from __future__ import annotations

from datetime import datetime
from secrets import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)

from editorial_os_api.domain.enums import WorkflowStatus
from editorial_os_api.operator_console.models import (
    GateActionRequest,
    OperatorRunDetail,
    OperatorRunSummary,
    RecoveryActionRequest,
)
from editorial_os_api.operator_console.service import (
    OperatorConsoleError,
    OperatorConsoleService,
    OperatorRunNotFoundError,
)
from editorial_os_api.persistence.session import get_session_factory


def _authenticate_operator(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    settings = request.app.state.settings
    if settings.environment not in {"staging", "production"}:
        return

    expected = settings.operator_api_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Operator Console authentication is not configured.",
        )

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Operator Console authentication is required.",
        )

    supplied = authorization.removeprefix("Bearer ").strip()
    if not supplied or not compare_digest(supplied, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Operator Console credential.",
        )


router = APIRouter(
    prefix="/api/operator",
    tags=["operator"],
    dependencies=[Depends(_authenticate_operator)],
)




def _trusted_access_actor(request: Request) -> str | None:
    # The Worker overwrites this header after Cloudflare Access authentication.
    # Bare API-token clients retain the existing explicit actor_id behaviour.
    identity = request.headers.get("x-editorial-verified-actor")
    return identity if identity and len(identity) <= 255 else None


@router.get("/session", response_model=dict[str, str | None])
def operator_session(request: Request) -> dict[str, str | None]:
    return {"actor_id": _trusted_access_actor(request)}


def _service(request: Request) -> OperatorConsoleService:
    return OperatorConsoleService(get_session_factory(request.app.state.settings))


@router.get("/runs", response_model=list[OperatorRunSummary])
def list_runs(
    request: Request,
    vertical: str | None = None,
    run_status: Annotated[WorkflowStatus | None, Query(alias="status")] = None,
    risk: str | None = None,
    topic_decision: str | None = None,
    policy_version: str | None = None,
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[OperatorRunSummary]:
    return _service(request).list_runs(
        vertical=vertical,
        status=run_status,
        risk=risk,
        topic_decision=topic_decision,
        policy_version=policy_version,
        updated_after=updated_after,
        updated_before=updated_before,
        limit=limit,
    )


@router.get("/radar/proposals", response_model=list[OperatorRunSummary])
def radar_proposals(
    request: Request,
    response: Response,
    vertical: Annotated[str, Query(min_length=1, max_length=120)],
    updated_after: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before_updated_at: datetime | None = None,
    before_id: UUID | None = None,
    proposal_id: UUID | None = None,
) -> list[OperatorRunSummary]:
    # Preserve the array contract; signal continuation explicitly.
    # The caller uses the last row's (updated_at, id) as its next seek position.
    if (before_updated_at is None) != (before_id is None):
        raise HTTPException(status_code=422, detail="Both seek fields are required.")
    if any(value is not None and value.utcoffset() is None
           for value in (updated_after, before_updated_at)):
        raise HTTPException(status_code=422, detail="Timezone-aware timestamps required.")
    if proposal_id is not None and (
        updated_after is not None or before_updated_at is not None or before_id is not None
    ):
        raise HTTPException(
            status_code=422, detail="Exact proposal reads cannot use time or seek filters."
        )
    before = (
        (before_updated_at, before_id)
        if before_updated_at is not None and before_id is not None else None
    )
    rows = _service(request).list_runs(
        vertical=vertical,
        status=WorkflowStatus.CANDIDATE,
        topic_decision="PROPOSE",
        updated_after=updated_after,
        limit=limit + 1,
        include_source_urls=True,
        pending_topic_gate=True,
        before=before,
        proposal_id=proposal_id,
    )
    if any(row.topic_decision != "PROPOSE" or row.pending_gate != "A" for row in rows):
        raise HTTPException(status_code=503, detail="Radar inventory policy mismatch.")
    response.headers["X-Radar-Has-More"] = "true" if len(rows) > limit else "false"
    response.headers["Cache-Control"] = "private, no-store"
    if proposal_id is not None:
        response.headers["X-Radar-Exact-Read"] = "eligible" if rows else "not-confirmed"
    return rows[:limit]


@router.get("/runs/{workflow_run_id}", response_model=OperatorRunDetail)
def run_detail(workflow_run_id: UUID, request: Request) -> OperatorRunDetail:
    try:
        return _service(request).detail(workflow_run_id)
    except OperatorRunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workflow run not found.",
        ) from exc


@router.post("/runs/{workflow_run_id}/gate", response_model=OperatorRunDetail)
def decide_gate(
    workflow_run_id: UUID,
    action: GateActionRequest,
    request: Request,
) -> OperatorRunDetail:
    try:
        verified_actor = _trusted_access_actor(request)
        if verified_actor:
            action = action.model_copy(update={"actor_id": verified_actor})
        return _service(request).decide_gate(workflow_run_id, action)
    except OperatorRunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workflow run not found.",
        ) from exc
    except OperatorConsoleError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.post("/runs/{workflow_run_id}/recover", response_model=OperatorRunDetail)
def recover_run(
    workflow_run_id: UUID,
    action: RecoveryActionRequest,
    request: Request,
) -> OperatorRunDetail:
    try:
        verified_actor = _trusted_access_actor(request)
        if verified_actor:
            action = action.model_copy(update={"actor_id": verified_actor})
        return _service(request).recover(workflow_run_id, action)
    except OperatorRunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workflow run not found.",
        ) from exc
    except OperatorConsoleError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
