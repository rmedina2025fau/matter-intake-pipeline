"""FR-09, FR-10, FR-19 gate conditions, NFR-09, NFR-12, NFR-17, NFR-21, C2 denials, and the
fixes from the end-of-project code review (exclusion bypass, adapter crash, edit sources, retyping)."""
import json
import sqlite3
import unittest

from helpers import (MATTER, approve_candidates, decide, ev, mrev, open_flags, reg, reg_process, sample, setup,
                     signed_matter)
from matter_intake import gate, intake, pipeline, review
from matter_intake.config import CONFIG
from matter_intake.errors import AccessDenied, GateBlocked, Rejected, StaleBasis
from matter_intake.model import MockAdapter


class CrashingModel(MockAdapter):
    def extract(self, text):
        raise ValueError("adapter bug")


def answer_late(s, row):
    """Dismiss proposals, approve what reopened or is new, record no impact."""
    for p in open_flags(s, "possible_impact"):
        review.resolve_flag(s, "paula", MATTER, p["id"], "dismiss", ev(s))
    approve_candidates(s)
    for f in s.facts(MATTER, "needs_rereview"):
        decide(s, f["fact_id"])
    review.dispose(s, "paula", MATTER, row, "no_impact", ev(s), opened_full_document=True)


def audit_count(s, action):
    return s.q("SELECT COUNT(*) AS n FROM audit WHERE action=?", action)[0]["n"]


class Report(unittest.TestCase):
    def test_fr10_report_has_seven_elements_and_every_item_sourced_or_marked(self):
        s = setup()
        reg_process(s, "D1", sample("D1_intake_form.txt"))
        reg_process(s, "D2", sample("D2_clinic_note.txt"))
        approve_candidates(s)
        decide(s, "F2", "edit", value="2026-03-13", no_source_reason="client phone call, no document yet")
        content = gate.compose(s, MATTER)
        self.assertEqual(set(content), {"matter_id", "processed_documents", "approved_facts", "open_questions",
                                        "conflicts", "source_references", "review_status"})
        for f in content["approved_facts"]:
            self.assertTrue(f["sources"] or f["no_source_reason"], f["fact_id"])
        self.assertIn("no source (staff reason: client phone call", gate.render_text(content))

    def test_fr05_second_source_travels_into_the_report_not_called_corroborated(self):
        s = setup()
        reg_process(s, "D1", sample("D1_intake_form.txt"))
        reg_process(s, "D2", sample("D2_clinic_note.txt"))
        approve_candidates(s)
        name = [f for f in gate.compose(s, MATTER)["approved_facts"] if f["field"] == "client_name"][0]
        self.assertEqual([x["doc_id"] for x in name["sources"]], ["D1"])
        self.assertEqual([x["doc_id"] for x in name["also_in"]], ["D2"])
        text = gate.render_text(gate.compose(s, MATTER))
        self.assertIn("same value also in D2 v1", text)
        self.assertNotIn("corroborat", text)


