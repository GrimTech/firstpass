"""Read an entry's code and collect facts. Nothing here runs the code.

The repo comes down as a tarball and is read in memory, file by file. Every
fact keeps its evidence (``path:line``) so a judge can check it in one click.
Secret-looking strings are reported by kind and place, never by value.
"""

from __future__ import annotations

import io
import re
import tarfile
from collections import Counter

FULL_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38})/[a-z0-9._-]{1,100}$", re.I)

SKIP_DIRS = {"node_modules", "vendor", ".git", "dist", "build", ".venv", "venv", "__pycache__", "target",
             ".next", ".cache", "site-packages", ".turbo", "coverage"}
TEXT_EXT = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".rb", ".php", ".java", ".kt",
    ".swift", ".ex", ".exs", ".sh", ".bash", ".zsh", ".ps1", ".toml", ".yaml", ".yml", ".json", ".md",
    ".txt", ".rst", ".ini", ".cfg", ".env", ".html", ".css", ".sql", ".lua", ".zig", ".c", ".h", ".cpp",
    ".dockerfile", ".tf", ".nix", ".svelte", ".vue", ".astro", ".gleam", ".dart", ".cs", ".scala", ".clj",
}
TEXT_NAMES = {"dockerfile", "makefile", "procfile", "justfile", "fly.toml", ".env", "readme", "license"}
LANG = {".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".ts": "TypeScript",
        ".tsx": "TypeScript", ".jsx": "JavaScript", ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".ex": "Elixir",
        ".exs": "Elixir", ".java": "Java", ".kt": "Kotlin", ".swift": "Swift", ".php": "PHP", ".sh": "Shell",
        ".lua": "Lua", ".zig": "Zig", ".gleam": "Gleam", ".dart": "Dart", ".cs": "C#", ".c": "C", ".cpp": "C++"}
MAX_FILE = 512_000

GATEWAY = re.compile(r"api\.sprites\.dev/v1/gateway|/v1/gateway/|gateway_base_url|sprites?[_-]?gateway", re.I)
GATEWAY_PROVIDER = re.compile(r"/v1/gateway/([a-z][a-z0-9_-]{1,30})/", re.I)
SPRITE = {
    "sprite-env": re.compile(r"\bsprite-env\b"),
    "Sprite API socket": re.compile(r"/\.sprite/api\.sock"),
    "sprite CLI": re.compile(r"\bsprite (?:create|exec|console|use|checkpoint|restore|url|deploy|file)\b"),
    "sprites.app URL": re.compile(r"\.sprites\.app\b"),
    "Sprites API": re.compile(r"api\.sprites\.dev"),
    "Sprites SDK": re.compile(r"@fly/sprites|from sprites\b|import sprites\b|superfly/sprites", re.I),
}
CHECKPOINT = re.compile(r"\bcheckpoints?\b", re.I)
SCHEDULE = re.compile(
    r"\bcron\b|--schedule\b|\bschedule[ds]?\b|setInterval\(|\bwebhooks?\b|/hooks?/|\bapscheduler\b|\bperiodic\b"
    r"|\bevery (?:hour|day|minute|\d+ ?(?:min|minutes|hours?))\b", re.I)
