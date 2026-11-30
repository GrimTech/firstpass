"""Configuration.

Values come from ``<data dir>/config.json`` and are overridden by
``FIRSTPASS_*`` environment variables. On a Sprite every ``*_url`` is a
Sprites gateway base URL and every ``*_key`` stays empty: the gateway adds
the credential, so no API key lives on the machine. Off a Sprite you can
point a ``*_url`` at the real upstream and set its ``*_key`` for testing.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

# The rules First Pass checks. Each one is a yes/no question for Jev, asked
# with the facts the code checks found. The wording is the hackathon's own
# (https://fly.io/hacksgiving/), so a judge can see exactly what was asked.
RULES: dict[str, str] = {
    "runs_on_sprite": "Is this an agent that runs on a Fly.io Sprite (not only on a laptop or another host)?",
    "uses_connector": "Does the agent call at least one Sprites connector, i.e. an external service "
    "reached through the Sprites connector gateway (api.sprites.dev/v1/gateway)?",
    "built_this_week": "Was the project built during Hacksgiving week (Monday 23 to Sunday 29 November "
    "2026, Pacific time), rather than being older work that was resubmitted? Dates in the evidence are UTC: "
    "the week runs from 2026-11-23T08:00Z to 2026-11-30T07:59Z, so a repo created or pushed on 30 November "
    "UTC before 08:00 is inside the week.",
    "acts_on_its_own": "Does it do work on its own over time (on a schedule, a webhook, or a loop), "
    "rather than only answering when a person types into it?",
}

RULE_LABELS: dict[str, str] = {
    "runs_on_sprite": "Runs on a Sprite",
    "uses_connector": "Uses a connector",
    "built_this_week": "Built this week",
    "acts_on_its_own": "Acts on its own",
}
HACKSGIVING_RULES = dict(RULES)
HACKSGIVING_LABELS = dict(RULE_LABELS)


def apply_event(event_rules: dict | None) -> None:
    """Make the event's rulebook the one every module uses. RULES and RULE_LABELS are
    changed in place, so modules that imported them see the change. An empty rulebook
    restores Hacksgiving's."""
    rules = {k: str(v.get("question") or "") for k, v in (event_rules or {}).items() if isinstance(v, dict)}
    labels = {k: str(v.get("label") or k) for k, v in (event_rules or {}).items() if isinstance(v, dict)}
    RULES.clear()
    RULE_LABELS.clear()
    RULES.update(rules or HACKSGIVING_RULES)
    RULE_LABELS.update(labels if rules else HACKSGIVING_LABELS)


def is_hacksgiving() -> bool:
    return RULES == HACKSGIVING_RULES

# Tags for clustering. Fixed so the index can count them.
TAGS: dict[str, str] = {
    "email": "Reads, sorts or answers email or messages.",
    "documents": "Files, reads or organises documents, receipts or records.",
    "coding": "Works on code: reviews, fixes, tests, PRs, CI.",
    "security": "Security: secrets, sandboxes, scanning, isolation.",
    "money": "Personal finance, spending, bills, trading or prices.",
    "research": "Research, scouting, briefings, news or monitoring the web.",
    "home": "Family, home, health, food or personal life.",
    "ops": "Infrastructure, cost, uptime, deploys or monitoring systems.",
    "social": "Social media, community, marketing or content.",
    "weird": "Playful, artistic or deliberately strange.",
}


