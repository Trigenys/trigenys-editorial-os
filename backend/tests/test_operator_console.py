from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from editorial_os_api import db as database
from editorial_os_api.config import Settings
from editorial_os_api.domain.enums import GateKind, RiskClass, WorkflowStatus
from editorial_os_api.main import app, create_app
from editorial_os_api.operator_console.service import OperatorConsoleService
from editorial_os_api.orchestration.engine import PostgresWorkflowEngine
from editorial_os_api.orchestration.policy import GatePolicy
from editorial_os_api.persistence.models import (
    GateDecision,
    ModelUsageRecord,
    TopicCandidate,
    WorkflowRun,
)
from editorial_os_api.persistence.session import get_session_factory

BACKEND_DIR = Path(__file__).resolve().parents[1]
client = TestClient(app)


def _upgrade_schema() -> None:
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")


def _run(
    *,
    status: str,
    resume_status: str | None = None,
    vertical: str = "operator-fixture",
) -> WorkflowRun:
    _upgrade_schema()
    with get_session_factory().begin() as session:
        run = WorkflowRun(
            vertical_key=vertical,
            vertical_version="1",
            status=status,
            risk_class="R1",
            confidence_class="C3",
            policy_version="1",
            idempotency_key=f"operator-{uuid4().hex}",
            context={"provider_api_token": "must-never-reach-browser"},
            resume_status=resume_status,
        )
        session.add(run)
        session.flush()
        session.expunge(run)
        return run


def _candidate_run(vertical: str = "operator-fixture") -> tuple[WorkflowRun, TopicCandidate]:
    run = _run(status="CANDIDATE", vertical=vertical)
    with get_session_factory().begin() as session:
        topic = TopicCandidate(
            workflow_run_id=run.id,
            version=1,
            cluster_key=f"topic-{uuid4().hex}",
            title="Operator fixture topic",
            proposed_angle="Inspect the evidence before approval.",
            proposed_format="article",
            urgency="NORMAL",
            decision="PROPOSE",
            novelty_score=80,
            relevance_score=90,
            source_diversity_score=70,
            composite_score=82,
            risk_class="R1",
            confidence_class="C3",
            reason_codes=["fixture"],
            source_item_ids=[],
            reason_details={},
        )
        session.add(topic)
        session.flush()
        session.expunge(topic)
        return run, topic


