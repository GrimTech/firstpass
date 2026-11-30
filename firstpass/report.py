"""What judges read: the per-entry dossier, the index, and the emails."""

from __future__ import annotations

import html
import re
from collections import Counter

from .config import RULE_LABELS, RULES, TAGS

MARK = {"pass": "✓", "fail": "✗", "unsure": "?", "info": "·"}
WORD = {"pass": "yes", "fail": "no", "unsure": "needs a human"}


CANON = {"custom_api": "Custom API", "slack_bot": "Slack"}


def _canon(name: str) -> str:
    n = name.strip()
    return CANON.get(n.lower(), n)


def connectors(e: dict) -> tuple[list[str], list[str]]:
    """(named with the gateway, only named in the code) from an entry's connectors check."""
    ev = next((c.get("evidence") or "" for c in e.get("checks") or [] if c.get("id") == "connectors"), "")
    ev = ev.split(". Gateway URLs", 1)[0]
    head, _, also = ev.partition("; also mentioned: ")
    via: list[str] = []
    for n in re.findall(r"(?:^|, )([^,()]+?) \(", head):
        n = _canon(n)
        if n.lower() not in {v.lower() for v in via}:
            via.append(n)
    seen = {v.lower() for v in via}
    named: list[str] = []
    for n in (also.split(", ") if also else []):
        n = _canon(n)
        if n and n.lower() not in seen:
            seen.add(n.lower())
            named.append(n)
    return via, named


def _pct(p) -> str:
    return "–" if p is None else f"{round(float(p) * 100)}%"


def _md(s) -> str:
    return str(s or "").replace("|", "\\|").replace("\n", " ")


def title(e: dict) -> str:
    return f"#{e['id']} {e.get('name') or (e.get('repo') or e.get('author') or 'untitled')}"


def rule_calls(e: dict, sure: float) -> dict[str, str]:
    from .brain import band

    return {k: band(float(p), sure) for k, p in (e.get("rules") or {}).items() if k in RULES}


def dossier(e: dict, posts: list[dict], sure: float, decider: str) -> str:
    calls = rule_calls(e, sure)
    lines = [f"# {title(e)}", ""]
    if e.get("one_liner"):
        lines += [f"> {e['one_liner']}", ""]
    needs = e.get("needs_human") or []
    lines += ["**For a judge to check:** " + ("; ".join(needs) if needs else "nothing. Every rule call was clear."), ""]
    if e.get("rules"):
        from .brain import explain
        parts = (e.get("facts") or {}).get("rule_parts") or {}
        lines += ["| Rule | First Pass's call | Probability | Jev's answers behind it |", "|---|---|---|---|"]
        for k in RULES:
            if k in e["rules"]:
                lines.append(f"| {RULE_LABELS[k]} | {MARK[calls[k]]} {WORD[calls[k]]} | {_pct(e['rules'][k])} "
                             f"| {explain(k, parts) if parts else ''} |")
        lines.append("")
        if e.get("weird") is not None:
            lines += [f"Weird Uncle flag: {_pct(e['weird'])} (how strange most people would find it; not a ranking).", ""]
    if e.get("summary"):
        lines += ["## What it does", "", e["summary"], ""]
    if e.get("tags"):
        lines += ["Tags: " + ", ".join(e["tags"]), ""]
    if e.get("claims"):
        lines += ["## What they say vs what the code shows", "", "| Claim | Verdict | Evidence |", "|---|---|---|"]
        lines += [f"| {_md(c['claim'])} | {c['verdict']} | {_md(c['evidence'])} |" for c in e["claims"]]
        lines.append("")
    if e.get("checks"):
        lines += ["## Code checks", "", "| Check | Result | Evidence |", "|---|---|---|"]
        lines += [f"| {_md(c['label'])} | {MARK[c['result']]} | {_md(c['evidence'])} |" for c in e["checks"]]
        lines.append("")
    if e.get("similar"):
        lines += ["## Closest other entries", ""]
        lines += [f"- #{s['id']} {s['name']} ({_pct(s['score'])} similar)" for s in e["similar"]]
        lines.append("")
    lines += ["## Sources", ""]
    if e.get("repo"):
        lines.append(f"- Code: https://github.com/{e['repo']}")
    for p in posts:
        lines.append(f"- {p['source']} post by @{p.get('author') or '?'}: {p['url']}")
    lines += [
        "",
        "---",
        f"Checked {(e.get('checked_at') or '')[:16].replace('T', ' ')} UTC. Rule probabilities come from {decider}; "
        f"a call is yes or no only at {_pct(sure)} or more either way, otherwise it is left for a human. "
        "First Pass reads the code but never runs it, never contacts entrants and never ranks entries.",
    ]
    return "\n".join(lines) + "\n"


