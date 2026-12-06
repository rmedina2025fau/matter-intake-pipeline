# AI assistance record

The brief asks to record material AI assistance, validation work, rejected or revised outputs, and known limits. This is that record.

## Tool and role

Claude Code (Anthropic) was the coding assistant. I set the scope and the design. The design is my Assignment 2 report (revision 3): components E1 to E7, controls C1 to C4, records, processing rules R1 to R12 and the validation questions for FR-01 to FR-20 and NFR-01 to NFR-25. The assistant drafted code, tests, samples and documentation from that specification. I reviewed every file and ran everything locally before each commit.

## Rules I gave the assistant (A2 Section 8.4)

- Do not change the record formats, state rules, gate conditions or the single-writer rule without a recorded decision.
- Synthetic data only. No real client data in prompts, tests or the repository.
- Tests come from the requirements and validation questions, not from the generated code. Test names carry the requirement ID.
- No packages for the core. The real model adapter is optional.

## What was checked and how

| Check | How | Result |
|---|---|---|
| Every FR and NFR the prototype claims | One or more unit tests per requirement, 56 total | All pass on Python 3.9, 3.12, 3.15 (CI 3.10, 3.12) |
| Core scenario end to end | `demo.py`, read line by line against A2 Section 7.8 | Matches, with one design change (below) |
| Web UI | Walked the normal path and the exception table in the README by hand | All behave as listed |
| Workload and proposal quality | `evaluate.py` on three hand-labeled scenarios | 76% fewer repeat reviews. Mock adapter only |

## Rejected or revised outputs

| Output | Problem found | What changed |
|---|---|---|
| Demo stale-save step | It reused an evidence revision that happened to still be current, so the "stale" save went through and silently re-approved F6 | Demo now captures the revision when the screen opens, before the late document. The save is rejected as it should be |
| "Approvals kept" check in the demo | Compared decision timestamps at one-second resolution, so a new decision in the same second looked unchanged | Compares decision IDs instead |
| Workload test labels | The test and `evaluate.py` labeled the replacement scenario differently | One labeled set in `evaluate.py`. The test reads it |
| Impact proposals | Proposals only targeted approved facts. E4 had already reopened F5 for a conflict, so no proposal pointed at F5 | Proposals also target facts reopened in the same run. Recorded in `docs/architecture.md` |
| Audit call in `decide` | Keyword clash crashed the first approval | Renamed the field |
| Correction-line rule in the mock | Missed the visit fact (F7) because it compared the visit value, not the visit date | Also matches the event date |

## End-of-project review

Before submission three other AI agents reviewed the work, read-only: one for code bugs, one to check every claim in the report against the code, one to grade the report against the rubric. I checked each finding against the code before changing anything.

| Finding | Confirmed? | Fix |
|---|---|---|
| Excluding a late document closed its open proposals without staff answering them | Yes, reproduced | Exclusion now needs every proposal answered first, like the other dispositions |
| Denials (stale save, blocked sign-off, held duplicate) were audited inside the transaction that then rolled back, so C2 lost them | Yes, 0 audit rows | The store re-writes denial entries after a rollback. Test checks each one |
| An unexpected adapter error left a document stuck in processing | Yes | Any adapter error now fails the document visibly. Staff retry works |
| An edit could cite a failed or excluded document | Yes | Edits cite processed documents only |
| Retyping a processed document turned the current snapshot historical | Yes | Only a registered, unclassified document can get a type |
| Bad link parameters dropped the connection | Yes | The page shows a message |
| The duplicate's second source was stored on a flag but never shown | Yes | The UI and the signed report list it as "same value also in" |
| Proposal recall counted facts reopened by rules | Yes | `evaluate.py` now scores proposals alone. Result unchanged, 3 of 3 |
| Several requirement tests checked less than their name says (FR-01, FR-04, FR-05, FR-16, FR-19, NFR-21) and FR-10 had none | Yes | Tests extended. New file `tests/test_gate_audit_and_report.py`. 56 tests |

## Final check before submission

A second read-only pass checked the README from a fresh clone, every number and test name in the report, and the report layout. No claim in the report was wrong. Fixed: README Python version (3.9+ works), a Configuration section, a requirement range that included NFR-08 (not built), the test count in the table above, the UI message "Flag acknowledgeed", the readiness wording "is needs rereview", and the sequence diagram, split in two so it can be read in print. The recorded demonstration in `docs/demo/` was made with a Playwright script (written with the assistant) that clicks through the real UI.

## Limits I accept

- The mock adapter's perfect scores come from samples written alongside its rules. They show the workflow works, not that a model would do as well.
- The Claude adapter follows the Anthropic SDK documentation and uses structured output, but I did not run it against the labeled set. That is the next step before any claim about real model quality.
- Concurrency is tested in one process with one lock. Not across machines.
