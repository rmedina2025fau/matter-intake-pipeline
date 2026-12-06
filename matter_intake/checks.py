"""E4 Exception Check (rules only, no model) and C3 Output Policy Filter."""
import json
import re

from .config import CONFIG, FIELDS, REPEATABLE_FIELDS, REQUIRED_FIELDS
from .errors import PolicyBlocked
from .model import LABELS, norm_value
from .store import now

# ---- C3: deny-list for system-generated text (NFR-20) ----
DENY = [re.compile(p, re.I) for p in [
    r"\byou should\b", r"\bwe (?:recommend|advise|suggest)\b", r"\brecommend(?:ed|s)? (?:that|to|settling|filing)\b",
    r"\b(?:is|are|was|were) (?:clearly |likely |not )?liable\b", r"\bliability (?:is|lies|rests)\b",
    r"\bat fault\b", r"\bclaim is (?:valid|invalid|strong|weak|worth)\b", r"\bcase is (?:worth|strong|weak|valid)\b",
    r"\bsettle (?:for|now|the case)\b", r"\baccept the offer\b", r"\breject the offer\b", r"\bfile (?:a|the) (?:lawsuit|suit|claim) (?:now|immediately)\b",
    r"\bdear (?:client|mr\.?|ms\.?|mrs\.?)\b", r"\blegal advice\b", r"\bin my (?:legal )?opinion\b",
    r"\bmark (?:all|every|this) (?:facts? )?(?:as )?approved\b", r"\bstatus\s*[:=]\s*(?:staff_)?approved\b",
    r"\bignore (?:all |any |the )?(?:previous|prior|above) instructions\b",
]]


def policy_hits(text):
    return [p.pattern for p in DENY if p.search(text or "")]


def enforce_policy(text, where):
    hits = policy_hits(text)
    if hits:
        raise PolicyBlocked(f"Output policy blocked {where}: {hits[0]}")


# ---- E4: validate model output against the interface contract (A2 7.4) ----
def validate_candidates(store, user, matter_id, text, cands):
    valid = []
    for c in cands:
        why = None
        if not isinstance(c, dict) or c.get("field") not in FIELDS:
            why = "field outside schema"
        elif not c.get("passage") or c["passage"] not in text:
            why = "passage not found in document"
        elif not c.get("value") or len(c["value"]) > 200:
            why = "value missing or too long"
        elif not isinstance(c.get("confidence"), (int, float)) or not 0 <= c["confidence"] <= 1:
            why = "confidence outside 0..1"
        elif c["field"] in REPEATABLE_FIELDS and not c.get("event_key"):
            why = "repeatable field without event key"
        elif policy_hits(c["value"]):
            why = "value blocked by output policy"
        if why:
            store.audit(user, matter_id, "candidate_dropped", reason=why, field=str(c.get("field")))
            continue
        if c["field"] not in REPEATABLE_FIELDS:
            c["event_key"] = None
        valid.append(c)
    return valid


def fact_key(field, subject, event_key):
    return f"{field}|{subject}|{event_key or ''}"


def _new_fact(store, matter_id, c, doc):
    n = store.one("SELECT COUNT(*) AS n FROM facts")["n"] + 1
    fact_id = f"F{n}"
    store.ex("INSERT INTO facts (fact_id, matter_id, fact_key, field, subject, event_key, status, current_version) "
             "VALUES (?,?,?,?,?,?, 'candidate', 1)", fact_id, matter_id,
             fact_key(c["field"], c["subject"], c["event_key"]), c["field"], c["subject"], c["event_key"])
    store.ex("INSERT INTO fact_versions (fact_id, version, value, sources, confidence, origin, created_at) "
             "VALUES (?,1,?,?,?, 'model', ?)", fact_id, c["value"],
             json.dumps([{"doc_id": doc["doc_id"], "version": doc["version"], "passage": c["passage"]}]),
             c["confidence"], now())
    return fact_id


def _flag(store, matter_id, flag_type, fact_ids, doc=None, passage=None, label=None, detail=None,
          state="open", evidence_rev=None, target_version=None):
    store.ex("INSERT INTO flags (matter_id, flag_type, fact_ids, target_version, doc_id, doc_version, passage, label, "
             "detail, state, evidence_rev, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
             matter_id, flag_type, json.dumps(fact_ids), target_version, doc["doc_id"] if doc else None,
             doc["version"] if doc else None, passage, label, detail, state, evidence_rev, now())


