from datetime import UTC, datetime
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
import structlog

from app.api.deps import TOKEN_COOKIE_NAME, get_current_user
from app.core.rate_limit import SlidingWindowLimiter, email_login_limiter
from app.core.security import (
    create_access_token,
    create_reset_token,
    decode_access_token,
    decode_reset_token,
    hash_password,
    verify_password,
)
from app.core.task_queue import enqueue_seed_default_sources
from app.db.session import get_db
from app.models import Organization, OrganizationProfile, Role, User
from app.schemas import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    RegisterRequest,
    ResetPasswordRequest,
    Token,
    UserRead,
)
from app.services import audit, slugify

router = APIRouter()
logger = structlog.get_logger(__name__)

# Cookie name and lifetime for JWT auth (SEC-1.5). Name comes from deps to
# avoid an import cycle; the lifetime is local to this module.
TOKEN_COOKIE_MAX_AGE_SECONDS = 3600

# PR2-4: in-process rate limiter for the forgot-password endpoint. 5
# requests per email per hour is the documented contract (spec:
# "6th request in an hour is throttled"). The limiter is module-level so
# state survives across requests within a single process; a process
# restart resets the bucket, which is acceptable for the MVP per design
# §4. Tests clear the bucket between cases via ``forgot_limiter._buckets.clear()``.
forgot_limiter = SlidingWindowLimiter(max_requests=5, window_seconds=3600)

# SEC-REMEDIATION-T1: per-email rate limiter for the register endpoint. 5
# attempts per email per hour, 6th is 429 — same documented contract as
# login and forgot-password. Keyed by email (not IP): the API sits behind
# the Next rewrite, so the socket IP is the web container for all browser
# traffic and a per-IP bucket would be one shared budget. Spraying unique
# emails is bounded by the global per-IP middleware plus the T2
# registration-mode gate. Tests clear the bucket via
# ``register_limiter._buckets.clear()``.
register_limiter = SlidingWindowLimiter(max_requests=5, window_seconds=3600)


def _registration_denial(email: str) -> str | None:
    """Return the 403 detail when registration is gated, else None.

    SEC-REMEDIATION-T2. Modes (REGISTRATION_MODE): ``open`` (default,
    historic behavior), ``closed`` (reject all), ``domain`` (only
    REGISTRATION_ALLOWED_DOMAINS, comma-separated, exact or subdomain
    suffix match). Unknown modes fail closed. Lazy settings import, same
    pattern as ``_smtp_configured`` below, to avoid import cycles.
    """
    from app.core.config import get_settings

    settings = get_settings()
    mode = (settings.registration_mode or "open").lower().strip()
    if mode == "open":
        return None
    if mode == "closed":
        return "Registration is disabled"
    if mode == "domain":
        allowed = {
            d.strip().lower()
            for d in (settings.registration_allowed_domains or "").split(",")
            if d.strip()
        }
        domain = (email or "").lower().strip().rsplit("@", 1)[-1]
        if domain and any(domain == d or domain.endswith("." + d) for d in allowed):
            return None
        return "Email domain not allowed for registration"
    return "Registration is disabled"


def _password_changed_at_epoch(user: User) -> int:
    """Return ``user.password_changed_at`` as epoch seconds, or 0 when NULL.

    Used by both ``forgot-password`` (to embed the claim in the reset
    JWT) and ``reset-password`` (to compare against the claim). Keeping
    the conversion in one place ensures the two endpoints agree on the
    semantics — both treat NULL as the floor (epoch 0) so a user who
    has never changed their password can still request a reset.

    Naive datetimes from the ORM (SQLite drops tzinfo on read) are
    treated as UTC, matching the write path which always uses
    ``datetime.now(UTC)``.
    """
    if user.password_changed_at is None:
        return 0
    pca = user.password_changed_at
    if pca.tzinfo is None:
        pca = pca.replace(tzinfo=UTC)
    return int(pca.timestamp())


def _password_reset_url(token: str) -> str:
    """Build the user-facing reset URL the endpoint logs at info level.

    The Next.js app lives under ``/observatorio/reset-password``. ``FRONTEND_URL``
    is the public origin; the helper appends the base path when it is missing.
    """
    from app.core.config import get_settings
    from app.core.frontend import password_reset_url

    return password_reset_url(token, get_settings().frontend_url)