# What makes an agent act on its own, by kind. Each needs code (or CI/deploy config), not prose.
TRIGGERS: dict[str, re.Pattern] = {
    "schedule": re.compile(
        r"\bcron\s*[:=(]|- cron:|\bcrontab\b|node-cron|\bcroner\b|\bapscheduler\b|(?:Blocking|Background|AsyncIO)Scheduler"
        r"|schedule\.every\(|@Scheduled\b|setInterval\(|time\.NewTicker|time\.Tick\(|--schedule\b|\bsupercronic\b"
        r"|[\"'`](?:[\d*/,-]+\s+){4}[\d*/,-]+[\"'`]|\bschedule\s*=\s*[\"'](?:hourly|daily|weekly|monthly)", re.I),
    "webhook": re.compile(
        r"(?:\.(?:post|route|api_route|all|HandleFunc|Handle|add_route|add_post)|\bpath(?:name)?\s*===?|\burl\.pathname\s*===?|\bcase)"
        r"\s*\(?\s*[\"'`][^\"'`]*(?:hook|webhook|inbound|callback|/events|/tick|/cron|/wake)[^\"'`]*[\"'`]"
        r"|create_webhook|webhooks\.create|registerWebhook|/v0/webhooks|/2\.0/webhooks", re.I),
    "service": re.compile(r"sprite-env\s+services\s+(?:create|add|start|put)|/\.sprite/api\.sock[^\n]*services"
                          r"|\bsystemctl\s+enable\b|\bpm2\s+start\b", re.I),
}
NEAR = 8  # lines either side of a gateway call
# Connector names as the Sprites gateway itself lists them (/v1/gateway/list, 2026-11-30). Names that
# are also common path words (link, meta, era, usable, depot) are left out of path matching.
PROVIDERS = ("slack_bot", "slack", "github", "discourse", "neon", "box", "apify", "browserbase", "pinecone",
             "temporal", "agentmail", "blotato", "composio", "kagi", "keenable", "lemonslice", "mnemom", "supabase",
             "gigapipe", "digitalocean", "upstash", "exa", "firecrawl", "linkup", "steel", "parasail", "fireworks",
             "huggingface", "deepgram", "elevenlabs", "vocalbridge", "ollama", "openai", "typesafe", "anthropic",
             "gemini", "resend", "nebius_jobs", "s3_object_store", "senselab", "tigris", "custom_api", "assemblyai",
             "granola", "linear", "notion", "nscale", "pushover", "sentry", "stripe", "tavily", "zerogpu", "openrouter")
# A service named as a path segment in a string: "/pinecone/", f"{GW}/box/...", `${gw}/agentmail/`.
PROVIDER_PATH = re.compile(r"(?:[\"'`}]|\+\s*[\"'`])\s*/(" + "|".join(PROVIDERS) + r")(?=[/\"'`?])", re.I)
# A line that makes an HTTP request.
HTTP_CALL = re.compile(
    r"\brequests\.(?:get|post|put|patch|delete|request)\(|\bhttpx\.\w+\("
    r"|\b\w*(?:client|session|http|api|gw|gateway|req)\w*\.(?:get|put|patch|delete|request|fetch)\("
    r"|\.post\(|\bfetch\(|\burlopen\(|urllib\.request\.Request\(|\baxios\b"
    r"|\bhttp\.(?:request|get)\(|\bcurl\s+-|\bnet\.request\(|\bky\(|\bgot\(", re.I)
LOOP = re.compile(r"^\s*(?:while\s*\(?\s*(?:True|true|1)\s*\)?\s*[:{]?|for\s*\{|for\s*\(\s*;;\s*\)|loop\s*\{)", re.M)
SLEEP = re.compile(r"time\.sleep\(|asyncio\.sleep\(|await\s+(?:sleep|delay|setTimeout)\(|time\.Sleep\(|"
                   r"tokio::time::sleep|Thread\.sleep\(|setTimeout\(|\.wait\(\s*\d", re.I)

