"""E6 Review Gate, Composer & Snapshots (A2 7.5 R9 to R11)."""
import hashlib
import json

from .checks import enforce_policy, flags
from .errors import GateBlocked, Rejected, StaleBasis
from .intake import documents
from .store import now


def is_current(store, matter_id, snap):
    """Derived, never stored: current = latest snapshot and no report-affecting change since."""
    latest = store.latest_snapshot(matter_id)
    _, matter_rev = store.revs(matter_id)
    return bool(latest) and latest["number"] == snap["number"] and matter_rev == snap["matter_rev"]


def readiness(store, matter_id):
    reasons = []
    for d in documents(store, matter_id):
        name = f"{d['doc_id']} v{d['version']}"
        if d["state"] == "excluded":
            continue
        if d["state"] in ("registered", "processing", "failed"):
            reasons.append(f"{name} is {d['state']}" + (f" ({d['failure']})" if d["failure"] else ""))
        elif d["doc_type"] == "unclassified":
            reasons.append(f"{name} is unclassified")
        if d["after_snapshot"] and not d["disposition"]:
            reasons.append(f"{name} arrived after sign-off and needs a staff disposition")
    for f in store.facts(matter_id):
        if f["status"] in ("candidate", "needs_rereview"):
            label = "needs rereview" if f["status"] == "needs_rereview" else "is " + f["status"]
            reasons.append(f"{f['fact_id']} {f['field']} {label}")
    for fl in flags(store, matter_id, {"open"}):
        what = {"possible_impact": "possible-impact proposal", "conflict": "conflict",
                "possible_same_event": "possible-same-event flag", "missing": "open question"}[fl["flag_type"]]
        target = fl["detail"] if fl["flag_type"] == "missing" else ", ".join(fl["fact_ids"])
        label = f" ({fl['label']}, from {fl['doc_id']} v{fl['doc_version']})" if fl["flag_type"] == "possible_impact" else ""
        reasons.append(f"{what} on {target}{label} is open")
    if reasons:
        return {"state": "blocked", "reasons": reasons}
    latest = store.latest_snapshot(matter_id)
    if latest and is_current(store, matter_id, latest):
        return {"state": "signed", "reasons": [f"S{latest['number']} is current"]}
    return {"state": "ready", "reasons": []}


def also_in(store, matter_id, fact_id):
    """FR-05: other processed sources with the same value. Listed, never called corroborated."""
    out = []
    for fl in flags(store, matter_id, {"info"}):
        if fl["flag_type"] == "duplicate" and fact_id in fl["fact_ids"]:
            d = store.one("SELECT state FROM documents WHERE matter_id=? AND doc_id=? AND version=?",
                          matter_id, fl["doc_id"], fl["doc_version"])
            if d and d["state"] == "processed":
                out.append({"doc_id": fl["doc_id"], "version": fl["doc_version"], "passage": fl["passage"]})
    return out


def compose(store, matter_id):
    """FR-10: seven elements, every item sourced or marked. Built from fixed templates and
    approved facts only. The model never writes the report."""
    approved = []
    for f in store.facts(matter_id, "staff_approved"):
        approved.append({"fact_id": f["fact_id"], "field": f["field"], "event_key": f["event_key"],
                         "value": f["value"], "version": f["current_version"], "decision_id": f["current_decision_id"],
                         "sources": f["sources"], "no_source_reason": f["no_source_reason"],
                         "also_in": also_in(store, matter_id, f["fact_id"])})
    ack = flags(store, matter_id, {"acknowledged"})
    content = {
        "matter_id": matter_id,
        "processed_documents": [{"doc_id": d["doc_id"], "version": d["version"], "type": d["doc_type"],
                                 "state": d["state"], "excluded_reason": d["excluded_reason"],
                                 "disposition": d["disposition"]} for d in documents(store, matter_id)],
        "approved_facts": approved,
        "open_questions": [{"field": fl["detail"], "note": fl["state_reason"]} for fl in ack if fl["flag_type"] == "missing"],
        "conflicts": [{"facts": fl["fact_ids"], "passage": fl["passage"], "source": f"{fl['doc_id']} v{fl['doc_version']}",
                       "note": fl["state_reason"]} for fl in ack if fl["flag_type"] in ("conflict", "possible_same_event")],
        "source_references": "listed beside each approved fact",
        "review_status": {"approved": len(approved),
                          "rejected": len(store.facts(matter_id, "staff_rejected"))},
    }
    enforce_policy(render_text(content), "report")
    return content


