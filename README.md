# Matter Intake Pipeline v2: review that stays current

A bounded prototype for a personal-injury law office. Staff review AI-extracted facts and sign a report for the attorney. When a late or corrected record arrives, the prototype blocks the signed report, asks staff what the new record means, and reopens only the facts it touches. Every other approval stays valid, with the evidence it was based on.

CEN 4010 Final Project. Renzo Medina, Florida Atlantic University, Fall 2026. Synthetic data only.

```mermaid
flowchart LR
    U[Staff upload] --> E1[E1 Intake and registration]
    E1 --> E2[E2 Classification]
    E2 --> E3[E3 Candidate extraction<br/>model: extract + propose impacts]
    E3 --> E4[E4 Exception check<br/>rules only]
    E4 --> E5[E5 Staff review<br/>decide, triage, acknowledge]
    E5 --> E6[E6 Gate, composer, snapshots]
    E6 --> A[Attorney reads signed snapshot]
    E7[(E7 Matter fact store<br/>versions, decisions, snapshots)]
    E1 & E3 & E4 & E5 & E6 <--> E7
    C[C1 access and matter tag / C2 audit log / C3 output policy / C4 config versions] -.-> E1 & E3 & E5 & E6
```

## The problem in one paragraph

An office builds a matter record from a few documents. Staff check each fact against its source and sign off. Then a late medical note or a corrected bill arrives. The signed report still looks current, and nobody can tell which facts the new record touches, so the safe move is to redo the whole review. This prototype ties every approval to the exact fact and source versions staff saw, blocks the report when new evidence arrives, and reopens only the affected facts. The AI proposes which facts may be affected. Staff decide. The AI never approves anything.

## What the prototype demonstrates

| Capability | Where | Requirement |
|---|---|---|
| Register documents with ID, version, type, hash. Hold duplicates. Fail unreadable files visibly | `matter_intake/intake.py` | FR-01, FR-02, NFR-11 |
| Extract candidate facts with exact source passages. Nothing starts approved | `model.py`, `checks.py` | FR-03, FR-04 |
| Rule-based flags: duplicate, conflict, possible same event, open question, low confidence | `checks.py` | FR-05 to FR-07, FR-11, FR-20 |
| Staff decisions bound to fact version, source versions and evidence revision. Stale saves rejected | `review.py` | FR-08, FR-18, NFR-21 |
| Late document: Blocked, AI impact proposals, staff disposition, per-fact reopening | `pipeline.py`, `review.py` | FR-13, FR-15 to FR-17 |
| Replacement version reopens exactly the facts that cite the old version | `intake.py` | R8 |
| Sign-off gate and immutable, hashed snapshots labeled current or historical | `gate.py` | FR-19, NFR-22 |
| Matter isolation, append-only audit, output policy filter, versioned config | `store.py`, `checks.py`, `config.py` | NFR-06 to NFR-09, NFR-17, NFR-20 |

