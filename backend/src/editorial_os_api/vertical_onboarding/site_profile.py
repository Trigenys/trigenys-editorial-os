from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from editorial_os_api.net.safe_fetch import FetchedPage
from editorial_os_api.vertical_onboarding.contracts import SiteProfileSuggestion
from editorial_os_api.vertical_packs.builtin import generic_demo_pack
from editorial_os_api.vertical_packs.registry import ProposedSource

MAX_FEED_URL_LENGTH = 2000  # mirrors ProposedSource.url max_length

MAX_FEEDS = 10
_FEED_TYPES = {
    "application/rss+xml": "RSS",
    "application/atom+xml": "ATOM",
}
_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_TITLE_SPLIT = re.compile(r"\s+[|\-–—]\s+|\s*\|\s*")


class _SiteMetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.lang: str | None = None
        self.meta: dict[str, str] = {}
        self.feeds: list[tuple[str, str, str | None]] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name.lower(): (value or "") for name, value in attrs}
        if tag == "html" and self.lang is None:
            self.lang = values.get("lang") or None
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (values.get("property") or values.get("name") or "").lower()
            content = values.get("content", "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
        elif tag == "link":
            rels = values.get("rel", "").lower().split()
            kind = _FEED_TYPES.get(values.get("type", "").lower().split(";")[0].strip())
            href = values.get("href", "").strip()
            if "alternate" in rels and kind and href:
                self.feeds.append((href, kind, values.get("title") or None))

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)


class SiteProfileEnricher(Protocol):
    def enrich(self, suggestion: SiteProfileSuggestion) -> SiteProfileSuggestion: ...


class DeterministicEnricher:
    """No-op enricher: the prefill stays purely rule-based."""

    def enrich(self, suggestion: SiteProfileSuggestion) -> SiteProfileSuggestion:
        return suggestion


def _slug(host: str) -> str:
    host = host.lower().removeprefix("www.")
    slug = re.sub(r"[^a-z0-9]+", "-", host).strip("-")
    return (slug or "site")[:120].strip("-") or "site"


def _primary_locale(value: str | None) -> str | None:
    if not value:
        return None
    primary = re.split(r"[-_]", value.strip().lower())[0]
    return primary if 2 <= len(primary) <= 3 and primary.isalpha() else None


def _collapse(text: str) -> str:
    return " ".join(text.split())


def build_site_suggestion(page: FetchedPage) -> SiteProfileSuggestion:
    """Derive a draft pack from page metadata; no network access, no model call."""

    parser = _SiteMetaParser()
    parser.feed(page.text)
    parser.close()
    meta = parser.meta
    host = urlsplit(page.final_url).hostname or "site"
    warnings: list[str] = []

    title = _collapse("".join(parser.title_parts))
    display_name = _collapse(meta.get("og:site_name", ""))
    if not display_name:
        display_name = _TITLE_SPLIT.split(title)[0].strip() if title else ""
        if display_name:
            warnings.append("display_name_from_title")
    if not display_name:
        display_name = host.removeprefix("www.")
        warnings.append("display_name_from_host")

    description = _collapse(meta.get("og:description") or meta.get("description") or "")
    base = generic_demo_pack()
    audience = description[:1000] if description else base.audience
    warnings.append("audience_needs_review" if description else "audience_missing")

    locale = _primary_locale(parser.lang) or _primary_locale(meta.get("og:locale"))
    if locale is None:
        locale = base.default_locale
        warnings.append("locale_defaulted")

    theme = meta.get("theme-color")
    theme_color = theme if theme and _HEX_COLOR.match(theme) else None

    feeds: list[ProposedSource] = []
    seen: set[str] = set()
    for href, kind, feed_title in parser.feeds:
        absolute = urljoin(page.final_url, href)
        if urlsplit(absolute).scheme not in {"http", "https"} or absolute in seen:
            continue
        if len(absolute) > MAX_FEED_URL_LENGTH:
            if "feed_url_too_long" not in warnings:
                warnings.append("feed_url_too_long")
            continue
        seen.add(absolute)
        feeds.append(
            ProposedSource(url=absolute, title=(feed_title or "")[:200] or None, kind=kind)  # type: ignore[arg-type]
        )
        if len(feeds) >= MAX_FEEDS:
            break
    if not feeds:
        warnings.append("no_feed_found")

    pack = base.model_copy(
        update={
            "key": _slug(host),
            "version": "1",
            "display_name": display_name[:160],
            "audience": audience,
            "locales": [locale],
            "default_locale": locale,
            "metadata": {"kind": "operator", "source_url": page.final_url[:500]},
        }
    )
    return SiteProfileSuggestion(
        final_url=page.final_url,
        pack=type(pack).model_validate(pack.model_dump()),
        theme_color=theme_color,
        proposed_sources=feeds,
        warnings=warnings,
    )
