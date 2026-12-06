"""Local web UI for the prototype. Python standard library only.

    python3 app.py            then open http://127.0.0.1:8000
    python3 app.py --reset    start from an empty matter

Login is simulated: pick a user on the first page. Every form carries the
versions the page was built from, so a stale screen is rejected on save (FR-18).
"""
import html
import json
import sys
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from demo import MATTER, setup
from matter_intake import gate, intake, pipeline, review
from matter_intake.checks import flags
from matter_intake.config import DOC_TYPES
from matter_intake.gate import also_in
from matter_intake.errors import PipelineError

ROOT = Path(__file__).parent
DB = ROOT / "data" / "demo.db"
SAMPLES = sorted(p.name for p in (ROOT / "samples").iterdir())
USERS = {"paula": "Paula, paralegal", "sam": "Sam, paralegal", "alex": "Alex, attorney", "omar": "Omar, other matter"}


def open_store(reset=False):
    DB.parent.mkdir(exist_ok=True)
    if reset and DB.exists():
        DB.unlink()
    fresh = not DB.exists()
    from matter_intake.store import Store
    if fresh:
        s = setup(str(DB))
    else:
        s = Store(str(DB))
    return s


STORE = None
e = html.escape

CSS = """
*{box-sizing:border-box}body{font:15px/1.45 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:0;color:#1d2433;background:#f5f6f8}
header{background:#1d2433;color:#fff;padding:14px 28px;display:flex;justify-content:space-between;align-items:center}
header a{color:#cfd6e4}main{max-width:1180px;margin:0 auto;padding:20px 28px 60px}
h1{font-size:19px;margin:0}h2{font-size:16px;margin:28px 0 8px;border-bottom:1px solid #d9dde5;padding-bottom:4px}
table{border-collapse:collapse;width:100%;background:#fff;font-size:14px}td,th{border:1px solid #e1e4ea;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#eef0f4;font-weight:600}.badge{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;font-weight:600}
.blocked{background:#fde2e1;color:#9b1c1c}.ready{background:#fff1c2;color:#7a5200}.signed,.current{background:#dcf5e3;color:#14532d}
.historical{background:#e5e7eb;color:#374151}.candidate{background:#e0ecff;color:#1e40af}.staff_approved{background:#dcf5e3;color:#14532d}
.staff_rejected{background:#e5e7eb;color:#374151}.needs_rereview{background:#fde2e1;color:#9b1c1c}
.msg{padding:10px 14px;border-radius:6px;margin:12px 0}.err{background:#fde2e1;color:#7f1d1d}.ok{background:#dcf5e3;color:#14532d}
form.inline{display:inline}button{font:inherit;font-size:13px;padding:3px 10px;border:1px solid #9aa3b5;background:#fff;border-radius:4px;cursor:pointer}
button.primary{background:#1d4ed8;color:#fff;border-color:#1d4ed8}input[type=text],select,textarea{font:inherit;font-size:13px;padding:3px 6px}
q{color:#374151;font-style:italic}.muted{color:#6b7280;font-size:13px}.box{background:#fff;border:1px solid #e1e4ea;padding:12px 14px}
ul.reasons{margin:6px 0 0 18px;padding:0}pre{white-space:pre-wrap;background:#fff;border:1px solid #e1e4ea;padding:10px;font-size:13px}
"""


def badge(text, cls=None):
    return f'<span class="badge {cls or text}">{e(text.replace("_", " "))}</span>'


def hidden(**kw):
    return "".join(f'<input type="hidden" name="{k}" value="{e(str(v))}">' for k, v in kw.items())


def btn(op, label, primary=False, **kw):
    return (f'<form class="inline" method="post" action="/action">{hidden(op=op, **kw)}'
            f'<button{" class=primary" if primary else ""}>{e(label)}</button></form>')


def page(title, body, user, msg=None, err=False):
    flash = f'<div class="msg {"err" if err else "ok"}">{e(msg)}</div>' if msg else ""
    who = f'{e(USERS.get(user, user))} | <a href="/logout">switch user</a>' if user else ""
    return (f"<!doctype html><html><head><meta charset=utf-8><title>{e(title)}</title><style>{CSS}</style></head>"
            f"<body><header><h1>Matter Intake Pipeline v2</h1><div>{who}</div></header><main>{flash}{body}</main></body></html>")


