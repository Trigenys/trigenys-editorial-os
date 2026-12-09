from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from editorial_os_api.vertical_packs.contracts import ChannelKind, VerticalPack
from editorial_os_api.vertical_packs.registry import ProposedSource, VerticalPackView

__all__ = [
    "ActivateRequest",
    "DistributionReadiness",
    "GatePolicyReadiness",
    "IntegrationInfo",
    "ModelReadiness",
    "ProposedSource",
    "SetupReadiness",
    "SiteAnalysisRequest",
    "SiteProfileSuggestion",
    "VerticalPackDraftRequest",
    "VerticalPackView",
]

SUPPORTED_CHANNELS: tuple[ChannelKind, ...] = ("linkedin", "facebook", "instagram", "x")


class OnboardingModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SiteAnalysisRequest(OnboardingModel):
    url: HttpUrl


class SiteProfileSuggestion(OnboardingModel):
    final_url: str
    pack: VerticalPack
    theme_color: str | None = None
    proposed_sources: list[ProposedSource] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class VerticalPackDraftRequest(OnboardingModel):
    pack: VerticalPack
    proposed_sources: list[ProposedSource] = Field(default_factory=list, max_length=25)
    channel_bindings: dict[ChannelKind, str] = Field(default_factory=dict)
    actor_id: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def bindings_target_declared_channels(self) -> VerticalPackDraftRequest:
        undeclared = set(self.channel_bindings) - set(self.pack.distribution.channels)
        if undeclared:
            raise ValueError("channel_bindings must reference channels listed in the pack.")
        if any(not value.strip() or len(value) > 255 for value in self.channel_bindings.values()):
            raise ValueError("channel_bindings values must be non-empty ids (max 255 chars).")
        return self


class ActivateRequest(OnboardingModel):
    expected_sha256: str = Field(min_length=64, max_length=64)
    actor_id: str | None = Field(default=None, max_length=255)


class ModelReadiness(OnboardingModel):
    mode: Literal["disabled", "fake", "litellm"]
    model: str | None
    provider_key_present: bool
    budget_per_run_usd: str | None
    status: Literal["READY", "NOT_CONFIGURED"]


class IntegrationInfo(OnboardingModel):
    id: str
    channel: str
    kind: ChannelKind | None = None
    name: str
    disabled: bool = False


class DistributionReadiness(OnboardingModel):
    provider: Literal["postiz"] = "postiz"
    enabled: bool
    configured: bool
    status: Literal["READY", "DISABLED", "NOT_CONFIGURED", "UNREACHABLE"]
    integrations: list[IntegrationInfo] = Field(default_factory=list)


class GatePolicyReadiness(OnboardingModel):
    required: list[str]
    locked: bool
    publish_gate_mandatory: bool = True


class SetupReadiness(OnboardingModel):
    model: ModelReadiness
    distribution: DistributionReadiness
    gate_policy: GatePolicyReadiness
    supported_channels: list[ChannelKind]
