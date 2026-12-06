"""FR-01 to FR-07, FR-11, FR-12, FR-20, NFR-03, NFR-05, NFR-11."""
import unittest

from helpers import MATTER, approve_candidates, decide, mrev, open_flags, reg, reg_process, sample, setup
from matter_intake import gate, intake, pipeline
from matter_intake.errors import GateBlocked, Rejected


class Registration(unittest.TestCase):
    def test_fr01_bundle_registered_with_ids_before_any_fact(self):
        s = setup()
        for doc_id, name in [("D1", "D1_intake_form.txt"), ("D2", "D2_clinic_note.txt"), ("D3", "D3_email_no_change.txt")]:
            reg(s, doc_id, sample(name))
        docs = intake.documents(s, MATTER)
        self.assertEqual([d["doc_id"] for d in docs], ["D1", "D2", "D3"])
        self.assertTrue(all(d["version"] == 1 and d["received_at"] and d["state"] == "registered" for d in docs))
        self.assertEqual([d["doc_type"] for d in docs], ["intake_form", "medical_note", "email"])
        self.assertEqual(s.facts(MATTER), [])

    def test_nfr05_no_authorization_assertion_is_refused(self):
        s = setup()
        with self.assertRaises(Rejected):
            intake.register(s, "paula", MATTER, "D1", sample("D1_intake_form.txt"), authorized=False)

    def test_same_file_twice_is_held_not_registered(self):
        s = setup()
        reg(s, "D1", sample("D1_intake_form.txt"))
        with self.assertRaises(Rejected):
            reg(s, "D9", sample("D1_intake_form.txt"))
        self.assertEqual(len(intake.documents(s, MATTER)), 1)

    def test_fr02_off_type_document_is_unclassified_and_not_extracted(self):
        s = setup()
        row = reg(s, "D4", "Grocery list\nmilk\neggs\nDate of incident: 2026-01-01")
        self.assertEqual(intake.documents(s, MATTER)[0]["doc_type"], "unclassified")
        with self.assertRaises(Rejected):
            pipeline.process(s, "paula", MATTER, row)
        intake.set_type(s, "paula", MATTER, row, "email")
        pipeline.process(s, "paula", MATTER, row)
        self.assertEqual(len(s.facts(MATTER)), 1)

    def test_nfr11_corrupted_file_is_visible_failed_and_blocks_until_excluded(self):
        s = setup()
        reg_process(s, "D1", sample("D1_intake_form.txt"))
        bad = reg(s, "D7", sample("D7_corrupted.bin"))
        approve_candidates(s)
        self.assertEqual(intake.documents(s, MATTER)[1]["state"], "failed")
        with self.assertRaises(GateBlocked):
            gate.sign_off(s, "paula", MATTER, mrev(s))
        from matter_intake import review
        review.dispose(s, "paula", MATTER, bad, "excluded", s.revs(MATTER)[0], reason="corrupted upload")
        for fl in open_flags(s, "missing"):
            review.resolve_flag(s, "paula", MATTER, fl["id"], "acknowledge", s.revs(MATTER)[0])
        self.assertEqual(gate.sign_off(s, "paula", MATTER, mrev(s)), 1)
        self.assertEqual(intake.documents(s, MATTER)[1]["state"], "excluded")  # still listed (FR-12)


