from __future__ import annotations

import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from editorial_os_api.domain.enums import SourceFailureKind
from editorial_os_api.net.safe_fetch import Resolver
from editorial_os_api.scout.adapters.guarded import guarded_get
from editorial_os_api.scout.contracts import RawFetchBatch, RawSourceItem, SourceSnapshot
from editorial_os_api.scout.errors import SourceAdapterError

_LISTING_TYPES = ("text/html", "application/xhtml+xml")


class _LinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._href: str | None = None
        self._text: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag.lower() != "a":
            return
        values = dict(attrs)
        self._href = values.get("href")
        self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            value = " ".join(data.split())
            if value:
                self._text.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "a" or self._href is None:
            return
        text = " ".join(self._text).strip()
        if text:
            self.links.append((self._href, text))
        self._href = None
        self._text = []


class ListingPageAdapter:
    """Discover article URLs from a publisher listing/home page.

    This adapter deliberately stores only link metadata. Full article text is fetched later
    by the research/verification path for the small set of promoted candidates.
    """

    name = "listing-page"

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        resolver: Resolver = socket.getaddrinfo,
        max_items: int = 50,
        min_title_length: int = 24,
    ) -> None:
        self._client = client
        self._resolver = resolver
        self._max_items = max_items
        self._min_title_length = min_title_length

    def requested_url(self, source: SourceSnapshot) -> str:
        if not source.base_url:
            raise SourceAdapterError(
                "Listing-page source requires base_url.",
                kind=SourceFailureKind.CONFIGURATION,
                retryable=False,
            )
        return source.base_url

    def fetch(self, source: SourceSnapshot) -> RawFetchBatch:
        if not source.base_url:
            raise SourceAdapterError(
                "Listing-page source requires base_url.",
                kind=SourceFailureKind.CONFIGURATION,
                retryable=False,
            )

        page = guarded_get(
            source,
            source.base_url,
            label="Listing",
            allowed_content_types=_LISTING_TYPES,
            accept="text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
            client=self._client,
            resolver=self._resolver,
        )
        items = self.parse(source, final_url=page.final_url, payload=page.text)
        return RawFetchBatch(
            adapter=self.name,
            requested_url=page.final_url,
            raw_payload=page.text,
            http_status=page.status,
            content_type=page.raw_content_type or None,
            items=items,
            metadata={"entry_count": len(items)},
        )

    def parse(
        self,
        source: SourceSnapshot,
        *,
        final_url: str,
        payload: str,
    ) -> list[RawSourceItem]:
        collector = _LinkCollector()
        collector.feed(payload)

        origin = urlparse(final_url)
        seen: set[str] = set()
        items: list[RawSourceItem] = []
        for href, title in collector.links:
            normalized_title = " ".join(title.split()).strip()
            if len(normalized_title) < self._min_title_length:
                continue

            absolute = urljoin(final_url, href)
            parsed = urlparse(absolute)
            if parsed.scheme not in {"http", "https"} or parsed.netloc != origin.netloc:
                continue
            if self._excluded_path(parsed.path):
                continue

            canonical = parsed._replace(fragment="", query="").geturl()
            if canonical in seen:
                continue
            seen.add(canonical)
            items.append(
                RawSourceItem(
                    external_id=canonical,
                    url=canonical,
                    title=normalized_title,
                    body=None,
                    summary=None,
                    locale=source.locale,
                    payload={"discovery_transport": self.name},
                )
            )
            if len(items) >= self._max_items:
                break

        if not items:
            raise SourceAdapterError(
                "Listing page did not expose any article-like links.",
                kind=SourceFailureKind.PARSE,
                retryable=False,
            )
        return items

    @staticmethod
    def _excluded_path(path: str) -> bool:
        value = path.lower().rstrip("/")
        if value in {"", "/"}:
            return True
        excluded = (
            "/category/",
            "/tag/",
            "/author/",
            "/page/",
            "/contact",
            "/about",
            "/qui-sommes",
            "/pricing",
            "/offers",
            "/catalog",
            "/member/",
            "/legal/",
            "/feed",
            "/wp-",
        )
        return any(token in value for token in excluded)
