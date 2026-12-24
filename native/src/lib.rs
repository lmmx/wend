//! wend's native batch matcher: many paths in, typed Arrow columns out.
//!
//! `wend_native` (Python) lowers a `wend.PathExpr` to a `Plan` and falls back to wend for
//! what a plan does not cover. This crate does no fallback of its own: it refuses a plan
//! it cannot run exactly, and hands back single paths it cannot decide.

mod columns;
mod format;
mod matcher;
mod path;
mod plan;

use arrow_array::cast::AsArray;
use arrow_array::ffi::from_ffi;
use arrow_array::ffi_stream::{ArrayStreamReader, FFI_ArrowArrayStream};
use arrow_array::types::Int64Type;
use arrow_array::{Array, ArrayRef, RecordBatchIterator, make_array};
use arrow_schema::{DataType, SchemaRef, ffi::FFI_ArrowSchema};
use pyo3::exceptions::{PyNotImplementedError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyCapsule, PyDict, PyList, PyString, PyTuple};

use columns::{Batch, Builders, Owned};
use format::Format;
use matcher::{Matcher, Outcome};
use plan::{Choices, Head, Part, Piece, Slot, SlotType};

fn arrow_error(e: arrow_schema::ArrowError) -> PyErr {
    PyValueError::new_err(e.to_string())
}

// ---------------------------------------------------------------------------
// Plans
// ---------------------------------------------------------------------------

/// A compiled expression over typed slots.
#[pyclass(frozen, module = "wend_native._native")]
struct Plan(plan::Plan);

#[pymethods]
impl Plan {
    /// `slots`: `(name, "int" | "str", choices | None)`.
    /// `head`: `"."`, `"/"`, `"//"`, or `(slot, absolute)`.
    /// `parts`: a literal segment, a slot (a splice), or a list of pieces, each a literal
    /// or `(slot, conversion, spec)`, where a spec of `None` is a whole segment.
    /// Raises NotImplementedError for a format this module does not reproduce.
    #[new]
    fn new(
        slots: Vec<(String, String, Option<Bound<'_, PyAny>>)>,
        head: Bound<'_, PyAny>,
        parts: Vec<Bound<'_, PyAny>>,
    ) -> PyResult<Plan> {
        let slots: Vec<Slot> =
            slots.into_iter().map(|(n, k, c)| slot(n, &k, c)).collect::<PyResult<_>>()?;
        let head = if let Ok((slot, absolute)) = head.extract::<(usize, bool)>() {
            Head::Param { slot, absolute }
        } else {
            match head.extract::<String>()?.as_str() {
                "." => Head::Relative,
                root @ ("/" | "//") => Head::Root(root.to_owned()),
                other => return Err(PyValueError::new_err(format!("no head {other:?}"))),
            }
        };
        let parts = parts.iter().map(|p| part(p, &slots)).collect::<PyResult<_>>()?;
        plan::Plan::new(head, parts, slots).map(Plan).map_err(PyNotImplementedError::new_err)
    }

    /// Match each path. `paths` is a list, or an object with Arrow's PyCapsule interface
    /// holding strings. `reference(path)` gives the bindings (or None) of a path the plan
    /// cannot decide, and may raise; it is called in the paths' order. At most `threads`
    /// threads share the work.
    fn run<'py>(
        &self,
        paths: &Bound<'py, PyAny>,
        reference: &Bound<'py, PyAny>,
        threads: usize,
    ) -> PyResult<Columns> {
        if let Ok(list) = paths.cast::<PyList>() {
            // A tuple of our own: `reference` is Python, and could change the list while
            // the paths' text is borrowed.
            let objects = list.to_tuple();
            let texts = objects.iter_borrowed().map(|o| o.extract::<&str>().ok());
            let texts = texts.collect();
            run(&self.0, &Paths { texts, objects: Some(&objects) }, reference, threads)
        } else {
            let chunks = arrow_strings(paths)?;
            let mut texts = Vec::with_capacity(chunks.iter().map(|c| c.len()).sum());
            for chunk in &chunks {
                texts.extend(chunk_strings(chunk));
            }
            if let Some(row) = texts.iter().position(Option::is_none) {
                return Err(PyTypeError::new_err(format!("row {row} is null, not a path")));
            }
            run(&self.0, &Paths { texts, objects: None }, reference, threads)
        }
    }

