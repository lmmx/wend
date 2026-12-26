"""The attribution gate (.github/check_attribution.py), on commits made for the purpose.

unittest, not pytest, so that the gate's own job can run this file with nothing installed.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".github"))
import check_attribution  # noqa: E402
from strip_ai_footer import strip  # noqa: E402


OWNER = ("Louis Maddox", "louismmx@gmail.com")
OWNER_WEB = ("Louis Maddox", "lmmx@users.noreply.github.com")
GITHUB = ("GitHub", "noreply@github.com")
ACTIONS = (
    "github-actions[bot]",
    "41898282+github-actions[bot]@users.noreply.github.com",
)
PRE_COMMIT = (
    "pre-commit-ci[bot]",
    "66853113+pre-commit-ci[bot]@users.noreply.github.com",
)
CLAUDE = ("Claude", "noreply@anthropic.com")
GUEST = ("Claude Shannon", "shannon@example.org")
SESSION = "https://claude.ai/code/session_0123456789abcdef"
MARKER = '<!-- claude-projects-attribution: {"github_login":"someone"} -->'
FOOTER = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"

GOOD_COMMITS = [
    ("feat: a thing\n\nWhy it is.\n", OWNER, OWNER),
    ("feat: a thing (#1)\n\n* feat: a thing\n", OWNER_WEB, GITHUB),
    ("chore(release): bump 🐍 -> v0.6.1\n", ACTIONS, ACTIONS),
    ("chore(pre-commit): autofix run\n", PRE_COMMIT, PRE_COMMIT),
    ("fix: theirs\n\nCo-authored-by: Ada <ada@example.org>\n", GUEST, OWNER),
    ("docs: what an AI model reads, by session\n", OWNER, OWNER),
]
BAD_COMMITS = [
    ("feat: a\n\nCo-Authored-By: Claude Opus <noreply@anthropic.com>\n", OWNER, OWNER),
    ("feat: a\n\nco-authored-by: Copilot <copilot@github.com>\n", OWNER, OWNER),
    (f"feat: a\n\nClaude-Session: {SESSION}\n", OWNER, OWNER),
    (f"feat: a\n\nMore.\n\n{SESSION}\n\nAnd more.\n", OWNER, OWNER),
    (f"feat: a\n\n{FOOTER}\n", OWNER, OWNER),
    (f"feat: a\n\n{MARKER}\n", OWNER, OWNER),
    ("feat: a\n", CLAUDE, OWNER),
    ("feat: a\n", OWNER, CLAUDE),
    ("feat: a\n", ("Codex", "codex@example.org"), OWNER),
    ("feat: a\n\n[skip ci]\n", OWNER, OWNER),
]


class Repo(unittest.TestCase):
    """A repository of its own, with one commit on master."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        # Neither the machine's Git configuration nor its identity takes part.
        env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.git("init", "-q", "-b", "master")
        self.base = self.commit("chore: start\n")

    def git(self, *args, **kwargs):
        run = subprocess.run(["git", *args], check=True, capture_output=True, **kwargs)
        return run.stdout.decode().strip()

    def commit(self, message, author=OWNER, committer=OWNER):
        people = {}
        for role, (name, email) in {"AUTHOR": author, "COMMITTER": committer}.items():
            people |= {f"GIT_{role}_NAME": name, f"GIT_{role}_EMAIL": email}
        self.git(
            "commit", "-q", "--allow-empty", "--cleanup=verbatim", "-F", "-",
            input=message.encode(), env=os.environ | people,
        )  # fmt: skip
        return self.git("rev-parse", "HEAD")

    def raw_commit(self, raw):
        sha = self.git(
            "hash-object", "-t", "commit", "-w", "--literally", "--stdin", input=raw
        )
        self.git("reset", "-q", "--soft", sha)
        return sha

    def run_check(self, *args, stdin=""):
        out = io.StringIO()
        given = io.TextIOWrapper(io.BytesIO(stdin.encode()))
        with contextlib.redirect_stdout(out), mock.patch("sys.stdin", given):
            code = check_attribution.main(list(args))
        return code, out.getvalue()

    def push(self, before=None):
        return self.run_check(
            "push", "--before", before or self.base, "--after", "HEAD"
        )

    def pr(self, title="feat: a thing", body="What it does.", own=True, meta=None):
        path = Path("meta.json")
        path.write_text(
            json.dumps({"title": title, "body": body}) if meta is None else meta
        )
        args = ["pr", "--head", "HEAD", "--base", self.base, "--meta", str(path)]
        return self.run_check(*args, *(["--own-branch"] if own else []))


class Commits(Repo):
    def test_ordinary_commits_pass(self):
        for commit in GOOD_COMMITS:
            self.commit(*commit)
        self.assertEqual(self.push()[0], 0, self.push()[1])
        self.assertEqual(self.pr()[0], 0, self.pr()[1])

    def test_each_violation_fails_wherever_it_is_in_the_range(self):
        for bad in BAD_COMMITS:
            with self.subTest(bad):
                self.git("reset", "-q", "--soft", self.base)
                sha = self.commit(*bad)
                self.commit("fix: a clean commit on top\n")
                for code, out in (self.push(), self.pr()):
                    self.assertEqual(code, 1, out)
                    self.assertIn(f"commit {sha}", out)

    def test_a_violation_on_a_merged_side_branch_fails(self):
        self.git("switch", "-q", "-c", "side")
        self.commit(*BAD_COMMITS[0])
        self.git("switch", "-q", "master")
        self.commit("feat: meanwhile\n")
        who = {"GIT_COMMITTER_NAME": OWNER[0], "GIT_COMMITTER_EMAIL": OWNER[1]}
        who |= {"GIT_AUTHOR_NAME": OWNER[0], "GIT_AUTHOR_EMAIL": OWNER[1]}
        self.git(
            "merge", "-q", "--no-ff", "-m", "Merge side", "side", env=os.environ | who
        )
        self.assertEqual(self.push()[0], 1)

    def test_what_the_base_already_has_is_not_blamed(self):
        old = self.commit(*BAD_COMMITS[0])
        self.commit("fix: new\n")
        self.assertEqual(self.push(before=old)[0], 0)

    def test_an_unknown_committer_fails_on_our_branches_only(self):
        self.commit("feat: a\n", ("root", "root@vm"), ("root", "root@vm"))
        self.assertEqual(self.pr(own=True)[0], 1)
        self.assertEqual(self.pr(own=False)[0], 0)