def login_page():
    links = "".join(f'<p><a href="/login?u={u}">{e(n)}</a></p>' for u, n in USERS.items())
    return page("Login", "<h2>Pick a user (simulated login, synthetic data only)</h2>" + links, None)


def source_html(f):
    if f["sources"]:
        out = "<br>".join(f'{e(x["doc_id"])} v{x["version"]}: <q>{e(x["passage"])}</q>' for x in f["sources"])
    else:
        out = f'<span class="muted">no source. Staff reason: {e(f["no_source_reason"] or "")}</span>'
    for x in f.get("also_in") or []:  # FR-05: second source listed, not called corroborated
        out += f'<br><span class="muted">same value also in {e(x["doc_id"])} v{x["version"]}: <q>{e(x["passage"])}</q></span>'
    return out


def staff_view(s, user):
    evr, mr = s.revs(MATTER)
    r = gate.readiness(s, MATTER)
    out = [f'<div class="box"><b>Matter {MATTER}</b> {badge(r["state"])} '
           f'<span class="muted">evidence revision {evr}, matter revision {mr}</span>']
    if r["reasons"]:
        out.append('<ul class="reasons">' + "".join(f"<li>{e(x)}</li>" for x in r["reasons"]) + "</ul>")
    out.append(f'<p>{btn("sign_off", "Sign off and create snapshot", True, mrev=mr)}</p></div>')

    # documents
    out.append("<h2>Documents (E1, E2)</h2><table><tr><th>Doc</th><th>Type</th><th>State</th><th>Late?</th>"
               "<th>Disposition</th><th>Actions</th></tr>")
    for d in intake.documents(s, MATTER):
        acts = []
        if d["state"] == "registered" and d["doc_type"] != "unclassified":
            acts.append(btn("process", "Extract", True, row=d["id"]))
        if d["doc_type"] == "unclassified" and d["state"] == "registered":
            opts = "".join(f"<option>{t}</option>" for t in DOC_TYPES)
            acts.append(f'<form class="inline" method="post" action="/action">{hidden(op="set_type", row=d["id"])}'
                        f'<select name="doc_type">{opts}</select><button>Assign type</button></form>')
        if d["state"] == "failed" and (d["failure"] or "").startswith("extraction failed"):
            acts.append(btn("retry", "Retry", row=d["id"]))
        if d["state"] != "excluded" and not d["disposition"]:
            if d["after_snapshot"] and d["state"] == "processed":
                acts.append(f'<form class="inline" method="post" action="/action">{hidden(op="dispose", row=d["id"], ev=evr)}'
                            '<select name="disposition"><option value="affects">affects facts</option>'
                            '<option value="no_impact">no impact</option></select> '
                            '<input type="text" name="facts" placeholder="F5, F7" size="8"> '
                            '<label class="muted"><input type="checkbox" name="opened"> I read the full document</label> '
                            '<button>Save disposition</button></form>')
            acts.append(f'<form class="inline" method="post" action="/action">{hidden(op="exclude", row=d["id"], ev=evr)}'
                        '<input type="text" name="reason" placeholder="reason" size="10"><button>Exclude</button></form>')
        disp = d["disposition"] or ("needed" if d["after_snapshot"] and d["state"] != "excluded" else "")
        if d["disposition_facts"]:
            disp += ": " + ", ".join(d["disposition_facts"])
        state = d["state"] + (f" ({d['failure']})" if d["failure"] else "") + (f" ({d['excluded_reason']})" if d["excluded_reason"] else "")
        out.append(f'<tr><td><a href="/doc?row={d["id"]}">{e(d["doc_id"])} v{d["version"]}</a>'
                   f'{" replaces v" + str(d["replaces_version"]) if d["replaces_version"] else ""}</td>'
                   f'<td>{e(d["doc_type"])}</td><td>{e(state)}</td><td>{"yes" if d["after_snapshot"] else ""}</td>'
                   f'<td>{e(disp)}</td><td>{" ".join(acts)}</td></tr>')
    out.append("</table>")
    opts = "".join(f"<option>{n}</option>" for n in SAMPLES)
    out.append(f'<form method="post" action="/action" class="box" style="margin-top:8px">{hidden(op="register")}'
               f'<b>Register a document</b> ID <input type="text" name="doc_id" size="5" placeholder="D5"> '
               f'sample <select name="sample"><option value="">(paste text below)</option>{opts}</select> '
               '<label><input type="checkbox" name="replaces"> replacement of the same ID</label> '
               '<label><input type="checkbox" name="authorized"> I confirm this is synthetic or authorized data</label>'
               '<br><textarea name="text" rows="3" style="width:100%;margin-top:6px" placeholder="or paste document text"></textarea>'
               '<button class="primary">Register</button></form>')

    # flags needing a staff answer
    fl_open = flags(s, MATTER, {"open"})
    out.append("<h2>Proposals and flags waiting for staff (E3 via E4)</h2>")
    if not fl_open:
        out.append('<p class="muted">None open.</p>')
    else:
        out.append("<table><tr><th>Type</th><th>Facts</th><th>New passage</th><th>What the fact cites now</th><th>Answer</th></tr>")
        for fl in fl_open:
            cites = "<br>".join(f'{e(fid)}: {source_html(s.fact(MATTER, fid))}' for fid in fl["fact_ids"] if s.fact(MATTER, fid))
            if fl["flag_type"] == "possible_impact":
                ans = btn("flag", "Accept, reopen fact", True, flag=fl["id"], act="accept", ev=evr) + " " + \
                      btn("flag", "Dismiss", flag=fl["id"], act="dismiss", ev=evr)
                kind = f'possible impact {badge(fl["label"], "candidate")}'
            else:
                ans = (f'<form class="inline" method="post" action="/action">{hidden(op="flag", flag=fl["id"], act="acknowledge", ev=evr)}'
                       '<input type="text" name="note" placeholder="note" size="14"><button>Acknowledge</button></form>')
                kind = fl["flag_type"].replace("_", " ") + (f': {e(fl["detail"])}' if fl["flag_type"] == "missing" else "")
            src = f'{e(fl["doc_id"] or "")} v{fl["doc_version"]}: <q>{e(fl["passage"])}</q>' if fl["passage"] else ""
            out.append(f'<tr><td>{kind}</td><td>{e(", ".join(fl["fact_ids"]))}</td><td>{src}</td><td>{cites}</td><td>{ans}</td></tr>')
        out.append("</table><p class='muted'>The list may be incomplete. A proposal changes no status until staff answer it.</p>")

    # review queue
    facts = s.facts(MATTER)
    order = {"needs_rereview": 0, "candidate": 1, "staff_approved": 2, "staff_rejected": 3}
    facts.sort(key=lambda f: (order[f["status"]], f["confidence"] if f["confidence"] is not None else 1, f["fact_id"]))
    out.append("<h2>Facts and review queue (E5)</h2><table><tr><th>Fact</th><th>Field</th><th>Value</th><th>Source</th>"
               "<th>Status</th><th>Decide</th></tr>")
    for f in facts:
        exp = dict(fact=f["fact_id"], ver=f["current_version"], dec=f["current_decision_id"] or "", ev=evr)
        why = f'<br><span class="muted">{e(f["reopen_reason"])}</span>' if f.get("reopen_reason") else ""
        conf = f'<br><span class="muted">confidence {f["confidence"]:.2f}</span>' if f["confidence"] is not None and f["confidence"] < 0.6 else ""
        dec = (btn("decide", "Approve", True, act="approve", **exp) +
               f' <form class="inline" method="post" action="/action">{hidden(op="decide", act="reject", **exp)}'
               '<input type="text" name="reason" placeholder="reason" size="9"><button>Reject</button></form>'
               f' <form class="inline" method="post" action="/action">{hidden(op="decide", act="edit", **exp)}'
               '<input type="text" name="value" placeholder="new value" size="10"> '
               '<input type="text" name="cite" placeholder="DocID:ver:exact passage" size="14"> '
               '<input type="text" name="nosrc" placeholder="or no-source reason" size="10"><button>Edit</button></form>')
        out.append(f'<tr><td>{f["fact_id"]} v{f["current_version"]}</td><td>{e(f["field"])}'
                   f'{"<br><span class=muted>" + e(f["event_key"]) + "</span>" if f["event_key"] else ""}</td>'
                   f'<td>{e(f["value"])}{conf}</td><td>{source_html(dict(f, also_in=also_in(s, MATTER, f["fact_id"])))}</td><td>{badge(f["status"])}{why}</td><td>{dec}</td></tr>')
    out.append("</table>")
    out.append(snapshots_html(s, user))
    audit = s.q("SELECT at, user_id, action, detail FROM audit WHERE matter_id=? ORDER BY id DESC LIMIT 12", MATTER)
    out.append("<h2>Audit log, latest 12 (C2)</h2><pre>" + "\n".join(
        f'{a["at"]}  {a["user_id"] or "-":<6} {a["action"]:<26} {e(a["detail"])}' for a in audit) + "</pre>")
    return "".join(out)