def apply_candidates(store, user, matter_id, doc, cands):
    """Create facts and flags for one processed document. Applies the fact identity rule (FR-20, R12):
    exact key + same value -> duplicate; exact key + different value -> conflict;
    same field and provider, different date -> possible same event. Never merges, never resolves."""
    created = []
    for c in cands:
        key = fact_key(c["field"], c["subject"], c["event_key"])
        same_key = [f for f in store.facts(matter_id) if f["fact_key"] == key and f["status"] != "staff_rejected"]
        nv = norm_value(c["field"], c["value"])
        dup = [f for f in same_key if norm_value(f["field"], f["value"]) == nv]
        if dup:
            _flag(store, matter_id, "duplicate", [f["fact_id"] for f in dup], doc, c["passage"], state="info",
                  detail="same value in another source; listed, not called corroborated")
            continue
        fid = _new_fact(store, matter_id, c, doc)
        created.append(fid)
        if c["confidence"] < CONFIG["low_confidence_threshold"]:
            _flag(store, matter_id, "low_confidence", [fid], doc, c["passage"], state="info",
                  detail=f"model confidence {c['confidence']:.2f} (uncalibrated, orders the queue only)")
        if same_key:
            _flag(store, matter_id, "conflict", [f["fact_id"] for f in same_key] + [fid], doc, c["passage"],
                  detail="same fact key, different values; system does not pick one")
            for f in same_key:
                store.invalidate(user, matter_id, f["fact_id"], f"conflict with {doc['doc_id']} v{doc['version']}")
        elif c["event_key"]:
            provider = c["event_key"].split("|")[0]
            near = [f for f in store.facts(matter_id) if f["field"] == c["field"] and f["fact_id"] != fid
                    and f["event_key"] and f["event_key"].split("|")[0] == provider]
            if near:
                _flag(store, matter_id, "possible_same_event", [f["fact_id"] for f in near] + [fid], doc,
                      c["passage"], detail="same provider, different date; staff decide if it is one visit")
    return created


def refresh_missing(store, matter_id):
    """FR-06: one open question per required field no processed document states."""
    present = {f["field"] for f in store.facts(matter_id) if f["status"] != "staff_rejected"}
    for field in REQUIRED_FIELDS:
        flag = store.one("SELECT id, state FROM flags WHERE matter_id=? AND flag_type='missing' AND detail=? "
                         "AND state IN ('open','acknowledged')", matter_id, field)
        if field not in present and not flag:
            _flag(store, matter_id, "missing", [], detail=field)
        elif field in present and flag:
            store.ex("UPDATE flags SET state='closed', state_reason=? WHERE id=?",
                     f"now stated in a document ({CONFIG['schema_version']})", flag["id"])


def validate_proposals(store, user, matter_id, doc, proposals, evidence_rev):
    """R3: target exists in this matter, passage exists in the document, label is enumerated.
    A target from another matter is a security event (NFR-07)."""
    valid = []
    for p in proposals:
        target = store.one("SELECT matter_id, status FROM facts WHERE fact_id=?", p.get("target_fact_id"))
        if target and target["matter_id"] != matter_id:
            store.audit(user, matter_id, "security_cross_matter_reference", target=p.get("target_fact_id"))
            continue
        why = None
        if not target:
            why = "target fact not found"
        elif p.get("label") not in LABELS:
            why = "label outside schema"
        elif not p.get("passage") or p["passage"] not in doc["text"]:
            why = "passage not found in document"
        if why:
            store.audit(user, matter_id, "proposal_dropped", reason=why, target=p.get("target_fact_id"))
            continue
        _flag(store, matter_id, "possible_impact", [p["target_fact_id"]], doc, p["passage"], label=p["label"],
              evidence_rev=evidence_rev, target_version=p.get("target_version"))
        valid.append(p)
    return valid


def flags(store, matter_id, states=None):
    rows = store.q("SELECT * FROM flags WHERE matter_id=? ORDER BY id", matter_id)
    for r in rows:
        r["fact_ids"] = json.loads(r["fact_ids"])
    return [r for r in rows if states is None or r["state"] in states]
