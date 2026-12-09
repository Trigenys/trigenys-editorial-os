"""SSRF-resistant HTTP fetch for operator-supplied URLs.

Every hop (including redirects) is validated before a connection is made: only
http/https on ports 80/443, no credentials, and every resolved address must be
globally routable. The validated address is then pinned for the connection (Host
header and TLS SNI keep the original hostname), so a second DNS lookup cannot
redirect the request to an internal address between validation and connect.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from editorial_os_api.scout.contracts import FetchPolicy

Resolver = Callable[..., Sequence[tuple[Any, ...]]]

ALLOWED_PORTS = frozenset({80, 443})
_DEFAULT_PORT = {"http": 80, "https": 443}
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CHUNK_BYTES = 16_384


class FetchError(Exception):
    """Base class for failures of a guarded fetch."""


class UnsafeUrlError(FetchError, ValueError):
    """The URL is not a publicly routable http(s) destination."""


class FetchTooLargeError(FetchError):
    """The response body exceeded the configured size cap."""


class UnsupportedContentTypeError(FetchError):
    """The response is not an HTML document."""


class FetchTransportError(FetchError):
    """Network failure, timeout, redirect loop or HTTP error status."""


@dataclass(frozen=True)
class FetchedPage:
    final_url: str
    status: int
    content_type: str
    text: str


def _ip_is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def assert_public_url(url: str, *, resolver: Resolver = socket.getaddrinfo) -> list[str]:
    """Return the validated addresses of ``url`` or raise ``UnsafeUrlError``."""

    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise UnsafeUrlError("URL is malformed.") from exc
    if parts.scheme not in _DEFAULT_PORT:
        raise UnsafeUrlError("Only http and https URLs are allowed.")
    if not host:
        raise UnsafeUrlError("URL has no host.")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrlError("URLs with credentials are not allowed.")
    effective_port = port or _DEFAULT_PORT[parts.scheme]
    if effective_port not in ALLOWED_PORTS:
        raise UnsafeUrlError("Only ports 80 and 443 are allowed.")

    try:
        infos = resolver(host, effective_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeUrlError("Host could not be resolved.") from exc

    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if not isinstance(sockaddr, tuple) or not sockaddr:
            continue
        address = str(sockaddr[0])
        if not _ip_is_public(address):
            raise UnsafeUrlError("URL is not publicly routable.")
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise UnsafeUrlError("Host could not be resolved.")
    return addresses


def _pinned_request(url: str, address: str) -> tuple[httpx.URL, dict[str, str], dict[str, object]]:
    parts = urlsplit(url)
    hostname = parts.hostname or ""
    port = parts.port
    default_port = _DEFAULT_PORT[parts.scheme]
    host_header = hostname if port in (None, default_port) else f"{hostname}:{port}"
    if ":" in hostname:
        host_header = f"[{hostname}]" + host_header[len(hostname) :]
    pinned = httpx.URL(url).copy_with(host=address)
    extensions: dict[str, object] = {}
    if parts.scheme == "https":
        extensions["sni_hostname"] = hostname
    return pinned, {"Host": host_header}, extensions


def fetch_public_html(
    url: str,
    *,
    max_bytes: int = 2_000_000,
    timeout: float = 10.0,
    max_redirects: int = 3,
    user_agent: str | None = None,
    client: httpx.Client | None = None,
    resolver: Resolver = socket.getaddrinfo,
) -> FetchedPage:
    """Fetch an HTML page from a public host with redirect, size and type guards."""

    headers = {
        "User-Agent": user_agent or FetchPolicy().user_agent,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
    }
    owned = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)
    try:
        current = url
        for _ in range(max_redirects + 1):
            addresses = assert_public_url(current, resolver=resolver)
            location = _fetch_hop(http, current, addresses, headers, max_bytes, timeout)
            if isinstance(location, FetchedPage):
                return location
            current = urljoin(current, location)
        raise FetchTransportError("Too many redirects.")
    finally:
        if owned:
            http.close()


def _fetch_hop(
    http: httpx.Client,
    url: str,
    addresses: list[str],
    headers: dict[str, str],
    max_bytes: int,
    timeout: float,
) -> FetchedPage | str:
    last_error: Exception | None = None
    for address in addresses:
        pinned, host_headers, extensions = _pinned_request(url, address)
        try:
            with http.stream(
                "GET",
                pinned,
                headers={**headers, **host_headers},
                extensions=extensions,
                timeout=timeout,
            ) as response:
                return _read_response(response, url, max_bytes)
        except httpx.ConnectError as exc:
            last_error = exc
            continue
        except httpx.HTTPError as exc:
            raise FetchTransportError(f"Request failed: {type(exc).__name__}.") from exc
    raise FetchTransportError("Could not connect to host.") from last_error


def _read_response(response: httpx.Response, url: str, max_bytes: int) -> FetchedPage | str:
    if response.status_code in _REDIRECT_STATUSES:
        location = response.headers.get("location")
        if not location:
            raise FetchTransportError("Redirect without a location.")
        return location
    if response.status_code >= 400:
        raise FetchTransportError(f"Upstream returned HTTP {response.status_code}.")

    content_type = response.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in _HTML_TYPES:
        raise UnsupportedContentTypeError("Response is not an HTML document.")
    declared = response.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
        raise FetchTooLargeError("Response is larger than the allowed size.")

    body = bytearray()
    for chunk in response.iter_bytes(_CHUNK_BYTES):
        body.extend(chunk)
        if len(body) > max_bytes:
            raise FetchTooLargeError("Response is larger than the allowed size.")
    encoding = response.charset_encoding or "utf-8"
    try:
        text = bytes(body).decode(encoding, errors="replace")
    except LookupError:
        text = bytes(body).decode("utf-8", errors="replace")
    return FetchedPage(
        final_url=url,
        status=response.status_code,
        content_type=media_type,
        text=text,
    )