def _set_token_cookie(response: Response, token: str) -> None:
    """Set the JWT as an HttpOnly cookie for browser-based auth.

    SEC-1.5: dual-support migration — the cookie is the new primary path; the
    Authorization: Bearer header remains supported by get_current_user for legacy
    clients. By default (``COOKIE_SECURE=true``) SameSite=None (with
    Secure=True) allows the cookie to be sent on cross-origin fetch calls
    from the frontend (Vercel) to the API (Render). With
    ``COOKIE_SECURE=false`` (plain-HTTP LAN) the cookie uses Secure=False +
    SameSite=Lax — browsers drop Secure cookies over plain HTTP, and
    SameSite=None requires Secure.
    """
    from app.core.config import get_settings

    secure = get_settings().cookie_secure
    response.set_cookie(
        key=TOKEN_COOKIE_NAME,
        value=token,
        max_age=TOKEN_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=secure,
        samesite="none" if secure else "lax",
        path="/",
    )


def _clear_token_cookie(response: Response) -> None:
    """Delete the JWT cookie on logout (flags must match the set path)."""
    from app.core.config import get_settings

    secure = get_settings().cookie_secure
    response.delete_cookie(
        key=TOKEN_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=secure,
        samesite="none" if secure else "lax",
    )


@router.post("/auth/register", response_model=Token)
def register(payload: RegisterRequest, response: Response, db: Session = Depends(get_db)) -> Token:
    # SEC-REMEDIATION-T1: rate-limit by email before any DB query or
    # password hash so a sustained attacker does not burn CPU/DB.
    email_key = payload.email.lower().strip()
    if not register_limiter.check(email_key):
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again later.",
        )
    # SEC-REMEDIATION-T2: registration-mode gate after rate-limit, before DB.
    denial = _registration_denial(payload.email)
    if denial is not None:
        raise HTTPException(status_code=403, detail=denial)
    existing = db.scalar(select(User).where(User.email == payload.email))
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")
    organization = Organization(
        name=payload.organization_name,
        slug=slugify(payload.organization_name),
        type=payload.organization_type,
        country=payload.country,
    )
    db.add(organization)
    db.flush()
    db.add(
        OrganizationProfile(
            organization_id=organization.id,
            country=payload.country,
            organization_type=payload.organization_type,
            areas_of_interest=["innovación", "emprendimiento"],
            funding_types=["grant", "cofinancing"],
            preferred_currencies=["COP", "USD"],
        )
    )
    user = User(
        email=payload.email,
        name=payload.name,
        password_hash=hash_password(payload.password),
        organization_id=organization.id,
        role=Role.member.value,
    )
    db.add(user)
    db.commit()
    # GAP-1: decouple source seeding from the request path. The Celery
    # task is idempotent (uses check-then-update on (organization_id, key))
    # so races with the bootstrap.py startup sweep are safe. The helper
    # already logs a warning inside the broker-down path; we also surface
    # a request-path warning when the helper returns None so on-call sees
    # the broker outage even if the helper's internal log is lost.
    task_id = enqueue_seed_default_sources(organization.id)
    if task_id is None:
        logger.warning(
            "seed_default_sources_enqueue_skipped",
            org_id=organization.id,
            user_id=user.id,
            hint="broker may be down; bootstrap.py startup sweep will retry",
        )
    token_str = create_access_token(
        user.id,
        {
            "organization_id": organization.id,
            "password_changed_at": _password_changed_at_epoch(user),
        },
        scope="access",
    )
    _set_token_cookie(response, token_str)
    # Keep returning the token in the JSON body for legacy clients (SEC-1.5).
    return Token(access_token=token_str)


@router.post("/auth/login", response_model=Token)
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)) -> Token:
    # SEC-4: rate-limit by email before password validation. 5 attempts
    # per email per hour, 6th gets 429. The check fires before any DB
    # query or password hash so a sustained attacker does not burn CPU.
    email_key = payload.email.lower().strip()
    if not email_login_limiter.check(email_key):
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again later.",
        )

    user = db.scalar(select(User).where(User.email == email_key))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token_str = create_access_token(
        user.id,
        {
            "organization_id": user.organization_id,
            "password_changed_at": _password_changed_at_epoch(user),
        },
        scope="access",
    )
    _set_token_cookie(response, token_str)
    # Keep returning the token in the JSON body for legacy clients (SEC-1.5).
    return Token(access_token=token_str)


@router.post("/auth/logout")
def logout(response: Response) -> dict[str, str]:
    """Clear the JWT cookie. Idempotent — no auth required to drop a session."""
    _clear_token_cookie(response)
    return {"detail": "Sesión cerrada"}


