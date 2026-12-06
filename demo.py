"""Scripted run of the core scenario (A2 Section 8.3) on synthetic documents.

    python3 demo.py            prints the run
    python3 demo.py --write    also writes docs/evidence/demo-run.md

Two documents give seven facts. Staff approve them and sign S1. A late clinic
addendum (D5) arrives. S1 turns historical and readiness turns Blocked. The model
proposes impacts, staff triage D5, only the affected facts reopen, staff re-review
them and sign S2.
"""
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from matter_intake import gate, intake, pipeline, review
from matter_intake.errors import PipelineError
from matter_intake.model import MockAdapter
from matter_intake.store import Store

ROOT = Path(__file__).parent
MATTER = "M-1001"


def setup(path=":memory:"):
    s = Store(path)
    s.add_user("paula", "Paula (paralegal)", "staff")
    s.add_user("sam", "Sam (paralegal)", "staff")
    s.add_user("alex", "Alex (attorney)", "attorney")
    s.add_user("omar", "Omar (other matter)", "staff")
    s.add_matter(MATTER, "Testcase v. Example Driver (synthetic)", ["paula", "sam", "alex"])
    s.add_matter("M-2002", "Other matter (synthetic)", ["omar"])
    return s


def sample(name):
    data = (ROOT / "samples" / name).read_bytes()
    return data.decode("utf-8", "replace")


def show_state(s, title):
    r = gate.readiness(s, MATTER)
    print(f"\n--- {title}")
    print(f"readiness: {r['state'].upper()}")
    for why in r["reasons"]:
        print(f"  - {why}")
    for f in s.facts(MATTER):
        print(f"  {f['fact_id']:<4} {f['field']:<21} {f['value']:<42} {f['status']}")
    for snap in gate.snapshot_list(s, "alex", MATTER):
        print(f"  S{snap['number']}: {snap['label']} ({snap['why']}), hash {snap['hash'][:12]}, unchanged={snap['hash_ok']}")


def approve_all(s, user, fact_ids):
    for fid in fact_ids:
        f = s.fact(MATTER, fid)
        review.decide(s, user, MATTER, fid, "approve", f["current_version"], f["current_decision_id"], s.revs(MATTER)[0])