class Extraction(unittest.TestCase):
    def setUp(self):
        self.s = setup()
        reg_process(self.s, "D1", sample("D1_intake_form.txt"))
        reg_process(self.s, "D2", sample("D2_clinic_note.txt"))

    def test_fr03_every_fact_is_candidate(self):
        facts = self.s.facts(MATTER)
        self.assertEqual(len(facts), 7)
        self.assertTrue(all(f["status"] == "candidate" for f in facts))

    def test_fr04_nfr03_every_fact_opens_its_document_version_and_passage(self):
        for f in self.s.facts(MATTER):
            self.assertTrue(f["sources"], f["fact_id"])  # extracted facts always carry a passage
            for src in f["sources"]:
                doc = self.s.one("SELECT text FROM documents WHERE doc_id=? AND version=?", src["doc_id"], src["version"])
                self.assertIn(src["passage"], doc["text"])
        # NFR-03: flags point at a document passage; open questions name the absent field instead
        for fl in self.s.q("SELECT * FROM flags"):
            if fl["flag_type"] == "missing":
                self.assertTrue(fl["detail"])
            else:
                doc = self.s.one("SELECT text FROM documents WHERE doc_id=? AND version=?", fl["doc_id"], fl["doc_version"])
                self.assertIn(fl["passage"], doc["text"])

    def test_fr05_same_value_in_two_sources_is_one_entry_not_corroborated(self):
        names = [f for f in self.s.facts(MATTER) if f["field"] == "client_name"]
        self.assertEqual(len(names), 1)
        dup = self.s.q("SELECT * FROM flags WHERE flag_type='duplicate'")
        self.assertEqual(len(dup), 1)
        self.assertEqual([x["doc_id"] for x in names[0]["sources"]], ["D1"])  # original source
        self.assertEqual((dup[0]["doc_id"], dup[0]["passage"]), ("D2", "Patient: Maria Testcase"))  # second source
        self.assertNotIn("corroborated", dup[0]["detail"].replace("not called corroborated", ""))

    def test_fr06_open_question_names_exactly_the_absent_fields(self):
        s = setup()
        reg_process(s, "D1", sample("D1_intake_form.txt"))
        missing = sorted(f["detail"] for f in open_flags(s, "missing"))
        self.assertEqual(missing, ["first_treatment_date", "injury"])

    def test_fr07_fr20_different_incident_dates_are_a_conflict_with_both_sources(self):
        reg_process(self.s, "D8", "INCIDENT REPORT\nDate of incident: 2026-03-15\n")
        conflict = open_flags(self.s, "conflict")
        self.assertEqual(len(conflict), 1)
        dates = [f for f in self.s.facts(MATTER) if f["field"] == "incident_date"]
        self.assertEqual(sorted(f["value"] for f in dates), ["2026-03-14", "2026-03-15"])
        self.assertTrue(all(f["status"] == "candidate" for f in dates))  # system never picks one

    def test_fr20_separate_visits_are_possible_same_event_not_conflict(self):
        reg_process(self.s, "D9", "PROGRESS NOTE\nVisit: 2026-03-20, Dr. Alvarez - follow-up\n")
        self.assertEqual(open_flags(self.s, "conflict"), [])
        self.assertEqual(len(open_flags(self.s, "possible_same_event")), 1)

    def test_fr11_low_confidence_fact_is_flagged(self):
        reg_process(self.s, "D10", "INCIDENT REPORT\nThe collision happened on 2026-03-14, approximately at noon.\n")
        low = self.s.q("SELECT * FROM flags WHERE flag_type='low_confidence'")
        self.assertEqual(len(low), 0)  # same value as F2: listed as duplicate, no new fact
        reg_process(self.s, "D11", "CLINIC NOTE\nDiagnosis: possibly a lumbar sprain\n")
        low = self.s.q("SELECT * FROM flags WHERE flag_type='low_confidence'")
        self.assertEqual(len(low), 1)

    def test_fr08_edit_keeps_history_and_unsupported_edit_is_marked(self):
        decide(self.s, "F2")
        decide(self.s, "F2", "edit", value="2026-03-13", no_source_reason="client phone call, no document yet")
        f = self.s.fact(MATTER, "F2")
        self.assertEqual(f["current_version"], 2)
        self.assertEqual(f["sources"], [])
        self.assertTrue(f["no_source_reason"])
        versions = self.s.q("SELECT value FROM fact_versions WHERE fact_id='F2' ORDER BY version")
        self.assertEqual([v["value"] for v in versions], ["2026-03-14", "2026-03-13"])


if __name__ == "__main__":
    unittest.main()
