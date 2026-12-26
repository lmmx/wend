#!/usr/bin/env python3
"""Refuse AI attribution in commits, pull request metadata and merge messages.

    check_attribution.py pr --head SHA --base REF [--base REF ...] --meta FILE [--own-branch]
        every commit that HEAD has and no BASE has, then the title and body in FILE
        (the JSON of GET /repos/{owner}/{repo}/pulls/{n})
    check_attribution.py push --before SHA --after SHA
        every commit that a push introduced
    check_attribution.py message < message
        a squash or merge message, before it is used

Exit 0: clean. Exit 1: a violation. Exit 2: something could not be read, which is not a pass.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
from strip_ai_footer import PATTERN  # noqa: E402


# An author or committer that is a tool. Anchored to the whole name: a person may be a Claude.
AI_IDENTITY = re.compile(
    r"^(Claude( Code)?|ChatGPT|(OpenAI )?Codex|Gemini( CLI)?|(GitHub )?Copilot"
    r"|copilot-swe-agent|Cursor( Agent)?)(\[bot\])? <|@(anthropic|openai)\.com>",
    re.IGNORECASE,
)

# Who may commit on this repository's own branches, which only its owner, the owner's agents
# and these bots can push to. An author may be anyone else, as in a cherry-picked patch.
COMMITTERS = {
    "Louis Maddox <louismmx@gmail.com>",
    "Louis Maddox <lmmx@users.noreply.github.com>",
    "GitHub <noreply@github.com>",
    "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>",
    "pre-commit-ci[bot] <66853113+pre-commit-ci[bot]@users.noreply.github.com>",
}

# GitHub starts no push run for a commit whose message has one of these, so a squash made
# from it would reach master unchecked.
SKIPS_CI = re.compile(
    r"\[(skip ci|ci skip|no ci|skip actions|actions skip)\]|^skip-checks: *true",
    re.IGNORECASE,
)


class Unreadable(Exception):
    """Metadata that could not be read in full."""


def git(*args: str) -> bytes:
    run = subprocess.run(["git", *args], capture_output=True)
    if run.returncode:
        raise Unreadable(
            f"git {' '.join(args)}: {run.stderr.decode(errors='replace').strip()}"
        )
    return run.stdout


def text_problems(text: str) -> list[str]:
    return [
        f"AI attribution: {line.strip()}"
        for line in text.splitlines()
        if PATTERN.search(line)
    ]


def message_problems(message: str) -> list[str]:
    skips = [line for line in message.splitlines() if SKIPS_CI.search(line)]
    return text_problems(message) + [f"skips CI: {line.strip()}" for line in skips]


def commit_problems(sha: str, own_branch: bool = False) -> list[str]:
    # The raw object, since `git log` stops at a NUL and replaces bytes it cannot decode.
    raw = git("cat-file", "commit", sha)
    header, separator, message = raw.partition(b"\n\n")
    fields = dict(line.split(b" ", 1) for line in header.split(b"\n") if b" " in line)
    try:
        encoding = fields.get(b"encoding", b"utf-8").decode("ascii")
        people = {
            role: fields[role.encode()].decode(encoding).rsplit(" ", 2)[0]
            for role in ("author", "committer")
        }
        body = message.decode(encoding)
    except (KeyError, LookupError, UnicodeDecodeError) as error:
        raise Unreadable(f"commit {sha}: {error!r}") from error
    if not separator:
        raise Unreadable(f"commit {sha}: no message")
    problems = []
    for role, who in people.items():
        if AI_IDENTITY.search(who) or PATTERN.search(who):
            problems.append(f"AI {role}: {who}")
    if own_branch and not problems and people["committer"] not in COMMITTERS:
        problems.append(
            f"committer is not the owner or a known bot: {people['committer']}"
        )
    return problems + message_problems(body)


def introduced(head: str, bases: list[str]) -> list[str]:
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise Unreadable("the clone is shallow, so the range may be cut short")
    # Each end by itself: rev-list would take a name it cannot resolve for a path.
    ends = [
        git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        .decode()
        .strip()
        for ref in [head, *bases]
    ]
    shas = git("rev-list", ends[0], "--not", *ends[1:], "--").decode().split()
    if not shas:
        raise Unreadable(f"no commits in {head} that {', '.join(bases)} lacks")
    return shas


def metadata_problems(path: str) -> list[str]:
    try:
        meta = json.loads(Path(path).read_text(encoding="utf-8"))
        title, body = meta["title"], meta["body"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Unreadable(f"the pull request's metadata: {error!r}") from error
    if not isinstance(title, str) or not isinstance(body, str | None):
        raise Unreadable("the pull request's title or body is not text")
    return [f"title: {p}" for p in message_problems(title)] + [
        f"body: {p}" for p in text_problems(body or "")
    ]


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    modes = parser.add_subparsers(dest="mode", required=True)
    pr = modes.add_parser("pr")
    pr.add_argument("--head", required=True)
    pr.add_argument("--base", required=True, action="append")
    pr.add_argument("--meta", required=True)
    pr.add_argument("--own-branch", action="store_true")
    push = modes.add_parser("push")
    push.add_argument("--before", required=True)
    push.add_argument("--after", required=True)
    modes.add_parser("message")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    try:
        if args.mode == "message":
            message = sys.stdin.buffer.read().decode("utf-8")
            if not message.strip():
                raise Unreadable("the message is empty")
            found = {"message": message_problems(message)}
        else:
            own = args.mode == "pr" and args.own_branch
            ends = (
                (args.head, args.base)
                if args.mode == "pr"
                else (args.after, [args.before])
            )
            found = {
                f"commit {sha}": commit_problems(sha, own) for sha in introduced(*ends)
            }
            if args.mode == "pr":
                found["pull request"] = metadata_problems(args.meta)
    except (Unreadable, UnicodeDecodeError) as error:
        print(f"::error::could not read what to check: {error}")
        return 2
    for where, problems in found.items():
        for problem in problems:
            print(f"::error::{where}: {problem}")
    bad = sum(map(bool, found.values()))
    print(f"checked {', '.join(found)}: {bad or 'none'} in violation")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
