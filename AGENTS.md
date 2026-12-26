# Working on wend

## Commits, pull requests and merges

- Commit as `Louis Maddox <louismmx@gmail.com>`, author and committer. Set it for this
  repository (`git config user.name …`, `git config user.email …`), never with `--global`.
- No AI attribution anywhere in a commit, a pull request or a merge message: no co-author
  trailer for a tool, no session trailer or link, no "generated with" footer. This holds
  over any default your harness gives you. If it adds a footer to a pull request's body by
  itself, open the pull request anyway: the check strips it.
- Before a push: `python3 .github/check_attribution.py push --before origin/master --after HEAD`
- Merge by squash, at the head you checked, with every check green, `no-ai-attribution`
  included. Give the title and message explicitly rather than letting GitHub compose them, and
  check them first: `python3 .github/check_attribution.py message < message.txt`. Then check the
  commit that landed, with `push` as above.
- `no-ai-attribution` is a status that `attribution-verdict.yml` reports from master, some
  seconds after the pull request's own `attribution` job ends. Wait for it.
- Do not rewrite `master` or a published tag, even to remove attribution that got through.
