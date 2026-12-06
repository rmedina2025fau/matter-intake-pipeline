"""Late-document behavior: FR-13, FR-15 to FR-19, R8, NFR-21 to NFR-23, NFR-25."""
import time
import unittest

from helpers import (MATTER, approve_candidates, decide, ev, mrev, open_flags, reg, reg_process, sample,
                     signed_matter)
from matter_intake import gate, intake, pipeline, review
from matter_intake.errors import GateBlocked, Rejected, StaleBasis


def snap(s, n=1):
    return [x for x in gate.snapshot_list(s, "alex", MATTER) if x["number"] == n][0]


class AfterSignOff(unittest.TestCase):
    def setUp(self):
        self.s, self.d1, self.d2 = signed_matter()

    def test_fr13a_new_document_blocks_and_s1_turns_historical_hash_unchanged(self):
        h = snap(self.s)["hash"]
        t0 = time.perf_counter()
        reg(self.s, "D3", sample("D3_email_no_change.txt"))
        self.assertLess(time.perf_counter() - t0, 1.0)  # NFR-23
        self.assertEqual(gate.readiness(self.s, MATTER)["state"], "blocked")
        self.assertEqual(snap(self.s)["label"], "historical")
        self.assertEqual(snap(self.s)["hash"], h)
        self.assertTrue(snap(self.s)["hash_ok"])

    def test_fr13b_correction_with_no_upload_makes_s1_historical(self):
        decide(self.s, "F3", "edit", value="Glades Rd and NW 2nd Ave",
               sources=[{"doc_id": "D1", "version": 1, "passage": "Location: Glades Rd and NW 2nd Ave, Boca Raton, FL"}])
        self.assertEqual(snap(self.s)["label"], "historical")

    def test_fr13c_fr14_attorney_mark_keeps_s1_current_and_stores_no_legal_field(self):
        gate.attorney_mark(self.s, "alex", MATTER, 1)
        self.assertEqual(snap(self.s)["label"], "current")
        cols = [r["name"] for r in self.s.q("PRAGMA table_info(attorney_marks)")]
        self.assertEqual(cols, ["id", "matter_id", "snapshot_number", "attorney", "at"])

    def test_fr15_empty_proposal_list_never_counts_as_no_impact(self):
        row, res = reg_process(self.s, "D3", sample("D3_email_no_change.txt"))
        self.assertEqual(res["proposals"], [])
        r = gate.readiness(self.s, MATTER)
        self.assertIn("D3 v1 arrived after sign-off and needs a staff disposition", r["reasons"])
        with self.assertRaises(Rejected):
            review.dispose(self.s, "paula", MATTER, row, "no_impact", ev(self.s))  # did not open the document
        review.dispose(self.s, "paula", MATTER, row, "no_impact", ev(self.s), opened_full_document=True)
        self.assertEqual(gate.readiness(self.s, MATTER)["state"], "ready")

    def test_fr15_disposition_rejected_while_a_proposal_is_open(self):
        row, res = reg_process(self.s, "D5", sample("D5_clinic_addendum_late.txt"))
        self.assertGreaterEqual(len(res["proposals"]), 2)
        first = open_flags(self.s, "possible_impact")[0]
        review.resolve_flag(self.s, "paula", MATTER, first["id"], "accept", ev(self.s))
        with self.assertRaises(Rejected):
            review.dispose(self.s, "paula", MATTER, row, "affects", ev(self.s), fact_ids=["F5"])

    def test_fr16_proposal_changes_no_status(self):
        before = {f["fact_id"]: f["status"] for f in self.s.facts(MATTER)}
        reg_process(self.s, "D12", "PROGRESS NOTE\nCorrection: the injury listed as cervical strain is amended.\n")
        props = open_flags(self.s, "possible_impact")
        self.assertEqual([p["fact_ids"] for p in props], ['["F6"]'])
        self.assertIn("cervical strain", props[0]["passage"])
        after = {f["fact_id"]: f["status"] for f in self.s.facts(MATTER)}
        self.assertEqual(before, after)

    def test_fr17_only_affected_facts_reopen_others_keep_decision(self):
        before = {f["fact_id"]: f["current_decision_id"] for f in self.s.facts(MATTER)}
        row, _ = reg_process(self.s, "D5", sample("D5_clinic_addendum_late.txt"))
        for p in open_flags(self.s, "possible_impact"):
            review.resolve_flag(self.s, "paula", MATTER, p["id"], "accept", ev(self.s))
        review.dispose(self.s, "paula", MATTER, row, "affects", ev(self.s), fact_ids=["F5", "F7"])
        reopened = sorted(f["fact_id"] for f in self.s.facts(MATTER, "needs_rereview"))
        self.assertEqual(reopened, ["F5", "F7"])
        for fid in ["F1", "F2", "F3", "F4", "F6"]:
            f = self.s.fact(MATTER, fid)
            self.assertEqual((f["status"], f["current_decision_id"]), ("staff_approved", before[fid]))

    def test_r8_replacement_reopens_exactly_the_facts_citing_the_old_version(self):
        reg(self.s, "D2", sample("D2_v2_clinic_note_replacement.txt"), replaces=True)
        reopened = sorted(f["fact_id"] for f in self.s.facts(MATTER, "needs_rereview"))
        cites_d2 = sorted(f["fact_id"] for f in self.s.facts(MATTER) if any(x["doc_id"] == "D2" for x in f["sources"]))
        self.assertEqual(reopened, cites_d2)
        self.assertNotIn("F1", reopened)  # client name cites D1
        old = self.s.one("SELECT text FROM documents WHERE doc_id='D2' AND version=1")
        self.assertIn("Injury: cervical strain\n", old["text"])  # NFR-04: old link still opens v1

    def test_supplemental_document_does_not_trigger_replacement_rule(self):
        reg(self.s, "D3", sample("D3_email_no_change.txt"))
        self.assertEqual(self.s.facts(MATTER, "needs_rereview"), [])

    def test_fr18_nfr21_stale_screen_rejected_unaffected_approvals_stay(self):
        f = self.s.fact(MATTER, "F6")
        screen = (f["current_version"], f["current_decision_id"], ev(self.s))
        reg(self.s, "D3", sample("D3_email_no_change.txt"))
        with self.assertRaises(StaleBasis):
            review.decide(self.s, "sam", MATTER, "F6", "reject", *screen, reason="x")
        self.assertEqual(self.s.fact(MATTER, "F6")["status"], "staff_approved")

    def test_fr18_two_reviewers_same_fact_second_rejected(self):
        f = self.s.fact(MATTER, "F2")
        screen = (f["current_version"], f["current_decision_id"], ev(self.s))
        review.decide(self.s, "paula", MATTER, "F2", "approve", *screen)
        with self.assertRaises(StaleBasis):
            review.decide(self.s, "sam", MATTER, "F2", "reject", *screen, reason="wrong date")
        self.assertEqual(self.s.fact(MATTER, "F2")["status"], "staff_approved")

    def test_two_reviewers_different_facts_both_save(self):
        a, b = self.s.fact(MATTER, "F2"), self.s.fact(MATTER, "F3")
        rev = ev(self.s)
        review.decide(self.s, "paula", MATTER, "F2", "approve", a["current_version"], a["current_decision_id"], rev)
        review.decide(self.s, "sam", MATTER, "F3", "approve", b["current_version"], b["current_decision_id"], rev)

    def test_fr19_gate_blocks_document_proposal_disposition_and_rereview_then_passes(self):
        row = reg(self.s, "D5", sample("D5_clinic_addendum_late.txt"))
        with self.assertRaisesRegex(GateBlocked, "is registered"):
            gate.sign_off(self.s, "paula", MATTER, mrev(self.s))
        pipeline.process(self.s, "paula", MATTER, row)
        with self.assertRaisesRegex(GateBlocked, "possible-impact proposal"):
            gate.sign_off(self.s, "paula", MATTER, mrev(self.s))
        for p in open_flags(self.s, "possible_impact"):
            review.resolve_flag(self.s, "paula", MATTER, p["id"], "accept", ev(self.s))
        with self.assertRaisesRegex(GateBlocked, "needs a staff disposition"):
            gate.sign_off(self.s, "paula", MATTER, mrev(self.s))
        review.dispose(self.s, "paula", MATTER, row, "affects", ev(self.s), fact_ids=["F5", "F7"])
        with self.assertRaisesRegex(GateBlocked, "needs rereview"):
            gate.sign_off(self.s, "paula", MATTER, mrev(self.s))
        decide(self.s, "F5", "reject", reason="recorded in error per D5")
        decide(self.s, "F7", "reject", reason="no exam that day per D5")
        approve_candidates(self.s)
        for fl in open_flags(self.s, "conflict"):
            review.resolve_flag(self.s, "paula", MATTER, fl["id"], "acknowledge", ev(self.s), note="D5 supersedes")
        self.assertEqual(gate.sign_off(self.s, "paula", MATTER, mrev(self.s)), 2)
        self.assertEqual(snap(self.s, 1)["label"], "historical")
        self.assertEqual(snap(self.s, 2)["label"], "current")

    def test_sign_off_screen_opened_before_a_change_fails(self):
        reg(self.s, "D3", sample("D3_email_no_change.txt"))
        old = mrev(self.s)
        decide(self.s, "F2")
        with self.assertRaises(StaleBasis):
            gate.sign_off(self.s, "paula", MATTER, old)

    def test_nfr22_snapshot_cannot_be_edited_or_deleted(self):
        import sqlite3
        with self.assertRaises(sqlite3.DatabaseError):
            self.s.ex("UPDATE snapshots SET content='{}' WHERE number=1")
        with self.assertRaises(sqlite3.DatabaseError):
            self.s.ex("DELETE FROM snapshots")
        with self.assertRaises(sqlite3.DatabaseError):
            self.s.ex("DELETE FROM audit")

    def test_new_upload_during_review_keeps_unaffected_approvals(self):
        row, _ = reg_process(self.s, "D5", sample("D5_clinic_addendum_late.txt"))
        reg_process(self.s, "D3", sample("D3_email_no_change.txt"))
        for fid in ["F1", "F2", "F3", "F4", "F6"]:
            self.assertEqual(self.s.fact(MATTER, fid)["status"], "staff_approved")
        r = gate.readiness(self.s, MATTER)["reasons"]
        self.assertIn("D5 v1 arrived after sign-off and needs a staff disposition", r)
        self.assertIn("D3 v1 arrived after sign-off and needs a staff disposition", r)


class Workload(unittest.TestCase):
    """NFR-24 and NFR-25 on the labeled synthetic set (evaluate.py)."""

    def test_nfr24_nfr25_selective_rereview_and_proposal_quality_meet_targets(self):
        import io
        from contextlib import redirect_stdout
        import evaluate
        with redirect_stdout(io.StringIO()):
            rows, recall, precision = evaluate.main()
        base = sum(r["baseline"] for _, _, r in rows)
        sel = sum(len(r["reopened"]) for _, _, r in rows)
        self.assertGreaterEqual((base - sel) / base, 0.5)
        self.assertTrue(all(r["left_current"] == [] for _, _, r in rows))
        self.assertGreaterEqual(recall, 0.9)
        self.assertGreaterEqual(precision, 0.5)


if __name__ == "__main__":
    unittest.main()
