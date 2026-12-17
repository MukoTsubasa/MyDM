"""Process-wide urllib proxy configuration."""

from __future__ import annotations

import urllib.request
import ssl
from functools import lru_cache


@lru_cache(maxsize=1)
def _tls_context() -> ssl.SSLContext:
    return ssl.create_default_context()


class _SelectiveProxyHandler(urllib.request.ProxyHandler):
    """ProxyHandler that skips configured host patterns."""

    def __init__(self, proxies: dict[str, str], patterns: list[str]):
        super().__init__(proxies)
        self.patterns = patterns

    def proxy_open(self, req, proxy, proxy_type):
        host = (req.host or "").lower()
        for pattern in self.patterns:
            if pattern.startswith("*."):
                if host.endswith(pattern[1:]) or host == pattern[2:]:
                    return None
            elif host == pattern or host.endswith("." + pattern):
                return None
        return super().proxy_open(req, proxy, proxy_type)


def configure_proxy(proxy_url: str = "", bypass: str = "") -> None:
    """Install (or clear) the HTTP(S) proxy used by every urllib request.

    ``bypass`` accepts a semicolon/space/comma separated list of host patterns
    such as ``localhost;*.internal.test``.
    """
    proxy_url = (proxy_url or "").strip()
    if not proxy_url:
        urllib.request.install_opener(
            urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                        urllib.request.HTTPSHandler(
                                            context=_tls_context())))
        return
    patterns = [p.strip().lower() for p in
                bypass.replace(",", ";").replace(" ", ";").split(";") if p.strip()]
    handler = _SelectiveProxyHandler({"http": proxy_url, "https": proxy_url}, patterns)
    urllib.request.install_opener(urllib.request.build_opener(
        handler, urllib.request.HTTPSHandler(context=_tls_context())))