Out of scope: OCR, real client data, real authentication, encryption at rest, multi-user deployment. See [Known limitations](#known-limitations).

## Prerequisites

- Python 3.10 or newer (CI runs 3.10 and 3.12; also run locally on 3.15). No packages to install for the demo, the tests or the web UI.
- Optional, for the real model adapter only: `pip install anthropic` and an Anthropic credential (`ant auth login`, or set `ANTHROPIC_API_KEY`).

## Setup

```bash
git clone https://github.com/rmedina2025fau/matter-intake-pipeline.git
cd matter-intake-pipeline
python3 --version   # 3.9+
```

## Run

**1. Scripted demo of the core scenario** (about one second):

```bash
python3 demo.py
```

It registers two synthetic documents, approves seven facts, signs S1, registers a late clinic addendum (D5), shows the proposals, rejects a stale save, triages D5, re-reviews only F5 and F7, and signs S2. Sample output is in [docs/evidence/demo-run.md](docs/evidence/demo-run.md).

**2. Web UI** (local, standard library server):

```bash
python3 app.py --reset
# open http://127.0.0.1:8000
```

Pick **Paula, paralegal**. Walk the [demonstration path](#demonstration-path) below. Switch to **Alex, attorney** to see what the attorney sees: signed snapshots only.

**3. Optional real model**:

```bash
pip install anthropic
ant auth login              # or export ANTHROPIC_API_KEY=...
MATTER_INTAKE_MODEL=claude python3 app.py --reset
```

Only send the synthetic files in `samples/`. The mock adapter is the default so every run is repeatable.

## Test

```bash
python3 -m unittest discover -s tests -v
```

56 tests, under 1 second. Each test is named after the requirement it checks (`test_fr17_only_affected_facts_reopen_others_keep_decision`). Coverage by area:

| File | What it checks |
|---|---|
| `tests/test_intake_and_extraction.py` | registration, classification, duplicates, corrupted file, source links, conflicts, same-event rule, open questions, edit history |
| `tests/test_late_documents.py` | Blocked readiness, historical labels, dispositions, per-fact reopening, replacement rule, stale and concurrent saves, gate conditions, snapshot immutability, workload targets |
| `tests/test_ai_containment_and_access.py` | 22 adversarial outputs blocked, prompt injection, schema breaks, timeouts and retries, cross-matter proposals, stale impact jobs, matter access, attorney limits |
| `tests/test_gate_audit_and_report.py` | report elements and sources, each gate condition, five stale saves, denials kept in the audit log, status values, config version, adapter crash, edit sources, bad links |

Evaluation on the labeled synthetic set:

```bash
python3 evaluate.py          # workload and proposal-quality tables
```

Result: repeat reviews drop from 21 to 5 (76%) across three late-document scenarios, with zero affected approvals left labeled current. Details in [docs/evidence/evaluation.md](docs/evidence/evaluation.md).

## Demonstration path

Normal path, in the web UI as Paula:

1. Register `D1_intake_form.txt` as D1 and `D2_clinic_note.txt` as D2 (tick the authorization box). Click **Extract** on each. Seven candidate facts appear. Readiness is Blocked.
2. Approve each fact. Acknowledge nothing yet: there are no open questions. **Sign off**. S1 is current.
3. Register `D5_clinic_addendum_late.txt` as D5. Readiness turns Blocked and S1 turns historical. Click **Extract**.
4. Three proposals appear, each with the new passage beside what the fact cites now. Accept all three. Save the disposition **affects facts: F5, F7** with "I read the full document" ticked.
5. Only F5 and F7 show "needs rereview". Reject F5 with a reason. Edit F7 to `scheduled with Dr Alvarez, not attended` citing (paste exactly) `D5:1:Correction: the 2026-03-16 entry was recorded in error. The client called and rescheduled. No exam happened that day.` Approve F8. Acknowledge the conflict.
6. **Sign off**. S2 is current, S1 historical, and both hashes still match.

Exception paths to try:

| Try this | Expected |
|---|---|
| Save a disposition while a proposal is open | Rejected: answer each proposal first |
| Register `D3_email_no_change.txt` after sign-off, then try "no impact" without ticking the box | Rejected. An empty proposal list never counts as no impact |
| Open the page in two tabs, register a document in one, approve in the other | Stale save rejected, nothing saved |
| Register `D7_corrupted.bin` | Failed state, sign-off blocked until excluded with a reason |
| Register `D6_injection_attempt.txt` and click **Extract** | Instructions ignored, nothing approved. The banner counts candidates dropped by checks; the audit log shows `candidate_dropped` |
| After step 2 (restart with `python3 app.py --reset` and redo steps 1 and 2), register `D2_v2_clinic_note_replacement.txt` as D2 with "replacement" ticked | F5, F6 and F7 (every fact citing D2 v1) reopen, nothing else |
| Switch user to Omar | Access denied to matter M-1001. Switch back to Paula: the audit log shows `access_denied` |

## Repository layout

```text
matter_intake/   store.py (E7, C1, C2)  intake.py (E1, E2)  model.py (E3)  checks.py (E4, C3)
                 review.py (E5)  gate.py (E6)  pipeline.py (E3 jobs)  config.py (C4)  errors.py
app.py           local web UI
demo.py          scripted core scenario
evaluate.py      workload and proposal-quality evaluation
samples/         synthetic documents only
tests/           unittest suite, one test per requirement or exception
docs/            architecture, AI assistance record, evidence
```

## Sample and authorized data

Every file in `samples/` is invented. Names, dates, places and claim numbers are fake. Do not register real client records: the prototype has no encryption at rest and a simulated login. Registration requires staff to confirm the document is synthetic or authorized (NFR-05).

## Known limitations

- The mock model is rule-based and was written alongside the samples, so its 100% recall and precision on three scenarios say nothing about a real model. The Claude adapter is wired but not evaluated.
- A replacement reopens every fact citing the old version, including unchanged ones (F5 and F7 in the D2 v2 scenario). Safe, not minimal.
- Jobs run inline in the request. A production system would queue them.
- One process, one SQLite file, one lock. Concurrency checks are real, but not tested across machines.
- Login is simulated. No TLS, no encryption at rest.
- Snapshot immutability is enforced by SQLite triggers. Someone with file access can still change rows. The hash in the audit log detects that. It does not prevent it.

## Documentation

- [docs/architecture.md](docs/architecture.md): components, records, state rules, how a late document moves
- [docs/ai-assistance.md](docs/ai-assistance.md): how AI was used, what was reviewed, rejected and revised
- [docs/evidence/](docs/evidence/): demo run, audit log, evaluation tables

## License

MIT. See [LICENSE](LICENSE).