def render_text(content):
    lines = [f"Matter {content['matter_id']}"]
    for f in content["approved_facts"]:
        src = "; ".join(f"{s['doc_id']} v{s['version']}: \"{s['passage']}\"" for s in f["sources"]) \
            or f"no source (staff reason: {f['no_source_reason']})"
        also = "; ".join(f"{a['doc_id']} v{a['version']}: \"{a['passage']}\"" for a in f.get("also_in", []))
        lines.append(f"{f['field']}: {f['value']}  [{src}]" + (f"  [same value also in {also}]" if also else ""))
    return "\n".join(lines)


def _hash(content):
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def sign_off(store, user, matter_id, expected_matter_rev):
    """FR-19. Gate check and snapshot write are one transaction."""
    store.require(user, matter_id, {"staff"})
    with store.tx():
        _, matter_rev = store.revs(matter_id)
        if matter_rev != expected_matter_rev:
            raise StaleBasis(f"The matter changed since you opened sign-off (revision {expected_matter_rev} -> "
                             f"{matter_rev}). Reload and check again.")
        r = readiness(store, matter_id)
        if r["state"] == "blocked":
            store.audit(user, matter_id, "sign_off_blocked", reasons=r["reasons"])
            raise GateBlocked("Sign-off blocked: " + "; ".join(r["reasons"]))
        if r["state"] == "signed":
            raise Rejected("Nothing changed since the current snapshot.")
        content = compose(store, matter_id)
        content_hash = _hash(content)
        latest = store.latest_snapshot(matter_id)
        number = (latest["number"] if latest else 0) + 1
        store.ex("INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)", matter_id, number, user, now(), matter_rev,
                 json.dumps(content, sort_keys=True), content_hash)
        store.audit(user, matter_id, "sign_off", snapshot=number, hash=content_hash, matter_rev=matter_rev)
        return number


def snapshot_list(store, user, matter_id):
    store.require(user, matter_id, {"staff", "attorney"})
    out = []
    for s in store.q("SELECT * FROM snapshots WHERE matter_id=? ORDER BY number", matter_id):
        out.append(label(store, matter_id, s))
    return out


def label(store, matter_id, s):
    current = is_current(store, matter_id, s)
    latest = store.latest_snapshot(matter_id)
    if current:
        why = "latest signed snapshot, no change since"
    elif latest["number"] != s["number"]:
        why = f"replaced by S{latest['number']}"
    else:
        why = "matter changed after sign-off (new evidence or correction); re-review in progress"
    marks = store.q("SELECT attorney, at FROM attorney_marks WHERE matter_id=? AND snapshot_number=?",
                    matter_id, s["number"])
    return {"number": s["number"], "signer": s["signer"], "at": s["at"], "hash": s["content_hash"],
            "label": "current" if current else "historical", "why": why, "attorney_marks": marks,
            "hash_ok": _hash(json.loads(s["content"])) == s["content_hash"]}


def view_snapshot(store, user, matter_id, number):
    """R11: the attorney sees only signed snapshots, always labeled. A view is not report-affecting."""
    store.require(user, matter_id, {"staff", "attorney"})
    s = store.one("SELECT * FROM snapshots WHERE matter_id=? AND number=?", matter_id, number)
    if not s:
        raise Rejected(f"S{number} does not exist.")
    store.audit(user, matter_id, "view_snapshot", snapshot=number)
    return dict(label(store, matter_id, s), content=json.loads(s["content"]))


def attorney_mark(store, user, matter_id, number):
    """FR-14: stores only the mark, identity and time. No legal field exists."""
    store.require(user, matter_id, {"attorney"})
    if not store.one("SELECT 1 FROM snapshots WHERE matter_id=? AND number=?", matter_id, number):
        raise Rejected(f"S{number} does not exist.")
    store.ex("INSERT INTO attorney_marks (matter_id, snapshot_number, attorney, at) VALUES (?,?,?,?)",
             matter_id, number, user, now())
    store.audit(user, matter_id, "attorney_reviewed_mark", snapshot=number)
