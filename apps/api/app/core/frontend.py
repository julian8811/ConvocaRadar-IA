"""Public frontend URL helpers.

The Next.js app is served under ``basePath`` ``/observatorio``. Password-reset
and invitation emails must land on ``/observatorio/reset-password``, not the
legacy ``/reset`` path.
"""

from __future__ import annotations

OBSERVATORIO_BASE_PATH = "/observatorio"
RESET_PASSWORD_PATH = "/reset-password"


def frontend_origin_with_base_path(frontend_url: str) -> str:
    """Return the public frontend origin, appending ``/observatorio`` when missing."""
    base = frontend_url.rstrip("/")
    if base.endswith(OBSERVATORIO_BASE_PATH):
        return base
    return f"{base}{OBSERVATORIO_BASE_PATH}"


def password_reset_url(token: str, frontend_url: str) -> str:
    """Build the user-facing reset URL for a password-reset token."""
    base = frontend_origin_with_base_path(frontend_url)
    return f"{base}{RESET_PASSWORD_PATH}?token={token}"
