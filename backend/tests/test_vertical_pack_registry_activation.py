from __future__ import annotations

import contextlib
import socket
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from editorial_os_api.persistence.models import VerticalPackRecord
from editorial_os_api.persistence.session import get_session_factory
from editorial_os_api.vertical_packs.builtin import generic_demo_pack
from editorial_os_api.vertical_packs.registry import (
    ActivationConflictError,
    ProposedSource,
    VerticalPackRegistry,
    feed_source_key,
    pack_sha256,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def _schema() -> None:
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")


def _resolver(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port))]


def _draft(registry: VerticalPackRegistry, key: str, version: str, urls: list[str]) -> str:
    pack = generic_demo_pack().model_copy(
        update={"key": key, "version": version, "display_name": "Fixture", "metadata": {}}
    )
    registry.upsert_draft(
        pack,
        proposed_sources=[ProposedSource(url=url) for url in urls],
        channel_bindings={},
        actor="op",
    )
    return pack_sha256(pack)


def test_concurrent_activation_of_two_versions_of_a_new_key_serializes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from editorial_os_api.vertical_packs import registry as registry_module

    meeting = threading.Barrier(2)
    original = registry_module.reconcile_owned_sources

    def rendezvous(*args: Any, **kwargs: Any) -> Any:
        # Without a per-key lock both activations reach this point together and then
        # both commit an ACTIVE row; with it the second one is still waiting for the lock.
        with contextlib.suppress(threading.BrokenBarrierError):
            meeting.wait(timeout=1.5)
        return original(*args, **kwargs)

    monkeypatch.setattr(registry_module, "reconcile_owned_sources", rendezvous)
    registry = VerticalPackRegistry(get_session_factory(), resolver=_resolver)
    key = f"race-{uuid4().hex[:8]}"
    shas = {v: _draft(registry, key, v, []) for v in ("1", "2")}
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def run(version: str) -> None:
        barrier.wait()
        try:
            registry.activate(key, version, expected_sha256=shas[version], actor="op")
        except BaseException as exc:  # noqa: BLE001 - the test inspects every failure
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(v,)) for v in shas]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    with get_session_factory()() as session:
        statuses = [
            row.status
            for row in session.scalars(
                select(VerticalPackRecord).where(VerticalPackRecord.key == key)
            )
        ]
    assert sorted(statuses) == ["ACTIVE", "RETIRED"]


def test_integrity_error_during_activation_maps_to_registry_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = VerticalPackRegistry(get_session_factory(), resolver=_resolver)
    key = f"race-{uuid4().hex[:8]}"
    sha = _draft(registry, key, "1", [])

    def boom(*_: Any, **__: Any) -> None:
        raise IntegrityError("INSERT", {}, Exception("duplicate key"))

    monkeypatch.setattr(registry, "_activate_locked", boom)
    with pytest.raises(ActivationConflictError) as excinfo:
        registry.activate(key, "1", expected_sha256=sha, actor="op")
    assert excinfo.value.status_code == 409


def test_feed_urls_are_resolved_before_the_row_lock_is_taken() -> None:
    lock_free: list[bool] = []
    key = f"lock-{uuid4().hex[:8]}"

    def resolver(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        with get_session_factory()() as other:
            try:
                other.execute(
                    select(VerticalPackRecord.id)
                    .where(VerticalPackRecord.key == key)
                    .with_for_update(nowait=True)
                ).all()
                lock_free.append(True)
            except Exception:  # noqa: BLE001 - a lock failure is the signal under test
                lock_free.append(False)
        return _resolver(host, port)

    registry = VerticalPackRegistry(get_session_factory(), resolver=resolver)
    sha = _draft(registry, key, "1", ["https://feeds.example.org/rss.xml"])
    registry.activate(key, "1", expected_sha256=sha, actor="op")

    assert lock_free == [True]


def test_feed_source_key_lowercases_scheme_and_host_only() -> None:
    assert feed_source_key("HTTPS://Feeds.Example.ORG/Rss.xml") == feed_source_key(
        "https://feeds.example.org/Rss.xml"
    )
    assert feed_source_key("https://feeds.example.org/Rss.xml") != feed_source_key(
        "https://feeds.example.org/rss.xml"
    )
    assert feed_source_key("https://feeds.example.org/a?Token=AB") != feed_source_key(
        "https://feeds.example.org/a?token=ab"
    )
    assert feed_source_key(" https://feeds.example.org/rss.xml ") == feed_source_key(
        "https://feeds.example.org/rss.xml"
    )
