"""Where entries come from, turned into one shape: a *post*.

A post is ``{url, source, author, author_name, text, created_at, links}``.
Sources: X (through Exa or an Apify Actor), GitHub repository search, the Fly.io
community forum, Bluesky's public search, and links a judge forwards by email.
"""

from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from . import net

URL = re.compile(r"https?://[^\s<>\"'\)\]]+", re.I)
GITHUB_REPO = re.compile(r"(?i)\bgithub\.com/([a-z0-9](?:[a-z0-9-]{0,38}))/([a-z0-9._-]{1,100})")
SPRITE_URL = re.compile(r"(?i)\bhttps://[a-z0-9][a-z0-9-]{0,62}\.sprites\.app\b[^\s<>\"'\)\]]*")
NOT_OWNERS = {
    "orgs", "sponsors", "features", "topics", "marketplace", "settings", "login", "about", "pricing",
    "apps", "collections", "enterprise", "explore", "notifications", "search", "trending", "users",
    "site", "security", "readme", "codespaces", "customer-stories", "events",
}
POST_URL = re.compile(
    r"(?i)^https?://(?:www\.)?(?:x\.com|twitter\.com|bsky\.app|linkedin\.com|reddit\.com|old\.reddit\.com|community\.fly\.io)/\S+$")


def repos_in(text: str) -> list[str]:
    """``owner/name`` for every GitHub repo linked in the text, in order, lower-cased."""
    out = []
    for owner, name in GITHUB_REPO.findall(text or ""):
        name = re.sub(r"\.git$", "", name.rstrip(".,;:!?"))
        if owner.lower() in NOT_OWNERS or not name or name.startswith("."):
            continue
        full = f"{owner}/{name}".lower()
        if full not in out:
            out.append(full)
    return out


def sprite_urls_in(text: str) -> list[str]:
    out = []
    for u in SPRITE_URL.findall(text or ""):
        u = u.rstrip(".,;:!?")
        if u not in out:
            out.append(u)
    return out


def urls_in(node) -> list[str]:
    """Every URL in a nested JSON value (Apify items put links in different places)."""
    found: list[str] = []

    def walk(v):
        if isinstance(v, str):
            for u in URL.findall(v):
                u = u.rstrip(".,;:!?")
                if u not in found:
                    found.append(u)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(node)
    return found


def expand(links: list[str], unshorten=net.safe_unshorten) -> list[str]:
    out = []
    for u in links:
        u = unshorten(u)
        if u not in out:
            out.append(u)
    return out


def _iso(value) -> str | None:
    if not value:
        return None
    s = str(value)
    for parse in (
        lambda x: datetime.fromisoformat(x.replace("Z", "+00:00")),
        parsedate_to_datetime,
        lambda x: datetime.strptime(x, "%a %b %d %H:%M:%S %z %Y"),
    ):
        try:
            d = parse(s)
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            return d.astimezone(timezone.utc).isoformat(timespec="seconds")
        except (ValueError, TypeError):
            continue
    return None


# ----------------------------------------------------------------------- X
def from_apify(item: dict, unshorten=net.safe_unshorten) -> dict | None:
    """One Apify tweet item -> post. Retweets are dropped."""
    if item.get("isRetweet") or item.get("retweeted_tweet") or item.get("noResults"):
        return None
    url = item.get("url") or item.get("twitterUrl")
    text = item.get("fullText") or item.get("text") or ""
    author = item.get("author") or {}
    handle = (author.get("userName") or author.get("screen_name") or "").lstrip("@")
    if not url or not text:
        return None
    url = url.replace("twitter.com/", "x.com/")
    links = [u for u in urls_in({k: v for k, v in item.items() if k not in ("author", "url", "twitterUrl")})
             if "x.com/" not in u and "twitter.com/" not in u and "pbs.twimg.com" not in u]
    return {
        "url": url, "source": "x", "author": handle.lower(), "author_name": author.get("name") or handle,
        "text": text, "created_at": _iso(item.get("createdAt")), "links": expand(links, unshorten),
    }


STATUS_URL = re.compile(r"(?i)^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([a-z0-9_]{1,15})/status/(\d+)")


def from_exa(item: dict, since: str, unshorten=net.safe_unshorten) -> dict | None:
    """One Exa ``tweet`` result -> post. Not a post URL, a retweet, or older than ``since`` -> None."""
    m = STATUS_URL.match(item.get("url") or "")
    text = (item.get("text") or item.get("title") or "").strip()
    if not m or not text or re.match(r"(?i)^RT @", text):
        return None
    created = _iso(item.get("publishedDate"))
    if created and created[:10] < since:
        return None
    handle = m.group(1).lower()
    links = [u for u in urls_in(text) if "x.com/" not in u and "twitter.com/" not in u and "pbs.twimg.com" not in u]
    return {
        "url": f"https://x.com/{handle}/status/{m.group(2)}", "source": "x", "author": handle,
        "author_name": (item.get("author") or handle).lstrip("@"), "text": text, "created_at": created,
        "links": expand(links, unshorten),
    }


