"""Sprite-native helpers.

A Sprite pauses when nothing is happening. While the agent is in the middle
of filing documents it registers a short-lived *task* through the Sprite's
local API socket so the machine stays awake, renews it while work continues,
and deletes it when done so the Sprite can go back to sleep (and stop
costing money). Off a Sprite these helpers are no-ops.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import socket
import threading

SOCK = "/.sprite/api.sock"


def on_sprite() -> bool:
    return os.path.exists(SOCK)


class _UnixConn(http.client.HTTPConnection):
    def __init__(self, path: str):
        super().__init__("sprite", timeout=5)
        self._path = path

    def connect(self):  # pragma: no cover - only runs on a Sprite
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined]
        s.settimeout(5)
        s.connect(self._path)
        self.sock = s


def _call(method: str, path: str, body: dict | None = None) -> int | None:
    if not on_sprite():
        return None
    try:  # pragma: no cover - only runs on a Sprite
        conn = _UnixConn(SOCK)
        conn.request(
            method,
            path,
            body=json.dumps(body) if body is not None else None,
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status
    except OSError:
        return None


@contextlib.contextmanager
def stay_awake(name: str = "firstpass-work", expire: str = "5m", renew_every: float = 120):
    """Keep the Sprite awake for the duration of the block."""
    if not on_sprite():
        yield
        return
    _call("POST", "/v1/tasks", {"name": name, "expire": expire})  # pragma: no cover
    stop = threading.Event()  # pragma: no cover

    def renew():  # pragma: no cover
        while not stop.wait(renew_every):
            _call("PUT", f"/v1/tasks/{name}", {"expire": expire})

    t = threading.Thread(target=renew, daemon=True)  # pragma: no cover
    t.start()  # pragma: no cover
    try:  # pragma: no cover
        yield
    finally:  # pragma: no cover
        stop.set()
        _call("DELETE", f"/v1/tasks/{name}")
