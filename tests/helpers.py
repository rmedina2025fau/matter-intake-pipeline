import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from demo import MATTER, sample, setup  # noqa: E402
from matter_intake import gate, intake, pipeline, review  # noqa: E402
from matter_intake.model import MockAdapter  # noqa: E402

MODEL = MockAdapter()


def ev(s):
    return s.revs(MATTER)[0]


def mrev(s):
    return s.revs(MATTER)[1]


def reg(s, doc_id, text, replaces=False, user="paula"):
    return intake.register(s, user, MATTER, doc_id, text, authorized=True, replaces=replaces)


def reg_process(s, doc_id, text, replaces=False, model=MODEL):
    row = reg(s, doc_id, text, replaces)
    return row, pipeline.process(s, "paula", MATTER, row, model)


def decide(s, fid, action="approve", user="paula", **kw):
    f = s.fact(MATTER, fid)
    return review.decide(s, user, MATTER, fid, action, f["current_version"], f["current_decision_id"], ev(s), **kw)


def approve_candidates(s):
    for f in s.facts(MATTER, "candidate"):
        decide(s, f["fact_id"])


def signed_matter():
    """D1 + D2 processed, all seven facts approved, S1 signed."""
    s = setup()
    d1, _ = reg_process(s, "D1", sample("D1_intake_form.txt"))
    d2, _ = reg_process(s, "D2", sample("D2_clinic_note.txt"))
    approve_candidates(s)
    gate.sign_off(s, "paula", MATTER, mrev(s))
    return s, d1, d2


def open_flags(s, flag_type):
    return s.q("SELECT * FROM flags WHERE matter_id=? AND flag_type=? AND state='open'", MATTER, flag_type)
