"""Entra-only credential with a per-scope token cache (no keys).

DefaultAzureCredential's Azure CLI hop can take more than its 10-second default on
Windows and doesn't cache tokens between calls, so long experiment loops fail. This
wrapper uses DefaultAzureCredential with a longer CLI timeout and reuses each token
until five minutes before it expires.
"""
from __future__ import annotations

import threading
import time

from azure.identity import DefaultAzureCredential


class CachedCredential:
    def __init__(self) -> None:
        self._inner = DefaultAzureCredential(process_timeout=60, exclude_interactive_browser_credential=True)
        self._cache: dict[tuple[str, ...], object] = {}
        self._lock = threading.Lock()

    def get_token(self, *scopes: str, **kwargs):
        with self._lock:
            token = self._cache.get(scopes)
            if token is None or token.expires_on - time.time() < 300:
                token = self._inner.get_token(*scopes, **kwargs)
                self._cache[scopes] = token
            return token

    def bearer(self, scope: str) -> str:
        return self.get_token(scope).token


_shared: CachedCredential | None = None


def credential() -> CachedCredential:
    global _shared
    if _shared is None:
        _shared = CachedCredential()
    return _shared