    fn __repr__(&self) -> String {
        format!("{:#?}", self.0)
    }
}

fn slot(name: String, kind: &str, choices: Option<Bound<'_, PyAny>>) -> PyResult<Slot> {
    let (kind, choices) = match (kind, choices) {
        ("int", None) => (SlotType::Int, None),
        ("str", None) => (SlotType::Str, None),
        ("int", Some(c)) => {
            let mut all: Vec<i64> = c.extract()?;
            all.sort_unstable();
            (SlotType::Int, Some(Choices::Int(all)))
        }
        ("str", Some(c)) => {
            let mut all: Vec<String> = c.extract()?;
            all.sort_unstable();
            (SlotType::Str, Some(Choices::Str(all)))
        }
        (other, _) => return Err(PyValueError::new_err(format!("no slot type {other:?}"))),
    };
    Ok(Slot { name, kind, choices })
}

fn part(part: &Bound<'_, PyAny>, slots: &[Slot]) -> PyResult<Part> {
    if let Ok(text) = part.extract::<String>() {
        return Ok(Part::Literal(text));
    }
    if let Ok(slot) = part.extract::<usize>() {
        return Ok(Part::Splice { slot });
    }
    let mut pieces = Vec::new();
    for piece in part.try_iter()? {
        let piece = piece?;
        if let Ok(text) = piece.extract::<String>() {
            if !text.is_empty() {
                pieces.push(Piece::Literal(text));
            }
            continue;
        }
        let (slot, conversion, spec): (usize, Option<String>, Option<String>) = piece.extract()?;
        let Some(spec) = spec else {
            pieces.push(Piece::Segment { slot });
            continue;
        };
        let int = slots.get(slot).is_some_and(|s| s.kind == SlotType::Int);
        let format = Format::parse(int, conversion.as_deref(), &spec)
            .map_err(PyNotImplementedError::new_err)?;
        pieces.push(Piece::Field { slot, format });
    }
    Ok(Part::Template(pieces))
}

// ---------------------------------------------------------------------------
// Running a plan
// ---------------------------------------------------------------------------

struct Paths<'a, 'py> {
    /// Each path's text, or None if it is not a `str`, or is one with a lone surrogate
    /// (a file name that is not UTF-8).
    texts: Vec<Option<&'a str>>,
    /// The paths as given, unless they came from Arrow.
    objects: Option<&'a Bound<'py, PyTuple>>,
}

/// The fewest paths worth a thread of their own.
const LEAST: usize = 8192;

fn run<'py>(
    plan: &plan::Plan,
    paths: &Paths<'_, 'py>,
    reference: &Bound<'py, PyAny>,
    threads: usize,
) -> PyResult<Columns> {
    let rows = paths.texts.len();
    let size = rows.div_ceil(threads.max(1)).max(LEAST);
    let mut out = Columns { batches: Vec::new(), rows, referred: 0, unheld: Vec::new() };
    let mut natively: Vec<Option<Batch>> = Vec::new();
    if rows > size {
        natively = std::thread::scope(|scope| {
            let chunks = paths.texts.chunks(size);
            let running: Vec<_> = chunks.map(|c| scope.spawn(|| match_all(plan, c))).collect();
            running.into_iter().map(|t| t.join().expect("matching does not panic")).collect()
        });
    }
    let mut natively = natively.into_iter();
    let mut start = 0;
    // Once without chunks, so that no paths still give their columns.
    while start < rows || out.batches.is_empty() {
        let end = rows.min(start + size);
        let batch = match natively.next().flatten() {
            Some(batch) => batch,
            // One chunk, or one with a path that only the reference can decide.
            None => match_with(plan, paths, start..end, reference, &mut out)?,
        };
        out.batches.push(batch);
        start = end;
    }
    Ok(out)
}

