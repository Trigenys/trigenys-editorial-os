from __future__ import annotations

from secrets import compare_digest

from fastapi import Header, HTTPException, Request, status


def authenticate_operator(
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


def trusted_access_actor(request: Request) -> str | None:
    # The Worker overwrites this header after Cloudflare Access authentication.
    # Bare API-token clients retain the existing explicit actor_id behaviour.
    identity = request.headers.get("x-editorial-verified-actor")
    return identity if identity and len(identity) <= 255 else None
