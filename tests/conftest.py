"""What a test needs, and what did not run.

Two markers:

- ``linux``: Linux system calls (``openat2``, ``renameat2``, ``O_TMPFILE``,
  leases, inotify, memfd seals). Skipped on other platforms.
- ``privileged``: root or a capability: mounts, loop devices,
  ``CAP_LINUX_IMMUTABLE``, acting as other users. Such a test skips without
  it, and the summary lists every privileged test that did not run, so that
  the evidence a journal cites is never absent without saying so. With
  ``WEND_REQUIRE_PRIVILEGED=1`` (the privileged CI job), a privileged test
  that skips fails instead.

Measurements made by scripts (benchmarks, probes, the mutation harness) are
not tests and run in neither job; docs/journal/2026-10-22-research-index.md
lists them with the commands that rerun them.

On Windows, the tests in `POSIX_HOST` do not run either: they were written for a POSIX
host. The report's header says so.
"""

import os
import platform
import sys

import pytest
from hypothesis import Phase, settings


# The mutation harness asks only whether a test fails. It neither shrinks
# nor explains a failure, and keeps no examples between runs, so that no
# mutant's verdict depends on another's (experiments/mutation/mutants.py).
settings.register_profile(
    "mutation", phases=[Phase.explicit, Phase.generate, Phase.target], database=None
)


REQUIRE = "WEND_REQUIRE_PRIVILEGED"
_skipped: dict[str, str] = {}
_ran: set[str] = set()


# What a Windows host does not run (found by running everything there, #33).
# POSIX expressions are lexical, and their rules are tested on Windows too. These
# use them with the host's own paths and disk, which SEMANTICS §16.7 does not
# support, or import Linux system calls.
POSIX_HOST = {
    # import fcntl
    "consistency_test.py",
    "drafts_test.py",
    "durability_test.py",
    "events_test.py",
    "fresh_test.py",
    "held_test.py",
    "leases_test.py",
    "lifecycle_test.py",
    "publish_test.py",
    "synthesis_test.py",
    # read and write trees through POSIX expressions
    "conditions_fs_test.py",
    "evidence_test.py",
    "examples_test.py",
    "fs_test.py",
    "fsspec_test.py",
    "infer_test.py",
    "knowledge_test.py",
    "schema_test.py",
    "templates_test.py",
    # single tests that compare with the host's Path, or use its disk
    "algebra_test.py::test_not_pathlike_by_design",
    "bindings_test.py::test_an_object_binds_by_field_name_everywhere",
    "conditions_test.py::test_binding_a_step_binds_each_path_and_keeps_what_it_declares",
    "conditions_test.py::test_match_and_glob_only_find_contained_paths",
    "conditions_test.py::test_under_resolves_symlinks_when_checked",
    "defaults_test.py::test_a_lens_target_fills_its_defaults",
    "defaults_test.py::test_glob_discovers_defaulted_parameters_rather_than_fixing_them",
    "defaults_test.py::test_render_uses_the_default_of_an_unbound_parameter",
    "match_test.py::test_glob_uses_the_same_segment_plans",
    "pydantic_test.py::test_a_path_must_match_and_its_type_decides_the_value",
    "pydantic_test.py::test_conditions_combine_with_a_pattern",
    "pydantic_test.py::test_preconditions_are_checked",
    "runs_test.py::test_preconditions_of_an_open_output_are_checked_for_each_file",
    "security_test.py::test_literal_strings_are_trusted_paths",
    "steps_test.py::test_a_base_of_the_other_phase_is_not_evidence",
    "types_read_back_test.py::test_a_path_type_keeps_its_kind_and_choices",
    "union_test.py::test_difference_drops_what_another_pattern_matches",
    "union_test.py::test_first_is_the_first_alternative_that_exists",
    "union_test.py::test_query_match_applies_every_filter",
}
collect_ignore = [n for n in POSIX_HOST if "::" not in n] if os.name == "nt" else []


def pytest_report_header() -> str | None:
    if os.name != "nt":
        return None
    return f"NOT RUN on a Windows host: {', '.join(sorted(POSIX_HOST))}"


def _yama() -> str:
    """Yama's ptrace_scope, which decides what the drafts tests expect."""
    try:
        with open("/proc/sys/kernel/yama/ptrace_scope") as f:
            return f", Yama ptrace_scope {f.read().strip()}"
    except OSError:
        return ", no Yama"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "linux: needs Linux system calls")
    config.addinivalue_line(
        "markers", "privileged: needs root or a capability; listed when it skips"
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if os.name == "nt":
        host = pytest.mark.skip(reason="written for a POSIX host")
        for item in items:
            if f"{item.path.name}::{item.name}" in POSIX_HOST:
                item.add_marker(host)
    if sys.platform.startswith("linux"):
        return
    skip = pytest.mark.skip(reason="needs Linux system calls")
    for item in items:
        if item.get_closest_marker("linux"):
            item.add_marker(skip)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    report = yield
    if item.get_closest_marker("privileged") is None:
        return report
    if report.when == "call" and not report.skipped:
        _ran.add(item.nodeid)
    if report.skipped:
        reason = (
            report.longrepr[2]
            if isinstance(report.longrepr, tuple)
            else str(report.longrepr)
        )
        if os.environ.get(REQUIRE) == "1":
            report.outcome = "failed"
            report.longrepr = f"a privileged test skipped where {REQUIRE}=1: {reason}"
        else:
            _skipped[item.nodeid] = reason
    return report


def pytest_terminal_summary(terminalreporter) -> None:
    tr = terminalreporter
    if not (_skipped or _ran):
        return
    tr.section("privileged evidence")
    tr.write_line(
        f"as uid {getattr(os, 'geteuid', lambda: None)()}, on {platform.system()} {platform.release()}{_yama()}"
    )
    for nodeid, reason in sorted(_skipped.items()):
        tr.write_line(f"NOT RUN  {nodeid}: {reason}")
    tr.write_line(
        f"{len(_ran)} privileged tests ran; {len(_skipped)} did not"
        + (
            " (their claims are unchecked by this run: run as root, or see the "
            "privileged CI job)"
            if _skipped
            else ""
        )
    )