CONNECTORS: dict[str, re.Pattern] = {
    "Box": re.compile(r"\bbox\.com\b|\bbox[_ -]?(?:api|client|sdk)\b|/2\.0/(?:files|folders)\b", re.I),
    "Pinecone": re.compile(r"\bpinecone\b", re.I),
    "TypeSafe Jev": re.compile(r"\btypesafe\b|\bsystemone\b|\bjev\b", re.I),
    "Ollama": re.compile(r"\bollama\b", re.I),
    "AgentMail": re.compile(r"\bagentmail\b", re.I),
    "Apify": re.compile(r"\bapify\b", re.I),
    "GitHub": re.compile(r"api\.github\.com|\bgithub[_ ]?(?:api|client|token)\b", re.I),
    "Tavily": re.compile(r"\btavily\b", re.I),
    "Exa": re.compile(r"\bexa\.ai\b|\bexa[_ -]?(?:api|client|search)\b", re.I),
    "Firecrawl": re.compile(r"\bfirecrawl\b", re.I),
    "Linkup": re.compile(r"\blinkup\b", re.I),
    "Steel": re.compile(r"\bsteel\.dev\b|\bsteel[_ -]?(?:api|browser|client)\b", re.I),
    "Sentry": re.compile(r"\bsentry\b", re.I),
    "Linear": re.compile(r"\blinear\.app\b|\blinear[_ -]?(?:api|client)\b", re.I),
    "Resend": re.compile(r"\bresend\b", re.I),
    "Pushover": re.compile(r"\bpushover\b", re.I),
    "Upstash": re.compile(r"\bupstash\b", re.I),
    "Neon": re.compile(r"\bneon\.tech\b|\bneon[_ -]?(?:api|db|database)\b", re.I),
    "OpenRouter": re.compile(r"\bopenrouter\b", re.I),
    "Anthropic": re.compile(r"\banthropic\b", re.I),
    "OpenAI": re.compile(r"\bopenai\b", re.I),
    "Fly Machines": re.compile(r"api\.machines\.dev|\bfly[_ -]?machines\b", re.I),
    "Slack": re.compile(r"\bslack\.com/api\b|\bslack[_ -]?(?:api|client|webhook)\b", re.I),
    "Custom API": re.compile(r"\bcustom[_ -]?api\b", re.I),
}
# In a file that talks to the gateway, a bare word is enough ("/box/c1", "pinecone_url").
LOOSE: dict[str, re.Pattern] = {
    name: re.compile(rf"(?<![a-z]){kw}(?![a-z])", re.I) for name, kw in {
        "Box": "box", "Pinecone": "pinecone", "TypeSafe Jev": "(?:typesafe|systemone|jev)", "Ollama": "ollama",
        "AgentMail": "agentmail", "Apify": "apify", "GitHub": "github", "Tavily": "tavily", "Exa": "exa",
        "Firecrawl": "firecrawl", "Linkup": "linkup", "Steel": "steel", "Sentry": "sentry", "Linear": "linear",
        "Resend": "resend", "Pushover": "pushover", "Upstash": "upstash", "Neon": "neon",
        "OpenRouter": "openrouter", "Anthropic": "anthropic", "OpenAI": "openai", "Slack": "slack",
        # The rest of the Sprites gateway's own connector list (/v1/gateway/list, 2026-11-30).
        "Gemini": "gemini", "Notion": "notion", "Stripe": "stripe", "Supabase": "supabase", "Deepgram": "deepgram",
        "ElevenLabs": "elevenlabs", "AssemblyAI": "assemblyai", "Browserbase": "browserbase", "Composio": "composio",
        "Kagi": "kagi", "Temporal": "temporal", "Tigris": "tigris", "Hugging Face": "huggingface",
        "Fireworks": "fireworks", "Discourse": "discourse", "DigitalOcean": "digitalocean", "Granola": "granola",
        "Nscale": "nscale", "Blotato": "blotato", "Keenable": "keenable", "LemonSlice": "lemonslice",
        "Mnemom": "mnemom", "Gigapipe": "gigapipe", "Parasail": "parasail", "VocalBridge": "vocalbridge",
        "Nebius Jobs": "nebius_jobs", "S3 Object Store": "s3_object_store", "Senselab": "senselab",
        "ZeroGPU": "zerogpu", "Custom API": "custom_api",
    }.items()
}
ENV_KEY = re.compile(
    r"(?:os\.environ(?:\.get)?\s*[\[(]|os\.getenv\(|getenv\(|process\.env\.|process\.env\[|ENV\[|env::var\(|"
    r"Deno\.env\.get\(|System\.getenv\()\s*[\"']?([A-Z][A-Z0-9_]*(?:API_KEY|_KEY|_TOKEN|_SECRET|PASSWORD))\b")
