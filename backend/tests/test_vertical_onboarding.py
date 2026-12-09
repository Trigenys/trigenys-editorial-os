from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from editorial_os_api.config import Settings
from editorial_os_api.main import app
from editorial_os_api.net.safe_fetch import (
    FetchedPage,
    FetchTooLargeError,
    UnsafeUrlError,
    UnsupportedContentTypeError,
    assert_public_url,
    fetch_public_html,
)
from editorial_os_api.persistence.models import AuditEvent, Source
from editorial_os_api.persistence.session import get_session_factory
from editorial_os_api.vertical_onboarding import router as onboarding_router
from editorial_os_api.vertical_onboarding.readiness import (
    distribution_readiness,
    setup_readiness,
)
from editorial_os_api.vertical_onboarding.site_profile import build_site_suggestion
from editorial_os_api.vertical_packs.builtin import (
    builtin_keys,
    builtin_versions,
    generic_demo_pack,
    get_builtin_vertical_pack,
)
from editorial_os_api.vertical_packs.registry import pack_sha256

BACKEND_DIR = Path(__file__).resolve().parents[1]
PUBLIC_IP = "93.184.216.34"


def _resolver_for(*addresses: str) -> Any:
    def resolve(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    return resolve


@pytest.fixture(autouse=True)
def _schema() -> None:
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")


@pytest.fixture
def api() -> Iterator[TestClient]:
    app.dependency_overrides[onboarding_router.get_resolver] = lambda: _resolver_for(PUBLIC_IP)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _pack_payload(key: str, **overrides: Any) -> dict[str, Any]:
    pack = generic_demo_pack().model_copy(
        update={"key": key, "version": "1", "display_name": "Fixture", "metadata": {}}
    )
    body = pack.model_dump(mode="json")
    body["distribution"] = {"channels": ["linkedin"]}
    body.update(overrides)
    return body


def _draft(key: str, **extra: Any) -> dict[str, Any]:
    return {"pack": _pack_payload(key), "actor_id": "operator-1", **extra}


# --- safe_fetch -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/",
        "http://user:pw@example.com/",
        "http://example.com:8080/",
        "http:///nohost",
    ],
)
def test_assert_public_url_rejects_unsafe_shapes(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        assert_public_url(url, resolver=_resolver_for(PUBLIC_IP))


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "::1", "::ffff:10.0.0.1"]
)
def test_assert_public_url_rejects_non_public_addresses(address: str) -> None:
    with pytest.raises(UnsafeUrlError):
        assert_public_url("https://example.com/", resolver=_resolver_for(PUBLIC_IP, address))


def test_assert_public_url_accepts_public_host() -> None:
    assert assert_public_url("https://example.com/", resolver=_resolver_for(PUBLIC_IP)) == [
        PUBLIC_IP
    ]


def _client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_pins_validated_address_and_keeps_host_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<html></html>")

    page = fetch_public_html(
        "https://example.com/a", client=_client(handler), resolver=_resolver_for(PUBLIC_IP)
    )
    assert page.final_url == "https://example.com/a"
    assert seen[0].url.host == PUBLIC_IP
    assert seen[0].headers["host"] == "example.com"
    assert seen[0].extensions["sni_hostname"] == "example.com"


def test_fetch_revalidates_every_redirect_hop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://internal.example/"})

    def resolver(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        address = "10.0.0.1" if host == "internal.example" else PUBLIC_IP
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    with pytest.raises(UnsafeUrlError):
        fetch_public_html("https://example.com/", client=_client(handler), resolver=resolver)


def test_fetch_enforces_size_cap_while_streaming() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"x" * 5000)

    with pytest.raises(FetchTooLargeError):
        fetch_public_html(
            "https://example.com/",
            max_bytes=1000,
            client=_client(handler),
            resolver=_resolver_for(PUBLIC_IP),
        )


def test_fetch_rejects_non_html() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")

    with pytest.raises(UnsupportedContentTypeError):
        fetch_public_html(
            "https://example.com/", client=_client(handler), resolver=_resolver_for(PUBLIC_IP)
        )


# --- site profile ---------------------------------------------------------------------------

HTML = """<html lang="fr-FR"><head><title>Acme Tools | Home</title>
<meta property="og:site_name" content="Acme Tools">
<meta name="description" content="Outils pour artisans">
<meta name="theme-color" content="#112233">
<link rel="alternate" type="application/rss+xml" title="Blog" href="/feed.xml">
<link rel="alternate" type="application/rss+xml" href="/feed.xml">
<link rel="alternate" type="application/atom+xml" href="javascript:alert(1)">
</head></html>"""


