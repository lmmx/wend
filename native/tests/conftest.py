"""The parity tests reuse wend's own expression corpora and reference evaluator, which
live in the repository's ``tests/``."""

import sys
from pathlib import Path


sys.path[:0] = [str(Path(__file__).parents[2] / "tests"), str(Path(__file__).parent)]
