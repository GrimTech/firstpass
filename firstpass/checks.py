"""Deterministic checks: things code can establish without a model.

Each check is ``{id, label, result, evidence, by}`` where ``result`` is
``pass``, ``fail``, ``unsure`` or ``info``. A judge should be able to
confirm every ``evidence`` string by opening the file or page it names.
"""

from __future__ import annotations

import re

CLAIM_KINDS = ("connector", "no_keys", "sleeps", "checkpoints", "schedule", "other")


def _c(id_, label, result, evidence, by="code") -> dict:
    return {"id": id_, "label": label, "result": result, "evidence": evidence, "by": by}


def _day(iso: str | None) -> str:
    return (iso or "")[:10]


def code_checks(facts: dict | None, posts: list[dict], probes: list[dict], event_start: str, tag: str) -> list[dict]:
    out: list[dict] = []
    if not facts:
        out.append(_c("code", "Code is public", "unsure", "No GitHub link found in any post yet"))
    elif not facts.get("reachable"):
        out.append(_c("code", "Code is public", "fail", f"github.com/{facts['repo']}: {facts.get('why')}"))
    else:
        out.append(_c("code", "Code is public", "pass", facts["url"]))
        created = _day(facts.get("created_at"))
        out.append(_c("created", "Repo created this week",
                      "pass" if created >= event_start else "fail", f"created {created}"))
        before = facts.get("commit_before_start")
        n = facts.get("commits_in_window", 0)
        if before:
            out.append(_c("history", "No commits before the event", "fail",
                          f"latest commit before {event_start} is dated {_day(before)}; "
                          f"{'100+' if facts.get('commits_in_window_capped') else n} commits since"))
        else:
            out.append(_c("history", "No commits before the event", "pass",
                          f"{'100+' if facts.get('commits_in_window_capped') else n} commits, "
                          f"first {_day(facts.get('first_commit_in_window')) or 'n/a'}"))
        if facts.get("fork"):
            out.append(_c("fork", "Not a fork", "fail", f"forked from {facts.get('parent') or 'another repo'}"))
        code = facts.get("code")
        if code is None:
            out.append(_c("read", "Code read", "unsure", facts.get("code_note") or "code not read"))
        else:
            out.extend(_code_facts(code))
    out.append(_live(probes))
    public = [p for p in posts if p.get("source") in ("x", "bluesky") or "linkedin.com" in p.get("url", "")
              or "reddit.com" in p.get("url", "")]
    tagged = [p for p in public if f"@{tag}" in (p.get("text") or "").lower()]
    if tagged:
        out.append(_c("post", f"Public post tagging @{tag}", "pass", tagged[0]["url"]))
    elif public:
        out.append(_c("post", f"Public post tagging @{tag}", "unsure", f"post found but no @{tag} tag seen: {public[0]['url']}"))
    else:
        out.append(_c("post", f"Public post tagging @{tag}", "unsure", "no public post found yet"))
    return out