# ------------------------------------------------------------------ GitHub
def from_github_repo(repo: dict) -> dict:
    """A repo found by search is a post with no text but its description."""
    full = repo["full_name"].lower()
    return {
        "url": repo["html_url"], "source": "github", "full_name": repo["full_name"],
        "author": repo.get("owner", {}).get("login", "").lower(),
        "author_name": repo.get("owner", {}).get("login", ""),
        "text": repo.get("description") or "", "created_at": _iso(repo.get("created_at")),
        "size_kb": repo.get("size"),
        "links": [f"https://github.com/{full}"] + ([repo["homepage"]] if repo.get("homepage") else []),
    }


# ----------------------------------------------------------------- Bluesky
def bluesky_search(query: str, since: str, limit: int = 50) -> list[dict]:
    """Bluesky's public AppView search. It may want auth; callers treat errors as 'no posts'."""
    url = (f"https://api.bsky.app/xrpc/app.bsky.feed.searchPosts?q={urllib.parse.quote(query)}"
           f"&sort=latest&limit={limit}&since={since}T00:00:00Z")
    res = net.request("GET", url, retries=1, timeout=20) or {}
    out = []
    for p in res.get("posts", []):
        rec = p.get("record", {})
        handle = p.get("author", {}).get("handle", "")
        rkey = p.get("uri", "").rsplit("/", 1)[-1]
        out.append({
            "url": f"https://bsky.app/profile/{handle}/post/{rkey}", "source": "bluesky",
            "author": "bsky:" + handle.lower(), "author_name": p.get("author", {}).get("displayName") or handle,
            "text": rec.get("text", ""), "created_at": _iso(rec.get("createdAt")),
            "links": urls_in([rec.get("facets"), rec.get("embed"), p.get("embed")]),
        })
    return out


# ------------------------------------------------------------ Fly forum
HREF = re.compile(r'(?i)<a\s[^>]*href="(https?://[^"]+)"')
TAG = re.compile(r"<[^>]+>")


def forum_search(base: str, query: str, since: str, *, get=None, limit: int = 30) -> list[dict]:
    """Topics on a Discourse forum (community.fly.io) matching ``query`` since ``since``.

    Only ``base`` is ever fetched: its public search, then each topic's first
    post for the full text and links. Links in the post are recorded, not opened.
    """
    get = get or (lambda url: net.request("GET", url, retries=2, timeout=20, headers={"Accept": "application/json"}))
    base = base.rstrip("/")
    q = urllib.parse.quote(f"{query} after:{since} order:latest")
    found = get(f"{base}/search.json?q={q}") or {}
    out = []
    for topic in (found.get("topics") or [])[:limit]:
        tid = topic.get("id")
        if not isinstance(tid, int):
            continue
        post = from_forum_topic(base, get(f"{base}/t/{tid}.json") or {})
        if post:
            out.append(post)
    return out


def from_forum_topic(base: str, topic: dict) -> dict | None:
    """A Discourse topic's JSON -> post, from its title and first post."""
    first = next((p for p in (topic.get("post_stream") or {}).get("posts") or [] if p.get("post_number") == 1), None)
    if not first or not topic.get("id"):
        return None
    cooked = first.get("cooked") or ""
    body = re.sub(r"\s+", " ", TAG.sub(" ", cooked)).strip()
    links = []
    for u in HREF.findall(cooked):
        u = u.replace("&amp;", "&")
        if "discourse-cdn.com" not in u and not u.startswith(base) and u not in links:
            links.append(u)
    user = (first.get("username") or "").lower()
    return {
        "url": f"{base}/t/{topic.get('slug') or 'topic'}/{topic['id']}", "source": "forum",
        "author": f"forum:{user}" if user else "", "author_name": first.get("name") or user,
        "text": f"{topic.get('title') or ''}\n\n{body}"[:4000], "created_at": _iso(first.get("created_at")),
        "links": links[:40],
    }


# ------------------------------------------------------------------- email
def from_email(text: str, sender: str, received_at: str | None) -> list[dict]:
    """Links a judge forwards. Each post or repo link becomes one post."""
    links = expand(urls_in(text))
    posts = [u for u in links if POST_URL.match(u)]
    repos = repos_in(" ".join(links) + " " + text)
    others = [u for u in links if u not in posts and not GITHUB_REPO.search(u)]
    out = []
    if posts:
        for u in posts:
            out.append({"url": u.split("?")[0], "source": "email", "author": _author_from_url(u),
                        "author_name": _author_from_url(u), "text": text[:4000], "created_at": received_at,
                        "links": [f"https://github.com/{r}" for r in repos] + others, "forwarded_by": sender})
    else:
        for r in repos:
            out.append({"url": f"https://github.com/{r}", "source": "email", "author": r.split("/")[0],
                        "author_name": r.split("/")[0], "text": text[:4000], "created_at": received_at,
                        "links": [f"https://github.com/{r}"] + others, "forwarded_by": sender})
    return out


def _author_from_url(u: str) -> str:
    m = re.match(r"(?i)https?://(?:www\.)?(?:x|twitter)\.com/([^/?#]+)", u)
    if m:
        return m.group(1).lower()
    m = re.match(r"(?i)https?://bsky\.app/profile/([^/?#]+)", u)
    if m:
        return "bsky:" + m.group(1).lower()
    return ""


def mentions_event(post: dict, tag: str, keyword: str = "hacksgiving") -> bool:
    t = (post.get("text") or "").lower()
    return (keyword.lower() in t if keyword else False) or (f"@{tag}" in t and bool(re.search(r"\b(sprites?|agent)\b", t)))
