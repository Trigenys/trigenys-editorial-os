from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, quote, urlparse

import asgi
from editorial_os_api.config import Settings
from editorial_os_api.main import create_app
from js import Request as JSRequest
from workers import Response, WorkerEntrypoint


def _text(value: object | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    return raw or None


SERVICE_TOKEN_ACTOR_PREFIX = "access-service-token:"


def _assertion_claims(assertion: str) -> dict[str, object]:
    """Decode the payload of the Access JWT already validated at the edge.

    The Worker is only reachable through Cloudflare Access, which verifies the
    signature before forwarding. Malformed assertions yield no claims and
    therefore no identity (fail closed).
    """
    parts = assertion.split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except (ValueError, UnicodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _access_identity(request: object, assertion: str) -> str | None:
    """Return the verified Access identity: a user email or a service token."""
    email = _text(request.headers.get("Cf-Access-Authenticated-User-Email"))
    if email is not None:
        return email
    claims = _assertion_claims(assertion)
    if _text(claims.get("email")) is not None:
        # A user assertion without the forwarded email header is inconsistent.
        return None
    common_name = _text(claims.get("common_name"))
    if common_name is None:
        return None
    return f"{SERVICE_TOKEN_ACTOR_PREFIX}{common_name}"


def _bool(value: object | None, *, default: bool = False) -> bool:
    raw = _text(value)
    if raw is None:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def _hyperdrive_database_url(binding: object) -> str:
    user = quote(str(getattr(binding, "user")), safe="")
    password = quote(str(getattr(binding, "password")), safe="")
    host = str(getattr(binding, "host"))
    port = int(getattr(binding, "port"))
    database = quote(str(getattr(binding, "database")), safe="")
    return f"postgresql+pg8000://{user}:{password}@{host}:{port}/{database}"


def _settings_for_env(env: object) -> Settings:
    payload_token = _text(getattr(env, "EDITORIAL_OS_PAYLOAD_API_TOKEN", None))
    return Settings(
        environment="staging",
        deployment_label="cloudflare-worker",
        database_url=_hyperdrive_database_url(getattr(env, "HYPERDRIVE")),
        database_echo=False,
        langfuse_enabled=False,
        posthog_enabled=False,
        payload_enabled=bool(payload_token),
        payload_base_url=(
            _text(getattr(env, "EDITORIAL_OS_PAYLOAD_BASE_URL", None))
            or "https://insight.trigenys.com"
        ),
        payload_api_token=payload_token,
        payload_collection=(
            _text(getattr(env, "EDITORIAL_OS_PAYLOAD_COLLECTION", None)) or "posts"
        ),
        payload_auth_mode=(
            _text(getattr(env, "EDITORIAL_OS_PAYLOAD_AUTH_MODE", None)) or "bearer"
        ),
        payload_auth_collection=(
            _text(getattr(env, "EDITORIAL_OS_PAYLOAD_AUTH_COLLECTION", None)) or "users"
        ),
        postiz_enabled=False,
        n8n_enabled=False,
        remotion_enabled=False,
        operator_api_token=_text(
            getattr(env, "EDITORIAL_OS_OPERATOR_TOKEN", None)
        ),
    )


class Default(WorkerEntrypoint):
    """Cloudflare transport adapter around the canonical FastAPI application."""

    async def fetch(self, request):
        # All Worker routes except the explicitly public health probes are
        # protected by Cloudflare Access at the edge. Authenticated operator
        # requests carry the Cloudflare-signed assertion; the legacy FastAPI
        # bearer token is injected *only in the Worker*, never sent to a browser.
        parsed_url = urlparse(str(request.url))
        path = parsed_url.path

        # A dedicated radar service identity is confined to one GET endpoint
        # and one configured vertical. Check this before any app route, not
        # just the operator console: pilot mutations must be unreachable too.
        radar_client_id = _text(
            getattr(self.env, "EDITORIAL_OS_RADAR_ACCESS_CLIENT_ID", None)
        )
        radar_vertical = _text(
            getattr(self.env, "EDITORIAL_OS_RADAR_VERTICAL", None)
        )
        assertion = _text(request.headers.get("Cf-Access-Jwt-Assertion"))
        claims = _assertion_claims(assertion) if assertion else {}
        radar_identity = (
            radar_client_id is not None
            and _text(claims.get("common_name")) == radar_client_id
            and _text(claims.get("email")) is None
        )
        if radar_identity:
            if (
                not radar_vertical
                or path != "/api/operator/radar/proposals"
                or request.method != "GET"
                or parse_qs(parsed_url.query).get("vertical") != [radar_vertical]
            ):
                return Response.json(
                    {"detail": "Radar service access is read-only and scoped."},
                    status=403,
                )
        elif path == "/api/operator/radar/proposals":
            return Response.json(
                {"detail": "Dedicated radar service access is required."},
                status=403 if assertion else 401,
            )

        if path.startswith("/api/operator/"):
            assertion = _text(request.headers.get("Cf-Access-Jwt-Assertion"))
            if assertion is None:
                return Response.json(
                    {"detail": "Cloudflare Access authentication is required."},
                    status=401,
                )
            identity = _access_identity(request, assertion)
            if identity is None or len(identity) > 255:
                return Response.json(
                    {"detail": "Verified Cloudflare Access identity is required."},
                    status=401,
                )
            operator_token = _text(getattr(self.env, "EDITORIAL_OS_OPERATOR_TOKEN", None))
            if operator_token is None:
                return Response.json(
                    {"detail": "Operator authentication is not configured."},
                    status=503,
                )
            # The workers-runtime-sdk wraps the native JS Request in a Python
            # workers.Request. Passing that wrapper to js.Request.new() makes
            # JavaScript interpret its repr as a URL (Worker error 1101).
            # Pass its native js_object instead; this preserves method/body.
            request = JSRequest.new(request.js_object)
            request.headers.set("Authorization", f"Bearer {operator_token}")
            # Never forward a client-supplied actor: replace it with Access identity.
            request.headers.set("X-Editorial-Verified-Actor", identity)

        application = getattr(self, "_editorial_os_app", None)
        if application is None:
            application = create_app(_settings_for_env(self.env))
            self._editorial_os_app = application

        return await asgi.fetch(application, request, self.env)