@router.get("/me", response_model=UserRead)
def me(user: User = Depends(get_current_user)) -> User:
    return user


# PR2-3: change-password endpoint. Authenticated (PR1's scope=access is
# enforced by ``get_current_user``). On success we bump
# ``User.password_changed_at`` so PR1-4's JWT claim check invalidates any
# other in-flight session for the same user. The AuditLog row is the
# security trail; the password hash itself is never written to the log.
@router.post("/auth/change-password", status_code=204)
def change_password(
    payload: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    if not verify_password(payload.current_password, user.password_hash):
        # Constant message — do not leak whether the user exists.
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    user.password_hash = hash_password(payload.new_password)
    user.password_changed_at = datetime.now(UTC)
    audit(db, "change_password", "user", user, user.id)
    db.commit()
    logger.info("auth.change_password", user_id=user.id)
    return Response(status_code=204)


# PR2-4: forgot-password endpoint. Public, rate-limited, constant
# response. Signs a ``scope="password_reset"`` JWT for known emails and
# logs the reset URL at info level (or, when SMTP is configured, calls
# ``send_email``). Unknown emails are silently ignored — no DB write,
# no email, no audit log. The constant 200 response prevents email
# enumeration.
@router.post("/auth/forgot-password")
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    # Key the limiter on the lowercased email so case variations
    # ("Alice@..." vs "alice@...") share the same budget. EmailStr
    # normalizes the form via Pydantic, but lower() is the explicit
    # signal that we want this.
    email_key = payload.email.lower()
    if not forgot_limiter.check(email_key):
        # 429 — but DO NOT log or write audit; the throttling itself
        # is the only side effect. Logging here would create a noisy
        # audit trail under attack without adding security value.
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again later.",
        )

    # Constant detail — the response body for a known email is
    # IDENTICAL to the body for an unknown email so a phishing site
    # cannot enumerate which addresses are registered.
    detail = "If the email exists, a reset link was sent"

    user = db.scalar(select(User).where(User.email == email_key))
    if user is not None:
        # Sign a password-reset JWT carrying the current
        # ``password_changed_at`` epoch. The reset-password endpoint
        # compares this claim against the live row to reject tokens
        # issued before the most recent change.
        token = create_reset_token(
            user.id,
            extra={"password_changed_at": _password_changed_at_epoch(user)},
        )
        reset_url = _password_reset_url(token)
        logger.info(
            "auth.forgot_password",
            user_id=user.id,
            smtp_configured=bool(get_settings_smtp_configured()),
        )
        # When SMTP is wired (future change), call ``send_email`` here
        # with the reset URL as the body. The dry-run fallback in
        # ``app.core.email.send_email`` returns ``status="sent",
        # dry_run=True`` when no host is configured — the same return
        # shape as a real send, so the call site is stable.
        try:
            from app.core.email import send_email

            send_email(
                recipient=user.email,
                subject="Reset your ConvocaRadar IA password",
                message=(
                    "You (or someone using your email) requested a password "
                    "reset. Click the link below within 1 hour:\n\n"
                    f"{reset_url}\n\n"
                    "If you did not request this, you can safely ignore this "
                    "message — your password will not change."
                ),
            )
        except Exception as exc:  # noqa: BLE001 — never let SMTP errors leak to the user
            # SMTP must never break the forgot-password contract. The
            # reset URL is already in the log; the user can still copy
            # it from their inbox in a real environment, and the 200
            # response keeps the enumeration contract intact.
            logger.warning("auth.forgot_password.email_failed", error=str(exc))
            # The HTTP response stays constant to prevent account enumeration.
            # In local development only, surface the URL so the developer can
            # complete the flow without an SMTP server. NEVER leak the URL in
            # test, staging, or production — that would let an attacker take
            # over any account if SMTP ever fails (the URL is a valid reset
            # token signed with the same secret as real reset links).
            from app.core.config import get_settings
            if get_settings().app_env == "development":
                detail = reset_url
        audit(db, "forgot_password_requested", "user", user, user.id, metadata={"ip": _client_ip(request)})
        db.commit()
    return {"detail": detail}


def get_settings_smtp_configured() -> str:
    """Tiny helper: return the SMTP host (or empty string) for the audit log.

    Kept as a function so tests can mock it without monkey-patching the
    settings module global.
    """
    from app.core.config import get_settings

    return get_settings().smtp_host or ""


