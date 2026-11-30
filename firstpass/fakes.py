"""In-memory stand-ins for every service, plus a small fake hackathon.

They follow the real clients' method signatures, so the whole agent runs and
is tested on a laptop with no accounts. The "models" are keyword heuristics:
crude, but enough to drive every branch.
"""

from __future__ import annotations

import io
import itertools
import json
import re
import tarfile

from .net import HTTPError
from . import sources

_ids = itertools.count(1000)


def _nid() -> str:
    return str(next(_ids))


# --------------------------------------------------------------------- Box
class FakeBox:
    def __init__(self):
        self.folders = {"0": {"name": "All Files", "parent": None}}
        self.files: dict[str, dict] = {}

    def ensure_folder(self, parent_id, name):
        for i, f in self.folders.items():
            if f["parent"] == parent_id and f["name"] == name:
                return i
        i = _nid()
        self.folders[i] = {"name": name, "parent": parent_id}
        return i

    def list_folder(self, folder_id):
        return [{"id": i, "type": "folder", "name": f["name"]} for i, f in self.folders.items() if f["parent"] == folder_id] + [
            {"id": i, "type": "file", "name": f["name"]} for i, f in self.files.items() if f["parent"] == folder_id]

    def put(self, parent_id, name, content, file_id=None):
        if file_id is None:
            file_id = next((i for i, f in self.files.items() if f["parent"] == parent_id and f["name"] == name), None)
        if file_id in self.files:
            self.files[file_id]["versions"].append(content)
            return {"id": file_id, "name": name}
        i = _nid()
        self.files[i] = {"name": name, "parent": parent_id, "versions": [content]}
        return {"id": i, "name": name}

    def read(self, file_id) -> str:
        return self.files[file_id]["versions"][-1].decode("utf-8")

    @staticmethod
    def link(file_id):
        return f"https://app.box.com/file/{file_id}"

    def path_of(self, file_id) -> str:
        f = self.files[file_id]
        parts, p = [f["name"]], f["parent"]
        while p and p != "0":
            parts.append(self.folders[p]["name"])
            p = self.folders[p]["parent"]
        return "/".join(reversed(parts))


# ------------------------------------------------------------------ models
CONNECTOR_WORDS = ["Box", "Pinecone", "Ollama", "AgentMail", "Apify", "Tavily", "Jev", "OpenAI"]


class FakeLLM:
    model = "fake"

    def chat(self, messages, *, want_json=False):
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        user = messages[-1]["content"]
        if system.startswith("You write the first-pass notes"):
            return self._summary(user)
        if system.startswith("You help a hackathon judge"):
            return self._answer(user)
        if "typed decisions" in user:
            return "{}"
        return "ok"

    @staticmethod
    def _summary(data):
        readme = data.split("<readme>", 1)[-1]
        posts = data.split("<posts>", 1)[-1].split("</posts>", 1)[0]
        head = re.search(r"(?m)^#\s+(.+)$", readme)
        desc = re.search(r"<repo_description>(.*?)</repo_description>", data, re.S)
        both = (posts + " " + readme).lower()
        claims = []
        for w in CONNECTOR_WORDS:
            if w.lower() in both:
                claims.append({"claim": f"Uses {w}", "kind": "connector", "detail": w})
        if re.search(r"no (api )?keys|zero (api )?keys|keyless", both):
            claims.append({"claim": "No API keys on the Sprite", "kind": "no_keys", "detail": ""})
        if "checkpoint" in both:
            claims.append({"claim": "Uses Sprite checkpoints", "kind": "checkpoints", "detail": ""})
        if re.search(r"every hour|hourly|cron|schedule", both):
            claims.append({"claim": "Runs on a schedule", "kind": "schedule", "detail": ""})
        tags = [t for t, words in {"email": ["email", "inbox"], "documents": ["receipt", "document", "file"],
                                   "coding": ["pr ", "code", "repo"], "security": ["secret", "sandbox"],
                                   "weird": ["ghost", "snore", "uncle"]}.items() if any(w in both for w in words)]
        text = (desc.group(1).strip() if desc and desc.group(1).strip() else posts.strip().split("\n")[-1])[:90]
        return json.dumps({
            "name": head.group(1).strip() if head else None,
            "one_liner": text, "summary": f"{text}. It runs on a Sprite.", "tags": tags[:3], "claims": claims,
        })

    @staticmethod
    def _answer(user):
        q = user.rsplit("QUESTION:", 1)[-1].lower()
        words = [w for w in re.findall(r"[a-z]{4,}", q) if w not in {"which", "entries", "entry", "with", "that", "use", "uses", "using", "both", "them", "they", "together", "what", "does"}]
        table = user.split("CLOSEST MATCHES:", 1)[0]
        ids = []
        for line in table.splitlines():
            m = re.match(r"#(\d+) ", line)
            if m and words and all(w in line.lower() for w in words):
                ids.append(int(m.group(1)))
        if "win" in q or "best" in q:
            return json.dumps({"answer": "That's the judges' call. Here are the facts instead.", "entry_ids": ids})
        return json.dumps({"answer": f"{len(ids)} entries match.",
                           "entries": [{"id": i, "why": "matches: " + ", ".join(words)} for i in ids]})


