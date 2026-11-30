"""Exact lists for questions that are really filters on First Pass's records.

The model only picks the filter (``{"all": [...]}`` or ``{"any": [...]}``);
First Pass applies it to every checked entry, so the list is complete and the
count is exact. Each condition is one small dict:

- ``{"needs_human": true}``: at least one thing a judge should look at
- ``{"rule": "uses_connector", "is": "no"}``: a rule's result (yes, no, needs a human)
- ``{"connector": "Pinecone"}``: reaches that connector through the gateway
- ``{"connectors_at_least": 2}``: reaches that many connectors through the gateway
- ``{"tag": "email"}``: has that topic tag
- ``{"weird_at_least": 0.7}``: weirdness score
- ``{"check": "secrets", "is": "fail"}``: a code check's result (pass, fail, unsure, info)
- ``{"has_repo": false}``: no GitHub repo found
"""

from __future__ import annotations

from .config import RULE_LABELS, RULES, TAGS
from .report import connectors, rule_calls

RESULT = {"yes": "pass", "no": "fail", "needs a human": "unsure", "unsure": "unsure",
          "pass": "pass", "fail": "fail"}
SAY = {"pass": "yes", "fail": "no", "unsure": "needs a human"}
CHECKS = {"code", "created", "fork", "history", "read", "gateway", "sprite", "connectors", "secrets", "fixtures",
          "env_keys", "injection", "readme", "tests", "live"}


class BadFilter(ValueError):
    pass


def _norm(s) -> str:
    return str(s or "").lower().replace(" ", "").replace("_", "").replace("-", "")


def _conds(spec) -> tuple[str, list[dict]]:
    if not isinstance(spec, dict):
        raise BadFilter("filter must be an object")
    mode = "any" if "any" in spec else "all"
    conds = spec.get(mode)
    if conds is None:  # a single bare condition
        conds = [spec]
    if not isinstance(conds, list) or not conds or not all(isinstance(c, dict) for c in conds):
        raise BadFilter("filter needs a list of conditions")
    for c in conds:
        _check(c)
    return mode, conds


def _check(c: dict) -> None:
    if "rule" in c:
        if c["rule"] not in RULES or str(c.get("is", "")).lower() not in RESULT:
            raise BadFilter(f"bad rule condition {c}")
    elif "check" in c:
        if c["check"] not in CHECKS or str(c.get("is", "")).lower() not in {"pass", "fail", "unsure", "info"}:
            raise BadFilter(f"bad check condition {c}")
    elif "tag" in c:
        if c["tag"] not in TAGS:
            raise BadFilter(f"unknown tag {c['tag']}")
    elif "connectors_at_least" in c or "weird_at_least" in c:
        try:
            float(c.get("connectors_at_least", c.get("weird_at_least")))
        except (TypeError, ValueError):
            raise BadFilter(f"bad number in {c}") from None
    elif not ({"needs_human", "connector", "has_repo"} & set(c)):
        raise BadFilter(f"unknown condition {c}")


def _hit(e: dict, c: dict, sure: float) -> str | None:
    """The reason ``e`` meets ``c``, or None when it doesn't."""
    if "needs_human" in c:
        need = e.get("needs_human") or []
        if bool(need) == bool(c["needs_human"]):
            return "; ".join(need) if need else "nothing needs a human"
        return None
    if "rule" in c:
        got = rule_calls(e, sure).get(c["rule"], "unsure")
        if got == RESULT[str(c["is"]).lower()]:
            p = (e.get("rules") or {}).get(c["rule"])
            return f"{RULE_LABELS[c['rule']]}: {SAY[got]}" + (f" ({round(float(p) * 100)}%)" if p is not None else "")
        return None
    if "connector" in c or "connectors_at_least" in c:
        via, _ = connectors(e)
        if "connector" in c and _norm(c["connector"]) not in {_norm(v) for v in via}:
            return None
        if "connectors_at_least" in c and len(via) < float(c["connectors_at_least"]):
            return None
        return "connectors: " + ", ".join(via)
    if "tag" in c:
        return f"tagged {c['tag']}" if c["tag"] in (e.get("tags") or []) else None
    if "weird_at_least" in c:
        w = float(e.get("weird") or 0)
        return f"weird {round(w * 100)}%" if w >= float(c["weird_at_least"]) else None
    if "check" in c:
        chk = next((x for x in e.get("checks") or [] if x.get("id") == c["check"]), None)
        if chk and chk.get("result") == str(c["is"]).lower():
            return f"{chk.get('label', c['check'])}: {chk.get('result')} ({str(chk.get('evidence') or '')[:120]})"
        return None
    if "has_repo" in c:
        return ("repo " + e["repo"] if e.get("repo") else "no repo found") if bool(e.get("repo")) == bool(c["has_repo"]) else None
    return None


def select(entries: list[dict], spec: dict, sure: float) -> tuple[list[dict], dict[int, str]]:
    """The entries that match ``spec``, in order, and the reason for each."""
    mode, conds = _conds(spec)
    out, why = [], {}
    for e in entries:
        reasons = [_hit(e, c, sure) for c in conds]
        ok = all(r is not None for r in reasons) if mode == "all" else any(r is not None for r in reasons)
        if ok:
            out.append(e)
            why[e["id"]] = "; ".join(dict.fromkeys(r for r in reasons if r))
    return out, why