def _client_ip(request: Request) -> str:
    """Best-effort client IP extraction for the audit log.

    Honors ``X-Forwarded-For`` (the first hop) when present — Render
    injects this — and falls back to the socket address. Never raises.
    """
    xff = request.headers.get("X-Forwarded-For")
    if xff:
        # First entry is the originating client; subsequent entries are
        # intermediate proxies.
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


# PR2-5: reset-password endpoint. Public, JWT-protected. The token
# carries ``scope="password_reset"`` (issued by /auth/forgot-password)
# and the ``password_changed_at`` epoch baked at issue time. We compare
# the claim against the live row to detect stale tokens — a token
# issued before a password change is invalid. The bump on success
# invalidates the token (single-use claim), so a second attempt with
# the same token is rejected.
@router.post("/auth/reset-password", status_code=204)
def reset_password(
    payload: ResetPasswordRequest,
    db: Session = Depends(get_db),
) -> Response:
    # Constant detail — never leak "expired" vs "wrong scope" vs "bad
    # signature" vs "user not found". The user gets the same 400 for
    # all four failure modes so a phishing site cannot use this
    # endpoint to probe for valid users.
    invalid_detail = "Reset token is invalid or expired"

    try:
        claims = decode_reset_token(payload.token)
    except ValueError:
        # Signature invalid or token expired (jose raises JWTError →
        # ValueError via decode_reset_token). Constant detail.
        raise HTTPException(status_code=400, detail=invalid_detail)

    # Scope check — only password_reset tokens are accepted.
    if claims.get("scope") != "password_reset":
        raise HTTPException(status_code=400, detail=invalid_detail)

    user_id = claims.get("sub")
    if not user_id:
        raise HTTPException(status_code=400, detail=invalid_detail)

    user = db.get(User, user_id)
    if user is None:
        # User not found. Constant detail — same as all other failure modes.
        raise HTTPException(status_code=400, detail=invalid_detail)

    # Belt-and-suspenders: the ``password_changed_at`` claim baked at
    # issue time must match the current value. A mismatch means the
    # user has changed their password since the reset was issued —
    # either directly via /change-password, or because another reset
    # already completed. Both mean the token is stale.
    claim_pca = claims.get("password_changed_at", 0)
    live_pca = _password_changed_at_epoch(user)
    if claim_pca != live_pca:
        raise HTTPException(status_code=400, detail=invalid_detail)

    # All checks passed — apply the reset.
    user.password_hash = hash_password(payload.new_password)
    user.password_changed_at = datetime.now(UTC)
    audit(db, "password_reset", "user", user, user.id)
    db.commit()
    logger.info("auth.password_reset", user_id=user.id)
    return Response(status_code=204)


def _sso_allowed_domains_list(raw: str | None) -> list[str]:
    return [d.strip().lower() for d in (raw or "").split(",") if d.strip()]


def _sso_endpoints(provider: str, tenant_id: str, discovery_url: str = "") -> tuple[str, str, str]:
    p = (provider or "").strip().lower()
    if p == "google":
        return (
            "https://accounts.google.com/o/oauth2/v2/auth",
            "https://oauth2.googleapis.com/token",
            "https://openidconnect.googleapis.com/v1/userinfo",
        )
    if p == "entra":
        tid = (tenant_id or "common").strip()
        return (
            f"https://login.microsoftonline.com/{tid}/oauth2/v2.0/authorize",
            f"https://login.microsoftonline.com/{tid}/oauth2/v2.0/token",
            "https://graph.microsoft.com/oidc/userinfo",
        )
    base = discovery_url.rstrip("/")
    return (f"{base}/authorize", f"{base}/token", f"{base}/userinfo")


@router.get("/auth/sso/config")
def get_sso_config():
    """Return whether institutional OIDC SSO is enabled for the login screen."""
    from app.core.config import get_settings
    from app.schemas import SsoConfigRead

    settings = get_settings()
    provider = (settings.sso_provider or "").strip().lower()
    enabled = bool(provider and settings.sso_client_id)
    return SsoConfigRead(
        enabled=enabled,
        provider=provider,
        allowed_domains=_sso_allowed_domains_list(settings.sso_allowed_domains),
        login_url="/api/v1/auth/sso/login" if enabled else None,
    )


