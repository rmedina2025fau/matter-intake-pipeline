"""E5 Staff Review Workspace: the only place a person approves, rejects, edits,
acknowledges, or records what a late document means (single-writer rule, A2 7.6)."""
import json

from .checks import refresh_missing
from .errors import Rejected, StaleBasis
from .store import now


def _check_evidence(store, user, matter_id, expected, what):
    current, _ = store.revs(matter_id)
    if current != expected:
        store.audit(user, matter_id, "stale_save_rejected", what=what, expected=expected, current=current)
        raise StaleBasis(f"New evidence arrived since you opened this screen (revision {expected} -> {current}). "
                         "Nothing was saved. Reload and review again.")
    return current


def decide(store, user, matter_id, fact_id, action, expected_version, expected_decision_id, expected_evidence_rev,
           value=None, sources=None, no_source_reason=None, reason=None):
    """FR-08, FR-18. Check and save are one transaction: of two concurrent decisions on one
    fact, only the first commits."""
    store.require(user, matter_id, {"staff"})
    if action not in ("approve", "reject", "edit"):
        raise Rejected(f"Unknown action {action}.")
    with store.tx():
        f = store.fact(matter_id, fact_id)
        if not f:
            raise Rejected(f"{fact_id} not found in this matter.")
        if f["current_version"] != expected_version or f["current_decision_id"] != expected_decision_id:
            store.audit(user, matter_id, "stale_save_rejected", fact_id=fact_id)
            raise StaleBasis(f"{fact_id} changed since you opened it (another decision or a new version). "
                             "Nothing was saved. Reload to see it.")
        evidence_rev = _check_evidence(store, user, matter_id, expected_evidence_rev, fact_id)
        version, used = f["current_version"], f["sources"]
        if action == "reject" and not reason:
            raise Rejected("A reason is required to reject a fact.")
        if action == "edit":
            if not value:
                raise Rejected("An edit needs a value.")
            sources = sources or []
            for s in sources:
                d = store.one("SELECT text FROM documents WHERE matter_id=? AND doc_id=? AND version=? "
                              "AND state='processed'", matter_id, s["doc_id"], s["version"])
                if not d or s["passage"] not in d["text"]:
                    raise Rejected(f"Passage not found in processed document {s['doc_id']} v{s['version']}.")
            if not sources and not no_source_reason:
                raise Rejected("An edit needs a supporting passage or a no-source reason (FR-04).")
            version += 1
            used = sources
            # the old passage stays in history and is never shown as support for the new value
            store.ex("INSERT INTO fact_versions (fact_id, version, value, sources, no_source_reason, confidence, "
                     "origin, created_at) VALUES (?,?,?,?,?,NULL,'staff',?)", fact_id, version, value,
                     json.dumps(sources), None if sources else no_source_reason, now())
        cur = store.ex(
            "INSERT INTO decisions (matter_id, fact_id, fact_version, source_versions, evidence_rev, decision, "
            "reviewer, at, reason, prior_decision_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            matter_id, fact_id, version, json.dumps(sorted({f"{s['doc_id']}@v{s['version']}" for s in used})),
            evidence_rev, action, user, now(), reason, expected_decision_id)
        status = "staff_rejected" if action == "reject" else "staff_approved"
        store.ex("UPDATE facts SET status=?, current_version=?, current_decision_id=?, reopen_reason=NULL "
                 "WHERE fact_id=?", status, version, cur.lastrowid, fact_id)
        store.bump(matter_id)
        store.audit(user, matter_id, "decision", fact_id=fact_id, choice=action, version=version,
                    decision_id=cur.lastrowid)
        if action == "reject":
            refresh_missing(store, matter_id)
        return cur.lastrowid