def index(entries: list[dict], event: str, sure: float, box_link) -> str:
    done = [e for e in entries if e.get("status") == "checked"]
    needs = [e for e in done if e.get("needs_human")]
    tags = Counter(t for e in done for t in (e.get("tags") or []))
    lines = [
        f"# First Pass: {event}", "",
        f"{len(done)} entries checked, {len(needs)} need a human. "
        f"{len([e for e in entries if e.get('status') != 'checked'])} waiting or failed.", "",
    ]
    if tags:
        lines += ["**What people built:** " + ", ".join(f"{n} {t}" for t, n in tags.most_common()), ""]
    if needs:
        lines += ["## Needs a human", ""]
        lines += [f"- {title(e)}: {'; '.join(e['needs_human'])}" for e in needs]
        lines.append("")
    lines += ["## All entries (in the order First Pass found them; not a ranking)", "",
              "| Entry | What it does | " + " | ".join(RULE_LABELS[k] for k in RULES) + " | Dossier |",
              "|---|---|" + "---|" * len(RULES) + "---|"]
    for e in done:
        calls = rule_calls(e, sure)
        link = box_link(e["box_dossier_id"]) if e.get("box_dossier_id") else ""
        lines.append(f"| {_md(title(e))} | {_md(e.get('one_liner'))} | "
                     + " | ".join(MARK.get(calls.get(k, "unsure"), "?") for k in RULES) + f" | {link} |")
    lines += ["", f"✓ yes ({_pct(sure)}+), ✗ no, ? needs a human. Tags: " + ", ".join(TAGS), ""]
    return "\n".join(lines)


# ------------------------------------------------------------------ emails
def _wrap(inner: str) -> str:
    return ('<div style="font:15px/1.5 -apple-system,Segoe UI,sans-serif;color:#1d1b18;max-width:640px">'
            f"{inner}<p style='color:#8a857c;font-size:12px;margin-top:20px'>First Pass reads the code but never "
            "runs it, never contacts entrants and never ranks. Reply with a question, or forward a post or repo link "
            "to add an entry.</p></div>")


def _row(e: dict, link) -> str:
    href = link(e["box_dossier_id"]) if e.get("box_dossier_id") else None
    name = html.escape(title(e))
    name = f'<a href="{href}">{name}</a>' if href else name
    why = "; ".join(e.get("needs_human") or [])
    return (f"<li>{name}: {html.escape(e.get('one_liner') or '')}"
            + (f"<br><span style='color:#a0522d'>For a judge to check: {html.escape(why)}</span>" if why else "") + "</li>")


DIGEST_MAX = 25  # per list; the rest are in INDEX.md


def digest(new: list[dict], needs: list[dict], total: int, index_link: str | None, link,
           all_needs: int | None = None) -> tuple[str, str, str]:
    all_needs = len(needs) if all_needs is None else all_needs
    subject = f"First Pass: {len(new)} new, {len(needs)} need you"
    head = (f"{len(new)} new entries since the last digest, {total} in all. {all_needs} need a human in all; "
            f"{len(needs)} of those are new or changed since the last digest.")
    more = lambda xs: [f"- and {len(xs) - DIGEST_MAX} more in the index"] if len(xs) > DIGEST_MAX else []  # noqa: E731
    text = [head]
    if needs:
        text += ["", "For a judge to check (new or changed):"] + [f"- {title(e)}: {'; '.join(e['needs_human'])}"
                                                      for e in needs[:DIGEST_MAX]] + more(needs)
    if new:
        text += ["", "New:"] + [f"- {title(e)}: {e.get('one_liner') or ''}" for e in new[:DIGEST_MAX]] + more(new)
    if index_link:
        text += ["", f"Index: {index_link}"]
    h = f"<p>{html.escape(head)}</p>"
    if needs:
        h += ("<p style='margin-bottom:4px'><b>For a judge to check (new or changed)</b></p><ul>"
              + "".join(_row(e, link) for e in needs[:DIGEST_MAX])
              + (f"<li>and {len(needs) - DIGEST_MAX} more in the index</li>" if len(needs) > DIGEST_MAX else "") + "</ul>")
    others = [e for e in new if e not in needs]
    if others:
        h += ("<p style='margin-bottom:4px'><b>New</b></p><ul>" + "".join(_row(e, link) for e in others[:DIGEST_MAX])
              + (f"<li>and {len(others) - DIGEST_MAX} more in the index</li>" if len(others) > DIGEST_MAX else "") + "</ul>")
    if index_link:
        h += f'<p><a href="{index_link}">Open the index in Box</a></p>'
    return subject, "\n".join(text), _wrap(h)