def snapshots_html(s, user):
    snaps = gate.snapshot_list(s, user, MATTER)
    out = ["<h2>Signed snapshots (E6)</h2>"]
    if not snaps:
        return out[0] + '<p class="muted">None signed yet.</p>'
    out.append("<table><tr><th>Snapshot</th><th>Label</th><th>Signed</th><th>Hash at sign-off</th><th>Attorney mark</th></tr>")
    for sn in reversed(snaps):
        marks = ", ".join(f'{m["attorney"]} {m["at"]}' for m in sn["attorney_marks"])
        out.append(f'<tr><td><a href="/snapshot?n={sn["number"]}">S{sn["number"]}</a></td><td>{badge(sn["label"])} '
                   f'<span class="muted">{e(sn["why"])}</span></td><td>{e(sn["signer"])} {e(sn["at"])}</td>'
                   f'<td><code>{sn["hash"][:16]}</code> {"matches" if sn["hash_ok"] else "CHANGED"}</td><td>{e(marks)}</td></tr>')
    return "".join(out) + "</table>"


def snapshot_page(s, user, n):
    v = gate.view_snapshot(s, user, MATTER, n)
    c = v["content"]
    out = [f'<p><a href="/">back</a></p><div class="box"><b>Snapshot S{n}</b> {badge(v["label"])} '
           f'<span class="muted">{e(v["why"])}. Signed by {e(v["signer"])} at {e(v["at"])}. '
           f'Hash {v["hash"][:16]} {"matches" if v["hash_ok"] else "CHANGED"}.</span>']
    if USERS_ROLE.get(user) == "attorney":
        out.append(" " + btn("mark", "Mark attorney-reviewed", n=n))
    out.append("</div><h2>Approved facts</h2><table><tr><th>Fact</th><th>Field</th><th>Value</th><th>Source</th></tr>")
    for f in c["approved_facts"]:
        out.append(f'<tr><td>{f["fact_id"]} v{f["version"]}</td><td>{e(f["field"])}</td><td>{e(f["value"])}</td>'
                   f'<td>{source_html(f)}</td></tr>')
    out.append("</table><h2>Open issues carried into this snapshot</h2>")
    issues = [f'open question: {e(q["field"])} ({e(q["note"] or "")})' for q in c["open_questions"]] + \
             [f'conflict on {e(", ".join(x["facts"]))}: <q>{e(x["passage"])}</q> ({e(x["note"] or "")})' for x in c["conflicts"]]
    out.append("<ul>" + "".join(f"<li>{i}</li>" for i in issues) + "</ul>" if issues else '<p class="muted">None.</p>')
    out.append("<h2>Documents</h2><ul>" + "".join(
        f'<li>{e(d["doc_id"])} v{d["version"]} ({e(d["type"])}, {e(d["state"])}{", " + e(d["disposition"]) if d["disposition"] else ""})</li>'
        for d in c["processed_documents"]) + "</ul>")
    return "".join(out)