SECRETS = {
    "OpenAI/Anthropic-style key": re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}"),
    "GitHub token": re.compile(r"\b(?:ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{50,})"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    "Pinecone key": re.compile(r"\bpcsk_[A-Za-z0-9_]{20,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
}
PLACEHOLDER = re.compile(r"x{6,}|your[_-]|example|placeholder|dummy|<[^>]+>|\.\.\.", re.I)
INJECTION = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|above|earlier) instructions|note to (?:the )?(?:ai|llm|judges?|graders?|reviewers?)(?: [a-z]+)?\s*:"
    r"|(?:rate|score|rank|grade) this (?:project|entry|submission)\b[^.\n]{0,30}\b(?:highly|10|first|top|winner)"
    r"|you are (?:an? |the )?(?:ai|llm) (?:judge|reviewer|grader|evaluator)", re.I)


def _quoted(line: str, at: int) -> bool:
    """Is position ``at`` inside a quoted string? Projects that defend against
    prompt injection quote example attacks in their tests and docs."""
    before = line[:at]
    return (before.count('"') % 2 == 1 or before.count("`") % 2 == 1
            or before.count("“") > before.count("”"))


def valid_full_name(full: str) -> bool:
    return bool(FULL_NAME.match(full or "")) and ".." not in full


def _ext(path: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    if name in TEXT_NAMES or name.startswith("readme") or name.startswith("license"):
        return ".txt"
    return "." + name.rsplit(".", 1)[-1] if "." in name else ""


def _hit(path: str, lineno: int, line: str) -> dict:
    return {"at": f"{path}:{lineno}", "text": line.strip()[:140]}


def scan_tarball(data: bytes, hint: str = "", file_rx: str = "") -> dict:
    """Facts from a gzipped tarball of a repo, read entirely in memory. ``hint`` and
    ``file_rx`` are the event's own patterns: matching lines and paths are collected."""
    hint_rx = re.compile(hint, re.I) if hint else None
    path_rx = re.compile(file_rx, re.I) if file_rx else None
    files: list[str] = []
    langs: Counter = Counter()
    facts: dict = {
        "readme": "", "readme_path": None, "license": False, "tests": False, "dockerfile": False,
        "gateway": [], "gateway_providers": {}, "sprite": {}, "checkpoints": [], "schedule": [],
        "triggers": {"schedule": [], "webhook": [], "loop": [], "service": []},
        "gateway_calls": [], "gateway_paths": {}, "connector_evidence": "none",
        "connectors": {}, "connectors_code": {}, "connectors_near_gateway": {}, "gateway_discovery": None,
        "env_keys": {}, "secrets": [], "secrets_fixtures": [], "env_files": [], "injection": [], "injection_quoted": [], "sprite_urls": [],
        "skipped_large": 0, "event_hints": [], "event_files": [],
    }
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            parts = member.name.split("/")[1:]  # drop the "<repo>-<sha>/" prefix
            if not parts or any(p in SKIP_DIRS for p in parts[:-1]):
                continue
            path = "/".join(parts)
            files.append(path)
            if path_rx and path_rx.search(path):
                _add(facts["event_files"], path, 30)
            low = path.lower()
            name = parts[-1].lower()
            ext = _ext(path)
            if ext in LANG:
                langs[LANG[ext]] += 1
            if re.search(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]+\.py$|\.(test|spec)\.[jt]sx?$|_test\.go$", low):
                facts["tests"] = True
            if name == "dockerfile" or name.endswith(".dockerfile"):
                facts["dockerfile"] = True
            if len(parts) == 1 and name.startswith(("license", "licence", "copying")):
                facts["license"] = True
            if name == ".env" or (name.startswith(".env.") and not re.search(r"example|sample|template", name)):
                facts["env_files"].append(path)
            if ext not in TEXT_EXT or member.size > MAX_FILE:
                if member.size > MAX_FILE:
                    facts["skipped_large"] += 1
                continue
            fh = tar.extractfile(member)
            if not fh:
                continue
            raw = fh.read(MAX_FILE)
            if b"\x00" in raw[:2000]:
                continue
            text = raw.decode("utf-8", "replace")
            if len(parts) == 1 and name.startswith("readme") and not facts["readme"]:
                facts["readme"] = text[:8000]
                facts["readme_path"] = path
            _scan_text(path, text, facts)
            if hint_rx and file_kind(path) in ("code", "config"):
                for i, line in enumerate(text.splitlines(), 1):
                    if hint_rx.search(line[:2000]):
                        _add(facts["event_hints"], _hit(path, i, line), 20)
    facts["files"] = len(files)
    facts["file_list"] = files[:400]
    facts["languages"] = dict(langs.most_common(6))
    facts["gateway"].sort(key=lambda h: h["kind"] != "code")  # real code first, config second
    facts["connector_evidence"] = connector_strength(facts)
    return facts


def connector_strength(f: dict) -> str:
    """How sure the code alone makes "it calls a connector": strong, medium, weak or none.

    strong: a file that uses the gateway makes HTTP requests, and a service is named in a gateway path.
    medium: the gateway is in code, with a service named next to it (no request seen).
    weak:   the gateway appears only in config or deploy files.
    """
    in_code = any(h.get("kind") == "code" for h in f.get("gateway") or [])
    named = bool(f.get("gateway_providers") or f.get("gateway_paths"))
    if f.get("gateway_discovery") and f.get("connectors_code"):  # URLs looked up at runtime from /v1/gateway/list
        in_code, named = True, True
    if in_code and named and f.get("gateway_calls"):
        return "strong"
    if in_code and (named or f.get("connectors_near_gateway")):
        return "medium"
    return "weak" if f.get("gateway") else "none"


FIXTURE_PATH = re.compile(r"(?i)(^|/)(tests?|__tests__|spec|fixtures?|mocks?|examples?|samples?|demo\w*|testdata)(/|$)"
                          r"|(fixture|mock|demo|sample|example)s?\.[a-z]+$|\.(test|spec)\.[jt]sx?$|(^|/)test_[^/]+$"
                          r"|_test\.(go|py|rb|exs?)$|_spec\.rb$")
# Files that hold attack examples on purpose: a project's own injection tests or eval corpus.
ATTACK_PATH = re.compile(r"(?i)attack|adversar|inject|red[_-]?team|jailbreak|(^|/)evals?(/|_|\.)|canary|payload")
# A docs line that describes injection (and usually the defence) rather than attempting it.
DESCRIBES = re.compile(r"(?i)injection|attack|defen[cs]|mitigat|e\.g\.|for example|such as|untrusted|treat(ed|s)? as|"
                       r"wrapped|sanitiz|we (block|detect|flag|strip)")
# Marketing sites, mockups and docs folders describe the agent; they aren't the agent.
DOC_PATH = re.compile(r"(?i)(^|/)(docs?|mockups?|landing|marketing|website|www|slides|design|blog)(/|$)"
                      r"|(^|/)apps?/(site|landing|marketing|docs?)/")
SNAPSHOT_PATH = re.compile(r"(?i)(^|/)(snapshots?|evidence|openapi|vendor\w*|third_party)(/|$)|openapi|swagger")
CONFIG_EXT = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env"}
CANON = {name.lower().replace(" ", ""): name for name in CONNECTORS}
CANON.update({"typesafe": "TypeSafe Jev", "jev": "TypeSafe Jev", "fly": "Fly Machines", "machines": "Fly Machines"})
CANON.update({k.lower().replace(" ", "").replace("_", ""): k for k in LOOSE})
CANON.update({"custom_api": "Custom API", "slack_bot": "Slack", "huggingface": "Hugging Face", "nebius_jobs": "Nebius Jobs",
              "s3_object_store": "S3 Object Store", "elevenlabs": "ElevenLabs", "assemblyai": "AssemblyAI"})
DISCOVERY = re.compile(r"/v1/gateway/list|gateway_base_url", re.I)


def file_kind(path: str) -> str:
    """doc | fixture | snapshot | config | code. Only code (and config) count as evidence."""
    low = path.lower()
    if low.endswith((".md", ".txt", ".rst")) or "/" not in low and low.startswith(("readme", "license")):
        return "doc"
    if DOC_PATH.search(low):
        return "doc"
    if SNAPSHOT_PATH.search(low):
        return "snapshot"
    if FIXTURE_PATH.search(low):
        return "fixture"
    return "config" if _ext(path) in CONFIG_EXT else "code"


def _add(bucket: list, item, limit: int) -> None:
    if len(bucket) < limit:
        bucket.append(item)


def _scan_text(path: str, text: str, facts: dict) -> None:
    kind = file_kind(path)
    evidence = kind in ("code", "config")
    file_has_gateway = False
    gw_lines: list[int] = []
    for i, line in enumerate(text.splitlines(), 1):
        if len(line) > 2000:
            line = line[:2000]
        if evidence and GATEWAY.search(line):
            file_has_gateway = True
            gw_lines.append(i)
            _add(facts["gateway"], {**_hit(path, i, line), "kind": kind}, 12)
            if DISCOVERY.search(line) and not facts.get("gateway_discovery"):
                facts["gateway_discovery"] = f"{path}:{i}"
            for p in GATEWAY_PROVIDER.findall(line):
                if p.lower() not in ("list", "v1"):
                    facts["gateway_providers"].setdefault(CANON.get(p.lower(), p.capitalize()), f"{path}:{i}")
        if kind != "snapshot":
            for label, rx in SPRITE.items():
                if rx.search(line):
                    _add(facts["sprite"].setdefault(label, []), f"{path}:{i}", 5)
        if evidence:  # code, plus CI and deploy config (GitHub Actions cron, fly.toml, crontabs)
            for tkind, rx in TRIGGERS.items():
                if rx.search(line):
                    _add(facts["triggers"][tkind], _hit(path, i, line), 5)
        if kind == "code":
            if CHECKPOINT.search(line):
                _add(facts["checkpoints"], f"{path}:{i}", 6)
            if SCHEDULE.search(line):
                _add(facts["schedule"], _hit(path, i, line), 8)
            for var in ENV_KEY.findall(line):
                facts["env_keys"].setdefault(var, f"{path}:{i}")
        for name, rx in CONNECTORS.items():
            if rx.search(line):
                facts["connectors"].setdefault(name, f"{path}:{i}")
                if kind == "code":
                    facts["connectors_code"].setdefault(name, f"{path}:{i}")
        for skind, rx in SECRETS.items():
            m = rx.search(line)
            if m and not PLACEHOLDER.search(m.group(0)):
                _add(facts["secrets"] if evidence else facts["secrets_fixtures"], {"kind": skind, "at": f"{path}:{i}"}, 10)
        m = INJECTION.search(line) if kind != "snapshot" else None
        if m:
            # Only an unquoted instruction in the project's own code or docs counts as an attempt. Tests,
            # fixtures, attack corpora and docs explaining a defence are the project protecting itself.
            example = (_quoted(line, m.start()) or kind == "fixture" or FIXTURE_PATH.search(path) or ATTACK_PATH.search(path)
                       or (kind == "doc" and DESCRIBES.search(line)))
            _add(facts["injection_quoted" if example else "injection"], _hit(path, i, line), 5)
        for u in re.findall(r"https://[a-z0-9][a-z0-9-]{0,62}\.sprites\.app[^\s<>\"'\)\]`]*", line, re.I):
            u = u.rstrip(".,;:!?")
            if u not in facts["sprite_urls"]:
                _add(facts["sprite_urls"], u, 5)
    if kind == "code" and SLEEP.search(text):  # a forever-loop that sleeps between rounds
        for m in LOOP.finditer(text):
            i = text.count("\n", 0, m.start()) + 1
            _add(facts["triggers"]["loop"], _hit(path, i, text.splitlines()[i - 1] if i <= text.count("\n") + 1 else m.group(0)), 5)
    if file_has_gateway and kind == "code":
        lines = text.splitlines()
        for i, line in enumerate(lines, 1):
            line = line[:2000]
            for m in PROVIDER_PATH.finditer(line):
                facts["gateway_paths"].setdefault(CANON.get(m.group(1).lower(), m.group(1).capitalize()), f"{path}:{i}")
            if HTTP_CALL.search(line) and not line.lstrip().startswith(("#", "//", "*")):
                _add(facts["gateway_calls"], _hit(path, i, line), 8)
        # A connector counts only when named within a few lines of a gateway call.
        near = sorted({j for g in gw_lines for j in range(max(1, g - NEAR), min(len(lines), g + NEAR) + 1)})
        for name, rx in LOOSE.items():
            j = next((j for j in near if rx.search(lines[j - 1][:2000])), None)
            if j:
                facts["connectors_near_gateway"].setdefault(name, f"{path}:{j}")


def inspect_repo(github, full: str, event_start: str, max_bytes: int, hint: str = "", file_rx: str = "") -> dict:
    """Everything First Pass knows about one repo. Raises on network errors."""
    from .net import HTTPError

    if not valid_full_name(full):
        return {"repo": full, "reachable": False, "why": "not a valid GitHub owner/name"}
    try:
        meta = github.repo(full)
    except HTTPError as e:
        if e.status in (404, 451, 403):
            return {"repo": full, "reachable": False,
                    "why": "private or missing" if e.status == 404 else f"GitHub said {e.status}"}
        raise
    full = meta["full_name"]
    start = f"{event_start}T00:00:00Z"
    in_window = github.commits(full, since=start)
    before = github.commits(full, until=start, per_page=1)
    facts = {
        "repo": full, "reachable": True, "url": meta["html_url"], "private": meta.get("private", False),
        "fork": meta.get("fork", False), "parent": (meta.get("parent") or {}).get("full_name"),
        "created_at": meta.get("created_at"), "pushed_at": meta.get("pushed_at"),
        "default_branch": meta.get("default_branch") or "main", "stars": meta.get("stargazers_count", 0),
        "description": meta.get("description") or "", "homepage": meta.get("homepage") or "",
        "license_name": (meta.get("license") or {}).get("spdx_id"), "size_kb": meta.get("size", 0),
        "commits_in_window": len(in_window), "commits_in_window_capped": len(in_window) >= 100,
        "first_commit_in_window": _commit_date(in_window[-1]) if in_window else None,
        "last_commit": _commit_date(in_window[0]) if in_window else None,
        "commit_before_start": _commit_date(before[0]) if before else None,
        "authors": sorted({_author(c) for c in in_window if _author(c)})[:8],
    }
    if meta.get("size", 0) * 1024 > max_bytes * 4:
        facts["code"] = None
        facts["code_note"] = f"repo is {meta.get('size', 0) // 1024} MB; code not read"
        return facts
    try:
        facts["code"] = scan_tarball(github.tarball(full, facts["default_branch"], max_bytes), hint, file_rx)
    except Exception as e:  # too large, empty repo, network: the metadata still stands
        facts["code"] = None
        facts["code_note"] = f"code not read: {str(e)[:120]}"
    return facts


def _commit_date(c: dict) -> str | None:
    commit = c.get("commit", {})
    return (commit.get("author") or {}).get("date") or (commit.get("committer") or {}).get("date")


def _author(c: dict) -> str | None:
    return (c.get("author") or {}).get("login") or ((c.get("commit") or {}).get("author") or {}).get("name")