@router.get("/auth/sso/login")
def sso_login(request: Request):
    """Redirect browser to the configured institutional OIDC provider."""
    from urllib.parse import urlencode
    from uuid import uuid4
    from fastapi.responses import RedirectResponse
    from app.core.config import get_settings

    settings = get_settings()
    provider = (settings.sso_provider or "").strip().lower()
    if not provider or not settings.sso_client_id:
        raise HTTPException(status_code=501, detail="Institutional SSO is not configured")

    auth_url, _, _ = _sso_endpoints(provider, settings.sso_tenant_id, settings.sso_discovery_url)
    redirect_uri = (
        settings.sso_redirect_uri.strip()
        or str(request.url_for("sso_callback"))
    )
    state_token = create_access_token(
        "sso-state",
        {"nonce": str(uuid4()), "provider": provider},
        scope="sso_state",
    )
    params = urlencode(
        {
            "client_id": settings.sso_client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": "openid email profile",
            "state": state_token,
        }
    )
    return RedirectResponse(url=f"{auth_url}?{params}", status_code=302)


def _sso_provisioning_organization(db: Session, settings) -> Organization:
    """Resolve the organization for a newly provisioned SSO user.

    Uses ``SSO_DEFAULT_ORG_ID`` when configured. If unset and exactly one
    organization exists, that organization is used. Multiple organizations
    without an explicit default reject the signup.
    """
    configured = (settings.sso_default_org_id or "").strip()
    if configured:
        org = db.get(Organization, configured)
        if org is None:
            raise HTTPException(
                status_code=403,
                detail="SSO default organization is not configured correctly",
            )
        return org
    orgs = list(db.scalars(select(Organization).order_by(Organization.created_at.asc())))
    if len(orgs) == 1:
        return orgs[0]
    raise HTTPException(
        status_code=403,
        detail="SSO provisioning requires SSO_DEFAULT_ORG_ID when multiple organizations exist",
    )


@router.get("/auth/sso/callback")
async def sso_callback(
    code: str,
    state: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Exchange authorization code for OIDC identity, auto-provision researcher, set session cookie."""
    import secrets
    import httpx
    from fastapi.responses import RedirectResponse
    from app.core.config import get_settings

    settings = get_settings()
    provider = (settings.sso_provider or "").strip().lower()
    if not provider or not settings.sso_client_id:
        raise HTTPException(status_code=501, detail="Institutional SSO is not configured")

    try:
        state_claims = decode_access_token(state)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid or expired SSO state")
    if state_claims.get("scope") != "sso_state":
        raise HTTPException(status_code=400, detail="Invalid SSO state scope")

    _, token_url, userinfo_url = _sso_endpoints(
        provider, settings.sso_tenant_id, settings.sso_discovery_url
    )
    redirect_uri = settings.sso_redirect_uri.strip() or str(request.url_for("sso_callback"))

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(
                token_url,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": settings.sso_client_id,
                    "client_secret": settings.sso_client_secret or "",
                },
            )
            token_resp.raise_for_status()
            token_data = token_resp.json()
            access_token = str(token_data.get("access_token") or "").strip()
            if not access_token:
                raise HTTPException(status_code=400, detail="SSO provider did not return an access token")
            u_resp = await client.get(
                userinfo_url,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if u_resp.status_code != 200:
                raise HTTPException(status_code=400, detail="SSO userinfo request failed")
            claims = u_resp.json()
            if not isinstance(claims, dict):
                raise HTTPException(status_code=400, detail="SSO userinfo response was unusable")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"SSO token exchange failed: {exc.__class__.__name__}")

    email = str(claims.get("email") or claims.get("preferred_username") or claims.get("upn") or "").strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="SSO provider did not return a valid email")

    allowed_domains = _sso_allowed_domains_list(settings.sso_allowed_domains)
    domain = email.rsplit("@", 1)[-1]
    if allowed_domains and not any(domain == d or domain.endswith(f".{d}") for d in allowed_domains):
        raise HTTPException(status_code=403, detail="Email domain not authorized for institutional SSO")

    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        org = _sso_provisioning_organization(db, settings)
        display_name = str(claims.get("name") or email.split("@", 1)[0]).strip()
        user = User(
            email=email,
            name=display_name,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            organization_id=org.id,
            role=Role.researcher.value,
        )
        db.add(user)
        db.flush()

    jwt_token = create_access_token(
        user.id,
        {
            "organization_id": user.organization_id,
            "password_changed_at": _password_changed_at_epoch(user),
        },
        scope="access",
    )
    audit(db, "sso_login", "user", user, user.id)
    db.commit()

    target = f"{settings.frontend_url.rstrip('/')}/dashboard"
    redirect_resp = RedirectResponse(url=target, status_code=302)
    _set_token_cookie(redirect_resp, jwt_token)
    return redirect_resp
