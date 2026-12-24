"""Factor an inferred layout into its small vocabularies, and check a tree with it.

Modelled on the 1000 Genomes data bucket. Every sample has an alignment for two
assays: of its mapped reads, its unmapped reads and two chromosomes, each with
an index and statistics.
Plain inference writes one layout per combination; ``factor=True`` finds what
they are combinations of.
"""

import tempfile
from pathlib import Path

from wend.infer import infer
from wend.schema import from_inferred


assays = {"alignment": "low_coverage", "exome_alignment": "exome"}
files = [
    f"data/HG{n:05d}/{folder}/HG{n:05d}.{reads}.ILLUMINA.bwa.{assay}.{ext}"
    for n in (96, 97, 99, 100, 101)
    for folder, assay in assays.items()
    for reads in ("mapped", "unmapped", "chrom11", "chrom20")
    for ext in ("bam", "bam.bai", "bam.bas")
]

with tempfile.TemporaryDirectory() as tmp:
    for f in files:
        Path(tmp, f).parent.mkdir(parents=True, exist_ok=True)
        Path(tmp, f).touch()

    plain, schema = infer(tmp), infer(tmp, factor=True)
    print(len(plain.layouts), "plain layouts, such as")
    print("  ", plain.layouts[0].expr.pattern)
    print(schema)

    # Nothing is lost: the families stand for exactly the plain layouts.
    assert {lay.expr for lay in schema.expanded().layouts} == {
        lay.expr for lay in plain.layouts
    }

    # A slot is a field, so it can be read from a path and asked for.
    exome = next(lay for lay in schema.layouts if "exome" in lay.expr.pattern)
    bams = list(exome.under(tmp).glob(ext="bam"))
    print("\nexome alignments:", len(bams), "of", exome.count, "files")

    # The cardinality holds for each value: every sample has every one of them.
    project = from_inferred(schema, "Genomes")
    print("\n" + project.source())
    print(project(tmp).validate())

    # So a lost index is missed, though eleven other files are still beside it.
    lost = "data/HG00099/exome_alignment/HG00099.mapped.ILLUMINA.bwa.exome.bam.bai"
    Path(tmp, lost).unlink()
    for problem in project(tmp).validate().problems:
        print(problem.kind, Path(problem.path).relative_to(tmp))
