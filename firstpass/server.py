"""HTTP service on port 8080.

The Sprite proxy routes the Sprite's URL here and wakes the Sprite when a
request arrives. The hourly timer and AgentMail call the webhook endpoints.
A webhook is only a *ping*: its payload is never read, the agent just runs a
pass that reads everything through the connectors. A forged ping can at most
cause an extra pass.
"""

from __future__ import annotations

import hmac
import html
import json
import re
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .agent import FirstPass
from .config import RULE_LABELS, RULES
from .report import MARK, rule_calls, title
from .sprite import on_sprite


class Worker:
    """Runs passes in the background and keeps the Sprite awake while it works.

    A Sprite keeps running only while it serves an HTTP request, so during a
    pass the worker holds a request open to its own public URL (``/hold``).
    A webhook is answered only once that hold is in place.
    """

    HOLD_SECONDS = 45
    OVERLAP = 10

    def __init__(self, agent: FirstPass, min_gap: float = 10):
        self.agent = agent
        self.min_gap = min_gap
        self._dirty = threading.Event()
        self.idle = threading.Event()
        self.idle.set()
        self.held = threading.Event()
        self._last = 0.0
        self.find_next = True
        url = (agent.cfg.public_url or "").rstrip("/")
        self._hold_url = url + "/hold" if url and on_sprite() else ""
        threading.Thread(target=self._run, daemon=True).start()

    def poke(self, find: bool = True) -> None:
        self.find_next = self.find_next or find
        self.idle.clear()
        self._dirty.set()

    def wait_until_held(self, timeout: float = 8) -> bool:
        if not self._hold_url:
            return True
        end = time.time() + timeout
        while time.time() < end:
            if self.held.wait(0.1) or self.idle.is_set():
                return True
        return False

    def _one_hold(self) -> None:
        try:
            with urllib.request.urlopen(self._hold_url, timeout=self.HOLD_SECONDS + 20) as r:
                r.read()
        except Exception as e:
            self.agent.log(f"hold failed: {e}")

    def _hold_open(self) -> None:
        while not self.idle.is_set():
            threading.Thread(target=self._one_hold, daemon=True).start()
            self.idle.wait(self.HOLD_SECONDS - self.OVERLAP)

    def _run(self) -> None:
        while True:
            self._dirty.wait()
            self.idle.clear()
            if self._hold_url:
                threading.Thread(target=self._hold_open, daemon=True).start()
            gap = self.min_gap - (time.time() - self._last)
            if gap > 0:
                time.sleep(gap)
            self._dirty.clear()
            find, self.find_next = self.find_next, False
            self._last = time.time()
            try:
                rep = self.agent.sync(find=find)
                self.agent.log(f"pass: {json.dumps(rep)}")
            except Exception as e:
                self.agent.log(f"pass failed: {e}")
            if not self._dirty.is_set():
                self.held.clear()
                self.idle.set()


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>First Pass</title>
<style>
:root{{--link:#1f5fbf;--bg:#f7f6f2;--fg:#1c1b19;--mut:#6d675e;--line:#e3ded4;--card:#fff;--ok:#2f6f3e;--no:#a23b2a;--q:#9a6a00}}
@media (prefers-color-scheme:dark){{:root{{--link:#8ab4ff;--bg:#141412;--fg:#ebe7df;--mut:#9b958b;--line:#2b2925;--card:#1b1a17;--ok:#7cc48b;--no:#f08a76;--q:#e6b54a}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}}
main{{max-width:1040px;margin:0 auto;padding:24px 16px}}
h1{{font-size:22px;margin:0 0 2px}} .sub,.mut{{color:var(--mut)}}
h2{{font-size:13px;margin:28px 0 8px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em}}
.tiles{{display:flex;gap:8px;flex-wrap:wrap}} .tile{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:110px}}
.tile b{{display:block;font-size:24px;font-variant-numeric:tabular-nums}}
table{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
th,td{{padding:8px 10px;border-top:1px solid var(--line);text-align:left;vertical-align:top}} th{{font-size:12px;color:var(--mut);font-weight:600;border-top:0}}
.c{{text-align:center;font-weight:700}} .pass{{color:var(--ok)}} .fail{{color:var(--no)}} .unsure{{color:var(--q)}}
.need{{color:var(--no);font-size:13px}} code{{font-size:12px}}
a{{color:var(--link);text-decoration:none;font-weight:600}} a:hover{{text-decoration:underline}}
</style></head><body><main>
<h1>First Pass</h1><div class="sub">{event} &middot; last pass {last} &middot; {models}</div>
<h2>So far</h2><div class="tiles">{tiles}</div>
{private}
<p class="mut" style="margin-top:24px;font-size:13px">First Pass reads each entry's code but never runs it, never contacts entrants and never ranks.
Every yes or no needs {sure} confidence; anything less is left for a human.</p>
</main></body></html>"""


def _when(iso: str | None) -> str:
    """'30 Nov, 04:31 UTC' from an ISO time."""
    if not iso:
        return "never"
    try:
        from datetime import datetime
        return datetime.fromisoformat(iso).strftime("%d %b, %H:%M UTC").lstrip("0")
    except ValueError:
        return iso[:16]


def render(agent: FirstPass, private: bool) -> str:
    st, cfg = agent.store, agent.cfg
    entries = st.entries()
    done = [e for e in entries if e["status"] == "checked"]
    needs = [e for e in done if e.get("needs_human")]
    chatter = st.count("SELECT COUNT(*) FROM posts WHERE status='chatter'")
    tiles = "".join(f'<div class="tile"><b>{n}</b>{label}</div>' for n, label in (
        (len(done), "entries checked"), (len(needs), "need a human"),
        (len(entries) - len(done), "waiting"), (chatter, "posts set aside")))
    body = ""
    if private:
        rows = []
        for e in done:
            calls = rule_calls(e, cfg.sure)
            cells = "".join(f'<td class="c {calls.get(k, "unsure")}" title="{round(e["rules"].get(k, 0.5) * 100)}%">'
                            f'{MARK[calls.get(k, "unsure")]}</td>' for k in RULES)
            link = agent.box.link(e["box_dossier_id"]) if e.get("box_dossier_id") else "#"
            need = "; ".join(e.get("needs_human") or [])
            rows.append(f'<tr><td><a href="{link}">{html.escape(title(e))}</a><br><span class="mut">'
                        f'{html.escape(e.get("one_liner") or "")}</span>'
                        + (f'<div class="need">For a judge to check: {html.escape(need)}</div>' if need else "")
                        + f"</td>{cells}</tr>")
        heads = "".join(f'<th class="c">{RULE_LABELS[k]}</th>' for k in RULES)
        body += (f"<h2>Entries, in the order found</h2><table><tr><th>Entry</th>{heads}</tr>"
                 + ("".join(rows) or f'<tr><td colspan="{len(RULES) + 1}" class="mut">None yet.</td></tr>') + "</table>")
        ev = []
        for x in st.recent_events(20):
            ev.append(f"<tr><td class='mut'>{x['at'][5:16].replace('T', ' ')}</td><td>{x['kind']}</td>"
                      f"<td><code>{html.escape(x['detail'][:160])}</code></td></tr>")
        body += "<h2>Activity</h2><table>" + "".join(ev) + "</table>"
    provider = {"openrouter": "OpenRouter", "ollama": "Ollama"}.get(cfg.llm_provider, cfg.llm_provider)
    model = (cfg.openrouter_model if cfg.llm_provider == "openrouter" else cfg.ollama_model).split("/")[-1]
    models = "mock models" if cfg.mock else (
        f"summaries by {model} on {provider} · rule calls by " + ("Jev (TypeSafe)" if cfg.decider == "jev"
                                                                  else "an LLM stand-in for Jev"))
    return PAGE.format(event=html.escape(cfg.event_name), last=html.escape(_when(st.get("last_sync"))),
                       models=html.escape(models), tiles=tiles, private=body, sure=f"{round(cfg.sure * 100)}%")


def make_handler(agent: FirstPass, worker: Worker):
    token = agent.cfg.dashboard_token

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            if "/hold" not in str(args[:1]):
                agent.log("http " + re.sub(r"(token=)[^&\s\"]+", r"\g<1>[redacted]", fmt % args))

        def _send(self, code: int, body: str, ctype: str = "text/plain; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authed(self) -> bool:
            q = parse_qs(urlparse(self.path).query).get("token", [""])[0]
            return bool(token) and hmac.compare_digest(q, token)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/healthz":
                return self._send(200, "ok")
            if path == "/hold":
                if not worker.idle.is_set():
                    worker.held.set()
                worker.idle.wait(Worker.HOLD_SECONDS)
                return self._send(200, "idle" if worker.idle.is_set() else "busy")
            if path == "/":
                return self._send(200, render(agent, self._authed()), "text/html; charset=utf-8")
            self._send(404, "not found")

        def do_POST(self):
            path = urlparse(self.path).path
            self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1_000_000))  # ignored
            if path in ("/hook/tick", "/hook/mail") or (path == "/sync" and self._authed()):
                worker.poke(find=path != "/hook/mail")  # mail alone doesn't need a new search
                return self._send(202, "queued" if worker.wait_until_held() else "queued (no hold)")
            if path == "/sync":
                return self._send(403, "forbidden")
            self._send(404, "not found")

    return Handler


def serve(agent: FirstPass) -> None:
    worker = Worker(agent)
    worker.poke(find=False)  # catch up on mail that arrived while asleep
    srv = ThreadingHTTPServer(("0.0.0.0", agent.cfg.port), make_handler(agent, worker))
    agent.log(f"First Pass listening on :{agent.cfg.port}")
    srv.serve_forever()
