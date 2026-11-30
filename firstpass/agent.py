"""The loop: find posts -> group into entries -> read the code -> check -> write the dossier.

One ``sync`` does a whole pass. An outside timer pings the Sprite hourly, and
an email from a judge wakes it too; between passes the Sprite sleeps.
"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

from . import brain, checks, net, query, report, sources, sprite
from .clients import (AgentMailClient, ApifyClient, BlockedByGateway, BoxClient, ExaClient, FallbackDecider, GitHubClient,
                      JevClient,
                      LLMDecider, OllamaClient, OpenAICompatClient, PineconeVectorClient)
from . import config
from .config import RULE_LABELS, Config
from .net import HTTPError
from .repocheck import inspect_repo
from .store import Store, now

MAX_ATTEMPTS = 3


def default_log(msg: str) -> None:
    print(msg, flush=True)


def _authentic(msg: dict, sender: str) -> bool:
    auth = msg.get("authentication_results") or {}
    if str(auth.get("dmarc", "")).lower() == "pass":
        return True
    return (str(auth.get("dkim", "")).lower() == "pass"
            and str(auth.get("dkim_domain", "")).lower() == sender.rsplit("@", 1)[-1])


def _slug(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t#]+', " ", s or "")
    return re.sub(r"\s+", " ", s).strip()[:60] or "entry"


def _hours_since(iso: str | None) -> float:
    if not iso:
        return 1e9
    try:
        then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return 1e9
    return (datetime.now(timezone.utc) - then).total_seconds() / 3600

SOCIAL = ("x", "bluesky", "forum")
# A wide-search repo between this and the entry threshold goes to a judge ("is this an entry?")
# instead of being set aside. Below it, it's set aside (a judge can still forward it).
WIDE_FLOOR = 0.2  # posts Jev sorts into entries and chatter


class FirstPass:
    def __init__(self, cfg: Config, store: Store, *, box, llm, jev, pinecone, mail, github, apify=None, exa=None,
                 bluesky=None, forum=None, unshorten=net.safe_unshorten, probe=net.safe_probe, log=None):
        self.cfg = cfg
        config.apply_event(cfg.event_rules)  # this event's rulebook, everywhere
        self.store = store
        self.box = box
        self.llm = llm
        self.jev = jev
        self.pinecone = pinecone
        self.mail = mail
        self.github = github
        self.apify = apify if cfg.x_source == "apify" else None
        self.exa = exa if cfg.x_source == "exa" else None
        self.bluesky = bluesky
        self.forum = forum
        self.unshorten = unshorten
        self.probe = probe
        self.log = log or default_log
        self.decider_name = "Jev" if cfg.mock or cfg.decider == "jev" else "an LLM stand-in for Jev"
        self._lock = threading.Lock()

    # ------------------------------------------------------------ wiring
    @classmethod
    def from_config(cls, cfg: Config, log=None) -> "FirstPass":
        log = log or default_log
        store = Store(cfg.db_path)
        if cfg.mock:
            from . import fakes

            return cls(cfg, store, log=log, **fakes.make_all(cfg))
        if cfg.llm_provider == "openrouter":
            llm = OpenAICompatClient(cfg.openrouter_url, cfg.openrouter_model, cfg.openrouter_key,
                                     {"X-Title": "First Pass"})
        else:
            llm = OllamaClient(cfg.ollama_url, cfg.ollama_model, cfg.ollama_key)
        if cfg.decider == "llm":
            jev = LLMDecider(llm)
        else:
            backup = None
            if cfg.jev_backup == "openrouter" and cfg.openrouter_url:
                base = re.sub(r"/v1/?$", "", cfg.openrouter_url.rstrip("/"))
                backup = JevClient(base, cfg.jev_backup_model, cfg.openrouter_key)

            def fell_back(why):
                log(why)
                store.event("jev_backup", {"why": why[:300]})

            jev = FallbackDecider(JevClient(cfg.jev_url, cfg.jev_model, cfg.jev_key), backup, on_fallback=fell_back)
        log(f"models: writing with {cfg.llm_provider}, deciding with {cfg.decider}"
            + (f" (TypeSafe, backup: {cfg.jev_backup or 'none'})" if cfg.decider == "jev" else ""))
        return cls(
            cfg, store,
            box=BoxClient(cfg.box_url, cfg.box_key, cfg.box_upload_url),
            llm=llm, jev=jev,
            pinecone=PineconeVectorClient(cfg.pinecone_url, cfg.pinecone_index_url, cfg.pinecone_key),
            mail=AgentMailClient(cfg.agentmail_url, cfg.agentmail_inbox, cfg.agentmail_key) if cfg.agentmail_inbox else None,
            github=GitHubClient(cfg.github_url, cfg.github_key),
            apify=ApifyClient(cfg.apify_url, cfg.apify_actor, cfg.apify_key) if cfg.apify_actor else None,
            exa=ExaClient(cfg.exa_url, cfg.exa_key),
            bluesky=sources.bluesky_search if cfg.bluesky_query else None,
            forum=(lambda q, since: sources.forum_search(cfg.forum_url, q, since)) if cfg.forum_query else None,
            log=log,
        )

    # ------------------------------------------------------------- setup
    def setup(self) -> dict:
        out = {}
        root = self.box.ensure_folder(self.cfg.box_root_folder, "First Pass")
        event = self.box.ensure_folder(root, _slug(self.cfg.event_name))
        entries = self.box.ensure_folder(event, "Entries")
        self.store.set("box_event", event)
        self.store.set("box_entries", entries)
        out["box"] = {"event_folder": event, "entries_folder": entries}
        if not self.pinecone.index_base:
            base = f"{self.cfg.pinecone_url.rstrip('/')}/indexes/{self.cfg.pinecone_index}"
            if "/gateway/" not in self.cfg.pinecone_url:
                base = "https://" + self.pinecone.describe(self.cfg.pinecone_index)["host"]
            self.cfg.save(pinecone_index_url=base)
            self.pinecone.index_base = base
            out["pinecone_index_url"] = base
        if self.cfg.public_url and self.mail:
            try:
                self.mail.create_webhook(self.cfg.public_url.rstrip("/") + "/hook/mail")
                out["mail_webhook"] = True
            except (HTTPError, BlockedByGateway) as e:
                out["mail_webhook"] = f"not registered ({str(e)[:100]}); add it in the AgentMail console"
        self.log(f"setup: {json.dumps(out)}")
        return out

    # -------------------------------------------------------------- sync
    def sync(self, find: bool = True) -> dict:
        rep = {"posts": 0, "chatter": 0, "entries_new": 0, "checked": [], "errors": [], "emails": 0}
        with self._lock, sprite.stay_awake("firstpass-sync"):
            if find:
                self.find(rep)
            self.scan_mail(rep)
            self.check_due(rep)
            if rep["checked"] or rep["entries_new"]:
                self.write_index()
            self.maybe_digest()
            self.store.set("last_sync", now())
        return rep

    # ------------------------------------------------------------- find
    def _gather(self) -> list[dict]:
        found: list[dict] = []
        cfg = self.cfg
        if (self.apify or self.exa) and _hours_since(self.store.get("x_at")) >= 0.8:
            name = "Exa" if self.exa else "Apify"
            try:
                if self.exa:
                    items = [i for q in cfg.exa_queries.split("|") if q.strip()
                             for i in self.exa.search(q.strip(), cfg.event_start, cfg.exa_max_results)]
                    posts = [sources.from_exa(i, cfg.event_start, self.unshorten) for i in items]
                else:
                    items = self.apify.search(cfg.queries(), cfg.apify_max_items, cfg.apify_max_usd)
                    posts = [sources.from_apify(i, self.unshorten) for i in items]
                self.store.set("x_at", now())
                posts = [p for p in posts if p]
                self.log(f"X via {name}: {len(items)} results, {len(posts)} posts")
                found += posts
            except Exception as e:
                self.log(f"X via {name} failed: {str(e)[:200]}")
                self.store.event("source_error", {"source": name.lower(), "error": str(e)[:200]})
        if cfg.github_query:
            try:
                for q in cfg.github_query.split("|"):
                    if q.strip():
                        repos = self.github.search_repos(q.strip().format(start=cfg.event_start))
                        found += [sources.from_github_repo(r) for r in repos]
            except Exception as e:
                self.log(f"GitHub search failed: {str(e)[:200]}")
        if cfg.github_wide_query:
            named = {p["url"] for p in found}
            try:
                for q in cfg.github_wide_query.split("|"):
                    if q.strip():
                        for r in self.github.search_repos(q.strip().format(start=cfg.event_start), pages=2):
                            p = sources.from_github_repo(r)
                            if p["url"] not in named:
                                p["needs_sorting"] = True  # Jev decides whether it's an entry
                                found.append(p)
                                named.add(p["url"])
            except Exception as e:
                self.log(f"GitHub wide search failed: {str(e)[:200]}")
        if self.forum:
            try:
                posts = self.forum(cfg.forum_query, cfg.event_start)
                for p in posts:
                    p["links"] = sources.expand(p["links"], self.unshorten)
                self.log(f"Fly forum: {len(posts)} topics")
                found += posts
            except Exception as e:
                self.log(f"Fly forum search failed: {str(e)[:200]}")
                self.store.event("source_error", {"source": "forum", "error": str(e)[:200]})
        if self.bluesky:
            try:
                found += self.bluesky(cfg.bluesky_query, cfg.event_start)
            except Exception as e:
                if not self.store.get("bluesky_warned"):
                    self.log(f"Bluesky search unavailable: {str(e)[:120]}")
                    self.store.set("bluesky_warned", now())
        return found

    def find(self, rep: dict) -> None:
        fresh, seen = [], set()
        for p in self._gather():
            if p["url"] in seen or self.store.post(p["url"]):
                continue
            seen.add(p["url"])
            if re.sub(r"^(bsky|forum):", "", p.get("author", "")) in self.cfg.ignored:
                continue
            if p["source"] in SOCIAL and not sources.mentions_event(p, self.cfg.event_tag, self.cfg.forum_query or self.cfg.bluesky_query):
                continue
            fresh.append(p)
        social = [p for p in fresh if p["source"] in SOCIAL]
        probs = {}
        for i in range(0, len(social), 12):  # one Jev call per batch of posts
            batch = social[i : i + 12]
            try:
                for p, pr in zip(batch, brain.which_are_entries(self.jev, batch, self.cfg.event_name)):
                    probs[p["url"]] = pr
            except Exception as e:  # leave the batch unstored, so the next pass tries it again
                self.log(f"sorting posts failed, will retry next pass: {str(e)[:200]}")
                rep["errors"].append(f"sorting posts: {str(e)[:120]}")
                skip = {p["url"] for p in batch}
                fresh = [p for p in fresh if p["url"] not in skip]
        wide = [p for p in fresh if p.get("needs_sorting")]
        for i in range(0, len(wide), 8):  # one Jev call per batch of repos
            batch = wide[i : i + 8]
            try:
                info = [{"full_name": p.get("full_name"), "description": p.get("text"), "created_at": p.get("created_at"),
                         "readme": self.github.readme(p["full_name"]) if hasattr(self.github, "readme") else ""}
                        for p in batch]
                ask = []
                for p, inf in zip(batch, info):
                    parent = self._parent_entry(p, (inf["description"] or "") + " " + inf["readme"])
                    if parent:  # made by an entry we know: evidence for that entry, not a new one
                        p["parent_id"] = parent["id"]
                        probs[p["url"]] = 1.0
                    elif p.get("size_kb") == 0:  # a README and nothing else: nothing to check
                        probs[p["url"]] = 0.0
                    else:
                        ask.append((p, inf))
                for (p, _), pr in zip(ask, brain.which_repos_are_entries(self.jev, [x for _, x in ask], self.cfg.event_name)):
                    probs[p["url"]] = pr
            except Exception as e:
                self.log(f"sorting repos failed, will retry next pass: {str(e)[:200]}")
                skip = {p["url"] for p in batch}
                fresh = [p for p in fresh if p["url"] not in skip]
        if wide:
            self.log(f"wide GitHub search: {len(wide)} new repos, "
                     f"{sum(1 for p in wide if probs.get(p['url'], 0) >= self.cfg.entry_threshold)} look like entries")
        for p in fresh:
            pr = probs.get(p["url"], 0.75)  # a repo that names the event is very likely an entry
            rep["posts"] += 1
            if p.get("parent_id"):
                self.store.add_post(p, pr, "entry", p["parent_id"])
                continue
            if pr < (WIDE_FLOOR if p.get("needs_sorting") else self.cfg.entry_threshold):
                self.store.add_post(p, pr, "chatter", None)
                rep["chatter"] += 1
                continue
            before = len(self.store.entries())
            self.attach(p, pr)
            rep["entries_new"] += len(self.store.entries()) - before

    def attach(self, post: dict, p_entry: float | None = None) -> int:
        """File a post under its entry: by repo if it links one, else by author."""
        text = " ".join([post["url"], *post.get("links", [])]) + " " + (post.get("text") or "")
        repos = sources.repos_in(text)
        author = post.get("author") or ""
        akey = f"author:{author}" if author else f"post:{post['url']}"
        e = None
        if repos:
            repo = repos[0]
            e = self.store.entry_by_key(f"gh:{repo}")
            if not e:
                stub = self.store.entry_by_key(akey)
                if stub and not stub.get("repo"):
                    self.store.update_entry(stub["id"], key=f"gh:{repo}", repo=repo, status="new")
                    e = self.store.entry(stub["id"])
                else:
                    e = self.store.entry(self.store.add_entry(f"gh:{repo}", repo, author))
                    self.log(f"new entry #{e['id']}: github.com/{repo}")
        else:
            e = self.store.entry_by_key(akey) or next(
                (x for x in self.store.entries() if author and x.get("author") == author), None)
            if not e:
                e = self.store.entry(self.store.add_entry(akey, None, author))
                self.log(f"new entry #{e['id']}: post by @{author}, no code link yet")
        self.store.add_post(post, p_entry, "entry", e["id"])
        self.store.claim_post(post["url"], e["id"], p_entry)  # if it was set aside before
        for u in post.get("links") or []:  # the repo's own post, if a search had set it aside
            if u.rstrip("/").lower().endswith(f"github.com/{e.get('repo') or ''}") and e.get("repo"):
                for r in self.store._q("SELECT url FROM posts WHERE lower(url)=?", (u.rstrip("/").lower(),)):
                    self.store.claim_post(r["url"], e["id"], p_entry)
        if e["status"] != "new":
            self.store.update_entry(e["id"], status="new")  # re-check with the new post
        return e["id"]

    # ------------------------------------------------------------ checks
    def check_due(self, rep: dict) -> None:
        due = []
        for e in self.store.entries():
            if e["status"] == "new" or (e["status"] == "error" and e["attempts"] < MAX_ATTEMPTS):
                due.append(e)
            elif e["status"] == "checked" and e.get("repo") and _hours_since(e.get("checked_at")) >= self.cfg.recheck_hours:
                try:  # cheap: only re-read the code when the repo has new pushes
                    pushed = self.github.repo(e["repo"]).get("pushed_at")
                except Exception:
                    continue
                if pushed and pushed != e.get("pushed_at"):
                    due.append(e)
                else:
                    self.store.update_entry(e["id"], checked_at=now())
        def one(e):
            try:
                self.check(e["id"])
                rep["checked"].append(e["id"])
            except Exception as ex:
                self.store.update_entry(e["id"], status="error", attempts=e["attempts"] + 1, error=str(ex)[:300])
                self.store.event("error", {"entry": e["id"], "error": str(ex)[:300]})
                rep["errors"].append(f"#{e['id']}: {str(ex)[:120]}")
                self.log(f"check #{e['id']} failed: {ex}")

        batch = due[: self.cfg.max_new_per_sync]
        workers = max(1, min(int(self.cfg.check_workers or 1), len(batch) or 1))
        if workers == 1:
            for e in batch:
                one(e)
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="check") as pool:
                list(pool.map(one, batch))
            rep["checked"].sort()

    def _probes(self, e: dict, posts: list[dict], facts: dict | None) -> list[dict]:
        if e.get("probes") and _hours_since(e.get("probed_at")) < 12:
            return e["probes"]
        urls: list[str] = []
        for p in posts:
            urls += sources.sprite_urls_in(" ".join(p.get("links", [])) + " " + (p.get("text") or ""))
        if facts:
            urls += sources.sprite_urls_in(facts.get("homepage") or "")
            urls += ((facts.get("code") or {}).get("sprite_urls") or [])
        urls = list(dict.fromkeys(urls))[:2]
        probes = [self.probe(u) for u in urls]
        self.store.update_entry(e["id"], probes=probes, probed_at=now())
        return probes

    def check(self, entry_id: int) -> dict:
        e = self.store.entry(entry_id)
        posts = self.store.posts_for(entry_id)
        self.log(f"checking #{entry_id} {e.get('repo') or e.get('author')}")
        facts = inspect_repo(self.github, e["repo"], self.cfg.event_start, self.cfg.max_repo_mb * 1_000_000,
                             self.cfg.event_hint_regex, self.cfg.event_file_regex) \
            if e.get("repo") else None
        probes = self._probes(e, posts, facts)
        found = checks.code_checks(facts, posts, probes, self.cfg.event_start, self.cfg.event_tag)
        if not self.cfg.platform_checks:  # Sprites-specific checks mean nothing for another event
            found = [c for c in found if c["id"] not in ("gateway", "sprite", "connectors", "live", "post")]
        summary = brain.summarise(self.llm, posts, facts)
        claims = checks.verify_claims(summary["claims"], facts)
        rules = brain.judge_rules(self.jev, facts, found, claims, posts, summary, self.cfg.event_about)
        weird = rules.pop("weird", None)
        parts = rules.pop("parts", {})
        needs = self._needs_human(e, facts, found, rules, claims, parts)
        name = summary["name"] or (facts or {}).get("repo", "").split("/")[-1] or e.get("author")
        kept = {}
        if facts:  # keep the facts, minus the bulky README and file list
            kept = {k: v for k, v in facts.items() if k != "code"}
            if facts.get("code"):
                kept["code"] = {k: v for k, v in facts["code"].items() if k not in ("file_list", "readme")}
        kept["rule_parts"] = parts  # Jev's answers to the small questions behind each rule
        self.store.update_entry(
            entry_id, name=name, one_liner=summary["one_liner"], summary=summary["summary"], tags=summary["tags"],
            rules=rules, weird=weird, checks=found, claims=claims, needs_human=needs, facts=kept,
            pushed_at=(facts or {}).get("pushed_at"), checked_at=now(), status="checked", error=None,
        )
        self.store.update_entry(entry_id, similar=self._similar(self.store.entry(entry_id)))
        self._write_dossier(self.store.entry(entry_id), posts)
        self.store.event("checked", {"entry": entry_id, "name": name, "needs": needs, "decided_by": getattr(self.jev, "last", ""),
                                     "rules": {k: round(v, 2) for k, v in rules.items()}})
        return self.store.entry(entry_id)

    def _parent_entry(self, post: dict, text: str) -> dict | None:
        """A known entry whose repo this repo links to, when this one is the smaller of the two: an app
        or output another entry generated. Links often go both ways (a project and the repo it writes
        receipts to), so size decides which is the project."""
        own = (post.get("full_name") or "").lower()
        own_kb = post.get("size_kb")
        for r in sources.repos_in(text):
            if r == own:
                continue
            e = self.store.entry_by_key(f"gh:{r}")
            if not e:
                continue
            parent_kb = ((e.get("facts") or {}).get("size_kb"))
            if parent_kb is None and hasattr(self.github, "repo"):
                try:
                    parent_kb = self.github.repo(r).get("size")
                except Exception:
                    parent_kb = None
            if own_kb is not None and parent_kb is not None and own_kb < parent_kb:
                return e
        return None

    def _needs_human(self, e, facts, found, rules, claims, parts=None) -> list[str]:
        out = []
        posts = self.store.posts_for(e["id"]) if e.get("id") else []
        sure_posts = [p for p in posts if p.get("p_entry") is None or p["p_entry"] >= self.cfg.entry_threshold]
        if posts and not sure_posts:
            p = max(x["p_entry"] for x in posts)
            out.append(f"Is this a {self.cfg.event_name} entry? ({round(p * 100)}%): found by a wider search, "
                       "it never names the event")
        if not e.get("repo"):
            out.append("no code link found yet, so the rules can't be checked")
        else:
            for k, p in rules.items():
                call = brain.band(p, self.cfg.sure)
                if call in ("unsure", "fail"):
                    out.append(brain.plain_reason(k, RULE_LABELS[k], p, call, parts))
        failed = {c["id"] for c in found if c["result"] == "fail"}
        if "secrets" in failed:
            out.append("possible secret committed to the repo")
        if "injection" in failed:
            out.append("text in the repo tries to instruct an AI reviewer")
        bad = [c["claim"] for c in claims if c["verdict"] == "contradicted"]
        if bad:
            out.append(f"claim contradicted by the code: \"{bad[0][:60]}\"")
        return out

    def _similar(self, e: dict) -> list[dict]:
        text = " ".join(filter(None, [e.get("name"), e.get("one_liner"), e.get("summary"), " ".join(e.get("tags") or [])]))
        if not text.strip():
            return []
        ns = self.cfg.pinecone_namespace
        self.pinecone.upsert(ns, [{"_id": f"entry-{e['id']}", "chunk_text": text[:2000], "entry_id": e["id"],
                                   "name": e.get("name") or ""}])
        out = []
        for h in self.pinecone.search(ns, text, top_k=5):
            other = int(h["fields"].get("entry_id") or 0)
            score = float(h.get("_score") or 0)
            if other and other != e["id"] and score >= 0.80:
                out.append({"id": other, "name": h["fields"].get("name") or f"entry {other}", "score": round(score, 2)})
        return out[:3]

    # --------------------------------------------------------------- Box
    def _entries_folder(self) -> str:
        f = self.store.get("box_entries")
        if not f:
            self.setup()
            f = self.store.get("box_entries")
        return f

    def _write_dossier(self, e: dict, posts: list[dict]) -> None:
        folder = e.get("box_folder_id") or self.box.ensure_folder(
            self._entries_folder(), f"{e['id']:03d} {_slug(e.get('name') or e.get('repo') or e.get('author'))}")
        who = getattr(self.jev, "last", "")
        md = report.dossier(e, posts, self.cfg.sure, self.decider_name + (f" (via {who})" if who else "")).encode("utf-8")
        d = self.box.put(folder, "dossier.md", md, e.get("box_dossier_id"))
        data = {k: e.get(k) for k in ("id", "name", "repo", "author", "rules", "weird", "checks", "claims",
                                      "needs_human", "tags", "similar", "probes", "facts", "checked_at")}
        data["posts"] = [{k: p.get(k) for k in ("url", "source", "author", "created_at", "p_entry")} for p in posts]
        c = self.box.put(folder, "checks.json", json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"),
                         e.get("box_checks_id"))
        self.store.update_entry(e["id"], box_folder_id=folder, box_dossier_id=d["id"], box_checks_id=c["id"])

    def write_index(self) -> None:
        event = self.store.get("box_event") or (self.setup() and self.store.get("box_event"))
        md = report.index(self.store.entries(), self.cfg.event_name, self.cfg.sure, self.box.link)
        f = self.box.put(event, "INDEX.md", md.encode("utf-8"), self.store.get("box_index_id"))
        self.store.set("box_index_id", f["id"])

    # -------------------------------------------------------------- mail
    def _send(self, to: str, subject: str, text: str, html: str) -> None:
        if to.lower() not in self.cfg.owners:  # First Pass only ever writes to its judges
            raise PermissionError(f"refusing to email {to}")
        self.mail.send(to, subject, text, html)

    def scan_mail(self, rep: dict) -> None:
        if not self.mail:
            return
        for m in sorted(self.mail.list_messages(50, include_spam=True), key=lambda m: m.get("timestamp", "")):
            mid = m["message_id"]
            if self.store.seen(mid):
                continue
            self.store.mark_seen(mid)
            labels = set(m.get("labels") or [])
            sender = parseaddr(m.get("from") or "")[1].lower()
            if labels & {"sent", "firstpass-sent"}:
                continue
            if sender not in self.cfg.owners or not _authentic(m, sender):
                self.store.event("ignored_mail", {"from": sender, "subject": (m.get("subject") or "")[:80]})
                continue
            rep["emails"] += 1
            try:
                self.handle_mail(self.mail.get_message(mid, m.get("thread_id")))
            except Exception as e:
                self.store.event("error", {"email": m.get("subject"), "error": str(e)[:300]})
                self.log(f"email failed: {e}")

    @staticmethod
    def _body(msg: dict) -> str:
        text = msg.get("extracted_text") or msg.get("text") or re.sub(r"<[^>]+>", " ", msg.get("html") or "")
        lines = []
        for line in text.splitlines():
            if line.startswith(">") or re.match(r"^On .+wrote:\s*$", line):
                break
            lines.append(line)
        return "\n".join(lines).strip() or (msg.get("subject") or "")

    def handle_mail(self, msg: dict) -> None:
        body = self._body(msg)
        sender = parseaddr(msg.get("from") or "")[1].lower()
        posts = sources.from_email(body, sender, msg.get("timestamp"))
        if posts:
            ids = []
            had = {e["id"] for e in self.store.entries("checked")}
            for p in posts[:5]:
                if self.store.post(p["url"]):
                    old = self.store.post(p["url"])
                    if old.get("entry_id"):
                        ids.append(old["entry_id"])
                        continue
                ids.append(self.attach(p, 1.0))
            for i in dict.fromkeys(ids):
                if self.store.entry(i)["status"] != "checked":
                    self.check(i)
            self.write_index()
            self.mail.reply(msg, *report.added([self.store.entry(i) for i in dict.fromkeys(ids)], self.box.link,
                                               known={i for i in ids if i in had}))
            return
        result = self.answer(body)
        self.mail.reply(msg, *report.answer(result["answer"], result["entries"], self.box.link, result["why"], result["total"]))

    def answer(self, question: str) -> dict:
        done = self.store.entries("checked")
        lines = []
        for e in done:
            calls = report.rule_calls(e, self.cfg.sure)
            via, named = report.connectors(e)
            conn = f"with the gateway ({len(via)}): {', '.join(via) or 'none'}; only named in code: {', '.join(named) or 'none'}"
            lines.append(
                f"#{e['id']} {e.get('name')} | {e.get('one_liner')} | tags: {','.join(e.get('tags') or [])} | "
                f"connectors {conn} | " + ", ".join(f"{RULE_LABELS[k]}: {report.WORD[v]}" for k, v in calls.items())
                + f" | weird: {round((e.get('weird') or 0) * 100)}% | needs human: {'; '.join(e.get('needs_human') or []) or 'no'}"
                + f" | repo: {e.get('repo') or 'none'}")
        hits = []
        try:
            hits = self.pinecone.search(self.cfg.pinecone_namespace, question, top_k=5)
        except Exception as ex:
            self.log(f"search failed: {ex}")
        res = brain.answer(self.llm, question, "\n".join(lines) or "(no entries checked yet)", hits)
        why = res.get("why") or {}
        found = None
        if res.get("filter"):  # a filter on the records: First Pass builds the whole list itself
            try:
                found, why = query.select(done, res["filter"], self.cfg.sure)
            except query.BadFilter as ex:
                self.log(f"bad filter from the model, using its list instead: {ex}")
        if found is None:
            found = [x for x in (self.store.entry(i) for i in res["entry_ids"]) if x]
        text = res["answer"]
        if res.get("filter") and not found:
            text += "\n\nNo entry matches that in First Pass's records."
        self.store.event("answered", {"question": question[:200], "filter": res.get("filter"),
                                      "entries": [e["id"] for e in found]})
        return {"answer": text, "entries": found[:60], "why": why, "total": len(found)}

    # ------------------------------------------------------------ digest
    def local_now(self) -> datetime:
        return datetime.now(timezone.utc) + timedelta(hours=self.cfg.utc_offset)

    def _calls_key(self, e: dict) -> str:
        """What a judge would call a change: the rule calls and whether there's a flag."""
        calls = report.rule_calls(e, self.cfg.sure)
        flags = sorted(n for n in e.get("needs_human") or [] if not any(n.startswith(l) for l in RULE_LABELS.values()))
        return json.dumps([sorted(calls.items()), [f[:40] for f in flags]])

    def maybe_digest(self, force: bool = False) -> bool:
        if not self.mail or not self.cfg.owners:
            return False
        local = self.local_now()
        today = local.date().isoformat()
        if not force and (self.cfg.digest_hour < 0 or local.hour < self.cfg.digest_hour
                          or self.store.get("digest_day") == today):
            return False
        since = self.store.get("digest_at") or "0000"
        done = self.store.entries("checked")
        new = [e for e in done if (e.get("first_seen") or "") > since]
        # "Need you" lists only what's news: new entries that need a human, and entries whose rule
        # calls changed since the last digest. A re-check that changes nothing isn't news.
        before = json.loads(self.store.get("digest_calls") or "null")
        calls = {str(e["id"]): self._calls_key(e) for e in done}
        new_ids = {e["id"] for e in new}
        needs = [e for e in done if e.get("needs_human") and (
            e["id"] in new_ids or (before is not None and before.get(str(e["id"])) != calls[str(e["id"])]))]
        all_needs = sum(1 for e in done if e.get("needs_human"))
        if not (new or needs) and not force:
            self.store.set("digest_day", today)
            return False
        idx = self.store.get("box_index_id")
        subject, text, html = report.digest(new, needs, len(done), self.box.link(idx) if idx else None, self.box.link,
                                            all_needs=all_needs)
        for to in sorted(self.cfg.owners):
            self._send(to, subject, text, html)
        self.store.set("digest_day", today)
        self.store.set("digest_at", now())
        self.store.set("digest_calls", json.dumps(calls))
        self.store.event("digest", {"new": len(new), "needs": len(needs)})
        return True
