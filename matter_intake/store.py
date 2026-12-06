"""E7 Matter Fact Store, plus C1 (access and matter context) and C2 (audit log).

One SQLite file holds every matter. Every read and write goes through a
matter ID that was checked against the user's assignment first (C1).
Review records, snapshots and the audit log are append-only: SQLite
triggers refuse UPDATE and DELETE on them (NFR-09, NFR-22).
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from .errors import AccessDenied

APPEND_ONLY = ["fact_versions", "decisions", "dispositions", "snapshots", "attorney_marks", "audit"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, name TEXT, role TEXT CHECK (role IN ('staff','attorney','admin')));
CREATE TABLE IF NOT EXISTS assignments (user_id TEXT, matter_id TEXT, PRIMARY KEY (user_id, matter_id));
CREATE TABLE IF NOT EXISTS matters (id TEXT PRIMARY KEY, name TEXT,
  evidence_rev INTEGER NOT NULL DEFAULT 0, matter_rev INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT, matter_id TEXT NOT NULL, doc_id TEXT NOT NULL, version INTEGER NOT NULL,
  replaces_version INTEGER, doc_type TEXT NOT NULL, received_at TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('registered','processing','processed','failed','excluded')),
  failure TEXT, uploader TEXT NOT NULL, authorized INTEGER NOT NULL, content_hash TEXT NOT NULL, text TEXT NOT NULL,
  after_snapshot INTEGER NOT NULL DEFAULT 0, excluded_reason TEXT,
  UNIQUE (matter_id, doc_id, version));
CREATE TABLE IF NOT EXISTS facts (
  fact_id TEXT PRIMARY KEY, matter_id TEXT NOT NULL, fact_key TEXT NOT NULL, field TEXT NOT NULL,
  subject TEXT NOT NULL, event_key TEXT,
  status TEXT NOT NULL CHECK (status IN ('candidate','staff_approved','staff_rejected','needs_rereview')),
  current_version INTEGER NOT NULL, current_decision_id INTEGER, reopen_reason TEXT);
CREATE TABLE IF NOT EXISTS fact_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, fact_id TEXT NOT NULL, version INTEGER NOT NULL, value TEXT NOT NULL,
  sources TEXT NOT NULL, no_source_reason TEXT, confidence REAL, origin TEXT NOT NULL CHECK (origin IN ('model','staff')),
  created_at TEXT NOT NULL, UNIQUE (fact_id, version));
CREATE TABLE IF NOT EXISTS flags (
  id INTEGER PRIMARY KEY AUTOINCREMENT, matter_id TEXT NOT NULL,
  flag_type TEXT NOT NULL CHECK (flag_type IN ('missing','duplicate','conflict','low_confidence','possible_impact','possible_same_event','impact_check_failed')),
  fact_ids TEXT NOT NULL DEFAULT '[]', target_version INTEGER, doc_id TEXT, doc_version INTEGER,
  passage TEXT, label TEXT, detail TEXT,
  state TEXT NOT NULL CHECK (state IN ('open','info','accepted','dismissed','acknowledged','closed')),
  state_reason TEXT, evidence_rev INTEGER, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, matter_id TEXT NOT NULL, fact_id TEXT NOT NULL, fact_version INTEGER NOT NULL,
  source_versions TEXT NOT NULL, evidence_rev INTEGER NOT NULL, decision TEXT NOT NULL,
  reviewer TEXT NOT NULL, at TEXT NOT NULL, reason TEXT, prior_decision_id INTEGER);
CREATE TABLE IF NOT EXISTS dispositions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, matter_id TEXT NOT NULL, doc_id TEXT NOT NULL, doc_version INTEGER NOT NULL,
  disposition TEXT NOT NULL CHECK (disposition IN ('affects','no_impact','excluded')),
  fact_ids TEXT NOT NULL, reason TEXT, evidence_rev INTEGER NOT NULL, staff TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS snapshots (
  matter_id TEXT NOT NULL, number INTEGER NOT NULL, signer TEXT NOT NULL, at TEXT NOT NULL,
  matter_rev INTEGER NOT NULL, content TEXT NOT NULL, content_hash TEXT NOT NULL, PRIMARY KEY (matter_id, number));
CREATE TABLE IF NOT EXISTS attorney_marks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, matter_id TEXT NOT NULL, snapshot_number INTEGER NOT NULL,
  attorney TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS model_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, matter_id TEXT NOT NULL, document_row INTEGER NOT NULL,
  task TEXT NOT NULL CHECK (task IN ('extract','propose_impacts')), evidence_rev INTEGER,
  attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL CHECK (state IN ('queued','running','applied','stale','failed')),
  config_version TEXT NOT NULL, error TEXT);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, user_id TEXT, matter_id TEXT, action TEXT NOT NULL, detail TEXT);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


DENIALS = {"access_denied", "stale_save_rejected", "sign_off_blocked", "duplicate_upload_held"}


class Store:
    def __init__(self, path=":memory:"):
        self._denials = []
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for table in APPEND_ONLY:
            for op in ("UPDATE", "DELETE"):
                self.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table} "
                    f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")
        # one lock for the whole store: check-and-save is atomic across threads.
        # Holds for a single-process prototype; a shared server would use DB row locks.
        self._lock = threading.RLock()
        self._depth = 0

    def __del__(self):
        self.db.close()

    # ---- transactions (E7 transaction boundary) ----
    @contextmanager
    def tx(self):
        with self._lock:
            name = f"sp{self._depth}"
            self.db.execute(f"SAVEPOINT {name}")
            self._depth += 1
            level = self._depth
            try:
                yield
            except BaseException:
                self.db.execute(f"ROLLBACK TO {name}")
                self.db.execute(f"RELEASE {name}")
                # C2: a denial is written inside the transaction it rejects. Re-write it after the
                # rollback so the refusal itself stays on record (it moves up one level each time).
                kept = [d for d in self._denials if d[0] >= level]
                self._denials = [d for d in self._denials if d[0] < level]
                self._depth -= 1
                for _, args in kept:
                    self.audit(*args[:3], **args[3])
                self._depth += 1
                raise
            else:
                self.db.execute(f"RELEASE {name}")
            finally:
                self._depth -= 1

    def q(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, *args):
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def ex(self, sql, *args):
        return self.db.execute(sql, args)

    # ---- setup helpers ----
    def add_user(self, user_id, name, role):
        self.ex("INSERT INTO users VALUES (?,?,?)", user_id, name, role)

    def add_matter(self, matter_id, name, members):
        self.ex("INSERT INTO matters (id, name) VALUES (?,?)", matter_id, name)
        for u in members:
            self.ex("INSERT INTO assignments VALUES (?,?)", u, matter_id)

    # ---- C1 access and matter context ----
    def require(self, user_id, matter_id, roles):
        user = self.one("SELECT * FROM users WHERE id=?", user_id)
        assigned = self.one("SELECT 1 FROM assignments WHERE user_id=? AND matter_id=?", user_id, matter_id)
        if not user or not assigned or user["role"] not in roles:
            self.audit(user_id, matter_id, "access_denied", roles=sorted(roles))
            raise AccessDenied(f"{user_id} may not do this on matter {matter_id}")
        return user

    # ---- C2 audit log ----
    def audit(self, user_id, matter_id, action, **detail):
        if action in DENIALS and self._depth:
            self._denials.append((self._depth, (user_id, matter_id, action, detail)))
        self.ex("INSERT INTO audit (at, user_id, matter_id, action, detail) VALUES (?,?,?,?,?)",
                now(), user_id, matter_id, action, json.dumps(detail, sort_keys=True, default=str))

    # ---- revision counters (A2 7.3) ----
    def revs(self, matter_id):
        m = self.one("SELECT evidence_rev, matter_rev FROM matters WHERE id=?", matter_id)
        return m["evidence_rev"], m["matter_rev"]

    def bump(self, matter_id, evidence=False):
        """Every report-affecting change bumps matter_rev. Registration, disposition and
        invalidation also bump evidence_rev."""
        self.ex("UPDATE matters SET matter_rev = matter_rev + 1, evidence_rev = evidence_rev + ? WHERE id=?",
                1 if evidence else 0, matter_id)

    # ---- facts ----
    def fact(self, matter_id, fact_id):
        f = self.one("SELECT * FROM facts WHERE fact_id=? AND matter_id=?", fact_id, matter_id)
        if f:
            v = self.one("SELECT * FROM fact_versions WHERE fact_id=? AND version=?", fact_id, f["current_version"])
            f["value"] = v["value"]
            f["sources"] = json.loads(v["sources"])
            f["no_source_reason"] = v["no_source_reason"]
            f["confidence"] = v["confidence"]
            f["origin"] = v["origin"]
        return f

    def facts(self, matter_id, status=None):
        ids = self.q("SELECT fact_id FROM facts WHERE matter_id=? AND (? IS NULL OR status=?) ORDER BY fact_id",
                     matter_id, status, status)
        return [self.fact(matter_id, r["fact_id"]) for r in ids]

    def invalidate(self, user_id, matter_id, fact_id, reason):
        """R5/R8: E7 applies invalidation by rule. Only approved or rejected facts move;
        a candidate is already waiting for review."""
        f = self.one("SELECT status FROM facts WHERE fact_id=? AND matter_id=?", fact_id, matter_id)
        if f and f["status"] in ("staff_approved", "staff_rejected"):
            self.ex("UPDATE facts SET status='needs_rereview', reopen_reason=? WHERE fact_id=?", reason, fact_id)
            self.bump(matter_id, evidence=True)
            self.audit(user_id, matter_id, "invalidation", fact_id=fact_id, reason=reason)
            return True
        return False

    def latest_snapshot(self, matter_id):
        return self.one("SELECT * FROM snapshots WHERE matter_id=? ORDER BY number DESC LIMIT 1", matter_id)
