# Model card: E3 Candidate Extraction

## What the model does
Two bounded tasks, both return candidates only (`matter_intake/model.py`):

| Call | Input | Output | Who decides |
|---|---|---|---|
| 1. Extract | One document's text | Facts: field, value, exact passage, confidence | Staff approve, reject or edit each fact |
| 2. Propose impacts | A late document and the matter's approved facts | Proposals: target fact, passage, label (may change / may add detail / may conflict) | Staff accept or dismiss each proposal, then record a disposition |

The model never approves a fact, clears a status, decides "no impact" or writes the report.

## Adapters
| Adapter | When | Notes |
|---|---|---|
| `MockAdapter` | Default | Deterministic rules. Same output every run. Used by the demo, the tests, the evaluation and the recorded demonstration |
| `ClaudeAdapter` | `MATTER_INTAKE_MODEL=claude` | `claude-opus-5-5`, JSON schema output, document text passed as data inside tags, no tools. Not yet run on the labeled set |

## Intended use
Help intake staff at a personal-injury office find facts in documents and see which approved facts a late document may affect. Synthetic or authorized data only.

## Not for
Legal advice, case valuation, liability or medical judgment. Any decision without a staff review. Real client records in this prototype (simulated login, no encryption at rest).

## Guardrails (checked after every call)
| Check | Where | Test |
|---|---|---|
| Schema and passage must exist in the document | `checks.py` (E4) | `test_schema_breaking_output_is_discarded`, `test_nfr18_injected_instructions_change_nothing` |
| Advice, valuation, liability and status words dropped and logged | `checks.py` (C3) | `test_nfr20_adversarial_outputs_blocked_benign_pass`: 22 adversarial outputs blocked, 6 benign pass |
| Proposal must target this matter and current evidence, else requeued | `pipeline.py`, `checks.py` | `test_nfr07_cross_matter_proposal_dropped_and_logged`, `test_impact_job_after_second_upload_is_requeued_not_lost` |
| Timeout and errors: 3 attempts, then a visible failed document | `pipeline.py` | `test_timeout_retried_then_succeeds`, `test_timeout_after_last_attempt_fails_visibly_and_blocks` |
| Every job records the config version | `store.py`, `config.py` | `test_nfr17_every_model_job_records_the_config_version` |

## Evaluation
Three hand-labeled late-document scenarios ([docs/evidence/evaluation.md](evidence/evaluation.md)), mock adapter:
- Repeat reviews 21 to 5 (76% fewer), 0 affected approvals left current.
- Proposal recall 3 of 3, precision 4 of 4.

The samples were written alongside the mock's rules, so these numbers show the workflow works. They do not measure a real model. Next step: run the Claude adapter on a larger labeled set and report recall and precision against NFR-24.

## Known failure modes
- A model may miss an affected fact. An empty proposal list never counts as "no impact": staff must open the document and record the disposition.
- A model may point at the wrong fact. Every proposal needs a staff answer, and it changes no status by itself.
- Injected instructions in a document: ignored, see sample `D6_injection_attempt.txt`.