/// Matches paths without Python, or gives up at one that the plan cannot decide.
fn match_all(plan: &plan::Plan, texts: &[Option<&str>]) -> Option<Batch> {
    let mut matcher = Matcher::default();
    let mut out = Builders::new(&plan.slots, texts.len());
    for text in texts {
        let read = matcher.read(plan, (*text)?);
        match read.outcome {
            Outcome::Match => out.push(&read),
            Outcome::NoMatch => out.push_null(),
            Outcome::Ambiguous | Outcome::TooLarge => return None,
        }
    }
    Some(out.finish())
}

/// Matches paths in order, asking the reference for those that the plan cannot decide.
fn match_with<'py>(
    plan: &plan::Plan,
    paths: &Paths<'_, 'py>,
    rows: std::ops::Range<usize>,
    reference: &Bound<'py, PyAny>,
    columns: &mut Columns,
) -> PyResult<Batch> {
    let mut matcher = Matcher::default();
    let mut out = Builders::new(&plan.slots, rows.len());
    for row in rows {
        let text = paths.texts[row];
        if let Some(text) = text {
            let read = matcher.read(plan, text);
            match read.outcome {
                Outcome::Match => {
                    out.push(&read);
                    continue;
                }
                Outcome::NoMatch => {
                    out.push_null();
                    continue;
                }
                Outcome::Ambiguous | Outcome::TooLarge => {}
            }
        }
        columns.referred += 1;
        let path = match (paths.objects, text) {
            (Some(objects), _) => objects.get_item(row)?,
            (None, Some(text)) => PyString::new(reference.py(), text).into_any(),
            (None, None) => unreachable!("Arrow paths all have text"),
        };
        let answer = reference.call1((path,))?;
        if answer.is_none() {
            out.push_null();
            continue;
        }
        let values = answer.cast_into::<PyDict>()?;
        match held(plan, &values)? {
            Some(values) => out.push_owned(&values),
            None => {
                out.push_null();
                columns.unheld.push((row, values.unbind()));
            }
        }
    }
    Ok(out.finish())
}

/// The reference's values as the columns hold them, or None if one does not fit.
fn held(plan: &plan::Plan, values: &Bound<'_, PyDict>) -> PyResult<Option<Vec<Owned>>> {
    let mut row = Vec::new();
    for slot in &plan.slots {
        let value = values.as_any().get_item(&slot.name)?;
        let value = match slot.kind {
            SlotType::Int => value.extract().map(Owned::Int),
            SlotType::Str => value.extract().map(Owned::Str),
        };
        match value {
            Ok(v) => row.push(v),
            Err(_) => return Ok(None),
        }
    }
    Ok(Some(row))
}

/// The result of `Plan.run`.
#[pyclass(frozen, module = "wend_native._native")]
struct Columns {
    /// At least one.
    batches: Vec<Batch>,
    rows: usize,
    /// How many paths the reference decided.
    #[pyo3(get)]
    referred: usize,
    unheld: Vec<(usize, Py<PyDict>)>,
}

#[pymethods]
impl Columns {
    fn __len__(&self) -> usize {
        self.rows
    }

    /// The rows whose values do not fit the columns, with their bindings.
    #[getter]
    fn unheld<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        for (row, values) in &self.unheld {
            out.set_item(row, values)?;
        }
        Ok(out)
    }

    /// Whether each path matched.
    fn matched<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let mut all: Vec<bool> = self.batches.iter().flat_map(|b| b.matched.iter()).collect();
        for (row, _) in &self.unheld {
            all[*row] = true;
        }
        PyList::new(py, all)
    }

    /// Each column as a list of Python values.
    fn to_pydict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(py);
        for (i, field) in self.schema().fields().iter().enumerate() {
            let columns = self.batches.iter().map(|b| b.columns.column(i));
            let values = PyList::empty(py);
            for column in columns {
                values.call_method1(
                    "extend",
                    (match field.data_type() {
                        DataType::Int64 => PyList::new(py, column.as_primitive::<Int64Type>())?,
                        _ => PyList::new(py, column.as_string::<i64>())?,
                    },),
                )?;
            }
            for (row, bindings) in &self.unheld {
                values.set_item(*row, bindings.bind(py).as_any().get_item(field.name())?)?;
            }
            out.set_item(field.name(), values)?;
        }
        Ok(out)
    }

    fn __arrow_c_schema__<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyCapsule>> {
        let schema = FFI_ArrowSchema::try_from(self.schema().as_ref()).map_err(arrow_error)?;
        PyCapsule::new_with_value(py, schema, c"arrow_schema")
    }

    /// Arrow's PyCapsule interface: a stream of batches. The caller checks `unheld`.
    /// A requested schema is best effort, and this ignores it.
    #[pyo3(signature = (requested_schema=None))]
    fn __arrow_c_stream__<'py>(
        &self,
        py: Python<'py>,
        requested_schema: Option<Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyCapsule>> {
        let _ = requested_schema;
        let batches: Vec<_> = self.batches.iter().map(|b| Ok(b.columns.clone())).collect();
        let reader = RecordBatchIterator::new(batches, self.schema());
        let stream = FFI_ArrowArrayStream::new(Box::new(reader));
        PyCapsule::new_with_value(py, stream, c"arrow_array_stream")
    }
}

