from __future__ import annotations

import hashlib
import json
import socket
from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from editorial_os_api.domain.enums import AuditActorKind, EvidenceTier, SourceKind
from editorial_os_api.net.safe_fetch import Resolver, assert_public_url
from editorial_os_api.persistence.base import utcnow
from editorial_os_api.persistence.models import AuditEvent, VerticalPackRecord
from editorial_os_api.persistence.models import Source as SourceRow
from editorial_os_api.scout.contracts import FetchPolicy, SourceRegistration
from editorial_os_api.scout.registry import reconcile_owned_sources
from editorial_os_api.vertical_packs.builtin import (
    builtin_keys,
    builtin_versions,
    get_builtin_vertical_pack,
)
from editorial_os_api.vertical_packs.contracts import ChannelKind, VerticalPack

PackOrigin = Literal["builtin", "operator"]
PackStatus = Literal["DRAFT", "ACTIVE", "RETIRED"]
UpsertOutcome = Literal["created", "updated", "unchanged"]


class ProposedSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(default=None, max_length=200)
    kind: Literal["RSS", "ATOM"] = "RSS"
    accepted: bool = True


class VerticalPackView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    version: str
    status: PackStatus
    origin: PackOrigin
    pack: VerticalPack
    pack_sha256: str
    proposed_sources: list[ProposedSource] = Field(default_factory=list)
    channel_bindings: dict[ChannelKind, str] = Field(default_factory=dict)
    activated_at: datetime | None = None
    source_ids: dict[str, UUID] = Field(default_factory=dict)


class VerticalPackRegistryError(Exception):
    """Base class for registry conflicts; ``status_code`` maps to HTTP."""

    status_code = 409


class ReservedVerticalKeyError(VerticalPackRegistryError):
    """The key belongs to a built-in pack and cannot be created or changed."""


class ImmutablePackVersionError(VerticalPackRegistryError):
    """An ACTIVE or RETIRED version cannot be modified."""


class StalePackError(VerticalPackRegistryError):
    """The caller reviewed a different pack content than the stored one."""


class ActivationConflictError(VerticalPackRegistryError):
    """Another activation or edit of the same key won a concurrent race."""


class UnknownVerticalPackError(VerticalPackRegistryError):
    status_code = 404