def _code_facts(code: dict) -> list[dict]:
    out = []
    if code["gateway"]:
        g = code["gateway"][0]
        out.append(_c("gateway", "Calls the Sprites connector gateway", "pass", f"{g['at']}: {g['text']}"))
    else:
        out.append(_c("gateway", "Calls the Sprites connector gateway", "fail", "no gateway URL anywhere in the code"))
    sprite = code["sprite"]
    if sprite:
        out.append(_c("sprite", "Sprite-specific code", "pass",
                      "; ".join(f"{k} ({v[0]})" for k, v in list(sprite.items())[:3])))
    else:
        out.append(_c("sprite", "Sprite-specific code", "fail", "no sprite-env, Sprite socket, CLI or sprites.app use"))
    via = connectors_via_gateway(code)
    mentioned = sorted(set(code["connectors"]) - set(via))
    ev = (", ".join(f"{k} ({v})" for k, v in list(via.items())[:8]) or "none named with the gateway") + (
        f"; also mentioned: {', '.join(mentioned[:8])}" if mentioned else "")
    if code.get("gateway_discovery") and via:
        ev += f". Gateway URLs are looked up at runtime ({code['gateway_discovery']})"
    out.append(_c("connectors", "Connectors used", "info", ev))
    if code["secrets"] or code["env_files"]:
        bits = [f"{s['kind']} at {s['at']}" for s in code["secrets"][:3]] + [f"{f} committed" for f in code["env_files"][:2]]
        out.append(_c("secrets", "No secrets committed", "fail", "possible secret: " + "; ".join(bits) + " (value not shown)"))
    else:
        out.append(_c("secrets", "No secrets committed", "pass", "no key-shaped strings or .env files in code or config"))
    if code.get("secrets_fixtures"):
        out.append(_c("fixtures", "Key-shaped strings in tests or demos", "info",
                      "; ".join(f"{s['kind']} at {s['at']}" for s in code["secrets_fixtures"][:3])
                      + " (probably fake test data; value not shown)"))
    keys = code["env_keys"]
    if keys:
        out.append(_c("env_keys", "Keys read from the environment", "info",
                      ", ".join(f"{k} ({v})" for k, v in list(keys.items())[:5])))
    if code["injection"]:
        h = code["injection"][0]
        out.append(_c("injection", "No instructions aimed at AI reviewers", "fail", f"{h['at']}: {h['text']}"))
    elif code.get("injection_quoted"):
        h = code["injection_quoted"][0]
        out.append(_c("injection", "No instructions aimed at AI reviewers", "info",
                      f"only quoted examples (probably the project's own injection tests): {h['at']}: {h['text']}"))
    readme = code.get("readme") or ""
    has_steps = bool(re.search(r"```", readme)) and bool(
        re.search(r"(?i)\b(install|run|deploy|sprite create|pip|npm|uv|cargo|go run|make)\b", readme))
    if not readme:
        out.append(_c("readme", "README with run steps", "fail", "no README at the repo root"))
    else:
        out.append(_c("readme", "README with run steps", "pass" if has_steps else "unsure",
                      f"{code.get('readme_path')}, {len(readme)} chars" + ("" if has_steps else ", no run commands seen")))
    out.append(_c("tests", "Has tests", "info", "yes" if code["tests"] else "none found"))
    return out


def connectors_via_gateway(code: dict) -> dict[str, str]:
    """Connector -> evidence, for services the code reaches through the gateway.

    Either named in a code file that calls the gateway, named in a gateway
    path (/v1/gateway/<provider>/), or, when the code looks gateway URLs up
    at runtime (/v1/gateway/list), named anywhere in the code.
    """
    via = dict(code.get("gateway_providers") or {})
    for k, v in (code.get("gateway_paths") or {}).items():
        via.setdefault(k, v)
    for k, v in (code.get("connectors_near_gateway") or {}).items():
        via.setdefault(k, v)
    if code.get("gateway_discovery"):
        for k, v in (code.get("connectors_code") or {}).items():
            via.setdefault(k, v)
    return via


def _live(probes: list[dict]) -> dict:
    if not probes:
        return _c("live", "Live Sprite URL answers", "unsure", "no *.sprites.app URL found")
    ok = [p for p in probes if p.get("ok")]
    if ok:
        p = ok[0]
        return _c("live", "Live Sprite URL answers", "pass",
                  f"{p['url']} answered {p['status']} in {p.get('seconds')}s" + (f" ({p['title']})" if p.get("title") else ""))
    p = probes[0]
    return _c("live", "Live Sprite URL answers", "fail", f"{p['url']}: {p.get('status') or p.get('note')}")


# An outside provider's key, as opposed to the app's own secrets (PING_TOKEN, DOWNLOAD_SECRET...).
PROVIDER_KEY = re.compile(
    r"(?i)openai|anthropic|claude|gemini|google|ollama|openrouter|mistral|groq|cohere|together|fireworks|deepgram"
    r"|elevenlabs|assembly|pinecone|box_|agentmail|apify|exa_|tavily|firecrawl|linkup|steel|github|gh_|slack|telegram"
    r"|discord|notion|stripe|supabase|neon|upstash|resend|sendgrid|twilio|pushover|sentry|linear|huggingface|hf_|replicate"
    r"|jev|typesafe|aws_|azure|llm_|model_|sprites?_token|fly_api")


