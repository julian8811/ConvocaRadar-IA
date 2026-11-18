"""`XSRF-TOKEN` duplicada no debe romper el fetch de MIT Solve.

Medido en producción (2026-11-18): la fuente fallaba con
`Multiple cookies exist with name=XSRF-TOKEN`. httpx lanza `CookieConflict`
en `cookies.get()` cuando el sitio setea la misma cookie en más de un
dominio/path, que es lo que hace solve.mit.edu.
"""

from __future__ import annotations

import httpx
import pytest
from http.cookiejar import Cookie

from app.connectors.mit_solve import MitSolveConnector


def _cookie(name: str, value: str, domain: str) -> Cookie:
    return Cookie(
        version=0, name=name, value=value, port=None, port_specified=False,
        domain=domain, domain_specified=True, domain_initial_dot=False,
        path="/", path_specified=True, secure=True, expires=None,
        discard=False, comment=None, comment_url=None, rest={}, rfc2109=False,
    )


@pytest.fixture()
def duplicate_cookie_client(monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    client = httpx.AsyncClient()
    client.cookies.jar.set_cookie(_cookie("XSRF-TOKEN", "primera", "solve.mit.edu"))
    client.cookies.jar.set_cookie(_cookie("XSRF-TOKEN", "segunda", ".mit.edu"))

    async def _client() -> httpx.AsyncClient:
        return client

    monkeypatch.setattr("app.core.http_client.http_client", _client)
    return client


async def test_duplicate_xsrf_cookie_does_not_raise(
    duplicate_cookie_client: httpx.AsyncClient,
) -> None:
    # Antes del arreglo, `cookies.get` lanzaba CookieConflict acá.
    token = await MitSolveConnector()._csrf_token()
    assert token == "segunda", "se toma la última del jar, no la primera"


async def test_missing_xsrf_cookie_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    client = httpx.AsyncClient()

    async def _client() -> httpx.AsyncClient:
        return client

    monkeypatch.setattr("app.core.http_client.http_client", _client)
    assert await MitSolveConnector()._csrf_token() == ""
