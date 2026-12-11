"""Tier A HTTP helpers for protocol fixtures; no product routes, sessions or authorization policy."""

from __future__ import annotations

import base64
import http.client
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def request(url: str, *, method: str = "GET", json_body: object | None = None, data: bytes | None = None,
            headers: dict[str, str] | None = None, basic_auth: tuple[str, str] | None = None,
            bearer_token: str | None = None, timeout: float = 15.0) -> tuple[int, bytes]:
    request_headers = dict(headers or {})
    if json_body is not None:
        if data is not None:
            raise ValueError("Specify either json_body or data, not both.")
        data = json.dumps(json_body).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    if basic_auth is not None:
        raw = f"{basic_auth[0]}:{basic_auth[1]}".encode("utf-8")
        request_headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
    if bearer_token is not None:
        request_headers["Authorization"] = f"Bearer {bearer_token}"
    req = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as response:
            return response.status, response.read()
    except HTTPError as error:
        with error:
            return error.code, error.read()
    except (URLError, OSError, http.client.HTTPException):
        return 0, b""


def probe(url: str, *, timeout: float = 10) -> dict[str, object]:
    try:
        with urlopen(url, timeout=timeout) as response:
            return {"url": url, "status": response.status, "ok": response.status == 200}
    except HTTPError as error:
        with error:
            return {"url": url, "status": error.code, "ok": False, "error": str(error)}
    except (URLError, OSError, http.client.HTTPException) as error:
        return {"url": url, "status": None, "ok": False, "error": str(getattr(error, "reason", error))}
