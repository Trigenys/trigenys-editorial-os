from __future__ import annotations

import os
from collections.abc import Callable

import httpx

from editorial_os_api.config import Settings
from editorial_os_api.distribution.postiz import PostizAdapter
from editorial_os_api.orchestration.policy import ALL_GATES, GatePolicy
from editorial_os_api.vertical_onboarding.contracts import (
    SUPPORTED_CHANNELS,
    DistributionReadiness,
    GatePolicyReadiness,
    IntegrationInfo,
    ModelReadiness,
    SetupReadiness,
)
from editorial_os_api.vertical_packs.contracts import ChannelKind

AdapterFactory = Callable[[Settings], PostizAdapter]


def default_adapter_factory(settings: Settings) -> PostizAdapter:
    return PostizAdapter(
        api_key=settings.postiz_api_key or "",
        base_url=settings.postiz_base_url,
        timeout_seconds=10.0,
    )


def _postiz_configured(settings: Settings) -> bool:
    return bool(settings.postiz_api_key and settings.postiz_api_key.strip())


def model_readiness(settings: Settings) -> ModelReadiness:
    """Report model configuration by name and presence only; never return secret values."""

    key_present = bool(
        settings.model_provider_key_env and os.environ.get(settings.model_provider_key_env)
    )
    mode = settings.model_gateway_mode
    if mode == "fake":
        ready = True
    elif mode == "litellm":
        ready = bool(
            settings.model_default_route
            and key_present
            and settings.model_budget_per_run_usd is not None
        )
    else:
        ready = False
    return ModelReadiness(
        mode=mode,
        model=settings.model_default_route,
        provider_key_present=key_present,
        budget_per_run_usd=(
            str(settings.model_budget_per_run_usd)
            if settings.model_budget_per_run_usd is not None
            else None
        ),
        status="READY" if ready else "NOT_CONFIGURED",
    )


def distribution_readiness(
    settings: Settings,
    adapter_factory: AdapterFactory = default_adapter_factory,
) -> DistributionReadiness:
    configured = _postiz_configured(settings)
    if not settings.postiz_enabled:
        return DistributionReadiness(enabled=False, configured=configured, status="DISABLED")
    if not configured:
        return DistributionReadiness(enabled=True, configured=False, status="NOT_CONFIGURED")
    adapter: PostizAdapter | None = None
    try:
        adapter = adapter_factory(settings)
        raw = adapter.list_integrations()
    except (httpx.HTTPError, ValueError):
        return DistributionReadiness(enabled=True, configured=True, status="UNREACHABLE")
    finally:
        close = getattr(adapter, "close", None)
        if callable(close):
            close()
    integrations = [
        IntegrationInfo(
            id=str(item["id"]),
            channel=str(item["channel"]),
            kind=_channel_kind(str(item["channel"])),
            name=str(item["name"]),
            disabled=bool(item["disabled"]),
        )
        for item in raw
    ]
    return DistributionReadiness(
        enabled=True, configured=True, status="READY", integrations=integrations
    )


def _channel_kind(identifier: str) -> ChannelKind | None:
    prefix = identifier.lower().split("-")[0]
    for kind in SUPPORTED_CHANNELS:
        if kind == prefix:
            return kind
    return None


def setup_readiness(settings: Settings) -> SetupReadiness:
    """Configuration readiness without any network call."""

    policy = GatePolicy()
    return SetupReadiness(
        model=model_readiness(settings),
        distribution=DistributionReadiness(
            enabled=settings.postiz_enabled,
            configured=_postiz_configured(settings),
            status=(
                "DISABLED"
                if not settings.postiz_enabled
                else "READY"
                if _postiz_configured(settings)
                else "NOT_CONFIGURED"
            ),
        ),
        gate_policy=GatePolicyReadiness(
            required=sorted(gate.value for gate in ALL_GATES),
            locked=policy.mvp_lock,
        ),
        supported_channels=list(SUPPORTED_CHANNELS),
    )