class Unreadable(Repo):
    def test_a_range_that_cannot_be_read(self):
        self.commit("feat: a\n")
        for before in ("0" * 40, "f" * 40, "nowhere", "HEAD"):
            with self.subTest(before):
                self.assertEqual(self.push(before=before)[0], 2)

    def test_a_shallow_clone(self):
        self.commit("feat: a\n")
        self.git("clone", "-q", "--depth", "1", f"file://{os.getcwd()}", "shallow")
        os.chdir("shallow")
        self.assertEqual(self.push(before="HEAD")[0], 2)

    def test_commits_that_do_not_decode(self):
        who = "Louis Maddox <louismmx@gmail.com> 1 +0000"
        tree = self.git("rev-parse", "HEAD^{tree}")
        head = f"tree {tree}\nparent {self.base}\nauthor {who}\ncommitter {who}\n"
        for raw in (
            head.encode() + b"\nfeat: \xff\n",
            head.encode() + b"encoding no-such\n\nfeat: a\n",
        ):
            with self.subTest(raw):
                self.raw_commit(raw)
                self.assertEqual(self.push()[0], 2)

    def test_a_trailer_after_a_nul_is_seen(self):
        who = "Louis Maddox <louismmx@gmail.com> 1 +0000"
        tree = self.git("rev-parse", "HEAD^{tree}")
        head = f"tree {tree}\nparent {self.base}\nauthor {who}\ncommitter {who}\n"
        self.raw_commit(f"{head}\nfeat: a\0\n\nClaude-Session: x\n".encode())
        self.assertEqual(self.push()[0], 1)

    def test_metadata_that_cannot_be_read(self):
        self.commit("feat: a\n")
        for meta in (
            "",
            "{",
            "[]",
            "{}",
            '{"title": "a"}',
            '{"title": null, "body": ""}',
        ):
            with self.subTest(meta):
                self.assertEqual(self.pr(meta=meta)[0], 2)


class Metadata(Repo):
    def test_title_and_body(self):
        self.commit("feat: a\n")
        self.assertEqual(self.pr(body=None)[0], 0)
        self.assertEqual(self.pr(title=f"feat: a {SESSION}")[0], 1)
        self.assertEqual(self.pr(body=f"What.\n\n{FOOTER}\n")[0], 1)
        self.assertEqual(self.pr(body=strip(f"What.\n\n{FOOTER}\n\n{SESSION}\n"))[0], 0)

    def test_a_merge_message(self):
        self.assertEqual(
            self.run_check("message", stdin="feat: a (#1)\n\nWhy.\n")[0], 0
        )
        self.assertEqual(self.run_check("message", stdin="")[0], 2)
        for message in (BAD_COMMITS[0][0], BAD_COMMITS[-1][0]):
            self.assertEqual(self.run_check("message", stdin=message)[0], 1)


class Footer(unittest.TestCase):
    def test_strip(self):
        for given, want in [
            ("A thing.", "A thing."),
            ("", ""),
            (f"A thing.\n\n{FOOTER}\n\n{SESSION}\n", "A thing.\n"),
            (
                f"A\n\n---\n\nB\n\n---\n_Generated by [Claude Code]({SESSION})_",
                "A\n\n---\n\nB\n",
            ),
            (f"{FOOTER}\n\n{SESSION}", ""),
            (f"{MARKER}\n\nA thing.\n\nMore.\n", "A thing.\n\nMore.\n"),
        ]:
            with self.subTest(given):
                self.assertEqual(strip(given), want)


class Workflows(unittest.TestCase):
    """What the required status needs of its workflows, so that no edit loses it unnoticed."""

    def holds(self, name, *needed):
        text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
        for part in needed:
            self.assertIn(part, text)
        self.assertNotIn("continue-on-error", text)

    def test_nothing_filters_the_check_out(self):
        self.holds(
            "no-ai-attribution.yml",
            "\nname: no AI attribution\n",
            "on:\n  pull_request:\n    types: [opened, synchronize, reopened, edited]\n"
            "  push:\n    branches: [master]\n\n",
            "\njobs:\n  attribution:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n"
            "    steps:\n",
            '"$GATE/check_attribution.py" pr ',
            '"$GATE/check_attribution.py" push ',
        )

    def test_the_verdict_comes_after_every_run_of_it(self):
        self.holds(
            "attribution-verdict.yml",
            'on:\n  workflow_run:\n    workflows: ["no AI attribution"]\n    types: [completed]\n\n',
            "-f context=no-ai-attribution",
            ".github/check_attribution.py pr ",
        )


if __name__ == "__main__":
    unittest.main()
