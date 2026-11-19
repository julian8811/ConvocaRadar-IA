"""`XSRF-TOKEN` duplicada no debe romper el fetch de MIT Solve.

Medido en producción (2026-11-18): la fuente fallaba con
`Multiple cookies exist with name=XSRF-TOKEN`. httpx lanza `CookieConflict`
en `cookies.get()` cuando el sitio setea la misma cookie en más de un
dominio/path, que es lo que hace solve.mit.edu.

Con duplicados hay que elegir una: el orden de iteración de `http.cookiejar`
va por dominio/path insertado, **no** por recencia, así que elegir por
posición manda el token de otro dominio y Laravel contesta `419 Page Expired`
sin ruido. La elección es por relevancia para el host de la request
(`solve.mit.edu` primero, luego `.mit.edu`) y luego por path `/`.
"""

from __future__ import annotations

import httpx
import pytest
from http.cookiejar import Cookie

from app.connectors.mit_solve import MitSolveConnector


def _cookie(name: str, value: str, domain: str, path: str = "/") -> Cookie:
    return Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=True,
        domain_initial_dot=domain.startswith("."),
        path=path,
        path_specified=True,
        secure=True,
        expires=None,
        discard=False,
        comment=None,
        comment_url=None,
        rest={},
        rfc2109=False,
    )


def _install_jar(monkeypatch: pytest.MonkeyPatch, *cookies: Cookie) -> httpx.AsyncClient:
    """Cliente compartido cuyo jar recibe las cookies en el orden recibido."""
    client = httpx.AsyncClient()
    for cookie in cookies:
        client.cookies.jar.set_cookie(cookie)

    async def _client() -> httpx.AsyncClient:
        return client

    monkeypatch.setattr("app.core.http_client.http_client", _client)
    return client


@pytest.fixture()
def duplicate_cookie_client(monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return _install_jar(
        monkeypatch,
        _cookie("XSRF-TOKEN", "primera", "solve.mit.edu"),
        _cookie("XSRF-TOKEN", "segunda", ".mit.edu"),
    )


async def test_duplicate_xsrf_cookie_does_not_raise(
    duplicate_cookie_client: httpx.AsyncClient,
) -> None:
    # Antes del arreglo, `cookies.get` lanzaba CookieConflict acá. De las dos
    # gana la del host del listado (`solve.mit.edu`), no la del dominio padre.
    token = await MitSolveConnector()._csrf_token()
    assert token == "primera", "gana el dominio más específico, no la posición"


async def test_wrong_domain_cookie_last_in_jar_order_is_not_chosen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Orden adverso: el token de `.mit.edu` es el último que itera el jar."""
    _install_jar(
        monkeypatch,
        _cookie("XSRF-TOKEN", "token-solve", "solve.mit.edu"),
        _cookie("XSRF-TOKEN", "token-padre", ".mit.edu"),
    )
    assert await MitSolveConnector()._csrf_token() == "token-solve"


@pytest.mark.parametrize("wrong_domain_first", [True, False])
async def test_selection_does_not_depend_on_jar_order(
    monkeypatch: pytest.MonkeyPatch, wrong_domain_first: bool
) -> None:
    right = _cookie("XSRF-TOKEN", "token-solve", "solve.mit.edu")
    wrong = _cookie("XSRF-TOKEN", "token-padre", ".mit.edu")
    _install_jar(monkeypatch, *((wrong, right) if wrong_domain_first else (right, wrong)))
    assert await MitSolveConnector()._csrf_token() == "token-solve"


async def test_root_path_token_wins_over_path_specific_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mismo dominio, dos paths: gana `/` (donde Laravel emite el token)."""
    _install_jar(
        monkeypatch,
        _cookie("XSRF-TOKEN", "token-raiz", "solve.mit.edu"),
        _cookie("XSRF-TOKEN", "token-path", "solve.mit.edu", path="/challenges"),
    )
    assert await MitSolveConnector()._csrf_token() == "token-raiz"


async def test_unrelated_domain_token_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un token de otro host no sirve: mejor vacío (falla ruidosa) que 419 mudo."""
    _install_jar(monkeypatch, _cookie("XSRF-TOKEN", "token-otro", "example.com"))
    assert await MitSolveConnector()._csrf_token() == ""


async def test_missing_xsrf_cookie_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    client = httpx.AsyncClient()

    async def _client() -> httpx.AsyncClient:
        return client

    monkeypatch.setattr("app.core.http_client.http_client", _client)
    assert await MitSolveConnector()._csrf_token() == ""