def test_build_site_suggestion_is_deterministic_and_dedupes_feeds() -> None:
    page = FetchedPage(
        final_url="https://www.acme.example/", status=200, content_type="text/html", text=HTML
    )
    first = build_site_suggestion(page)
    assert first == build_site_suggestion(page)
    assert first.pack.key == "acme-example"
    assert first.pack.display_name == "Acme Tools"
    assert first.pack.default_locale == "fr"
    assert first.theme_color == "#112233"
    assert [s.url for s in first.proposed_sources] == ["https://www.acme.example/feed.xml"]
    assert "audience_needs_review" in first.warnings


def test_site_analysis_endpoint_maps_fetch_errors(api: TestClient) -> None:
    def blocked(url: str, max_bytes: int) -> FetchedPage:
        raise UnsafeUrlError("nope")

    app.dependency_overrides[onboarding_router.get_page_fetcher] = lambda: blocked
    response = api.post("/api/operator/setup/site-analysis", json={"url": "http://10.0.0.1/"})
    assert response.status_code == 422

    def ok(url: str, max_bytes: int) -> FetchedPage:
        return FetchedPage(final_url=url, status=200, content_type="text/html", text=HTML)

    app.dependency_overrides[onboarding_router.get_page_fetcher] = lambda: ok
    good = api.post("/api/operator/setup/site-analysis", json={"url": "https://acme.example/"})
    assert good.status_code == 200
    assert good.headers["cache-control"] == "no-store"
    assert good.json()["pack"]["metadata"]["kind"] == "operator"


# --- registry API ---------------------------------------------------------------------------


def test_draft_activate_flow_is_idempotent_and_immutable(api: TestClient) -> None:
    key = f"onb-{uuid4().hex[:8]}"
    path = f"/api/operator/vertical-packs/{key}/versions/1"
    sources = [{"url": "https://feeds.example.org/rss.xml", "title": "Blog"}]

    created = api.put(path, json=_draft(key, proposed_sources=sources))
    assert created.status_code == 201
    assert created.json()["status"] == "DRAFT"
    again = api.put(path, json=_draft(key, proposed_sources=sources))
    assert again.status_code == 200
    assert again.json()["pack_sha256"] == created.json()["pack_sha256"]

    sha = created.json()["pack_sha256"]
    stale = api.post(f"{path}/activate", json={"expected_sha256": "0" * 64, "actor_id": "op"})
    assert stale.status_code == 409

    activated = api.post(f"{path}/activate", json={"expected_sha256": sha, "actor_id": "op"})
    assert activated.status_code == 200
    assert activated.json()["status"] == "ACTIVE"
    assert len(activated.json()["source_ids"]) == 1

    replay = api.post(f"{path}/activate", json={"expected_sha256": sha, "actor_id": "op"})
    assert replay.status_code == 200
    with get_session_factory()() as session:
        owned = [
            s
            for s in session.scalars(select(Source)).all()
            if s.config.get("registry_id") == f"vertical-pack:{key}"
        ]
        assert len(owned) == 1
        events = session.scalars(
            select(AuditEvent).where(AuditEvent.event_type.like("vertical_pack.%"))
        ).all()
        assert events

    locked = api.put(path, json=_draft(key, proposed_sources=[]))
    assert locked.status_code == 409


def test_reserved_builtin_key_is_rejected(api: TestClient) -> None:
    key = sorted(builtin_keys())[0]
    version = next(v for k, v in builtin_versions() if k == key)
    body = _draft(key)
    body["pack"]["version"] = version
    response = api.put(f"/api/operator/vertical-packs/{key}/versions/{version}", json=body)
    assert response.status_code == 409


def test_path_must_match_pack_and_actor_is_required(api: TestClient) -> None:
    key = f"onb-{uuid4().hex[:8]}"
    mismatch = api.put("/api/operator/vertical-packs/other/versions/1", json=_draft(key))
    assert mismatch.status_code == 422
    body = _draft(key)
    body.pop("actor_id")
    missing = api.put(f"/api/operator/vertical-packs/{key}/versions/1", json=body)
    assert missing.status_code == 422


def test_channel_bindings_must_reference_declared_channels(api: TestClient) -> None:
    key = f"onb-{uuid4().hex[:8]}"
    response = api.put(
        f"/api/operator/vertical-packs/{key}/versions/1",
        json=_draft(key, channel_bindings={"x": "int-1"}),
    )
    assert response.status_code == 422


def test_unsafe_source_blocks_activation(api: TestClient) -> None:
    def echo(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port))]

    app.dependency_overrides[onboarding_router.get_resolver] = lambda: echo
    key = f"onb-{uuid4().hex[:8]}"
    path = f"/api/operator/vertical-packs/{key}/versions/1"
    put = api.put(path, json=_draft(key, proposed_sources=[{"url": "http://127.0.0.1/feed.xml"}]))
    assert put.status_code == 201
    sha = put.json()["pack_sha256"]
    response = api.post(f"{path}/activate", json={"expected_sha256": sha, "actor_id": "op"})
    assert response.status_code == 422
    assert api.get(f"{path}").json()["status"] == "DRAFT"