USERS_ROLE = {"paula": "staff", "sam": "staff", "alex": "attorney", "omar": "staff"}


def attorney_view(s, user):
    return ('<p class="muted">Attorneys see signed snapshots only, each labeled current or historical (R11).</p>'
            + snapshots_html(s, user))


def do_action(s, user, f):
    g = lambda k, d="": f.get(k, [d])[0].strip()
    op = g("op")
    if op == "register":
        text = g("text")
        if g("sample"):
            text = (ROOT / "samples" / g("sample")).read_bytes().decode("utf-8", "replace")
        intake.register(s, user, MATTER, g("doc_id"), text, authorized=bool(g("authorized")), replaces=bool(g("replaces")))
        return f"Registered {g('doc_id')}."
    if op == "process":
        r = pipeline.process(s, user, MATTER, int(g("row")))
        return f"Extraction {r['state']}. New facts: {', '.join(r.get('facts', [])) or 'none'}. Proposals: {len(r.get('proposals', []))}." + \
            (f" Dropped by checks: {r['dropped']} (see audit log, candidate_dropped)." if r.get("dropped") else "")
    if op == "set_type":
        intake.set_type(s, user, MATTER, int(g("row")), g("doc_type"))
        return "Type assigned."
    if op == "retry":
        review.retry(s, user, MATTER, int(g("row")))
        return "Document back to registered. Run Extract."
    if op == "dispose":
        facts = [x.strip() for x in g("facts").split(",") if x.strip()]
        review.dispose(s, user, MATTER, int(g("row")), g("disposition"), int(g("ev")), fact_ids=facts,
                       opened_full_document=bool(g("opened")))
        return "Disposition saved."
    if op == "exclude":
        review.dispose(s, user, MATTER, int(g("row")), "excluded", int(g("ev")), reason=g("reason"))
        return "Document excluded. It stays in the list."
    if op == "flag":
        review.resolve_flag(s, user, MATTER, int(g("flag")), g("act"), int(g("ev")), note=g("note") or None)
        return {"accept": "Proposal accepted. Fact reopened.", "acknowledge": "Flag acknowledged."}.get(g("act"), "Proposal dismissed.")
    if op == "decide":
        sources = []
        if g("cite"):
            doc_id, ver, passage = g("cite").split(":", 2)
            sources = [{"doc_id": doc_id.strip(), "version": int(ver), "passage": passage.strip()}]
        review.decide(s, user, MATTER, g("fact"), g("act"), int(g("ver")), int(g("dec")) if g("dec") else None,
                      int(g("ev")), value=g("value") or None, sources=sources, no_source_reason=g("nosrc") or None,
                      reason=g("reason") or None)
        return f"{g('fact')}: {g('act')} saved."
    if op == "sign_off":
        n = gate.sign_off(s, user, MATTER, int(g("mrev")))
        return f"Signed. Snapshot S{n} created."
    if op == "mark":
        gate.attorney_mark(s, user, MATTER, int(g("n")))
        return "Attorney-reviewed mark stored."
    raise PipelineError(f"Unknown action {op}.")