def test_operator_queue_filters_and_never_exposes_run_context() -> None:
    run, _ = _candidate_run()
    with get_session_factory().begin() as session:
        session.add(
            ModelUsageRecord(
                workflow_run_id=run.id,
                agent_id="fixture-agent",
                task="fixture-task",
                call_key=f"call-{uuid4().hex}",
                route_name="fixture",
                provider_model="fixture/model",
                status="SUCCEEDED",
                reserved_cost_usd=Decimal("0.010000"),
                actual_cost_usd=Decimal("0.008000"),
                cost_is_estimated=False,
                input_tokens=100,
                output_tokens=40,
                latency_ms=250,
            )
        )

    response = client.get(
        "/api/operator/runs",
        params={
            "vertical": "operator-fixture",
            "status": "CANDIDATE",
            "topic_decision": "PROPOSE",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert any(item["id"] == str(run.id) for item in payload)

    detail = client.get(f"/api/operator/runs/{run.id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["run"]["pending_gate"] == "A"
    assert body["usage"]["calls"] == 1
    assert body["usage"]["input_tokens"] == 100
    assert "context" not in body["run"]
    assert "must-never-reach-browser" not in detail.text


def test_radar_queue_is_read_only_and_vertical_scoped() -> None:
    run, _ = _candidate_run()
    response = client.get(
        "/api/operator/radar/proposals",
        params={"vertical": "operator-fixture", "limit": 100},
    )
    assert response.status_code == 200
    rows = response.json()
    assert any(item["id"] == str(run.id) for item in rows)
    assert all(item["vertical_key"] == "operator-fixture" for item in rows)
    assert all(item["topic_decision"] == "PROPOSE" for item in rows)
    assert all(item["pending_gate"] == "A" for item in rows)
    assert all("topic_source_urls" in item for item in rows)
    assert "must-never-reach-browser" not in response.text
    assert client.get("/api/operator/radar/proposals").status_code == 422
    assert client.post("/api/operator/radar/proposals").status_code == 405


def test_radar_filters_superseded_proposals_before_limit() -> None:
    vertical = f"radar-{uuid4().hex}"
    current, _ = _candidate_run(vertical)
    superseded, _ = _candidate_run(vertical)
    with get_session_factory().begin() as session:
        now = datetime.now(UTC)
        old = session.get(WorkflowRun, current.id)
        newer = session.get(WorkflowRun, superseded.id)
        assert old is not None and newer is not None
        old.updated_at = now - timedelta(minutes=5)
        newer.updated_at = now
        session.add(
            TopicCandidate(
                workflow_run_id=superseded.id,
                version=2,
                cluster_key=f"superseding-{uuid4().hex}",
                title="Superseded candidate",
                proposed_angle="No longer eligible",
                proposed_format="article",
                urgency="NORMAL",
                decision="HOLD",
                risk_class="R1",
                confidence_class="C3",
            )
        )
    response = client.get(
        "/api/operator/radar/proposals",
        params={"vertical": vertical, "limit": 1},
    )
    assert response.status_code == 200
    assert [row["id"] for row in response.json()] == [str(current.id)]
    queue = client.get(
        "/api/operator/runs",
        params={"vertical": vertical, "topic_decision": "HOLD", "limit": 1},
    )
    assert queue.status_code == 200
    assert [row["id"] for row in queue.json()] == [str(superseded.id)]


def test_radar_seek_pagination_with_equal_timestamps() -> None:
    vertical = f"radar-{uuid4().hex}"
    runs = [_candidate_run(vertical)[0] for _ in range(3)]
    with get_session_factory().begin() as session:
        now = datetime.now(UTC)
        for run in runs:
            row = session.get(WorkflowRun, run.id)
            assert row is not None
            row.updated_at = now
    expected = sorted((str(run.id) for run in runs), reverse=True)
    params: dict[str, str | int] = {"vertical": vertical, "limit": 1}
    found: list[str] = []
    for index in range(3):
        response = client.get("/api/operator/radar/proposals", params=params)
        assert response.status_code == 200
        rows = response.json()
        assert len(rows) == 1
        found.append(rows[0]["id"])
        assert response.headers["X-Radar-Has-More"] == ("true" if index < 2 else "false")
        params = {
            "vertical": vertical, "limit": 1,
            "before_updated_at": rows[0]["updated_at"], "before_id": rows[0]["id"],
        }
    assert found == expected
    assert client.get(
        "/api/operator/radar/proposals",
        params={"vertical": vertical, "before_id": expected[0]},
    ).status_code == 422
    assert client.get(
        "/api/operator/radar/proposals",
        params={"vertical": vertical, "updated_after": "2026-01-01T00:00:00"},
    ).status_code == 422


def test_exact_radar_read_preserves_scope_and_reports_nonconfirmation() -> None:
    vertical = f"radar-{uuid4().hex}"
    run, _ = _candidate_run(vertical)
    other, _ = _candidate_run(f"radar-{uuid4().hex}")
    params = {"vertical": vertical, "proposal_id": str(run.id)}
    response = client.get("/api/operator/radar/proposals", params=params)
    assert response.status_code == 200
    assert response.headers["X-Radar-Exact-Read"] == "eligible"
    assert response.headers["X-Radar-Has-More"] == "false"
    assert [row["id"] for row in response.json()] == [str(run.id)]
    for proposal_id in (str(other.id), str(uuid4())):
        response = client.get(
            "/api/operator/radar/proposals",
            params={"vertical": vertical, "proposal_id": proposal_id},
        )
        assert response.status_code == 200
        assert response.headers["X-Radar-Exact-Read"] == "not-confirmed"
        assert response.json() == []
    with get_session_factory().begin() as session:
        row = session.get(WorkflowRun, run.id)
        assert row is not None
        row.status = "REJECTED"
    response = client.get("/api/operator/radar/proposals", params=params)
    assert response.status_code == 200
    assert response.headers["X-Radar-Exact-Read"] == "not-confirmed"
    assert response.json() == []
    assert client.get(
        "/api/operator/radar/proposals",
        params={**params, "updated_after": "2026-01-01T00:00:00Z"},
    ).status_code == 422


def test_gate_policy_filters_before_limit() -> None:
    vertical = f"radar-{uuid4().hex}"
    allowed, _ = _candidate_run(vertical)
    excluded, _ = _candidate_run(vertical)
    with get_session_factory().begin() as session:
        now = datetime.now(UTC)
        older = session.get(WorkflowRun, allowed.id)
        newer = session.get(WorkflowRun, excluded.id)
        assert older is not None and newer is not None
        older.risk_class = "R2"
        older.updated_at = now - timedelta(minutes=5)
        newer.risk_class = "R1"
        newer.updated_at = now
    factory = get_session_factory()
    policy = GatePolicy(
        mvp_lock=False,
        required_by_default=frozenset(),
        risk_required={RiskClass.R2: frozenset({GateKind.TOPIC})},
    )
    service = OperatorConsoleService(
        factory, workflow_engine=PostgresWorkflowEngine(factory, policy=policy)
    )
    rows = service.list_runs(
        vertical=vertical, status=WorkflowStatus.CANDIDATE,
        topic_decision="PROPOSE", pending_topic_gate=True, limit=1,
    )
    assert [row.id for row in rows] == [allowed.id]
    assert rows[0].pending_gate == "A"


def test_cloudflare_verified_identity_is_used_for_operator_audit() -> None:
    run, _ = _candidate_run()
    headers = {"X-Editorial-Verified-Actor": "verified@trigenys.com"}

    identity = client.get("/api/operator/session", headers=headers)
    assert identity.status_code == 200
    assert identity.json() == {"actor_id": "verified@trigenys.com"}

    response = client.post(
        f"/api/operator/runs/{run.id}/gate",
        headers=headers,
        json={
            "outcome": "APPROVED",
            "actor_id": "spoofed@invalid.test",
            "reason": "Topic context reviewed.",
        },
    )
    assert response.status_code == 200

    with get_session_factory()() as session:
        decision = session.scalar(
            select(GateDecision).where(GateDecision.workflow_run_id == run.id)
        )
        assert decision is not None
        assert decision.actor_id == "verified@trigenys.com"


def test_gate_action_resolves_canonical_artifact_server_side_and_audits_actor() -> None:
    run, topic = _candidate_run()

    bypass = client.post(
        f"/api/operator/runs/{run.id}/gate",
        json={
            "outcome": "APPROVED",
            "actor_id": "operator@example.test",
            "artifact_id": str(uuid4()),
        },
    )
    assert bypass.status_code == 422

    response = client.post(
        f"/api/operator/runs/{run.id}/gate",
        json={
            "outcome": "APPROVED",
            "actor_id": "operator@example.test",
            "reason": "Evidence reviewed.",
            "details": {"device": "tablet"},
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["run"]["status"] == "TOPIC_APPROVED"
    assert payload["run"]["state_version"] == 1

    with get_session_factory()() as session:
        decision = session.scalar(
            select(GateDecision)
            .where(GateDecision.workflow_run_id == run.id)
            .order_by(GateDecision.decided_at.desc())
            .limit(1)
        )
        assert decision is not None
        assert decision.gate == "A"
        assert decision.artifact_type == "topic_candidate"
        assert decision.artifact_id == topic.id
        assert decision.artifact_version == topic.version
        assert decision.actor_id == "operator@example.test"
        assert decision.reason == "Evidence reviewed."
        assert decision.details["surface"] == "operator-console"


def test_operator_cannot_decide_a_gate_from_a_non_gate_state() -> None:
    run = _run(status="VERIFIED")

    response = client.post(
        f"/api/operator/runs/{run.id}/gate",
        json={
            "outcome": "APPROVED",
            "actor_id": "operator@example.test",
        },
    )

    assert response.status_code == 409
    assert "no gate awaiting" in response.json()["detail"].lower()


def test_retryable_run_can_be_recovered_from_console() -> None:
    run = _run(status="FAILED_RETRYABLE", resume_status="VERIFIED")

    response = client.post(
        f"/api/operator/runs/{run.id}/recover",
        json={
            "actor_id": "operator@example.test",
            "reason": "Provider is healthy again.",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["run"]["status"] == "VERIFIED"
    assert payload["recovery_action"] is None


def test_recovery_is_rejected_when_workflow_state_does_not_allow_it() -> None:
    run = _run(status="PUBLISHED")

    response = client.post(
        f"/api/operator/runs/{run.id}/recover",
        json={"actor_id": "operator@example.test"},
    )

    assert response.status_code == 409
    assert "not legal" in response.json()["detail"].lower()


def test_staging_operator_api_requires_bearer_token() -> None:
    protected = TestClient(
        create_app(
            Settings(
                environment="staging",
                operator_api_token="operator-secret",
                langfuse_enabled=False,
                posthog_enabled=False,
                payload_enabled=False,
                postiz_enabled=False,
                n8n_enabled=False,
                remotion_enabled=False,
            )
        )
    )

    missing = protected.get("/api/operator/runs")
    assert missing.status_code == 401

    invalid = protected.get(
        "/api/operator/runs",
        headers={"Authorization": "Bearer wrong-secret"},
    )
    assert invalid.status_code == 401


def test_staging_operator_api_fails_closed_without_configured_secret() -> None:
    protected = TestClient(
        create_app(
            Settings(
                environment="staging",
                operator_api_token=None,
                langfuse_enabled=False,
                posthog_enabled=False,
                payload_enabled=False,
                postiz_enabled=False,
                n8n_enabled=False,
                remotion_enabled=False,
            )
        )
    )

    response = protected.get(
        "/api/operator/runs",
        headers={"Authorization": "Bearer anything"},
    )
    assert response.status_code == 503


def test_hyperdrive_engine_does_not_pool_worker_request_sockets(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_create_engine(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return object()

    database._engine_for.cache_clear()
    monkeypatch.setattr(database, "create_engine", fake_create_engine)
    database.get_engine(
        Settings(
            database_url="postgresql+pg8000://worker:secret@127.0.0.1:5432/editorial",
            database_echo=False,
        )
    )

    assert calls
    kwargs = calls[0]["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["poolclass"].__name__ == "NullPool"
    assert kwargs["connect_args"] == {"ssl_context": False}
    database._engine_for.cache_clear()
