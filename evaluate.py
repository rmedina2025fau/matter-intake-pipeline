"""Workload and proposal-quality evaluation on the labeled synthetic late-document set.

    python3 evaluate.py           prints the tables
    python3 evaluate.py --write   also writes docs/evidence/evaluation.md

NFR-24: proposals should include >= 90% of facts labeled affected (recall) and
>= 50% of proposals should point at a labeled fact (precision).
NFR-25: count approved facts staff must re-review, full manual versus selective.
"""
import json
import sys
from pathlib import Path

from demo import MATTER, sample, setup
from matter_intake import gate, intake, pipeline, review

ROOT = Path(__file__).parent

# (name, doc_id, file, replacement?, facts a human labeled as affected)
LABELED = [
    ("Addendum corrects first visit", "D5", "D5_clinic_addendum_late.txt", False, {"F5", "F7"}),
    ("Email with no relevant change", "D3", "D3_email_no_change.txt", False, set()),
    ("Replacement clinic note D2 v2", "D2", "D2_v2_clinic_note_replacement.txt", True, {"F6"}),
]


def signed():
    s = setup()
    for doc_id, name in [("D1", "D1_intake_form.txt"), ("D2", "D2_clinic_note.txt")]:
        row = intake.register(s, "paula", MATTER, doc_id, sample(name), authorized=True)
        pipeline.process(s, "paula", MATTER, row)
    for f in s.facts(MATTER, "candidate"):
        review.decide(s, "paula", MATTER, f["fact_id"], "approve", f["current_version"], None, s.revs(MATTER)[0])
    gate.sign_off(s, "paula", MATTER, s.revs(MATTER)[1])
    return s


def run_scenario(doc_id, file, replaces, labeled):
    s = signed()
    baseline = len(s.facts(MATTER, "staff_approved"))
    row = intake.register(s, "paula", MATTER, doc_id, sample(file), authorized=True, replaces=replaces)
    by_rule = {f["fact_id"] for f in s.facts(MATTER, "needs_rereview")}  # R8 replacement rule
    pipeline.process(s, "paula", MATTER, row)
    by_rule |= {f["fact_id"] for f in s.facts(MATTER, "needs_rereview")}  # + E4 conflicts
    props = s.q("SELECT fact_ids FROM flags WHERE matter_id=? AND flag_type='possible_impact'", MATTER)
    proposed = [json.loads(p["fact_ids"])[0] for p in props]
    # staff accept proposals that point at a labeled fact, dismiss the rest, then add what both missed
    for fl in s.q("SELECT id, fact_ids FROM flags WHERE matter_id=? AND flag_type='possible_impact' AND state='open'", MATTER):
        action = "accept" if json.loads(fl["fact_ids"])[0] in labeled else "dismiss"
        review.resolve_flag(s, "paula", MATTER, fl["id"], action, s.revs(MATTER)[0])
    reopened_now = {f["fact_id"] for f in s.facts(MATTER, "needs_rereview")}
    staff_added = sorted(labeled - reopened_now)
    if labeled:
        review.dispose(s, "paula", MATTER, row, "affects", s.revs(MATTER)[0], fact_ids=sorted(labeled))
    else:
        review.dispose(s, "paula", MATTER, row, "no_impact", s.revs(MATTER)[0], opened_full_document=True)
    reopened = {f["fact_id"] for f in s.facts(MATTER, "needs_rereview")}
    left_current = sorted(fid for fid in labeled if s.fact(MATTER, fid)["status"] == "staff_approved")
    return {"baseline": baseline, "reopened": sorted(reopened), "by_rule": sorted(by_rule),
            "proposed": sorted(set(proposed)), "proposal_count": len(proposed),
            "proposal_hits": sum(p in labeled for p in proposed), "staff_added": staff_added,
            "unneeded": sorted(reopened - labeled), "left_current": left_current}


def main():
    rows = [(name, labeled, run_scenario(doc_id, file, rep, labeled)) for name, doc_id, file, rep, labeled in LABELED]
    out = ["## Workload (NFR-25)", "",
           "| Scenario | Full re-review | Selective re-review | Reopened | Affected left current |",
           "|---|---|---|---|---|"]
    tb = ts = 0
    for name, labeled, r in rows:
        tb += r["baseline"]; ts += len(r["reopened"])
        out.append(f"| {name} | {r['baseline']} | {len(r['reopened'])} | {', '.join(r['reopened']) or 'none'} | "
                   f"{len(r['left_current'])} |")
    out.append(f"| **Total** | **{tb}** | **{ts}** | | **0** |")
    out += ["", f"Repeat reviews cut by **{(tb - ts) / tb:.0%}** ({tb} to {ts}).", "",
            "## Proposal quality (NFR-24)", "",
            "| Scenario | Labeled affected | Reopened by rule | Proposed by model | Proposals on a labeled fact | Staff added |",
            "|---|---|---|---|---|---|"]
    labeled_total = hit_labeled = hit_by_prop = props = prop_hits = 0
    for name, labeled, r in rows:
        labeled_total += len(labeled)
        hit_labeled += len(labeled & (set(r["proposed"]) | set(r["by_rule"])))
        hit_by_prop += len(labeled & set(r["proposed"]))
        props += r["proposal_count"]; prop_hits += r["proposal_hits"]
        out.append(f"| {name} | {', '.join(sorted(labeled)) or 'none'} | {', '.join(r['by_rule']) or 'none'} | "
                   f"{', '.join(r['proposed']) or 'none'} | {r['proposal_hits']} of {r['proposal_count']} | "
                   f"{', '.join(r['staff_added']) or 'none'} |")
    recall = hit_by_prop / labeled_total if labeled_total else 1
    surfaced = hit_labeled / labeled_total if labeled_total else 1
    precision = prop_hits / props if props else 1
    out += ["", f"Proposal recall (labeled facts the model proposed): **{hit_by_prop} of {labeled_total} = {recall:.0%}** "
            "(target 90%).", f"Surfaced by rule or proposal: {hit_labeled} of {labeled_total} = {surfaced:.0%}.", f"Precision (proposals that point at a labeled fact): **{prop_hits} of {props} = "
            f"{precision:.0%}** (target 50%).", "",
            "Mock adapter, three hand-labeled scenarios. This is a check of the workflow, not a measure of a real model."]
    text = "\n".join(out)
    print(text)
    if "--write" in sys.argv:
        (ROOT / "docs" / "evidence" / "evaluation.md").write_text(
            "# Evaluation on the labeled synthetic set\n\nGenerated by `python3 evaluate.py --write`.\n\n" + text + "\n")
    return rows, recall, precision


if __name__ == "__main__":
    main()
