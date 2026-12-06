"""E1 Intake & Registration and E2 Document Classification."""
import hashlib
import json

from .config import DOC_TYPES
from .errors import Rejected
from .store import now

# E2: header markers per type. The synthetic documents start with a header line.
TYPE_MARKERS = [
    ("intake_form", ["intake form"]),
    ("incident_description", ["incident description", "incident report"]),
    ("medical_note", ["medical note", "clinic note", "progress note", "addendum"]),
    ("court_filing", ["in the circuit court", "case no."]),
    ("insurer_communication", ["adjuster", "insurance company", "insurer letter"]),
    ("email", ["from:", "subject:"]),
]


def classify(text):
    head = "\n".join(text.strip().lower().splitlines()[:3])
    for doc_type, markers in TYPE_MARKERS:
        if any(m in head for m in markers):
            return doc_type
    return "unclassified"


def readable(text):
    """NFR-11: empty or binary-looking text goes to a visible failed state."""
    if not text.strip():
        return "empty document"
    printable = sum(ch.isprintable() or ch in "\n\r\t" for ch in text)
    if printable / len(text) < 0.9:
        return "unreadable content"
    return None


def register(store, user, matter_id, doc_id, text, authorized, replaces=False):
    """Register one document version (FR-01). A replacement is a new version of the
    same doc_id (marked by staff at upload). Raises a new-evidence event (R1)."""
    store.require(user, matter_id, {"staff"})
    if not authorized:
        raise Rejected("Staff must assert the document is synthetic, public or authorized (NFR-05).")
    content_hash = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    with store.tx():
        dup = store.one("SELECT doc_id, version FROM documents WHERE matter_id=? AND content_hash=?",
                        matter_id, content_hash)
        if dup:
            store.audit(user, matter_id, "duplicate_upload_held", doc_id=doc_id, same_as=dup)
            raise Rejected(f"Same content as {dup['doc_id']} v{dup['version']}. Held for staff, not registered.")
        prev = store.one("SELECT MAX(version) AS v FROM documents WHERE matter_id=? AND doc_id=?",
                         matter_id, doc_id)["v"]
        if prev and not replaces:
            raise Rejected(f"{doc_id} already exists. Mark the upload as a replacement or use a new ID.")
        if replaces and not prev:
            raise Rejected(f"Nothing to replace: {doc_id} is not registered.")
        version = (prev or 0) + 1
        failure = readable(text)
        after_snapshot = 1 if store.latest_snapshot(matter_id) else 0
        cur = store.ex(
            "INSERT INTO documents (matter_id, doc_id, version, replaces_version, doc_type, received_at, state, "
            "failure, uploader, authorized, content_hash, text, after_snapshot) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            matter_id, doc_id, version, prev if replaces else None,
            "unclassified" if failure else classify(text), now(),
            "failed" if failure else "registered", failure, user, 1, content_hash, text, after_snapshot)
        store.bump(matter_id, evidence=True)
        store.audit(user, matter_id, "register", doc_id=doc_id, version=version, hash=content_hash,
                    after_snapshot=bool(after_snapshot), failure=failure)
        if replaces:
            # R8: every active fact whose current version cites the replaced version reopens.
            for f in store.facts(matter_id):
                if any(s["doc_id"] == doc_id and s["version"] == prev for s in f["sources"]):
                    store.invalidate(user, matter_id, f["fact_id"], f"source {doc_id} v{prev} replaced by v{version}")
        return cur.lastrowid


def set_type(store, user, matter_id, row_id, doc_type):
    """Staff assign a type to an unclassified document (FR-02)."""
    store.require(user, matter_id, {"staff"})
    if doc_type not in DOC_TYPES:
        raise Rejected(f"Unknown type {doc_type}.")
    with store.tx():
        doc = store.one("SELECT doc_type, state FROM documents WHERE id=? AND matter_id=?", row_id, matter_id)
        if not doc or doc["doc_type"] != "unclassified" or doc["state"] != "registered":
            raise Rejected("Only a registered, unclassified document can get a type.")
        store.ex("UPDATE documents SET doc_type=? WHERE id=? AND matter_id=?", doc_type, row_id, matter_id)
        store.bump(matter_id)
        store.audit(user, matter_id, "set_type", row=row_id, doc_type=doc_type)


def documents(store, matter_id):
    rows = store.q("SELECT id, doc_id, version, replaces_version, doc_type, received_at, state, failure, "
                   "after_snapshot, excluded_reason FROM documents WHERE matter_id=? ORDER BY id", matter_id)
    for r in rows:
        d = store.one("SELECT disposition, fact_ids, reason FROM dispositions WHERE matter_id=? AND doc_id=? "
                      "AND doc_version=? ORDER BY id DESC LIMIT 1", matter_id, r["doc_id"], r["version"])
        r["disposition"] = d["disposition"] if d else None
        r["disposition_facts"] = json.loads(d["fact_ids"]) if d else []
    return rows