class GateConditions(unittest.TestCase):
    def test_fr09_fr19_no_staff_action_and_one_open_question_both_block(self):
        s = setup()
        reg_process(s, "D1", sample("D1_intake_form.txt"))
        with self.assertRaisesRegex(GateBlocked, "is candidate"):
            gate.sign_off(s, "paula", MATTER, mrev(s))
        approve_candidates(s)
        missing = open_flags(s, "missing")
        review.resolve_flag(s, "paula", MATTER, missing[0]["id"], "acknowledge", ev(s), note="asked client")
        with self.assertRaisesRegex(GateBlocked, "open question on"):
            gate.sign_off(s, "paula", MATTER, mrev(s))
        review.resolve_flag(s, "paula", MATTER, missing[1]["id"], "acknowledge", ev(s), note="asked clinic")
        self.assertEqual(gate.sign_off(s, "paula", MATTER, mrev(s)), 1)

    def test_fr19_open_conflict_blocks_until_acknowledged(self):
        s, _, _ = signed_matter()
        row, _ = reg_process(s, "D8", "INCIDENT REPORT\nDate of incident: 2026-03-15\n")
        answer_late(s, row)
        with self.assertRaisesRegex(GateBlocked, "conflict on"):
            gate.sign_off(s, "paula", MATTER, mrev(s))
        for fl in open_flags(s, "conflict"):
            review.resolve_flag(s, "paula", MATTER, fl["id"], "acknowledge", ev(s), note="police report differs")
        self.assertEqual(gate.sign_off(s, "paula", MATTER, mrev(s)), 2)
        self.assertEqual(len(gate.compose(s, MATTER)["conflicts"]), 1)  # travels into the report

    def test_fr19_open_same_event_flag_blocks_until_acknowledged(self):
        s, _, _ = signed_matter()
        row, _ = reg_process(s, "D9", "PROGRESS NOTE\nVisit: 2026-03-20, Dr. Alvarez - follow-up\n")
        answer_late(s, row)
        with self.assertRaisesRegex(GateBlocked, "possible-same-event flag"):
            gate.sign_off(s, "paula", MATTER, mrev(s))
        for fl in open_flags(s, "possible_same_event"):
            review.resolve_flag(s, "paula", MATTER, fl["id"], "acknowledge", ev(s), note="two separate visits")
        self.assertEqual(gate.sign_off(s, "paula", MATTER, mrev(s)), 2)

    def test_r4_excluding_a_late_document_still_needs_its_proposals_answered(self):
        s, _, _ = signed_matter()
        row, res = reg_process(s, "D12", "PROGRESS NOTE\nCorrection: the injury listed as cervical strain is amended.\n")
        self.assertEqual(len(res["proposals"]), 1)
        with self.assertRaisesRegex(Rejected, "still open"):
            review.dispose(s, "paula", MATTER, row, "excluded", ev(s), reason="wrong client")
        self.assertEqual(len(open_flags(s, "possible_impact")), 1)
        review.resolve_flag(s, "paula", MATTER, open_flags(s, "possible_impact")[0]["id"], "dismiss", ev(s))
        review.dispose(s, "paula", MATTER, row, "excluded", ev(s), reason="wrong client")


class Integrity(unittest.TestCase):
    def test_nfr21_five_stale_decisions_all_rejected_nothing_saved(self):
        s, _, _ = signed_matter()
        screens = {fid: (s.fact(MATTER, fid)["current_version"], s.fact(MATTER, fid)["current_decision_id"], ev(s))
                   for fid in ["F1", "F2", "F3", "F4", "F6"]}
        reg(s, "D3", sample("D3_email_no_change.txt"))
        before = s.q("SELECT COUNT(*) AS n FROM decisions")[0]["n"]
        for fid, screen in screens.items():
            with self.assertRaises(StaleBasis):
                review.decide(s, "sam", MATTER, fid, "reject", *screen, reason="stale screen")
        self.assertEqual(s.q("SELECT COUNT(*) AS n FROM decisions")[0]["n"], before)
        self.assertEqual(audit_count(s, "stale_save_rejected"), 5)  # C2 keeps each refusal

    def test_c2_denials_stay_in_the_audit_log_after_rollback(self):
        s = setup()
        reg_process(s, "D1", sample("D1_intake_form.txt"))
        with self.assertRaises(GateBlocked):
            gate.sign_off(s, "paula", MATTER, mrev(s))
        with self.assertRaises(Rejected):
            reg(s, "D9", sample("D1_intake_form.txt"))
        with self.assertRaises(AccessDenied):
            reg(s, "D3", sample("D3_email_no_change.txt"), user="omar")
        for action in ("sign_off_blocked", "duplicate_upload_held", "access_denied"):
            self.assertEqual(audit_count(s, action), 1, action)
        self.assertEqual([d["doc_id"] for d in intake.documents(s, MATTER)], ["D1"])  # nothing else kept

    def test_nfr09_audit_entries_cannot_be_edited_or_deleted(self):
        s = setup()
        reg(s, "D1", sample("D1_intake_form.txt"))
        with self.assertRaises(sqlite3.DatabaseError):
            s.ex("UPDATE audit SET action='x'")
        with self.assertRaises(sqlite3.DatabaseError):
            s.ex("DELETE FROM audit")

    def test_nfr12_every_status_is_one_defined_value(self):
        s, _, _ = signed_matter()
        reg_process(s, "D5", sample("D5_clinic_addendum_late.txt"))
        self.assertTrue({f["status"] for f in s.facts(MATTER)} <=
                        {"candidate", "staff_approved", "staff_rejected", "needs_rereview"})
        allowed = {"conflict": {"open", "acknowledged", "closed"}, "missing": {"open", "acknowledged", "closed"},
                   "possible_same_event": {"open", "acknowledged", "closed"},
                   "possible_impact": {"open", "accepted", "dismissed", "closed"},
                   "duplicate": {"info"}, "low_confidence": {"info"}}
        for fl in s.q("SELECT flag_type, state FROM flags"):
            self.assertIn(fl["state"], allowed[fl["flag_type"]])

    def test_nfr17_every_model_job_records_the_config_version(self):
        s, _, _ = signed_matter()
        jobs = s.q("SELECT config_version FROM model_jobs")
        self.assertTrue(jobs)
        self.assertTrue(all(j["config_version"] == CONFIG["config_version"] for j in jobs))


