"""Record the demonstration path of the web UI as a video.

Needs: pip install playwright, Google Chrome installed, and the app running:
    python3 app.py --reset            (serves http://127.0.0.1:8000)
    python3 docs/demo/record_demo.py  [base_url] [out_dir]
Drives the real UI with clicks; nothing is mocked beyond the default mock model adapter.
"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "docs/demo")
FIX = "Correction: the 2026-03-16 entry was recorded in error. The client called and rescheduled. No exam happened that day."

BANNER = """
(() => { const t = sessionStorage.getItem('cap'); if (!t) return;
  const show = () => { let b = document.getElementById('cap'); if (!b) { b = document.createElement('div'); b.id = 'cap';
    b.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:99;background:#fde047;color:#111;font:700 26px/1.3 system-ui;padding:18px 26px;border-top:4px solid #111;box-shadow:0 -6px 18px rgba(0,0,0,.35)';
    document.body.appendChild(b); } b.textContent = t; };
  if (document.body) show(); else document.addEventListener('DOMContentLoaded', show); })();
"""


def run():
    with sync_playwright() as p:
        br = p.chromium.launch(channel="chrome", headless=True, slow_mo=120)
        ctx = br.new_context(viewport={"width": 1280, "height": 800}, record_video_dir=str(OUT / "raw"),
                             record_video_size={"width": 1280, "height": 800})
        ctx.add_init_script(BANNER)
        pg = ctx.new_page()

        def cap(text, wait=2200):
            pg.evaluate("t => sessionStorage.setItem('cap', t)", text)
            pg.evaluate("t => { const b = document.getElementById('cap'); if (b) b.textContent = t; else location.reload(); }", text)
            pg.wait_for_timeout(wait)

        def top(wait=1200):
            pg.evaluate("window.scrollTo(0, 0)"); pg.wait_for_timeout(wait)

        def register(doc_id, sample, replaces=False):
            f = pg.locator("form:has(input[name=doc_id])")
            f.locator("input[name=doc_id]").fill(doc_id)
            f.locator("select[name=sample]").select_option(sample)
            if replaces:
                f.locator("input[name=replaces]").check()
            f.locator("input[name=authorized]").check()
            f.get_by_role("button", name="Register").click()

        def doc_row(doc):
            return pg.locator("tr", has=pg.locator(f"a:text-is('{doc}')")).first

        def fact_row(fid):
            return pg.locator("tr", has=pg.locator(f"td:text-matches('^{fid} v')")).first

        pg.goto(BASE)
        cap("Matter Intake Pipeline v2: a late record after sign-off reopens only the facts it touches", 3000)
        pg.get_by_role("link", name="Paula, paralegal").click()
        cap("1. Paula registers the intake form (D1) and a clinic note (D2), then runs Extract")
        register("D1", "D1_intake_form.txt")
        doc_row("D1 v1").get_by_role("button", name="Extract").click()
        register("D2", "D2_clinic_note.txt")
        doc_row("D2 v1").get_by_role("button", name="Extract").click()
        cap("Seven candidate facts, each with its source passage. Readiness is Blocked until staff decide", 3000)
        pg.locator("h2:has-text('Facts and review queue')").scroll_into_view_if_needed(); pg.wait_for_timeout(2500)

        cap("2. Paula checks each fact against its source and approves it")
        while pg.locator("tr:has(span.badge:text-is('candidate')) button:text-is('Approve')").count():
            pg.locator("tr:has(span.badge:text-is('candidate')) button:text-is('Approve')").first.click()
        top()
        cap("All facts approved. Sign off creates snapshot S1 for the attorney")
        pg.get_by_role("button", name="Sign off and create snapshot").click()
        top(1800)

        cap("3. A late clinic addendum (D5) arrives after sign-off. S1 turns historical, readiness turns Blocked", 2600)
        register("D5", "D5_clinic_addendum_late.txt")
        top(2500)
        doc_row("D5 v1").get_by_role("button", name="Extract").click()
        cap("4. The model only proposes. Each proposal shows the new passage beside what the fact cites now", 3500)
        pg.locator("h2:has-text('Proposals and flags')").scroll_into_view_if_needed(); pg.wait_for_timeout(3500)

        cap("Exception path: saving the disposition while proposals are still open is rejected", 2000)
        row = doc_row("D5 v1")
        row.locator("input[name=facts]").fill("F5, F7"); row.locator("input[name=opened]").check()
        row.get_by_role("button", name="Save disposition").click()
        top(3200)

        cap("Paula accepts the three proposals")
        while pg.get_by_role("button", name="Accept, reopen fact").count():
            pg.get_by_role("button", name="Accept, reopen fact").first.click()
        cap("Disposition: D5 affects F5 and F7, full document read")
        row = doc_row("D5 v1")
        row.locator("input[name=facts]").fill("F5, F7"); row.locator("input[name=opened]").check()
        row.get_by_role("button", name="Save disposition").click()
        pg.locator("h2:has-text('Facts and review queue')").scroll_into_view_if_needed()
        cap("5. Only F5 and F7 need re-review. F1 to F4 and F6 keep their approval and its basis", 3500)

        cap("Paula rejects F5 with a reason and edits F7 citing the exact D5 passage")
        r = fact_row("F5"); r.locator("input[name=reason]").fill("addendum: entry recorded in error"); r.get_by_role("button", name="Reject").click()
        r = fact_row("F7"); r.locator("input[name=value]").fill("scheduled with Dr Alvarez, not attended")
        r.locator("input[name=cite]").fill("D5:1:" + FIX); r.get_by_role("button", name="Edit").click()
        cap("She approves the new fact F8 and acknowledges the conflict flag")
        while pg.locator("tr:has(span.badge:text-is('candidate')) button:text-is('Approve')").count():
            pg.locator("tr:has(span.badge:text-is('candidate')) button:text-is('Approve')").first.click()
        while pg.get_by_role("button", name="Acknowledge").count():
            f = pg.locator("form:has(button:text-is('Acknowledge'))").first
            f.locator("input[name=note]").fill("checked against D5"); f.get_by_role("button", name="Acknowledge").click()
        top()
        cap("6. Gate passes. Sign off creates S2")
        pg.get_by_role("button", name="Sign off and create snapshot").click()
        top(2500)

        cap("The attorney sees signed snapshots only: S2 current, S1 historical, both hashes still match", 1500)
        pg.get_by_role("link", name="switch user").click()
        pg.get_by_role("link", name="Alex, attorney").click()
        pg.wait_for_timeout(4500)

        cap("Exception path: Omar works on another matter. Access is denied and logged", 1500)
        pg.get_by_role("link", name="switch user").click()
        pg.get_by_role("link", name="Omar, other matter").click()
        pg.wait_for_timeout(3500)

        cap("Exception path: a document with injected instructions. Instructions are ignored, nothing is approved", 1500)
        pg.get_by_role("link", name="switch user").click()
        pg.get_by_role("link", name="Paula, paralegal").click()
        register("D6", "D6_injection_attempt.txt")
        doc_row("D6 v1").get_by_role("button", name="Extract").click()
        top(1500)
        cap("D6 is late too, so S2 turns historical until staff answer it. Dropped candidates are in the audit log", 4000)
        cap("End. Repo: github.com/rmedina2025fau/matter-intake-pipeline", 3000)
        video = pg.video
        ctx.close(); br.close()
        print(video.path())


if __name__ == "__main__":
    run()