def answer(text: str, entries: list[dict], link, why: dict | None = None, total: int = 0) -> tuple[str, str]:
    """A reply: the answer, then one line per entry it names, with the reason and a Box link."""
    why = why or {}

    def reason(e):
        return f": {why[e['id']]}" if why.get(e["id"]) else ""

    lines = [f"- {title(e)}{reason(e)}" + (f" ({link(e['box_dossier_id'])})" if e.get("box_dossier_id") else "")
             for e in entries]
    n = len(entries)
    count = ""
    if why and entries:
        count = (f"The first {n} of {total} entries (all of them are in INDEX.md):" if total > n
                 else f"{n} entr{'y' if n == 1 else 'ies'}:")
    t = text + ("\n\n" + (count + "\n" if count else "") + "\n".join(lines) if lines else "")
    h = "".join(f"<p>{html.escape(p)}</p>" for p in text.split("\n\n") if p.strip())
    if count:
        h += f"<p style='margin-bottom:4px'><b>{count}</b></p>"
    if entries and why:
        items = []
        for e in entries:
            name = html.escape(title(e))
            if e.get("box_dossier_id"):
                name = f'<a href="{link(e["box_dossier_id"])}">{name}</a>'
            items.append(f"<li>{name}{html.escape(reason(e))}</li>")
        h += "<ul>" + "".join(items) + "</ul>"
    elif entries:
        h += "<ul>" + "".join(_row(e, link) for e in entries) + "</ul>"
    return t, _wrap(h)


def added(entries: list[dict], link, known: set | None = None) -> tuple[str, str]:
    if not entries:
        return answer("I couldn't find a post or GitHub link in that email, so nothing was added.", [], link)
    n = len(entries)
    known = known or set()
    old = sum(1 for e in entries if e["id"] in known)
    rule_note = (f"Each is checked against the {len(RULES)} rules; a rule is yes or no only at 80% confidence, "
                 "anything less is left for a judge.")
    if old == n:
        head = (f"I already have {'this entry' if n == 1 else f'these {n} entries'}. Here's where "
                f"{'it stands' if n == 1 else 'they stand'}. {rule_note}")
    elif old == 0:
        head = (f"Thanks, I added {'this entry' if n == 1 else f'these {n} entries'} and checked "
                f"{'it' if n == 1 else 'them'} against the {len(RULES)} rules. A rule is yes or no only at 80% "
                "confidence; anything less is left for a judge.")
    else:
        head = f"Thanks: {n - old} new, checked now; {old} I already had. {rule_note}"
    text, items = [head, ""], []
    for e in entries:
        calls = rule_calls(e, 0.8)
        rules = " · ".join(f"{MARK[calls[k]]} {RULE_LABELS[k][:1].lower() + RULE_LABELS[k][1:]}" for k in RULES if k in calls)
        need = e.get("needs_human") or []
        href = link(e["box_dossier_id"]) if e.get("box_dossier_id") else None
        seen = f" (already had it; checked {(e.get('checked_at') or '')[:10]})" if e["id"] in known else ""
        text += [f"{title(e)}{seen}: {e.get('one_liner') or ''}", f"  {rules}",
                 "  " + ("For a judge to check: " + "; ".join(need) if need else "Nothing for a judge to check."),
                 *([f"  Full notes: {href}"] if href else []), ""]
        name = f'<a href="{href}">{html.escape(title(e))}</a>' if href else html.escape(title(e))
        items.append(
            f"<li style='margin-bottom:10px'><b>{name}</b>{html.escape(seen)}: {html.escape(e.get('one_liner') or '')}"
            f"<br><span style='color:#555'>{html.escape(rules)}</span><br>"
            + (f"<span style='color:#a0522d'>For a judge to check: {html.escape('; '.join(need))}</span>" if need
               else "<span style='color:#2f6f3e'>Nothing for a judge to check.</span>") + "</li>")
    legend = "✓ yes · ✗ no · ? unclear"
    return "\n".join(text + [legend]), _wrap(f"<p>{html.escape(head)}</p><ul>{''.join(items)}</ul>"
                                               f"<p style='color:#777;font-size:12px'>{legend}</p>")
