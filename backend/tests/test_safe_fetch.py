from __future__ import annotations

import socket
from typing import Any

import httpx
import pytest

from editorial_os_api.net.safe_fetch import (
    FetchedPage,
    FetchError,
    FetchTimeoutError,
    FetchTransportError,
    UnsafeUrlError,
    UnsupportedContentTypeError,
    assert_public_url,
    fetch_public,
    fetch_public_html,
)

PUBLIC_IP = "93.184.216.34"


def _resolver_for(*addresses: str, seen: list[str] | None = None) -> Any:
    def resolve(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        if seen is not None:
            seen.append(host)
        family = socket.AF_INET6 if ":" in addresses[0] else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    return resolve


def _client(handler: Any, **kwargs: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), **kwargs)


# --- content encoding / decompression bombs ---------------------------------------------------


def test_requests_identity_encoding_and_closes_connection_per_hop() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(302, headers={"location": "https://other.example/x"})
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<html></html>")

    fetch_public_html(
        "https://example.com/", client=_client(handler), resolver=_resolver_for(PUBLIC_IP)
    )
    assert len(seen) == 2
    for request in seen:
        assert request.headers["accept-encoding"] == "identity"
        assert request.headers["connection"] == "close"


class _TrackedStream(httpx.SyncByteStream):
    def __init__(self) -> None:
        self.iterated = False

    def __iter__(self) -> Any:
        self.iterated = True
        yield b"0" * 64


@pytest.mark.parametrize("encoding", ["gzip", "zstd", "br", "deflate", "gzip, identity"])
def test_compressed_responses_are_rejected_before_any_body_is_read(encoding: str) -> None:
    stream = _TrackedStream()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html", "content-encoding": encoding},
            stream=stream,
        )

    with pytest.raises(UnsupportedContentTypeError):
        fetch_public_html(
            "https://example.com/", client=_client(handler), resolver=_resolver_for(PUBLIC_IP)
        )
    assert stream.iterated is False


def test_identity_content_encoding_is_accepted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html", "content-encoding": "identity"},
            text="<html>ok</html>",
        )

    page = fetch_public_html(
        "https://example.com/", client=_client(handler), resolver=_resolver_for(PUBLIC_IP)
    )
    assert page.text == "<html>ok</html>"


# --- generic fetch -----------------------------------------------------------------------------


def test_fetch_public_enforces_caller_content_types_and_reports_raw_header() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "application/rss+xml; charset=utf-8"}, text="<rss/>"
        )

    resolver = _resolver_for(PUBLIC_IP)
    page = fetch_public(
        "https://example.com/feed",
        allowed_content_types=("application/rss+xml",),
        client=_client(handler),
        resolver=resolver,
    )
    assert isinstance(page, FetchedPage)
    assert page.content_type == "application/rss+xml"
    assert page.raw_content_type == "application/rss+xml; charset=utf-8"
    with pytest.raises(UnsupportedContentTypeError):
        fetch_public(
            "https://example.com/feed",
            allowed_content_types=("text/html",),
            client=_client(handler),
            resolver=resolver,
        )
    assert fetch_public(
        "https://example.com/feed",
        allowed_content_types=None,
        client=_client(handler),
        resolver=resolver,
    ).text == "<rss/>"


def test_fetch_public_ignores_client_level_redirect_following() -> None:
    requested: list[str] = []

    def resolver(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        address = "169.254.169.254" if host == "169.254.169.254" else PUBLIC_IP
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.host)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"})

    with pytest.raises(UnsafeUrlError):
        fetch_public(
            "https://example.com/feed",
            allowed_content_types=None,
            client=_client(handler, follow_redirects=True),
            resolver=resolver,
        )
    assert requested == [PUBLIC_IP]


def test_fetch_public_exposes_http_status_and_timeouts() -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    resolver = _resolver_for(PUBLIC_IP)
    with pytest.raises(FetchTransportError) as excinfo:
        fetch_public(
            "https://example.com/", allowed_content_types=None, client=_client(failing),
            resolver=resolver,
        )
    assert excinfo.value.status == 503
    with pytest.raises(FetchTimeoutError):
        fetch_public(
            "https://example.com/", allowed_content_types=None, client=_client(slow),
            resolver=resolver,
        )


# --- IPv6 forms that embed IPv4 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::a00:1",  # NAT64 -> 10.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 -> 169.254.169.254
        "64:ff9b::7f00:1",  # NAT64 -> 127.0.0.1
        "64:ff9b:1::a00:1",  # local-use NAT64
        "::a00:1",  # IPv4-compatible -> 10.0.0.1
        "::ffff:0:a9fe:a9fe",  # IPv4-translated -> 169.254.169.254
        "2002:a9fe:a9fe::1",  # 6to4 -> 169.254.169.254
        "2002:7f00:1::1",  # 6to4 -> 127.0.0.1
    ],
)
def test_ipv6_embedding_non_public_ipv4_is_rejected(address: str) -> None:
    with pytest.raises(UnsafeUrlError):
        assert_public_url("https://example.com/", resolver=_resolver_for(address))


def test_ipv6_embedding_public_ipv4_is_accepted() -> None:
    assert assert_public_url(
        "https://example.com/", resolver=_resolver_for("64:ff9b::5db8:d822")
    ) == ["64:ff9b::5db8:d822"]


# --- hostnames -----------------------------------------------------------------------------------


def test_non_ascii_redirect_host_is_idna_encoded_for_resolution_and_host_header() -> None:
    resolved: list[str] = []
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(
                302, headers=[(b"location", "https://münchen.example/pfad".encode())]
            )
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<html></html>")

    page = fetch_public_html(
        "https://example.com/",
        client=_client(handler),
        resolver=_resolver_for(PUBLIC_IP, seen=resolved),
    )
    assert resolved[-1] == "xn--mnchen-3ya.example"
    assert seen[1].headers["host"] == "xn--mnchen-3ya.example"
    assert seen[1].extensions["sni_hostname"] == "xn--mnchen-3ya.example"
    assert page.status == 200


def test_unencodable_hostname_is_an_unsafe_url_not_a_crash() -> None:
    url = "https://" + "ü" * 70 + ".example/"
    with pytest.raises(UnsafeUrlError):
        assert_public_url(url, resolver=_resolver_for(PUBLIC_IP))
    with pytest.raises(UnsafeUrlError):
        fetch_public_html(url, resolver=_resolver_for(PUBLIC_IP))


def test_unencodable_redirect_hostname_is_a_fetch_error_not_a_crash() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        location = ("https://" + "ü" * 70 + ".example/").encode()
        return httpx.Response(302, headers=[(b"location", location)])

    with pytest.raises(FetchError):
        fetch_public_html(
            "https://example.com/", client=_client(handler), resolver=_resolver_for(PUBLIC_IP)
        )