@dataclass
class Config:
    data_dir: str = str(Path.home() / ".firstpass")
    mock: bool = False

    # Judges the agent works for (comma-separated). Mail from anyone else is
    # ignored, and First Pass never emails anyone else: never the entrants.
    owner_email: str = ""
    public_url: str = ""
    dashboard_token: str = ""
    port: int = 8080
    utc_offset: float = 1.0  # the owner's clock, for the daily digest (Lagos = +1)
    digest_hour: int = 8  # local hour for the daily digest; -1 turns it off

    # The event being judged.
    event_name: str = "Hacksgiving 2026"
    event_start: str = "2026-11-23"
    event_end: str = "2026-11-30T07:59:59Z"  # midnight PST, Sunday 29 November
    event_tag: str = "flydotio"  # entries tag this account
    # What the event is, in one sentence, for the decider.
    event_about: str = ("Fly.io Hacksgiving 2026: an agent that runs on Fly.io Sprites using at least one connector, "
                        "built during 23-29 November 2026, Pacific time (2026-11-23T08:00Z to 2026-11-30T07:59Z in UTC).")
    # The rulebook. Empty means Hacksgiving's four rules (RULES below), scored through Jev's small
    # questions. Any other event gives its own: {"key": {"label": "...", "question": "..."}}, and
    # each rule is asked of Jev as written.
    event_rules: dict = field(default_factory=dict)
    # Extra evidence the scanner collects for this event: lines and file paths matching these.
    event_hint_regex: str = ""
    event_file_regex: str = ""
    # Sprites-specific code checks (gateway, Sprite code, connectors, live URL, @flydotio post).
    platform_checks: bool = True
    # Where X posts come from: "exa" (Exa's tweet search), "apify" (an X search Actor) or "" (off).
    # Exa removed its "tweet" category and returns nothing for x.com (tested 2026-11-27), so the
    # Exa path is kept only in case that changes. Off until a working X source is chosen.
    x_source: str = ""
    # Exa searches: plain phrases, Exa matches by meaning.
    exa_queries: str = "Fly.io Hacksgiving|Hacksgiving agent on Fly.io Sprites|built an agent on @flydotio Sprites with connectors"
    # Apify X searches (Twitter advanced search syntax). {start} is filled in.
    x_queries: str = "hacksgiving since:{start}|@flydotio sprite since:{start}|@flydotio agent since:{start}"
    github_query: str = "hacksgiving created:>={start}|hacksgiving in:readme created:>={start}"
    bluesky_query: str = "hacksgiving"
    # Repos that never say "hacksgiving" but are built on Sprites this week. They may be unrelated
    # Sprite projects, so Jev decides which are entries (from description, dates and README start).
    github_wide_query: str = ('"Fly.io Sprite" created:>={start}|"sprites.dev" in:readme created:>={start}'
                              '|"sprites.app" in:readme created:>={start}|"fly.io sprites" in:readme created:>={start}')
    # The Fly.io community forum (Discourse). Only this host is fetched.
    forum_url: str = "https://community.fly.io"
    forum_query: str = "hacksgiving"
    ignore_authors: str = "flydotio"

    # Jev bands. A rule is "yes" at or above `sure`, "no" at or below
    # 1 - `sure`, and anything in between goes to a human.
    sure: float = 0.8
    # Posts below this "is this someone's entry?" probability are chatter.
    entry_threshold: float = 0.5
    # Re-check an entry when its repo changes, but at most this often.
    recheck_hours: float = 6
    max_new_per_sync: int = 15
    # Entries checked at the same time. Checking is almost all waiting on GitHub, the models,
    # Box and Pinecone, so a few in parallel cut a 300-entry run from ~50 minutes to ~10.
    check_workers: int = 6
    max_repo_mb: int = 40

    box_url: str = "https://api.box.com"
    box_upload_url: str = ""
    box_key: str = ""
    box_root_folder: str = "0"

    ollama_url: str = "https://ollama.com"
    ollama_key: str = ""
    ollama_model: str = "gemma4:31b"
    llm_provider: str = "ollama"  # "ollama" (the entry) or "openrouter" (stand-in)
    openrouter_url: str = "https://openrouter.ai/api/v1"
    openrouter_key: str = ""
    openrouter_model: str = ""

    decider: str = "jev"  # "jev" (the entry) or "llm" (stand-in, same shape)
    jev_url: str = "https://api.typesafe.ai"
    jev_key: str = ""
    jev_model: str = "jev-latest"
    # Backup when TypeSafe fails: the same Jev, called through the OpenRouter connector
    # (POST <openrouter base>/v1/systemone). "" turns the backup off.
    jev_backup: str = "openrouter"
    jev_backup_model: str = "typesafe/jev-1.14"

    pinecone_url: str = "https://api.pinecone.io"
    pinecone_index_url: str = ""
    pinecone_key: str = ""
    pinecone_index: str = "firstpass-vectors"
    pinecone_namespace: str = "entries"

    agentmail_url: str = "https://api.agentmail.to"
    agentmail_key: str = ""
    agentmail_inbox: str = ""

    apify_url: str = "https://api.apify.com"
    apify_key: str = ""
    apify_actor: str = "apidojo~tweet-scraper"
    apify_max_items: int = 60
    apify_max_usd: float = 0.25  # per run

    exa_url: str = "https://api.exa.ai"
    exa_key: str = ""
    exa_max_results: int = 25  # per query

    github_url: str = "https://api.github.com"
    github_key: str = ""

    extra: dict = field(default_factory=dict)

    # ------------------------------------------------------------ derived
    @property
    def owners(self) -> set[str]:
        return {e.strip().lower() for e in self.owner_email.split(",") if e.strip()}

    @property
    def ignored(self) -> set[str]:
        return {a.strip().lstrip("@").lower() for a in self.ignore_authors.split(",") if a.strip()}

    def queries(self) -> list[str]:
        return [q.strip().format(start=self.event_start) for q in self.x_queries.split("|") if q.strip()]

    @property
    def db_path(self) -> str:
        return str(Path(self.data_dir) / "firstpass.db")

    @property
    def config_path(self) -> str:
        return str(Path(self.data_dir) / "config.json")

    @classmethod
    def load(cls) -> "Config":
        cfg = cls(data_dir=os.environ.get("FIRSTPASS_DATA_DIR", cls.data_dir))
        path = Path(cfg.config_path)
        if path.exists():
            cfg._apply(json.loads(path.read_text(encoding="utf-8")))
        cfg._apply({
            f.name: os.environ[f"FIRSTPASS_{f.name.upper()}"]
            for f in fields(cls)
            if f"FIRSTPASS_{f.name.upper()}" in os.environ
        })
        Path(cfg.data_dir).mkdir(parents=True, exist_ok=True)
        return cfg

    def _apply(self, values: dict) -> None:
        known = {f.name for f in fields(self)}
        for k, v in values.items():
            if k not in known or k == "extra":
                continue
            current = getattr(self, k)
            if isinstance(current, bool):
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes")
            elif isinstance(current, int):
                v = int(v)
            elif isinstance(current, float):
                v = float(v)
            setattr(self, k, v)

    def save(self, **updates) -> None:
        path = Path(self.config_path)
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        existing.update(updates)
        path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        self._apply(updates)
