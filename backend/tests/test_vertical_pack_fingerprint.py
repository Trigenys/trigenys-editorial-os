"""Fingerprint stability for packs loaded from snapshots stored before ``distribution`` existed."""

from __future__ import annotations

import json
from hashlib import sha256
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from editorial_os_api.content_agent.service import ContentAgent
from editorial_os_api.creative_agent.service import CreativeAgent
from editorial_os_api.editorial_qa.loading import _fingerprint as qa_fingerprint
from editorial_os_api.vertical_packs import generic_demo_pack
from editorial_os_api.vertical_packs.contracts import DistributionRules, VerticalPack


def _legacy_snapshot() -> dict[str, Any]:
    snapshot = generic_demo_pack().model_dump(mode="json")
    del snapshot["distribution"]
    return snapshot


def _digest(payload: dict[str, Any]) -> str:
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _with_distribution(pack: VerticalPack) -> VerticalPack:
    return pack.model_copy(update={"distribution": DistributionRules(channels=["linkedin", "x"])})


def test_fingerprint_payload_equals_a_pre_distribution_snapshot() -> None:
    snapshot = _legacy_snapshot()
    pack = VerticalPack.model_validate(snapshot)

    assert pack.fingerprint_payload() == snapshot
    assert _with_distribution(pack).fingerprint_payload() == snapshot


def test_creative_fingerprint_is_stable_for_legacy_snapshots() -> None:
    snapshot = _legacy_snapshot()
    pack = VerticalPack.model_validate(snapshot)
    draft = SimpleNamespace(id=uuid4(), version=3, input_fingerprint="draft-fp")
    legacy = _digest(
        {
            "draft_id": str(draft.id),
            "draft_version": 3,
            "draft_fingerprint": "draft-fp",
            "vertical_pack": snapshot,
            "planner": "planner",
            "provider": "provider",
        }
    )

    for candidate in (pack, _with_distribution(pack)):
        assert (
            CreativeAgent._input_fingerprint(
                draft=draft,  # type: ignore[arg-type]
                vertical_pack=candidate,
                planner_name="planner",
                provider_name="provider",
            )
            == legacy
        )


def test_content_fingerprint_is_stable_for_legacy_snapshots() -> None:
    snapshot = _legacy_snapshot()
    pack = VerticalPack.model_validate(snapshot)
    research = SimpleNamespace(id=uuid4(), version=2)
    legacy = _digest(
        {
            "research_brief_id": str(research.id),
            "research_brief_version": 2,
            "vertical_pack": snapshot,
            "locale": "en",
            "content_format": "article",
            "adapter": "adapter",
            "revision_of_id": None,
            "revision_feedback": None,
        }
    )

    for candidate in (pack, _with_distribution(pack)):
        assert (
            ContentAgent._input_fingerprint(
                research=research,  # type: ignore[arg-type]
                vertical_pack=candidate,
                locale="en",
                content_format="article",
                adapter_name="adapter",
                revision_of_id=None,
                revision_feedback=None,
            )
            == legacy
        )


def test_qa_fingerprint_ignores_distribution() -> None:
    pack = VerticalPack.model_validate(_legacy_snapshot())
    manifest = SimpleNamespace(
        id=uuid4(), version=1, status="READY", rights_status="CLEARED", text_only=True
    )
    draft = SimpleNamespace(model_dump=lambda mode="json": {"id": "d"})
    policy = SimpleNamespace(model_dump=lambda mode="json": {"p": 1})

    def compute(candidate: VerticalPack) -> str:
        return qa_fingerprint(
            draft=draft,  # type: ignore[arg-type]
            manifest=manifest,  # type: ignore[arg-type]
            claims=[],
            assets=[],
            evidence={},
            vertical_pack=candidate,
            policy=policy,  # type: ignore[arg-type]
            adapter_name="adapter",
        )

    assert compute(pack) == compute(_with_distribution(pack))