def run():
    s = setup()
    model = MockAdapter()
    print("Matter Intake Pipeline v2: core scenario on synthetic data")

    # 1. initial bundle
    d1 = intake.register(s, "paula", MATTER, "D1", sample("D1_intake_form.txt"), authorized=True)
    d2 = intake.register(s, "paula", MATTER, "D2", sample("D2_clinic_note.txt"), authorized=True)
    for row in (d1, d2):
        pipeline.process(s, "paula", MATTER, row, model)
    show_state(s, "after extraction: every fact is a candidate (FR-03)")

    # 2. staff review and sign S1
    approve_all(s, "paula", [f["fact_id"] for f in s.facts(MATTER, "candidate")])
    s1 = gate.sign_off(s, "paula", MATTER, s.revs(MATTER)[1])
    decisions_before = {f["fact_id"]: f["current_decision_id"] for f in s.facts(MATTER)}
    # Sam opens F6 for a look now, before any late document
    f6_screen = s.fact(MATTER, "F6")
    f6_screen_rev = s.revs(MATTER)[0]
    gate.attorney_mark(s, "alex", MATTER, s1)
    show_state(s, f"S{s1} signed; attorney mark added (not report-affecting, S1 stays current)")

    # 3. a late document arrives
    d5 = intake.register(s, "paula", MATTER, "D5", sample("D5_clinic_addendum_late.txt"), authorized=True)
    show_state(s, "D5 registered after sign-off (R1): Blocked, S1 historical")
    result = pipeline.process(s, "paula", MATTER, d5, model)
    print(f"\nE3 call 2 proposed {len(result['proposals'])} possible impact(s):")
    for p in result["proposals"]:
        print(f"  {p['target_fact_id']} [{p['label']}] <- \"{p['passage']}\"")

    # 4. stale save: a reviewer screen opened before D5 must not save (FR-18)
    try:
        review.decide(s, "sam", MATTER, "F6", "approve", f6_screen["current_version"],
                      f6_screen["current_decision_id"], f6_screen_rev)
    except PipelineError as e:
        print(f"\nstale save rejected: {e}")

    # 5. triage: every proposal answered, then the disposition (FR-15, FR-16, FR-17)
    try:
        review.dispose(s, "paula", MATTER, d5, "affects", s.revs(MATTER)[0], fact_ids=["F5"])
    except PipelineError as e:
        print(f"disposition with open proposals rejected: {e}")
    for fl in s.q("SELECT id FROM flags WHERE matter_id=? AND flag_type='possible_impact' AND state='open'", MATTER):
        review.resolve_flag(s, "paula", MATTER, fl["id"], "accept", s.revs(MATTER)[0])
    review.dispose(s, "paula", MATTER, d5, "affects", s.revs(MATTER)[0], fact_ids=["F5", "F7"])
    show_state(s, "D5 triaged: only F5 and F7 reopened, the other approvals keep their decision")
    kept = [fid for fid, dec in decisions_before.items()
            if s.fact(MATTER, fid)["status"] == "staff_approved" and s.fact(MATTER, fid)["current_decision_id"] == dec]
    print(f"  approvals kept with original decision: {', '.join(kept)}")

    # 6. re-review only what reopened
    def rev(fid, action, **kw):
        f = s.fact(MATTER, fid)
        return review.decide(s, "paula", MATTER, fid, action, f["current_version"], f["current_decision_id"],
                             s.revs(MATTER)[0], **kw)
    rev("F5", "reject", reason="D5: the 2026-03-16 entry was recorded in error, no exam that day")
    rev("F7", "edit", value="scheduled with Dr Alvarez, not attended",
        sources=[{"doc_id": "D5", "version": 1, "passage": "Correction: the 2026-03-16 entry was recorded in error. "
                  "The client called and rescheduled. No exam happened that day."}])
    approve_all(s, "paula", [f["fact_id"] for f in s.facts(MATTER, "candidate")])
    for fl in s.q("SELECT id FROM flags WHERE matter_id=? AND flag_type IN ('conflict','possible_same_event') "
                  "AND state='open'", MATTER):
        review.resolve_flag(s, "paula", MATTER, fl["id"], "acknowledge", s.revs(MATTER)[0],
                            note="D2 date superseded by D5 correction; both values stay in the record")
    s2 = gate.sign_off(s, "paula", MATTER, s.revs(MATTER)[1])
    show_state(s, f"S{s2} signed after selective re-review")

    # 7. workload (NFR-25)
    baseline = len(decisions_before)
    reopened = 2
    print(f"\nworkload: full manual re-review = {baseline} approved facts; selective = {reopened} reopened "
          f"+ 1 new candidate; repeat reviews cut by {(baseline - reopened) / baseline:.0%}")

    # 8. what the attorney sees
    for n in (s1, s2):
        v = gate.view_snapshot(s, "alex", MATTER, n)
        print(f"attorney opens S{n}: {v['label']} ({v['why']}), hash still matches: {v['hash_ok']}")
    return s


if __name__ == "__main__":
    buf = io.StringIO()
    with redirect_stdout(buf):
        store = run()
    out = buf.getvalue()
    print(out)
    if "--write" in sys.argv:
        dest = ROOT / "docs" / "evidence" / "demo-run.md"
        audit = store.q("SELECT id, user_id, action, detail FROM audit WHERE matter_id=? ORDER BY id", MATTER)
        log = "\n".join(f"{a['id']:>3} {a['user_id'] or '-':<6} {a['action']:<28} {a['detail']}" for a in audit)
        dest.write_text("# Demo run: core late-document scenario\n\nGenerated by `python3 demo.py --write`. "
                        "Synthetic data only.\n\n```text\n" + out.strip() + "\n```\n\n## Audit log (C2, append-only)\n\n"
                        "```text\n" + log + "\n```\n")
        print(f"wrote {dest.relative_to(ROOT)}")
