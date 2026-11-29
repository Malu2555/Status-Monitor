"""Outbound network safety: SSRF guard and a conservative HTTP client.

Every server-side request to a user-supplied URL (monitors, crawls, notification
webhooks) must go through this module. It rejects non-HTTP schemes, resolves the
hostname and requires every resolved address to be globally routable, which
blocks loopback, private ranges, link-local/metadata endpoints and multicast.

Resolution happens once per request and the connection is **pinned to the
validated address** — the Host header and TLS SNI keep the original hostname —
so a DNS-rebinding hostname cannot pass validation with a public address and
then connect to an internal one on the second lookup.
"""

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx


def validate_target_url(url: str) -> str:
    """Validate that ``url`` is an http(s) URL resolving only to public IPs."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// URLs are allowed.")
    host = parsed.hostname
    if not host:
        raise ValueError("The URL must include a hostname.")
    host = host.strip("[]")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        raise ValueError("The hostname could not be resolved.") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ValueError("URLs pointing to private, loopback or internal networks are not allowed.")
    return parsed.geturl()


@dataclass(frozen=True)
class PinnedTarget:
    """A validated URL plus the single address its connections must use."""

    url: str
    host: str
    port: int
    ip: str
    family: int
    https: bool

    def host_header(self) -> str:
        default_port = 443 if self.https else 80
        return self.host if self.port == default_port else f"{self.host}:{self.port}"


def resolve_pinned_target(url: str) -> PinnedTarget:
    """Validate ``url`` and resolve it exactly once to the IP to connect to.

    The returned address is the only one a connection may use, which is what
    defeats DNS rebinding between validation and connect time.
    """
    normalized = validate_target_url(url)
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").strip("[]")
    https = parsed.scheme == "https"
    port = parsed.port or (443 if https else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("The hostname could not be resolved.") from exc
    if not infos:
        raise ValueError("The hostname could not be resolved.")
    # Prefer IPv4 (universally reachable); fall back to the first validated IPv6.
    infos.sort(key=lambda info: 0 if info[0] == socket.AF_INET else 1)
    family, _, _, _, sockaddr = infos[0]
    return PinnedTarget(url=normalized, host=host, port=port, ip=str(sockaddr[0]), family=family, https=https)


def pinned_request_parts(target: PinnedTarget, headers: dict | None = None) -> tuple[str, dict, dict]:
    """URL (as a string), headers and extensions that dial the pinned IP as the real host.

    ``Host`` keeps virtual hosting working; ``sni_hostname`` keeps TLS SNI and
    certificate validation against the original hostname.
    """
    pinned_host = f"[{target.ip}]" if ":" in target.ip else target.ip
    pinned_url = str(httpx.URL(target.url).copy_with(host=pinned_host, port=target.port))
    merged = dict(headers or {})
    merged["Host"] = target.host_header()
    extensions = {"sni_hostname": target.host} if target.https else {}
    return pinned_url, merged, extensions


def safe_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict | None = None,
    json=None,
    timeout: float = 10.0,
    follow_redirects: bool = False,
) -> httpx.Response:
    """One request pinned to the validated address of ``url``."""
    target = resolve_pinned_target(url)
    pinned_url, merged, extensions = pinned_request_parts(target, headers)
    with httpx.Client(timeout=timeout, follow_redirects=follow_redirects) as client:
        return client.request(method, pinned_url, headers=merged, json=json, extensions=extensions)


def safe_post(url: str, *, json=None, headers=None, timeout: float = 10.0):
    """POST to a validated public URL; never follow redirects automatically."""
    response = safe_request(url, method="POST", headers=headers, json=json, timeout=timeout)
    response.raise_for_status()
    return response
