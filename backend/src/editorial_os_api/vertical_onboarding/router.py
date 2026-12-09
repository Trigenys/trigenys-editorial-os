from __future__ import annotations

import socket
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from editorial_os_api.net.safe_fetch import (
    FetchedPage,
    FetchError,
    FetchTooLargeError,
    Resolver,
    UnsafeUrlError,
    UnsupportedContentTypeError,
    fetch_public_html,
)
from editorial_os_api.operator_console.auth import authenticate_operator, trusted_access_actor
from editorial_os_api.persistence.session import get_session_factory
from editorial_os_api.vertical_onboarding.contracts import (
    ActivateRequest,
    DistributionReadiness,
    SetupReadiness,
    SiteAnalysisRequest,
    SiteProfileSuggestion,
    VerticalPackDraftRequest,
    VerticalPackView,
)
from editorial_os_api.vertical_onboarding.readiness import (
    AdapterFactory,
    default_adapter_factory,
    distribution_readiness,
    setup_readiness,
)
from editorial_os_api.vertical_onboarding.site_profile import (
    DeterministicEnricher,
    SiteProfileEnricher,
    build_site_suggestion,
)
from editorial_os_api.vertical_packs.registry import (
    VerticalPackRegistry,
    VerticalPackRegistryError,
)

PageFetcher = Callable[[str, int], FetchedPage]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/api/operator",
    tags=["onboarding"],
    dependencies=[Depends(authenticate_operator), Depends(_no_store)],
)


def get_resolver() -> Resolver:
    return socket.getaddrinfo


def get_page_fetcher(resolver: Annotated[Resolver, Depends(get_resolver)]) -> PageFetcher:
    def fetch(url: str, max_bytes: int) -> FetchedPage:
        return fetch_public_html(url, max_bytes=max_bytes, resolver=resolver)

    return fetch


def get_adapter_factory() -> AdapterFactory:
    return default_adapter_factory


def get_enricher() -> SiteProfileEnricher:
    return DeterministicEnricher()


def get_registry(
    request: Request, resolver: Annotated[Resolver, Depends(get_resolver)]
) -> VerticalPackRegistry:
    return VerticalPackRegistry(get_session_factory(request.app.state.settings), resolver=resolver)


def _actor(request: Request, supplied: str | None) -> str:
    actor = trusted_access_actor(request) or (supplied.strip() if supplied else None)
    if not actor:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="actor_id is required.",
        )
    return actor


@router.get("/setup/readiness", response_model=SetupReadiness)
def get_setup_readiness(request: Request) -> SetupReadiness:
    return setup_readiness(request.app.state.settings)


@router.get("/setup/channels", response_model=DistributionReadiness)
def get_setup_channels(
    request: Request,
    adapter_factory: Annotated[AdapterFactory, Depends(get_adapter_factory)],
) -> DistributionReadiness:
    return distribution_readiness(request.app.state.settings, adapter_factory)


@router.post("/setup/site-analysis", response_model=SiteProfileSuggestion)
def analyze_site(
    body: SiteAnalysisRequest,
    request: Request,
    fetcher: Annotated[PageFetcher, Depends(get_page_fetcher)],
    enricher: Annotated[SiteProfileEnricher, Depends(get_enricher)],
) -> SiteProfileSuggestion:
    max_bytes = request.app.state.settings.onboarding_site_fetch_max_bytes
    try:
        page = fetcher(str(body.url), max_bytes)
    except UnsafeUrlError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="URL is not publicly routable.",
        ) from exc
    except (FetchTooLargeError, UnsupportedContentTypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The page is too large or is not an HTML document.",
        ) from exc
    except FetchError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The site could not be fetched.",
        ) from exc
    return enricher.enrich(build_site_suggestion(page))


@router.get("/vertical-packs", response_model=list[VerticalPackView])
def list_vertical_packs(
    registry: Annotated[VerticalPackRegistry, Depends(get_registry)],
) -> list[VerticalPackView]:
    return registry.list_versions()


@router.get("/vertical-packs/{key}/versions/{version}", response_model=VerticalPackView)
def get_vertical_pack(
    key: str,
    version: str,
    registry: Annotated[VerticalPackRegistry, Depends(get_registry)],
) -> VerticalPackView:
    try:
        return registry.get(key, version)
    except VerticalPackRegistryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.put("/vertical-packs/{key}/versions/{version}", response_model=VerticalPackView)
def put_vertical_pack(
    key: str,
    version: str,
    body: VerticalPackDraftRequest,
    request: Request,
    response: Response,
    registry: Annotated[VerticalPackRegistry, Depends(get_registry)],
) -> VerticalPackView:
    if body.pack.key != key or body.pack.version != version:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Pack key and version must match the request path.",
        )
    actor = _actor(request, body.actor_id)
    try:
        view, outcome = registry.upsert_draft(
            body.pack,
            proposed_sources=body.proposed_sources,
            channel_bindings={str(k): v for k, v in body.channel_bindings.items()},
            actor=actor,
        )
    except VerticalPackRegistryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    response.status_code = status.HTTP_201_CREATED if outcome == "created" else status.HTTP_200_OK
    return view


@router.post("/vertical-packs/{key}/versions/{version}/activate", response_model=VerticalPackView)
def activate_vertical_pack(
    key: str,
    version: str,
    body: ActivateRequest,
    request: Request,
    registry: Annotated[VerticalPackRegistry, Depends(get_registry)],
) -> VerticalPackView:
    actor = _actor(request, body.actor_id)
    try:
        return registry.activate(key, version, expected_sha256=body.expected_sha256, actor=actor)
    except VerticalPackRegistryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except UnsafeUrlError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A proposed source URL is not publicly routable.",
        ) from exc