class FakeJev:
    """Reads the same evidence Jev gets and turns it into probabilities."""

    def decide(self, state, questions):
        out = {}
        checks = {c["label"]: c["result"] for c in state.get("code_checks", [])} if isinstance(state, dict) else {}
        text = json.dumps(state).lower()
        for key, q in questions.items():
            out[key] = {"type": "noul", "noul": round(self._p(key, state, checks, text), 3)}
        return out

    @staticmethod
    def _p(key, state, checks, text):
        g = checks.get("Calls the Sprites connector gateway")
        s = checks.get("Sprite-specific code")
        if key == "runs_on_sprite":
            return {2: 0.96, 1: 0.6, 0: 0.12}[(g == "pass") + (s == "pass")] if g else 0.5
        if key == "uses_connector":
            return 0.95 if g == "pass" else (0.5 if g is None else 0.15)
        if key == "built_this_week":
            if checks.get("Code is public") != "pass":
                return 0.5
            if checks.get("Repo created this week") == "fail":
                return 0.08
            if checks.get("No commits before the event") == "fail" or checks.get("Not a fork") == "fail":
                return 0.3
            return 0.94
        if key == "acts_on_its_own":
            return 0.9 if isinstance(state.get("triggers_in_code"), dict) else (0.5 if g is None else 0.35)
        trig = state.get("triggers_in_code") if isinstance(state.get("triggers_in_code"), dict) else {}
        if key == "on_sprite":
            return {2: 0.96, 1: 0.6, 0: 0.12}[(g == "pass") + (s == "pass")] if g else 0.5
        if key == "elsewhere":
            return 0.05 if s == "pass" else (0.5 if s is None else 0.3)
        if key in ("gateway_call", "gateway_core"):
            return 0.95 if g == "pass" else (0.5 if g is None else 0.15)
        hints = bool(state.get("schedule_hints_in_code"))
        if key in ("schedule", "webhook", "loop"):
            hit = trig.get(key) or (key == "schedule" and (trig.get("service") or hints))
            return 0.9 if hit else (0.5 if g is None else 0.2)
        if key == "real_work":
            return 0.9 if trig or hints else (0.5 if g is None else 0.4)
        if key == "weird":
            return 0.85 if re.search(r"ghost|snore|uncle|haunt", text) else 0.12
        if key.startswith("post_"):
            n = int(key.split("_")[1])
            post = next(p for p in state["posts"] if p["n"] == n)["text"].lower()
            if re.search(r"can'?t wait|excited for|anyone (else )?(doing|joining)|who'?s in", post):
                return 0.08
            if re.search(r"\b(built|made|shipping|my entry|demo|introducing|meet)\b", post):
                return 0.92
            return 0.5
        return 0.5


# ---------------------------------------------------------------- Pinecone
class FakePinecone:
    def __init__(self):
        self.index_base = "fake://index"
        self.records: dict[str, dict] = {}

    def describe(self, name):
        return {"host": "fake-host"}

    def upsert(self, namespace, records):
        for r in records:
            self.records[r["_id"]] = dict(r)

    def search(self, namespace, text, top_k=6, filter=None):
        words = set(re.findall(r"[a-z]{4,}", text.lower()))
        scored = []
        for r in self.records.values():
            rw = set(re.findall(r"[a-z]{4,}", r["chunk_text"].lower()))
            if words and rw:
                scored.append((len(words & rw) / len(words | rw) ** 0.5 / len(words) ** 0.5, r))
        scored.sort(key=lambda x: -x[0])
        return [{"_id": r["_id"], "_score": s, "fields": r} for s, r in scored[:top_k]]


