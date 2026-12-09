"""Shared guarded HTTP retrieval for scout adapters that fetch operator-supplied URLs."""

from __future__ import annotations

import socket
from collections.abc import Collection

import httpx

from editorial_os_api.domain.enums import SourceFailureKind
from editorial_os_api.net.safe_fetch import (
    FetchedPage,
    FetchError,
    FetchTimeoutError,
    FetchTooLargeError,
    FetchTransportError,
    Resolver,
    UnsafeUrlError,
    UnsupportedContentTypeError,
    fetch_public,
)
from editorial_os_api.scout.contracts import SourceSnapshot
from editorial_os_api.scout.errors import SourceAdapterError

DEFAULT_MAX_BYTES = 5_000_000


def guarded_get(
    source: SourceSnapshot,
    url: str,
    *,
    label: str,
    allowed_content_types: Collection[str] | None,
    accept: str,
    client: httpx.Client | None = None,
    resolver: Resolver = socket.getaddrinfo,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> FetchedPage:
    """Fetch ``url`` through the SSRF guard and map failures to ``SourceAdapterError``."""

    try:
        return fetch_public(
            url,
            allowed_content_types=allowed_content_types,
            accept=accept,
            max_bytes=max_bytes,
            timeout=source.fetch_policy.timeout_seconds,
            user_agent=source.fetch_policy.user_agent,
            client=client,
            resolver=resolver,
        )
    except UnsafeUrlError as exc:
        raise SourceAdapterError(
            f"{label} URL is not an allowed public http(s) destination: {url}.",
            kind=SourceFailureKind.CONFIGURATION,
            retryable=False,
        ) from exc
    except FetchTimeoutError as exc:
        raise SourceAdapterError(
            f"{label} request timed out for {url}.",
            kind=SourceFailureKind.TIMEOUT,
            retryable=True,
        ) from exc
    except FetchTransportError as exc:
        status = exc.status
        if status is not None and status != 429 and status < 500:
            raise SourceAdapterError(
                f"{label} returned terminal HTTP {status}.",
                kind=SourceFailureKind.HTTP_TERMINAL,
                retryable=False,
                http_status=status,
            ) from exc
        if status is not None:
            raise SourceAdapterError(
                f"{label} returned retryable HTTP {status}.",
                kind=SourceFailureKind.HTTP_RETRYABLE,
                retryable=True,
                http_status=status,
            ) from exc
        raise SourceAdapterError(
            f"{label} request failed for {url}: {exc}",
            kind=SourceFailureKind.HTTP_RETRYABLE,
            retryable=True,
        ) from exc
    except (FetchTooLargeError, UnsupportedContentTypeError) as exc:
        raise SourceAdapterError(
            f"{label} response rejected for {url}: {exc}",
            kind=SourceFailureKind.PARSE,
            retryable=False,
        ) from exc
    except FetchError as exc:
        raise SourceAdapterError(
            f"{label} request failed for {url}: {type(exc).__name__}.",
            kind=SourceFailureKind.HTTP_RETRYABLE,
            retryable=True,
        ) from exc