def verify_claims(claims: list[dict], facts: dict | None) -> list[dict]:
    """Match what the entrant says against what the code shows."""
    code = (facts or {}).get("code")
    out = []
    for c in claims[:10]:
        kind = c.get("kind") if c.get("kind") in CLAIM_KINDS else "other"
        detail = str(c.get("detail") or "")
        claim = str(c.get("claim") or "")[:200]
        if not claim:
            continue
        if code is None:
            out.append({"claim": claim, "kind": kind, "verdict": "not checked", "evidence": "code not read"})
            continue
        verdict, ev = "not checked", ""
        want = detail.lower().replace(" ", "")
        if kind == "connector" and (not want or re.search(r"sprites?|fly(\.io)?$|connectors?$|^\d+$|four|three|two|five|six", want)):
            # Not one named service: "runs on Fly.io Sprites", "uses four connectors"...
            via = connectors_via_gateway(code)
            n = re.search(r"\b(\d+|two|three|four|five|six|seven|eight)\b", claim.lower())
            if n:
                need = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}.get(n.group(1)) or int(n.group(1))
                names = ", ".join(list(via)[:8]) or "none"
                verdict = "backed" if len(via) >= need else ("partly" if via else "not found")
                ev = f"{len(via)} connector(s) seen with the gateway: {names}"
            elif re.search(r"sprite|fly", (want + " " + claim).lower()):
                sig = code["sprite"]
                verdict, ev = ("backed", "Sprite-specific code: " + ", ".join(f"{k} ({v[0]})" for k, v in list(sig.items())[:2])) \
                    if sig else ("not found", "no Sprite-specific code")
            else:
                verdict, ev = ("backed", f"gateway calls with {', '.join(list(via)[:5])}") if via else (
                    "not found", "no connector named with a gateway call")
        elif kind == "connector":
            via = {k.lower().replace(" ", ""): v for k, v in connectors_via_gateway(code).items()}
            seen = {k.lower().replace(" ", ""): v for k, v in code["connectors"].items()}
            hit = next((k for k in via if want and (want in k or k in want)), None)
            if hit:
                verdict, ev = "backed", f"reached through the gateway: {via[hit]}"
            else:
                hit = next((k for k in seen if want and (want in k or k in want)), None)
                verdict, ev = ("mentioned only", f"named in {seen[hit]}, no gateway call seen with it") if hit else (
                    "not found", f"no sign of {detail or 'it'} in the code")
        elif kind == "no_keys":
            provider = [k for k in code["env_keys"] if PROVIDER_KEY.search(k)]
            own = [k for k in code["env_keys"] if k not in provider]
            if code["secrets"] or code["env_files"]:
                verdict, ev = "contradicted", "key-shaped strings or .env files are committed"
            elif provider and not code["gateway"]:
                verdict, ev = "contradicted", "reads " + ", ".join(provider[:4]) + " from the environment and never uses the gateway"
            elif provider:
                verdict, ev = "partly", ("uses the gateway, but also reads " + ", ".join(provider[:4])
                                         + " (perhaps a local fallback)")
            elif code["gateway"] and own:
                verdict, ev = "backed", (f"gateway used ({code['gateway'][0]['at']}); the only secrets read are its own: "
                                         + ", ".join(own[:3]))
            elif code["gateway"]:
                verdict, ev = "backed", f"gateway used ({code['gateway'][0]['at']}), no key variables read"
            else:
                verdict, ev = "not found", "no gateway calls and no key variables: unclear how it authenticates"
        elif kind == "checkpoints":
            verdict, ev = ("backed", ", ".join(code["checkpoints"][:2])) if code["checkpoints"] else (
                "not found", "no checkpoint calls in the code")
        elif kind == "schedule":
            verdict, ev = ("backed", code["schedule"][0]["at"]) if code["schedule"] else (
                "not found", "no schedule, cron, webhook or timer in the code")
        elif kind == "sleeps":
            sig = code["sprite"]
            verdict, ev = ("plausible", "Sprite services/URL code: " + ", ".join(list(sig)[:3])) if sig else (
                "not found", "no Sprite-specific code")
        out.append({"claim": claim, "kind": kind, "verdict": verdict, "evidence": ev})
    return out
