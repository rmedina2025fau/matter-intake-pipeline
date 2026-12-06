"""Runs E3 jobs for one document and hands results to E4 (A2 7.5 R2, R3 and 7.7).

Jobs run inline here so the prototype stays one process. Each job is still recorded
(ModelJob) with its attempts, state and config version, and a stale impact job is
requeued instead of applied.
"""
from .checks import _flag, apply_candidates, refresh_missing, validate_candidates, validate_proposals
from .config import CONFIG
from .errors import ModelError, Rejected
from .model import get_adapter


def _job(store, matter_id, row_id, task, evidence_rev=None):
    cur = store.ex("INSERT INTO model_jobs (matter_id, document_row, task, evidence_rev, state, config_version) "
                   "VALUES (?,?,?,?, 'queued', ?)", matter_id, row_id, task, evidence_rev, CONFIG["config_version"])
    return cur.lastrowid


def _job_set(store, job_id, **kw):
    for k, v in kw.items():
        store.ex(f"UPDATE model_jobs SET {k}=? WHERE id=?", v, job_id)


def process(store, user, matter_id, row_id, adapter=None):
    """Extract candidates from one registered document, apply E4 rules, and for a
    late document ask for possible impacts on approved facts."""
    store.require(user, matter_id, {"staff"})
    adapter = adapter or get_adapter()
    doc = store.one("SELECT * FROM documents WHERE id=? AND matter_id=?", row_id, matter_id)
    if not doc:
        raise Rejected("Document not found in this matter.")
    if doc["state"] != "registered":
        raise Rejected(f"{doc['doc_id']} is {doc['state']}, not registered.")
    if doc["doc_type"] == "unclassified":
        raise Rejected(f"{doc['doc_id']} is unclassified. Staff assign a type first (FR-02).")

    job = _job(store, matter_id, row_id, "extract")
    store.ex("UPDATE documents SET state='processing' WHERE id=?", row_id)
    cands, error = None, None
    for attempt in range(1, CONFIG["max_model_attempts"] + 1):
        _job_set(store, job, state="running", attempts=attempt)
        try:
            raw = adapter.extract(doc["text"])
            if not isinstance(raw, list):
                raise ModelError("output breaks the schema")
            cands = raw
            break
        except ModelError as e:
            error = str(e)
            store.audit(user, matter_id, "model_attempt_failed", job=job, attempt=attempt, error=error)
        except Exception as e:  # adapter bug: no retry, fail visibly so staff can retry
            error = f"adapter error: {type(e).__name__}"
            store.audit(user, matter_id, "model_attempt_failed", job=job, attempt=attempt, error=error)
            break
    if cands is None:
        with store.tx():
            _job_set(store, job, state="failed", error=error)
            store.ex("UPDATE documents SET state='failed', failure=? WHERE id=?", f"extraction failed: {error}", row_id)
            store.bump(matter_id)
        return {"state": "failed", "error": error}

    with store.tx():
        valid = validate_candidates(store, user, matter_id, doc["text"], cands)
        created = apply_candidates(store, user, matter_id, doc, valid)
        store.ex("UPDATE documents SET state='processed' WHERE id=?", row_id)
        refresh_missing(store, matter_id)
        _job_set(store, job, state="applied")
        store.bump(matter_id)
        store.audit(user, matter_id, "extracted", doc_id=doc["doc_id"], version=doc["version"],
                    candidates=len(cands), kept=len(valid), facts=created, model=getattr(adapter, "name", "?"))
    result = {"state": "processed", "facts": created, "proposals": [], "dropped": len(cands) - len(valid)}
    if doc["after_snapshot"]:
        result["proposals"] = propose_impacts(store, user, matter_id, row_id, adapter)
    return result


def propose_impacts(store, user, matter_id, row_id, adapter):
    """E3 call 2. A result built on an evidence revision that moved is not applied: the
    job is requeued with fresh context, up to the attempt limit (R3, A2 7.7)."""
    doc = store.one("SELECT * FROM documents WHERE id=?", row_id)
    for attempt in range(1, CONFIG["max_model_attempts"] + 1):
        evidence_rev, _ = store.revs(matter_id)
        job = _job(store, matter_id, row_id, "propose_impacts", evidence_rev)
        _job_set(store, job, state="running", attempts=attempt)
        # approved basis: approved facts, plus facts E4 just reopened (they were approved a moment ago)
        targets = [f for f in store.facts(matter_id) if f["status"] in ("staff_approved", "needs_rereview")]
        try:
            proposals = adapter.propose_impacts(doc["text"], targets)
        except ModelError as e:
            _job_set(store, job, state="failed", error=str(e))
            continue
        with store.tx():
            if store.revs(matter_id)[0] != evidence_rev:
                _job_set(store, job, state="stale")
                store.audit(user, matter_id, "impact_job_stale_requeued", job=job, built_on=evidence_rev)
                continue
            valid = validate_proposals(store, user, matter_id, doc, proposals, evidence_rev)
            _job_set(store, job, state="applied")
            store.bump(matter_id)
            store.audit(user, matter_id, "impacts_proposed", doc_id=doc["doc_id"], count=len(valid))
            return valid
    with store.tx():
        _flag(store, matter_id, "impact_check_failed", [], doc, state="info",
              detail="impact check did not finish; staff disposition is still required")
        store.bump(matter_id)
    return []
