# Architecture

Pattern: canonical model (1), Document Intelligence pipeline, from the course guide. Register, extract candidates with sources, validate with rules, human review, compose a work product. The change from Assignment 2 is not the pattern. It is how review survives new evidence.

![Architecture](img/arch.svg)

| Canonical element | Mine | Same or changed |
|---|---|---|
| API / CLI Ingestion | E1, E2 | Same, plus version, hash and an after-sign-off mark |
| Document Store | documents table | Same. Old versions never overwritten |
| GenAI Extraction Service | E3 | Same, plus a second call that proposes impacts of a late document. Candidates only |
| (none) | E4 Exception Check | Added. Rules only, between the model and the store |
| Knowledge / Fact Store | E7 | Same, plus decisions with their basis and two revision counters |
| Human Review Workbench | E5 | Same role, plus dispositions and stale-save refusal |
| GenAI Report Service | E6 | Changed. No model writes the report: templates, gate, hashed snapshot |
| Authorized Reviewer | Attorney | Same |

## Components and where they live

| Element | Responsibility | Code |
|---|---|---|
| E1 Intake and registration | Register each version, link replacements, raise new-evidence event | `intake.register` |
| E2 Classification | One of six types or unclassified | `intake.classify` |
| E3 Candidate extraction | Model call 1 extract, call 2 propose impacts. Candidates only | `model.py`, `pipeline.py` |
| E4 Exception check | Rules only. Identity rule, flags, proposal validation, invalidation on conflict | `checks.py` |
| E5 Staff review | Only writer of approved, rejected, acknowledged. Dispositions | `review.py` |
| E6 Gate, composer, snapshots | Gate R9, report from approved facts, hashed snapshots, current or historical | `gate.py` |
| E7 Matter fact store | Versions, decisions, counters, invalidation rule, transactions | `store.py` |
| C1 Access and matter context | Assignment and role check on every call | `Store.require` |
| C2 Audit log | Append-only entry per action | `Store.audit` |
| C3 Output policy filter | Deny-list on model values and on the composed report | `checks.policy_hits` |
| C4 Configuration registry | Versioned schema, prompts, rules, threshold. Stamped on every model job | `config.py` |

## Records

| Record | Mutable? | Notes |
|---|---|---|
| documents | state only | one row per version. Text and hash never change |
| facts | status pointer | points at the current version and decision |
| fact_versions | append-only | value, sources or no-source reason, origin model or staff |
| flags | state only | duplicate, conflict, possible_impact, possible_same_event, missing, low_confidence |
| decisions | append-only | fact version, source versions, evidence revision, prior decision |
| dispositions | append-only | affects / no impact / excluded, per late document |
| snapshots | append-only | content JSON and SHA-256 hash. No state column |
| attorney_marks | append-only | identity and time only |
| model_jobs | state only | attempts, stale or applied, config version |
| audit | append-only | every action, including denied access |

Append-only tables have SQLite triggers that abort UPDATE and DELETE.

Two counters per matter. **Evidence revision** moves on registration, disposition and invalidation. Staff saves check it. **Matter revision** moves on every report-affecting change. A snapshot is current only while the matter revision equals the value stored at sign-off.

## Fact states

![State machines](img/state.svg)

```mermaid
stateDiagram-v2
    [*] --> candidate: E3 extracts
    candidate --> staff_approved: staff approve or edit
    candidate --> staff_rejected: staff reject with reason
    staff_approved --> needs_rereview: invalidation (accepted proposal, disposition, E4 conflict, replacement)
    staff_rejected --> needs_rereview: invalidation
    needs_rereview --> staff_approved: new staff decision on current versions
    needs_rereview --> staff_rejected: new staff decision
```

No arrow out of `candidate` or `needs_rereview` is automatic. Only E5 moves a fact to approved or rejected.

## How a late document moves

![Sequence of a late document, part 1](img/seqA.svg)

![Sequence of a late document, part 2](img/seqB.svg)

```mermaid
sequenceDiagram
    participant P as Paralegal
    participant E1 as E1 Intake
    participant E3 as E3 Model
    participant E4 as E4 Rules
    participant E7 as E7 Store
    participant E6 as E6 Gate
    P->>E1: register D5 (after S1)
    E1->>E7: new version, evidence and matter revision +1
    Note over E6: readiness Blocked, S1 historical
    P->>E3: extract D5
    E3->>E4: candidates
    E4->>E7: F8 candidate, conflict F5/F8, F5 reopened by rule
    E3->>E4: proposals F5 may conflict, F5 may change, F7 may change
    E4->>E7: proposals stored as open flags, no status change
    P->>E7: accept proposals, disposition affects F5, F7
    E7->>E7: F7 reopened. F1 F2 F3 F4 F6 untouched
    P->>E7: re-decide F5, F7, F8, acknowledge conflict
    P->>E6: sign off
    E6->>E7: S2 with hash, current
```

## Control points

1. Basis check on every staff save: fact version, prior decision, evidence revision. One transaction.
2. Disposition required for every document registered after a snapshot. Not allowed while a proposal is open.
3. Sign-off gate (R9) and matter-revision check, in the same transaction as the snapshot write.
4. Output policy filter on model values and on the composed report.

## What changed from the Assignment 2 design during implementation

| Planned | Built | Why |
|---|---|---|
| Impact proposals target approved facts | Target approved facts and facts E4 reopened in the same run | E4 reopens a conflicting fact before call 2 runs. Without this, the proposal for that fact disappeared |
| Model jobs async with a queue | Inline, still recorded as jobs with attempts and stale state | One-process prototype. The stale and requeue rule is still tested |
| Immutability by database role grants | SQLite triggers | SQLite has no roles. Same effect inside the app |
| Duplicate value creates a flagged entry | No new fact. A duplicate flag lists the extra source | Keeps one fact per key and value, both sources visible |
| Denied actions are audited | Denials are re-written after the transaction that refused them rolls back | Found in review: the rollback was erasing the refusal itself |
| Disposition rules apply to affects and no impact | Also to excluded | Found in review: excluding closed open proposals unanswered |