# --------------------------------------------------------------- AgentMail
class FakeAgentMail:
    def __init__(self, inbox="firstpass@agentmail.to"):
        self.inbox = inbox
        self.messages: list[dict] = []
        self.outbox: list[dict] = []
        self._clock = itertools.count(1)

    def _ts(self):
        return f"2026-11-28T09:{next(self._clock):02d}:00Z"

    def deliver(self, sender, subject, text, thread_id=None, auth="pass"):
        mid = f"<m{_nid()}@example.com>"
        msg = {"message_id": mid, "thread_id": thread_id or f"t{_nid()}", "from": sender, "to": [self.inbox],
               "subject": subject, "text": text, "labels": ["received"], "timestamp": self._ts(),
               "authentication_results": {"dmarc": auth, "dkim": auth, "dkim_domain": sender.rsplit("@", 1)[-1]}}
        self.messages.append(msg)
        return msg

    def list_messages(self, limit=50, include_spam=False):
        return [dict(m) for m in self.messages[-limit:]]

    def get_message(self, message_id, thread_id=None):
        return next(dict(m) for m in self.messages if m["message_id"] == message_id)

    def _out(self, to, subject, text, html=None, thread_id=None):
        mid = f"<s{_nid()}@agentmail.to>"
        msg = {"message_id": mid, "thread_id": thread_id or f"t{_nid()}", "from": self.inbox, "to": [to],
               "subject": subject, "text": text, "html": html, "labels": ["sent", "firstpass-sent"],
               "timestamp": self._ts()}
        self.messages.append(msg)
        self.outbox.append(msg)
        return {"message_id": mid}

    def send(self, to, subject, text, html=None, headers=None):
        return self._out(to, subject, text, html)

    def reply(self, msg, text, html=None):
        s = msg.get("subject") or "your note to First Pass"
        return self._out(msg["from"], s if s.lower().startswith("re:") else "Re: " + s, text, html, msg["thread_id"])

    def create_webhook(self, url):
        return {"url": url}


# ------------------------------------------------------- GitHub and Apify
def make_tarball(prefix: str, files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"{prefix}/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeGitHub:
    def __init__(self, repos: dict[str, dict]):
        self.repos = {k.lower(): v for k, v in repos.items()}
        self.calls: list[str] = []

    def _r(self, full):
        r = self.repos.get(full.lower())
        if not r:
            raise HTTPError(404, '{"message":"Not Found"}', f"https://api.github.com/repos/{full}")
        return r

    def repo(self, full):
        self.calls.append(f"repo {full}")
        r = self._r(full)
        return {"full_name": r["full_name"], "html_url": f"https://github.com/{r['full_name']}", "private": False,
                "fork": r.get("fork", False), "parent": {"full_name": r["parent"]} if r.get("parent") else None,
                "created_at": r["created_at"], "pushed_at": r["pushed_at"], "default_branch": "main",
                "stargazers_count": 3, "description": r.get("description", ""), "homepage": r.get("homepage", ""),
                "license": {"spdx_id": "MIT"}, "size": 40, "owner": {"login": r["full_name"].split("/")[0]}}

    def commits(self, full, *, since=None, until=None, per_page=100):
        dates = sorted(self._r(full)["commits"], reverse=True)
        if since:
            dates = [d for d in dates if d >= since]
        if until:
            dates = [d for d in dates if d < until]
        return [{"commit": {"author": {"date": d, "name": "dev"}}, "author": {"login": full.split("/")[0]}}
                for d in dates[:per_page]]

    def search_repos(self, query, pages=4):
        self.searches = getattr(self, "searches", []) + [query]
        return [self.repo(k) for k, r in self.repos.items() if r.get("searchable")]

    def tarball(self, full, ref, max_bytes):
        r = self._r(full)
        return make_tarball(f"{r['full_name'].split('/')[1]}-abc123", r["files"])


class FakeApify:
    def __init__(self, items):
        self.items = items
        self.runs = 0

    def search(self, queries, max_items, max_usd):
        self.runs += 1
        return list(self.items)


class FakeExa:
    """Exa-shaped results built from the sample tweets (Exa has no retweet flag, so RTs keep their 'RT @')."""

    def __init__(self, tweets):
        self.results = [{"id": t["url"], "url": t["url"], "title": t["text"][:80],
                         "text": ("RT @someone: " if t.get("isRetweet") else "") + t["text"],
                         "author": t["author"]["userName"], "publishedDate": sources._iso(t.get("createdAt"))}
                        for t in tweets if t.get("url")]
        self.queries = []

    def search(self, query, since, num=25):
        self.queries.append(query)
        return list(self.results)  # every query returns the same posts; find() de-duplicates


def fake_probe(url):
    up = "cronbox" in url
    return {"url": url, "status": 200 if up else None, "ok": up, "seconds": 0.4, "title": "Cronbox" if up else None,
            **({} if up else {"note": "no answer (URLError)"})}


def make_all(cfg):
    from . import samples

    return {"box": FakeBox(), "llm": FakeLLM(), "jev": FakeJev(), "pinecone": FakePinecone(),
            "mail": FakeAgentMail(), "github": FakeGitHub(samples.REPOS), "apify": FakeApify(samples.TWEETS), "exa": FakeExa(samples.TWEETS),
            "bluesky": None,
            "forum": lambda q, since: [sources.from_forum_topic(samples.FORUM, t) for t in samples.FORUM_TOPICS],
            "unshorten": lambda u: samples.SHORT.get(u, u), "probe": fake_probe}