class Handler(BaseHTTPRequestHandler):
    def _user(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return c["user"].value if "user" in c and c["user"].value in USERS else None

    def _send(self, body, status=200, headers=None):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, to, cookie=None):
        self.send_response(303)
        self.send_header("Location", to)
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlparse(self.path)
        qs = parse_qs(url.query)
        if url.path == "/login":
            return self._redirect("/", f"user={qs.get('u', [''])[0]}; Path=/; SameSite=Strict")
        if url.path == "/logout":
            return self._redirect("/", "user=; Path=/; Max-Age=0")
        user = self._user()
        if not user:
            return self._send(login_page())
        msg, err = qs.get("msg", [None])[0], qs.get("err", ["0"])[0] == "1"
        try:
            if url.path == "/snapshot":
                body = snapshot_page(STORE, user, int(qs["n"][0]))
            elif url.path == "/doc" and USERS_ROLE[user] == "staff":
                STORE.require(user, MATTER, {"staff"})
                d = STORE.one("SELECT doc_id, version, text FROM documents WHERE id=? AND matter_id=?", int(qs["row"][0]), MATTER)
                body = f'<p><a href="/">back</a></p><h2>{e(d["doc_id"])} v{d["version"]} (full text)</h2><pre>{e(d["text"])}</pre>'
            elif USERS_ROLE[user] == "attorney":
                body = attorney_view(STORE, user)
            else:
                body = staff_view(STORE, user)
        except PipelineError as ex:
            body, msg, err = "", str(ex), True
        except (ValueError, KeyError, TypeError):
            body, msg, err = '<p><a href="/">back</a></p>', "Bad or missing link parameter.", True
        self._send(page("Matter Intake", body, user, msg, err))

    def do_POST(self):
        user = self._user()
        if not user:
            return self._redirect("/")
        length = int(self.headers.get("Content-Length", 0))
        form = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True)
        try:
            msg, err = do_action(STORE, user, form), "0"
        except (PipelineError, ValueError, KeyError) as ex:
            msg, err = str(ex), "1"
        back = f"/snapshot?n={form['n'][0]}&" if form.get("op", [""])[0] == "mark" else "/?"
        self._redirect(f"{back}msg={quote(msg)}&err={err}")


def main():
    global STORE
    STORE = open_store(reset="--reset" in sys.argv)
    port = 8000
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Matter Intake Pipeline v2 running at http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
