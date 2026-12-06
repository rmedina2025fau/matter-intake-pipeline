# Contributing

This is a course prototype. Changes are welcome if they keep the design rules.

## Rules that do not change without a recorded decision

- The model only proposes. It never approves, rejects, clears or acknowledges anything.
- Staff decisions carry the versions they were based on. A stale save is rejected, never merged.
- Snapshots, review decisions, dispositions and the audit log are append-only.
- Every query is scoped to one matter after the user's assignment is checked.
- No real client data in code, tests, samples, issues or commits.

## Workflow

1. Open an issue that names the requirement (FR-xx or NFR-xx) the change touches.
2. Write or update a test named after that requirement first.
3. Run `python3 -m unittest discover -s tests` and `python3 demo.py`. Both must pass.
4. Keep the standard library only for the core. Optional adapters may import packages lazily.
5. Describe in the pull request what AI tools drafted and what you checked by hand.

## Style

Short functions, plain names, a docstring that names the requirement or rule. Comments explain why, not what.
