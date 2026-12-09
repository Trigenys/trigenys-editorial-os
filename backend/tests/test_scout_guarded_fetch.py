from __future__ import annotations

import socket
from typing import Any
from uuid import uuid4

import httpx
import pytest

from editorial_os_api.domain.enums import (
    EvidenceTier,
    SourceFailureKind,
    SourceHealthStatus,
    SourceKind,
)
from editorial_os_api.scout.adapters.feed import RssAtomAdapter
from editorial_os_api.scout.adapters.listing import ListingPageAdapter
from editorial_os_api.scout.contracts import FetchPolicy, SourceSnapshot
from editorial_os_api.scout.errors import SourceAdapterError

PUBLIC_IP = "93.184.216.34"
METADATA_IP = "169.254.169.254"


def _resolver(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
    address = METADATA_IP if host.startswith("internal") else PUBLIC_IP
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]


def _source(kind: SourceKind, url: str) -> SourceSnapshot:
    return SourceSnapshot(
        id=uuid4(),
        name="Operator source",
        kind=kind,
        base_url=url,
        enabled=True,
        trust_tier=EvidenceTier.E3,
        default_evidence_tier=EvidenceTier.E3,
        locale="en",
        vertical_keys=[],
        fetch_policy=FetchPolicy(),
        retention_days=30,
        redact_raw_content=False,
        config={},
        health_status=SourceHealthStatus.HEALTHY,
        consecutive_failures=0,
    )


def _client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def _adapters(client: httpx.Client) -> list[tuple[Any, SourceSnapshot]]:
    return [
        (
            RssAtomAdapter(client, resolver=_resolver),
            _source(SourceKind.RSS, "https://feeds.example/rss.xml"),
        ),
        (
            ListingPageAdapter(client, resolver=_resolver),
            _source(SourceKind.WEB, "https://news.example/"),
        ),
    ]


def test_adapters_do_not_follow_redirects_to_internal_addresses() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.headers["host"])
        return httpx.Response(302, headers={"location": f"http://internal.example/{METADATA_IP}"})

    for adapter, source in _adapters(_client(handler)):
        requested.clear()
        with pytest.raises(SourceAdapterError) as excinfo:
            adapter.fetch(source)
        assert excinfo.value.kind is SourceFailureKind.CONFIGURATION
        assert excinfo.value.retryable is False
        assert len(requested) == 1


def test_adapters_reject_internal_resolution_of_the_source_itself() -> None:
    client = _client(lambda request: httpx.Response(200, text="<html></html>"))
    adapter = RssAtomAdapter(client, resolver=_resolver)
    with pytest.raises(SourceAdapterError) as excinfo:
        adapter.fetch(_source(SourceKind.RSS, "https://internal.example/rss.xml"))
    assert excinfo.value.kind is SourceFailureKind.CONFIGURATION


@pytest.mark.parametrize(
    ("status", "kind", "retryable"),
    [
        (429, SourceFailureKind.HTTP_RETRYABLE, True),
        (503, SourceFailureKind.HTTP_RETRYABLE, True),
        (404, SourceFailureKind.HTTP_TERMINAL, False),
    ],
)
def test_adapters_keep_http_status_failure_contract(
    status: int, kind: SourceFailureKind, retryable: bool
) -> None:
    client = _client(lambda request: httpx.Response(status))
    for adapter, source in _adapters(client):
        with pytest.raises(SourceAdapterError) as excinfo:
            adapter.fetch(source)
        assert excinfo.value.kind is kind
        assert excinfo.value.retryable is retryable
        assert excinfo.value.http_status == status


def test_adapters_map_timeouts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    for adapter, source in _adapters(_client(handler)):
        with pytest.raises(SourceAdapterError) as excinfo:
            adapter.fetch(source)
        assert excinfo.value.kind is SourceFailureKind.TIMEOUT
        assert excinfo.value.retryable is True


def test_listing_adapter_rejects_non_html_content_type() -> None:
    client = _client(
        lambda request: httpx.Response(
            200, headers={"content-type": "application/octet-stream"}, text="x"
        )
    )
    with pytest.raises(SourceAdapterError):
        ListingPageAdapter(client, resolver=_resolver).fetch(
            _source(SourceKind.WEB, "https://news.example/")
        )
