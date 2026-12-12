"""Minimal JSON-over-HTTPS transport for provider adapters (stdlib only).

Errors are mapped onto the provider contract: timeouts, connection failures, HTTP 429
and 5xx are retryable (TransientProviderError); other HTTP errors are permanent
(ProviderError). Response bodies are size-capped and parsed as untrusted JSON. Secrets
passed in headers are never logged or included in error messages.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request

from .. import __version__
from .base import ProviderError, TransientProviderError

MAX_BYTES = 8 * 1024 * 1024
USER_AGENT = f"Atlas-research/{__version__} (local research app; read-only)"


def request_json(url: str, body: dict | None = None, headers: dict | None = None,
                 timeout: float = 15.0, max_bytes: int = MAX_BYTES):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        if code == 429 or code >= 500:
            raise TransientProviderError(f"HTTP {code} from {_host(url)}") from None
        raise ProviderError(f"HTTP {code} from {_host(url)}") from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
        reason = getattr(exc, "reason", exc)
        raise TransientProviderError(f"network error reaching {_host(url)}: {reason}") from None
    if len(raw) > max_bytes:
        raise ProviderError(f"response from {_host(url)} exceeds {max_bytes} bytes")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProviderError(f"invalid JSON from {_host(url)}") from None


def _host(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).netloc or "provider"