def resolve_flag(store, user, matter_id, flag_id, action, expected_evidence_rev, note=None):
    """Accept or dismiss a possible-impact proposal (R5). Acknowledge a conflict,
    possible-same-event flag or open question. Acknowledging never resolves a conflict."""
    store.require(user, matter_id, {"staff"})
    with store.tx():
        flag = store.one("SELECT * FROM flags WHERE id=? AND matter_id=?", flag_id, matter_id)
        if not flag:
            raise Rejected("Flag not found in this matter.")
        _check_evidence(store, user, matter_id, expected_evidence_rev, f"flag {flag_id}")
        allowed = {"possible_impact": {"accept", "dismiss"},
                   "conflict": {"acknowledge"}, "possible_same_event": {"acknowledge"}, "missing": {"acknowledge"}}
        if flag["state"] != "open" or action not in allowed.get(flag["flag_type"], set()):
            raise Rejected(f"Cannot {action} a {flag['state']} {flag['flag_type']} flag.")
        state = {"accept": "accepted", "dismiss": "dismissed", "acknowledge": "acknowledged"}[action]
        store.ex("UPDATE flags SET state=?, state_reason=? WHERE id=?", state, note, flag_id)
        store.bump(matter_id, evidence=(action == "accept"))
        if action == "accept":
            for fid in json.loads(flag["fact_ids"]):
                store.invalidate(user, matter_id, fid, f"possible impact accepted from {flag['doc_id']}")
        store.audit(user, matter_id, "flag_" + state, flag_id=flag_id, flag_type=flag["flag_type"], note=note)


def dispose(store, user, matter_id, row_id, disposition, expected_evidence_rev, fact_ids=(), reason=None,
            opened_full_document=False):
    """FR-15. Every late document needs one: affects (with facts), no impact, or excluded with a
    reason. An empty model result never counts as no impact."""
    store.require(user, matter_id, {"staff"})
    with store.tx():
        doc = store.one("SELECT * FROM documents WHERE id=? AND matter_id=?", row_id, matter_id)
        if not doc:
            raise Rejected("Document not found in this matter.")
        evidence_rev = _check_evidence(store, user, matter_id, expected_evidence_rev, doc["doc_id"])
        open_props = store.q("SELECT id FROM flags WHERE matter_id=? AND flag_type='possible_impact' AND state='open' "
                             "AND doc_id=? AND doc_version=?", matter_id, doc["doc_id"], doc["version"])
        if disposition == "excluded":
            if not reason:
                raise Rejected("Excluding a document needs a reason.")
            if open_props:
                raise Rejected(f"{len(open_props)} possible-impact proposal(s) still open. Accept or dismiss each first.")
            store.ex("UPDATE documents SET state='excluded', excluded_reason=? WHERE id=?", reason, row_id)
            store.ex("UPDATE flags SET state='closed', state_reason=? WHERE matter_id=? AND doc_id=? AND doc_version=? "
                     "AND state='open'", f"document excluded: {reason}", matter_id, doc["doc_id"], doc["version"])
        else:
            if doc["state"] != "processed":
                raise Rejected(f"{doc['doc_id']} is {doc['state']}. Only a processed document can be triaged.")
            if open_props:
                raise Rejected(f"{len(open_props)} possible-impact proposal(s) still open. Accept or dismiss each first.")
            if disposition == "affects":
                if not fact_ids:
                    raise Rejected("'Affects facts' needs at least one fact.")
                for fid in fact_ids:
                    if not store.fact(matter_id, fid):
                        raise Rejected(f"{fid} not found in this matter.")
                for fid in fact_ids:
                    store.invalidate(user, matter_id, fid, f"staff: {doc['doc_id']} affects this fact")
            elif disposition == "no_impact":
                if not opened_full_document:
                    raise Rejected("Open the full document before recording 'no impact'.")
            else:
                raise Rejected(f"Unknown disposition {disposition}.")
        store.ex("INSERT INTO dispositions (matter_id, doc_id, doc_version, disposition, fact_ids, reason, evidence_rev, "
                 "staff, at) VALUES (?,?,?,?,?,?,?,?,?)", matter_id, doc["doc_id"], doc["version"], disposition,
                 json.dumps(list(fact_ids)), reason, evidence_rev, user, now())
        store.bump(matter_id, evidence=True)
        store.audit(user, matter_id, "disposition", doc_id=doc["doc_id"], version=doc["version"],
                    disposition=disposition, facts=list(fact_ids), reason=reason)


def retry(store, user, matter_id, row_id):
    """Staff retry a document whose extraction failed (A2 7.7)."""
    store.require(user, matter_id, {"staff"})
    doc = store.one("SELECT state, failure FROM documents WHERE id=? AND matter_id=?", row_id, matter_id)
    if not doc or doc["state"] != "failed" or not (doc["failure"] or "").startswith("extraction failed"):
        raise Rejected("Only a document whose extraction failed can be retried.")
    with store.tx():
        store.ex("UPDATE documents SET state='registered', failure=NULL WHERE id=?", row_id)
        store.bump(matter_id)
        store.audit(user, matter_id, "retry", row=row_id)
