from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ChannelKind = Literal["linkedin", "facebook", "instagram", "x"]
_FINGERPRINT_EXCLUDED_FIELDS = frozenset({"distribution"})


class VerticalPackModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VoiceRules(VerticalPackModel):
    tone: list[str] = Field(default_factory=list)
    style_notes: list[str] = Field(default_factory=list)
    prohibited_phrases: list[str] = Field(default_factory=list)
    max_headline_chars: int = Field(default=120, ge=20, le=300)
    max_deck_chars: int = Field(default=240, ge=20, le=600)
    min_sections: int = Field(default=1, ge=1, le=20)


class SourceRules(VerticalPackModel):
    require_citations_for_material_claims: bool = True
    allow_reviewed_contested_claims: bool = True
    include_source_urls_in_prompt: bool = True


class SeoRules(VerticalPackModel):
    title_max_chars: int = Field(default=60, ge=20, le=120)
    description_max_chars: int = Field(default=160, ge=60, le=320)
    require_keywords: bool = True


class VisualRules(VerticalPackModel):
    assets_required: bool = False
    allowed_kinds: list[str] = Field(default_factory=lambda: ["IMAGE", "INFOGRAPHIC"])
    allowed_aspect_ratios: list[str] = Field(default_factory=lambda: ["16:9", "1:1"])
    max_assets: int = Field(default=3, ge=0, le=20)
    require_alt_text: bool = True
    require_caption: bool = True
    allow_external_assets: bool = True
    allow_generated_assets: bool = True


class DistributionRules(VerticalPackModel):
    """Social channels a vertical distributes to; provider account ids are deployment data."""

    channels: list[ChannelKind] = Field(default_factory=list)


class VerticalPack(VerticalPackModel):
    key: str = Field(
        min_length=1,
        max_length=120,
        pattern=r"^[a-z0-9][a-z0-9._-]*$",
    )
    version: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=160)
    audience: str = Field(min_length=1, max_length=1000)
    locales: list[str] = Field(min_length=1)
    default_locale: str = Field(min_length=2, max_length=20)
    formats: list[str] = Field(min_length=1)
    default_format: str = Field(min_length=1, max_length=80)
    voice: VoiceRules = Field(default_factory=VoiceRules)
    source_rules: SourceRules = Field(default_factory=SourceRules)
    seo: SeoRules = Field(default_factory=SeoRules)
    visual: VisualRules = Field(default_factory=VisualRules)
    distribution: DistributionRules = Field(default_factory=DistributionRules)
    internal_link_topics: list[str] = Field(default_factory=list)
    metadata: dict[str, str | int | float | bool | None] = Field(default_factory=dict)

    @model_validator(mode="after")
    def defaults_must_be_supported(self) -> VerticalPack:
        if len(self.locales) != len(set(self.locales)):
            raise ValueError("locales must be unique.")
        if len(self.formats) != len(set(self.formats)):
            raise ValueError("formats must be unique.")
        if self.default_locale not in self.locales:
            raise ValueError("default_locale must be listed in locales.")
        if self.default_format not in self.formats:
            raise ValueError("default_format must be listed in formats.")
        if len(self.visual.allowed_kinds) != len(set(self.visual.allowed_kinds)):
            raise ValueError("visual.allowed_kinds must be unique.")
        if len(self.visual.allowed_aspect_ratios) != len(set(self.visual.allowed_aspect_ratios)):
            raise ValueError("visual.allowed_aspect_ratios must be unique.")
        if len(self.distribution.channels) != len(set(self.distribution.channels)):
            raise ValueError("distribution.channels must be unique.")
        return self

    def fingerprint_payload(self) -> dict[str, Any]:
        """Pack content that participates in generation/QA input fingerprints.

        Distribution targets never influence generation or review; excluding them keeps
        fingerprints of artefacts built from snapshots taken before the field existed
        identical to the ones recomputed after the field was introduced.
        """

        return self.model_dump(mode="json", exclude=set(_FINGERPRINT_EXCLUDED_FIELDS))

    def supports(self, *, locale: str, content_format: str) -> bool:
        return locale in self.locales and content_format in self.formats