def pack_sha256(pack: VerticalPack) -> str:
    payload = json.dumps(pack.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def owned_registry_id(key: str) -> str:
    return f"vertical-pack:{key}"


def _normalize_feed_url(url: str) -> str:
    """Lower-case the case-insensitive parts (scheme, host); keep path and query as given."""

    cleaned = url.strip()
    try:
        parts = urlsplit(cleaned)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return cleaned.lower()
    if not parts.scheme or host is None:
        return cleaned.lower()
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    if parts.username is not None:
        credentials = parts.username + (f":{parts.password}" if parts.password is not None else "")
        netloc = f"{credentials}@{netloc}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, parts.query, parts.fragment))


def feed_source_key(url: str) -> str:
    return hashlib.sha256(_normalize_feed_url(url).encode("utf-8")).hexdigest()[:16]


class VerticalPackRegistry:
    """Resolves vertical packs: built-ins (code) first, then operator packs (database)."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        resolver: Resolver = socket.getaddrinfo,
    ) -> None:
        self._session_factory = session_factory
        self._resolver = resolver

    def resolve(self, key: str, version: str) -> VerticalPack:
        try:
            return get_builtin_vertical_pack(key, version)
        except KeyError:
            pass
        with self._session_factory() as session:
            row = self._row(session, key, version)
            if row is None or row.status == "DRAFT":
                raise KeyError(f"Unknown vertical pack {key!r} version {version!r}.")
            return VerticalPack.model_validate(row.pack)

    def list_versions(self) -> list[VerticalPackView]:
        views = [self._builtin_view(key, version) for key, version in builtin_versions()]
        with self._session_factory() as session:
            rows = session.scalars(
                select(VerticalPackRecord).order_by(
                    VerticalPackRecord.key, VerticalPackRecord.created_at
                )
            )
            views.extend(self._view(row, {}) for row in rows)
        return views

    def get(self, key: str, version: str) -> VerticalPackView:
        if key in builtin_keys():
            try:
                return self._builtin_view(key, version)
            except KeyError as exc:
                raise UnknownVerticalPackError(str(exc)) from exc
        with self._session_factory() as session:
            row = self._row(session, key, version)
            if row is None:
                raise UnknownVerticalPackError(
                    f"Unknown vertical pack {key!r} version {version!r}."
                )
            return self._view(row, self._source_ids(session, row))

    def upsert_draft(
        self,
        pack: VerticalPack,
        *,
        proposed_sources: list[ProposedSource],
        channel_bindings: Mapping[str, str],
        actor: str,
    ) -> tuple[VerticalPackView, UpsertOutcome]:
        if pack.key in builtin_keys():
            raise ReservedVerticalKeyError(f"Vertical key {pack.key!r} is reserved.")
        digest = pack_sha256(pack)
        proposals = [item.model_dump(mode="json") for item in proposed_sources]
        bindings = dict(channel_bindings)
        now = utcnow()

        with self._session_factory.begin() as session:
            inserted = session.execute(
                pg_insert(VerticalPackRecord)
                .values(
                    id=uuid4(),
                    key=pack.key,
                    version=pack.version,
                    status="DRAFT",
                    pack=pack.model_dump(mode="json"),
                    pack_sha256=digest,
                    proposed_sources=proposals,
                    channel_bindings=bindings,
                    created_by=actor,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(constraint="vertical_pack_key_version")
                .returning(VerticalPackRecord.id)
            ).first()
            row = self._row(session, pack.key, pack.version, lock=True)
            if row is None:  # pragma: no cover - the insert above guarantees the row
                raise UnknownVerticalPackError(pack.key)

            if inserted is not None:
                outcome: UpsertOutcome = "created"
            elif (
                row.pack_sha256 == digest
                and row.proposed_sources == proposals
                and row.channel_bindings == bindings
            ):
                return self._view(row, self._source_ids(session, row)), "unchanged"
            else:
                outcome = "updated"
                if row.status != "DRAFT" and (
                    row.pack_sha256 != digest or row.proposed_sources != proposals
                ):
                    raise ImmutablePackVersionError(
                        f"Version {pack.version!r} of {pack.key!r} is {row.status} and immutable; "
                        "publish a new version instead."
                    )
                row.pack = pack.model_dump(mode="json")
                row.pack_sha256 = digest
                row.proposed_sources = proposals
                row.channel_bindings = bindings
                row.updated_at = now

            self._audit(
                session,
                "vertical_pack.saved",
                row,
                actor,
                {"outcome": outcome, "pack_sha256": digest},
            )
            return self._view(row, self._source_ids(session, row)), outcome

    def activate(
        self,
        key: str,
        version: str,
        *,
        expected_sha256: str,
        actor: str,
    ) -> VerticalPackView:
        if key in builtin_keys():
            raise ReservedVerticalKeyError(f"Vertical key {key!r} is reserved.")
        # DNS validation happens before any row lock is taken so a slow resolver cannot
        # hold the transaction (and the key's activation lock) open.
        validated = self._prevalidate_sources(key, version)
        try:
            with self._session_factory.begin() as session:
                session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key}
                )
                return self._activate_locked(
                    session, key, version, expected_sha256, actor, validated
                )
        except IntegrityError as exc:
            raise ActivationConflictError(
                f"Concurrent activation of {key!r}; retry the request."
            ) from exc

    def _prevalidate_sources(self, key: str, version: str) -> list[dict[str, object]] | None:
        with self._session_factory() as session:
            row = self._row(session, key, version)
            if row is None or row.status != "DRAFT":
                return None
            proposals = list(row.proposed_sources)
        for raw in proposals:
            proposal = ProposedSource.model_validate(raw)
            if proposal.accepted:
                assert_public_url(proposal.url, resolver=self._resolver)
        return proposals

    def _activate_locked(
        self,
        session: Session,
        key: str,
        version: str,
        expected_sha256: str,
        actor: str,
        validated: list[dict[str, object]] | None,
    ) -> VerticalPackView:
        row = self._row(session, key, version, lock=True)
        if row is None:
            raise UnknownVerticalPackError(f"Unknown vertical pack {key!r} version {version!r}.")
        if row.pack_sha256 != expected_sha256:
            raise StalePackError("Pack content changed since it was reviewed.")
        if row.status == "ACTIVE":
            return self._view(row, self._source_ids(session, row))
        if row.status == "RETIRED":
            raise ImmutablePackVersionError("A retired version cannot be reactivated.")
        if validated is None or list(row.proposed_sources) != validated:
            raise StalePackError("Proposed sources changed during activation; retry the request.")

        pack = VerticalPack.model_validate(row.pack)
        specs = self._source_specs(pack, row.proposed_sources)

        previous = session.scalars(
            select(VerticalPackRecord)
            .where(VerticalPackRecord.key == key, VerticalPackRecord.status == "ACTIVE")
            .with_for_update()
        ).all()
        for old in previous:
            old.status = "RETIRED"
        session.flush()

        now = utcnow()
        row.status = "ACTIVE"
        row.activated_by = actor
        row.activated_at = now
        row.updated_at = now
        ids = reconcile_owned_sources(
            session,
            registry_id=owned_registry_id(key),
            vertical_key=key,
            specs=specs,
            disable_missing=True,
        )
        self._audit(
            session,
            "vertical_pack.activated",
            row,
            actor,
            {
                "pack_sha256": row.pack_sha256,
                "retired_versions": [old.version for old in previous],
                "sources": len(ids),
            },
        )
        return self._view(row, ids)

    def _source_specs(
        self, pack: VerticalPack, proposals: list[dict[str, object]]
    ) -> dict[str, SourceRegistration]:
        specs: dict[str, SourceRegistration] = {}
        for raw in proposals:
            proposal = ProposedSource.model_validate(raw)
            if not proposal.accepted:
                continue
            key = feed_source_key(proposal.url)
            specs[key] = SourceRegistration(
                name=proposal.title or urlsplit(proposal.url).hostname or proposal.url,
                kind=SourceKind(proposal.kind),
                base_url=proposal.url,
                trust_tier=EvidenceTier.E1,
                default_evidence_tier=EvidenceTier.E1,
                locale=pack.default_locale,
                vertical_keys=[pack.key],
                fetch_policy=FetchPolicy(interval_seconds=3600),
                retention_days=90,
                redact_raw_content=True,
                config={
                    "registry_id": owned_registry_id(pack.key),
                    "source_key": key,
                    "collection_mode": "feed",
                    "publisher_url": proposal.url,
                    "store_full_text": False,
                    "scrape_policy": "respect-robots-and-terms",
                    "origin": "operator-onboarding",
                },
            )
        return specs

    @staticmethod
    def _row(
        session: Session, key: str, version: str, *, lock: bool = False
    ) -> VerticalPackRecord | None:
        statement = select(VerticalPackRecord).where(
            VerticalPackRecord.key == key, VerticalPackRecord.version == version
        )
        if lock:
            statement = statement.with_for_update()
        return session.scalar(statement)

    @staticmethod
    def _source_ids(session: Session, row: VerticalPackRecord) -> dict[str, UUID]:
        if row.status != "ACTIVE":
            return {}
        registry_id = owned_registry_id(row.key)
        sources = session.scalars(
            select(SourceRow).where(SourceRow.vertical_keys.contains([row.key]))
        )
        return {
            str(source.config["source_key"]): source.id
            for source in sources
            if source.enabled
            and source.config.get("registry_id") == registry_id
            and source.config.get("source_key")
        }

    @staticmethod
    def _builtin_view(key: str, version: str) -> VerticalPackView:
        pack = get_builtin_vertical_pack(key, version)
        return VerticalPackView(
            key=pack.key,
            version=pack.version,
            status="ACTIVE",
            origin="builtin",
            pack=pack,
            pack_sha256=pack_sha256(pack),
        )

    @staticmethod
    def _view(row: VerticalPackRecord, source_ids: dict[str, UUID]) -> VerticalPackView:
        return VerticalPackView(
            key=row.key,
            version=row.version,
            status=row.status,  # type: ignore[arg-type]
            origin="operator",
            pack=VerticalPack.model_validate(row.pack),
            pack_sha256=row.pack_sha256,
            proposed_sources=[ProposedSource.model_validate(item) for item in row.proposed_sources],
            channel_bindings=dict(row.channel_bindings),  # type: ignore[arg-type]
            activated_at=row.activated_at,
            source_ids=source_ids,
        )

    @staticmethod
    def _audit(
        session: Session,
        event_type: str,
        row: VerticalPackRecord,
        actor: str,
        payload: dict[str, object],
    ) -> None:
        session.add(
            AuditEvent(
                workflow_run_id=None,
                actor_kind=AuditActorKind.HUMAN.value,
                actor_id=actor,
                event_type=event_type,
                entity_type="vertical_pack",
                entity_id=row.id,
                occurred_at=utcnow(),
                payload={"key": row.key, "version": row.version, **payload},
            )
        )