def test_listing_includes_builtin_packs(api: TestClient) -> None:
    response = api.get("/api/operator/vertical-packs")
    assert response.status_code == 200
    origins = {(item["key"], item["origin"]) for item in response.json()}
    assert all((key, "builtin") in origins for key in builtin_keys())


# --- compatibility --------------------------------------------------------------------------


def test_builtin_packs_default_to_empty_distribution() -> None:
    for key, version in builtin_versions():
        assert get_builtin_vertical_pack(key, version).distribution.channels == []


def test_pack_hash_changes_with_distribution() -> None:
    pack = generic_demo_pack()
    changed = pack.model_copy(
        update={"distribution": pack.distribution.model_copy(update={"channels": ["x"]})}
    )
    assert pack_sha256(pack) != pack_sha256(changed)


# --- readiness ------------------------------------------------------------------------------


def test_readiness_never_exposes_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EOS_TEST_PROVIDER_KEY", "super-secret-value")
    settings = Settings(
        model_gateway_mode="litellm",
        model_default_route="provider/model",
        model_provider_key_env="EOS_TEST_PROVIDER_KEY",
        postiz_enabled=True,
        postiz_api_key="postiz-secret",
    )
    dumped = setup_readiness(settings).model_dump_json()
    assert "super-secret-value" not in dumped
    assert "postiz-secret" not in dumped
    assert setup_readiness(settings).model.provider_key_present is True


def test_distribution_readiness_states() -> None:
    assert distribution_readiness(Settings(postiz_enabled=False)).status == "DISABLED"
    assert (
        distribution_readiness(Settings(postiz_enabled=True, postiz_api_key=None)).status
        == "NOT_CONFIGURED"
    )

    class Boom:
        def list_integrations(self) -> list[dict[str, object]]:
            raise httpx.ConnectError("down")

    settings = Settings(postiz_enabled=True, postiz_api_key="k")
    assert distribution_readiness(settings, lambda _s: Boom()).status == "UNREACHABLE"  # type: ignore[arg-type,return-value]

    class Fine:
        def list_integrations(self) -> list[dict[str, object]]:
            return [{"id": "7", "channel": "linkedin-page", "name": "Acme", "disabled": False}]

    ready = distribution_readiness(settings, lambda _s: Fine())  # type: ignore[arg-type,return-value]
    assert ready.status == "READY"
    assert ready.integrations[0].kind == "linkedin"


def test_setup_endpoints_require_auth_in_production() -> None:
    secured = TestClient(app)
    original = app.state.settings
    app.state.settings = Settings(environment="production", operator_api_token="tok")
    try:
        assert secured.get("/api/operator/setup/readiness").status_code == 401
        ok = secured.get("/api/operator/setup/readiness", headers={"Authorization": "Bearer tok"})
        assert ok.status_code == 200
    finally:
        app.state.settings = original


def test_whitespace_postiz_key_is_not_ready() -> None:
    from editorial_os_api.vertical_onboarding.readiness import setup_readiness as _setup

    blank = Settings(postiz_enabled=True, postiz_api_key="   ")
    assert _setup(blank).distribution.status == "NOT_CONFIGURED"
    assert _setup(blank).distribution.configured is False
    assert _setup(Settings(postiz_enabled=True, postiz_api_key="k")).distribution.status == "READY"


def test_default_adapter_factory_client_is_closed_after_readiness_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from editorial_os_api.vertical_onboarding import readiness as readiness_module

    created: list[Any] = []

    def failing(settings: Settings) -> Any:
        adapter = readiness_module.default_adapter_factory(settings)
        created.append(adapter)
        monkeypatch.setattr(
            adapter, "list_integrations", lambda: (_ for _ in ()).throw(ValueError("down"))
        )
        return adapter

    result = distribution_readiness(
        Settings(postiz_enabled=True, postiz_api_key="k"), adapter_factory=failing
    )
    assert result.status == "UNREACHABLE"
    assert created[0]._client.is_closed is True


def test_overlong_feed_url_is_skipped_with_warning() -> None:
    from editorial_os_api.net.safe_fetch import FetchedPage
    from editorial_os_api.vertical_onboarding.site_profile import build_site_suggestion

    long_href = "https://acme.example/feed?" + "a" * 2100
    html = (
        "<html><head><title>Acme</title>"
        f'<link rel="alternate" type="application/rss+xml" href="{long_href}">'
        '<link rel="alternate" type="application/rss+xml" href="/ok.xml">'
        "</head></html>"
    )
    page = FetchedPage(
        final_url="https://acme.example/", status=200, text=html, content_type="text/html"
    )
    suggestion = build_site_suggestion(page)
    assert [f.url for f in suggestion.proposed_sources] == ["https://acme.example/ok.xml"]
    assert "feed_url_too_long" in suggestion.warnings
