"""Tiny HTTP helper on the standard library, with retries for flaky upstreams.

Links found in other people's posts and READMEs are untrusted. The brain
Sprite holds connector access, so it never fetches an arbitrary link: the
only untrusted URLs it touches are a single un-followed hop on a link
shortener (to read where it points) and a GET of a ``*.sprites.app`` page.
See ``safe_*`` below.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

UA = "firstpass/0.1 (hackathon first-pass agent)"


class HTTPError(Exception):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} from {url}: {body[:400]}")
        self.status = status
        self.body = body
        self.url = url

    def json(self) -> dict:
        try:
            return json.loads(self.body)
        except ValueError:
            return {}


class TooLarge(Exception):
    pass


RETRY_STATUS = {429, 500, 502, 503, 504, 529}


def request(
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    json_body=None,
    data: bytes | None = None,
    timeout: float = 90,
    retries: int = 3,
    raw: bool = False,
    max_bytes: int | None = None,
):
    hdrs = {"User-Agent": UA, "Accept": "application/json"}
    hdrs.update(headers or {})
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    last_exc: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if max_bytes is not None:
                    body = resp.read(max_bytes + 1)
                    if len(body) > max_bytes:
                        raise TooLarge(f"{url} is over {max_bytes // 1_000_000} MB")
                else:
                    body = resp.read()
            if raw:
                return body
            if not body:
                return None
            return json.loads(body)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            last_exc = HTTPError(e.code, body, url)
            if e.code in RETRY_STATUS and attempt < retries - 1:
                time.sleep(2**attempt)
                continue
            raise last_exc from None
        except (urllib.error.URLError, TimeoutError) as e:
            last_exc = e
            if attempt < retries - 1:
                time.sleep(2**attempt)
                continue
            raise
    raise last_exc  # pragma: no cover


def multipart(fields: dict[str, str], file_field: str, filename: str, content: bytes):
    boundary = uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )
    safe_name = filename.replace('"', "'")
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
        f'filename="{safe_name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
    )
    parts.append(content)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


# ----------------------------------------------------- untrusted links
SHORTENERS = {"t.co", "bit.ly", "buff.ly", "lnkd.in", "tinyurl.com", "dub.sh", "go.bsky.app"}
SPRITE_PAGE = re.compile(r"^https://[a-z0-9][a-z0-9-]{0,62}\.sprites\.app(/[^\s]*)?$", re.I)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def safe_unshorten(url: str, timeout: float = 8) -> str:
    """Where a short link points, read from its Location header (never followed)."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host not in SHORTENERS:
        return url
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.headers.get("Location") or url
    except urllib.error.HTTPError as e:  # 301/302 arrive here when not followed
        return e.headers.get("Location") or url
    except (urllib.error.URLError, TimeoutError, ValueError):
        return url


def safe_probe(url: str, timeout: float = 12) -> dict:
    """GET a public Sprite page once. Anything that isn't *.sprites.app is refused."""
    if not SPRITE_PAGE.match(url):
        return {"url": url, "ok": False, "status": None, "note": "not a sprites.app URL, not fetched"}
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    started = time.time()
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(4000).decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        status, body = e.code, ""
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"url": url, "ok": False, "status": None, "note": f"no answer ({type(e).__name__})"}
    title = re.search(r"(?is)<title>(.*?)</title>", body)
    return {
        "url": url, "status": status, "ok": 200 <= status < 400,
        "seconds": round(time.time() - started, 1),
        "title": re.sub(r"\s+", " ", title.group(1)).strip()[:80] if title else None,
    }
