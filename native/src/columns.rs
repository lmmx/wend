//! The result: one typed column per slot, one row per path, null where a path does not
//! match.

use std::sync::Arc;

use arrow_array::{ArrayRef, Int64Array, LargeStringArray, RecordBatch, RecordBatchOptions};
use arrow_buffer::{BooleanBuffer, BooleanBufferBuilder, Buffer, NullBuffer, OffsetBuffer};
use arrow_schema::{DataType, Field, Schema};

use crate::matcher::{Matched, Value};
use crate::plan::{Slot, SlotType};

enum Builder {
    Int(Vec<i64>),
    Str { offsets: Vec<i64>, bytes: Vec<u8> },
}

/// Appends rows to columns that share one null mask: a path has all its values or none.
pub struct Builders {
    names: Vec<String>,
    columns: Vec<Builder>,
    valid: BooleanBufferBuilder,
}

/// A value to append that did not come from the matcher.
pub enum Owned {
    Int(i64),
    Str(String),
}

impl Builders {
    pub fn new(slots: &[Slot], rows: usize) -> Builders {
        let columns = slots
            .iter()
            .map(|slot| match slot.kind {
                SlotType::Int => Builder::Int(Vec::with_capacity(rows)),
                SlotType::Str => {
                    let mut offsets = Vec::with_capacity(rows + 1);
                    offsets.push(0);
                    Builder::Str { offsets, bytes: Vec::new() }
                }
            })
            .collect();
        Builders {
            names: slots.iter().map(|s| s.name.clone()).collect(),
            columns,
            valid: BooleanBufferBuilder::new(rows),
        }
    }

    pub fn push(&mut self, row: &Matched) {
        for (column, value) in self.columns.iter_mut().zip(row.values) {
            match (column, value) {
                (Builder::Int(out), Value::Int(v)) => out.push(*v),
                (Builder::Str { offsets, bytes }, v) => {
                    bytes.extend_from_slice(row.text(*v).as_bytes());
                    offsets.push(bytes.len() as i64);
                }
                (Builder::Int(_), _) => unreachable!("an int slot holds an int"),
            }
        }
        self.valid.append(true);
    }

    /// Appends a row of values of the slots' types.
    pub fn push_owned(&mut self, row: &[Owned]) {
        for (column, value) in self.columns.iter_mut().zip(row) {
            match (column, value) {
                (Builder::Int(out), Owned::Int(v)) => out.push(*v),
                (Builder::Str { offsets, bytes }, Owned::Str(v)) => {
                    bytes.extend_from_slice(v.as_bytes());
                    offsets.push(bytes.len() as i64);
                }
                _ => unreachable!("values are converted by their slots' types"),
            }
        }
        self.valid.append(true);
    }

    pub fn push_null(&mut self) {
        for column in &mut self.columns {
            match column {
                Builder::Int(out) => out.push(0),
                Builder::Str { offsets, bytes } => offsets.push(bytes.len() as i64),
            }
        }
        self.valid.append(false);
    }

    pub fn finish(mut self) -> Batch {
        let matched = self.valid.finish();
        let nulls = NullBuffer::new(matched.clone());
        let nulls = (nulls.null_count() > 0).then_some(nulls);
        let mut fields = Vec::new();
        let mut arrays: Vec<ArrayRef> = Vec::new();
        for (name, column) in self.names.into_iter().zip(self.columns) {
            match column {
                Builder::Int(values) => {
                    fields.push(Field::new(name, DataType::Int64, true));
                    arrays.push(Arc::new(Int64Array::new(values.into(), nulls.clone())));
                }
                Builder::Str { offsets, bytes } => {
                    fields.push(Field::new(name, DataType::LargeUtf8, true));
                    let offsets = OffsetBuffer::new(offsets.into());
                    let bytes = Buffer::from_vec(bytes);
                    arrays.push(Arc::new(LargeStringArray::new(offsets, bytes, nulls.clone())));
                }
            }
        }
        let rows = RecordBatchOptions::new().with_row_count(Some(matched.len()));
        let schema = Arc::new(Schema::new(fields));
        let columns = RecordBatch::try_new_with_options(schema, arrays, &rows)
            .expect("the columns have the schema's types and one length");
        Batch { columns, matched }
    }
}

/// Some rows of the result.
pub struct Batch {
    pub columns: RecordBatch,
    /// Which rows matched, for a plan without columns too.
    pub matched: BooleanBuffer,
}