impl Columns {
    fn schema(&self) -> SchemaRef {
        self.batches[0].columns.schema()
    }
}

// ---------------------------------------------------------------------------
// Arrow input
// ---------------------------------------------------------------------------

/// The arrays of an object with Arrow's PyCapsule interface, if they hold strings.
fn arrow_strings(object: &Bound<'_, PyAny>) -> PyResult<Vec<ArrayRef>> {
    let chunks = if object.hasattr("__arrow_c_stream__")? {
        let capsule = object.call_method0("__arrow_c_stream__")?.cast_into::<PyCapsule>()?;
        let stream = capsule.pointer_checked(Some(c"arrow_array_stream"))?;
        // SAFETY: the capsule's name says that it holds a stream, and `from_raw` moves
        // the stream out, leaving a released one for the capsule's destructor.
        let reader = unsafe { ArrayStreamReader::from_raw(stream.as_ptr().cast()) };
        let reader = reader.map_err(arrow_error)?;
        reader.collect::<Result<Vec<_>, _>>().map_err(arrow_error)?
    } else {
        let pair = object.call_method0("__arrow_c_array__")?.cast_into::<PyTuple>()?;
        let schema = pair.get_item(0)?.cast_into::<PyCapsule>()?;
        let schema = schema.pointer_checked(Some(c"arrow_schema"))?;
        let array = pair.get_item(1)?.cast_into::<PyCapsule>()?;
        let array = array.pointer_checked(Some(c"arrow_array"))?;
        // SAFETY: the capsules' names say what they hold, and `pair` keeps both alive.
        // `from_raw` moves the array out, leaving a released one for its destructor.
        let data = unsafe {
            let array = arrow_array::ffi::FFI_ArrowArray::from_raw(array.as_ptr().cast());
            from_ffi(array, schema.cast::<FFI_ArrowSchema>().as_ref())
        };
        vec![make_array(data.map_err(arrow_error)?)]
    };
    if let Some(chunk) = chunks.iter().find(|c| {
        !matches!(c.data_type(), DataType::Utf8 | DataType::LargeUtf8 | DataType::Utf8View)
    }) {
        return Err(PyTypeError::new_err(format!(
            "paths must be strings, not an Arrow array of {}",
            chunk.data_type()
        )));
    }
    Ok(chunks)
}

fn chunk_strings(array: &ArrayRef) -> Box<dyn Iterator<Item = Option<&str>> + '_> {
    match array.data_type() {
        DataType::Utf8 => Box::new(array.as_string::<i32>().iter()),
        DataType::LargeUtf8 => Box::new(array.as_string::<i64>().iter()),
        _ => Box::new(array.as_string_view().iter()),
    }
}

/// The strings of an object with Arrow's PyCapsule interface, as Python strings.
#[pyfunction]
fn strings<'py>(py: Python<'py>, object: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let chunks = arrow_strings(object)?;
    PyList::new(py, chunks.iter().flat_map(chunk_strings).collect::<Vec<_>>())
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Plan>()?;
    m.add_class::<Columns>()?;
    m.add_function(wrap_pyfunction!(strings, m)?)
}