class Failures(unittest.TestCase):
    def test_adapter_crash_fails_the_document_visibly_and_retry_works(self):
        s = setup()
        row = reg(s, "D1", sample("D1_intake_form.txt"))
        res = pipeline.process(s, "paula", MATTER, row, CrashingModel())
        self.assertEqual(res["state"], "failed")
        self.assertEqual(intake.documents(s, MATTER)[0]["state"], "failed")
        self.assertTrue(any("is failed" in r for r in gate.readiness(s, MATTER)["reasons"]))
        review.retry(s, "paula", MATTER, row)
        self.assertEqual(pipeline.process(s, "paula", MATTER, row, MockAdapter())["state"], "processed")

    def test_edit_cannot_cite_a_document_that_is_not_processed(self):
        s = setup()
        reg_process(s, "D1", sample("D1_intake_form.txt"))
        reg(s, "D7", "Client: Robert Other\n" + "\x00" * 300)  # unreadable -> failed
        with self.assertRaisesRegex(Rejected, "processed document"):
            decide(s, "F1", "edit", value="Robert Other",
                   sources=[{"doc_id": "D7", "version": 1, "passage": "Client: Robert Other"}])
        self.assertEqual(s.fact(MATTER, "F1")["current_version"], 1)

    def test_retyping_a_processed_document_is_refused_and_s1_stays_current(self):
        s, d1, _ = signed_matter()
        with self.assertRaises(Rejected):
            intake.set_type(s, "paula", MATTER, d1, "email")
        snap = gate.snapshot_list(s, "alex", MATTER)[0]
        self.assertEqual(snap["label"], "current")


class Screens(unittest.TestCase):
    def test_fr16_triage_screen_shows_new_passage_beside_what_the_fact_cites(self):
        import app
        s, _, _ = signed_matter()
        reg_process(s, "D12", "PROGRESS NOTE\nCorrection: the injury listed as cervical strain is amended.\n")
        html = app.staff_view(s, "paula")
        props = html.split("Proposals and flags waiting for staff")[1].split("Facts and review queue")[0]
        self.assertIn("Correction: the injury listed as cervical strain is amended.", props)
        self.assertIn("Injury: cervical strain", props)  # prior source of F6

    def test_bad_link_parameters_get_a_message_not_a_dropped_connection(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        import app
        app.STORE = signed_matter()[0]
        srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            for path in ("/doc?row=abc", "/doc", "/doc?row=999", "/snapshot", "/snapshot?n=xyz"):
                req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}",
                                             headers={"Cookie": "user=paula"})
                with urllib.request.urlopen(req) as r:
                    self.assertIn("Bad or missing link parameter", r.read().decode(), path)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
