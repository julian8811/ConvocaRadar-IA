"""URL probe: curl_cffi fallback when plain httpx cannot confirm a link.

A WAF that blocks the plain HTTP probe but serves the page must not null a
valid ``official_url``. The fallback must be failure-only and cached.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.connectors.common import curl_cffi_is_reachable
from app.services import validation
from app.services.validation import async_url_is_reachable


@pytest.fixture(autouse=True)
def _clear_url_cache():
    validation._clear_url_cache()
    yield
    validation._clear_url_cache()


def _client(status: int) -> MagicMock:
    client = MagicMock()
    client.head = AsyncMock(return_value=MagicMock(status_code=status))
    client.get = AsyncMock(return_value=MagicMock(status_code=status))
    return client


@pytest.mark.asyncio
async def test_200_does_not_fall_back() -> None:
    with (
        patch("app.core.http_client.http_client", AsyncMock(return_value=_client(200))),
        patch(
            "app.connectors.common.curl_cffi_is_reachable", AsyncMock(return_value=True)
        ) as cffi,
    ):
        assert await async_url_is_reachable("https://example.com/a") is True
        cffi.assert_not_awaited()


@pytest.mark.asyncio
async def test_403_falls_back_to_curl_cffi() -> None:
    with (
        patch("app.core.http_client.http_client", AsyncMock(return_value=_client(403))),
        patch(
            "app.connectors.common.curl_cffi_is_reachable", AsyncMock(return_value=True)
        ) as cffi,
    ):
        assert await async_url_is_reachable("https://example.com/waf") is True
        cffi.assert_awaited_once()


@pytest.mark.asyncio
async def test_fallback_result_is_cached() -> None:
    with (
        patch("app.core.http_client.http_client", AsyncMock(return_value=_client(403))),
        patch(
            "app.connectors.common.curl_cffi_is_reachable", AsyncMock(return_value=True)
        ) as cffi,
    ):
        assert await async_url_is_reachable("https://example.com/cached") is True
        assert await async_url_is_reachable("https://example.com/cached") is True
        cffi.assert_awaited_once()


@pytest.mark.asyncio
async def test_both_probes_failing_returns_false() -> None:
    with (
        patch("app.core.http_client.http_client", AsyncMock(return_value=_client(403))),
        patch(
            "app.connectors.common.curl_cffi_is_reachable", AsyncMock(return_value=False)
        ),
    ):
        assert await async_url_is_reachable("https://example.com/dead") is False


@pytest.mark.asyncio
async def test_helper_retries_get_after_head_failure() -> None:
    calls: list[str] = []

    async def fake(url: str, **kwargs):
        calls.append(kwargs["method"])
        if kwargs["method"] == "HEAD":
            raise RuntimeError("403 head")
        return ("https://example.com", "", "text/html")

    with patch("app.connectors.common._curl_cffi_request", side_effect=fake):
        assert await curl_cffi_is_reachable("https://example.com/x") is True
    assert calls == ["HEAD", "GET"]


@pytest.mark.asyncio
async def test_helper_returns_false_when_both_methods_fail() -> None:
    with patch(
        "app.connectors.common._curl_cffi_request",
        AsyncMock(side_effect=RuntimeError("blocked")),
    ):
        assert await curl_cffi_is_reachable("https://example.com/x") is False
