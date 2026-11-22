"""Fetch engine selection: declarative opt-in to curl_cffi per source.

Measured 2026-11-21 from the production host: Cloudflare answers 403 to every
plain httpx request on afdb and british-academy, and accepts the same request
when curl_cffi presents a browser TLS fingerprint. These tests pin the transport
swap and the parity guarantees around it.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.connectors import common
from app.connectors.common import (
    FETCH_ENGINE_CURL_CFFI,
    FETCH_ENGINE_HTTPX,
    fetch_httpx_text,
    resolve_fetch_engine,
)


def _status_error(
    url: str, status: int, headers: dict[str, str] | None = None
) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", url)
    response = httpx.Response(
        status, headers=headers or {"content-type": "text/html"}, request=request
    )
    return httpx.HTTPStatusError(f"{status} for {url}", request=request, response=response)


def _canada_table_html() -> str:
    """Minimal SSR calendar: the row id Canada's connector looks for."""
    return (
        '<html><body><table id="dataset-filter"><tbody>'
        '<tr><td>Agencies</td><td><a href="/x/y/prog?prog=1">Program</a></td>'
        "<td></td><td>2026-11-24</td></tr>"
        "</tbody></table></body></html>"
    )


class TestEngineSelectionIsOptIn:
    """S1: the funnel keeps httpx unless a source asks otherwise."""

    async def test_default_engine_never_touches_curl_cffi(self) -> None:
        with (
            patch("app.connectors.common._curl_cffi_request", new_callable=AsyncMock) as cffi,
            patch("app.connectors.common.http_client", new_callable=AsyncMock) as http_client,
        ):
            client = AsyncMock()
            response = MagicMock()
            response.text = "plain body"
            response.headers = {"content-type": "text/html"}
            response.url = "https://example.com/result"
            response.status_code = 200
            response.raise_for_status = MagicMock()
            client.request = AsyncMock(return_value=response)
            http_client.return_value = client

            with patch("app.connectors.common._is_private_host", return_value=False):
                url, text, content_type = await fetch_httpx_text("https://example.com/test")

        assert (url, text, content_type) == (
            "https://example.com/result",
            "plain body",
            "text/html",
        )
        http_client.assert_awaited_once()
        cffi.assert_not_awaited()


class TestCurlCffiEngine:
    """S2: engine=curl_cffi swaps the transport, not the funnel contract."""

    async def test_uses_cffi_transport_and_skips_shared_client(self) -> None:
        with (
            patch("app.connectors.common._curl_cffi_request", new_callable=AsyncMock) as cffi,
            patch("app.connectors.common.http_client", new_callable=AsyncMock) as http_client,
        ):
            cffi.return_value = ("https://example.com/final", "<html>ok</html>", "text/html")

            with patch("app.connectors.common._is_private_host", return_value=False):
                url, text, content_type = await fetch_httpx_text(
                    "https://example.com/test",
                    engine=FETCH_ENGINE_CURL_CFFI,
                    impersonate="safari17_0",
                )

        assert (url, text, content_type) == (
            "https://example.com/final",
            "<html>ok</html>",
            "text/html",
        )
        cffi.assert_awaited_once()
        assert cffi.await_args is not None
        assert cffi.await_args.kwargs["impersonate"] == "safari17_0"
        http_client.assert_not_awaited()

    async def test_json_body_is_detected_like_the_httpx_path(self) -> None:
        with patch("app.connectors.common._curl_cffi_request", new_callable=AsyncMock) as cffi:
            cffi.return_value = ("https://example.com/api", '{"items": []}', "text/html")

            with patch("app.connectors.common._is_private_host", return_value=False):
                _, _, content_type = await fetch_httpx_text(
                    "https://example.com/api", engine=FETCH_ENGINE_CURL_CFFI
                )

        assert content_type == "application/json"

    async def test_403_still_falls_back_to_playwright(self) -> None:
        with (
            patch("app.connectors.common._curl_cffi_request", new_callable=AsyncMock) as cffi,
            patch("app.connectors.common.render_page_html", new_callable=AsyncMock) as render,
        ):
            cffi.side_effect = _status_error("https://example.com/test", 403)
            render.return_value = (
                "https://example.com/rendered",
                "<html>rendered</html>",
                "text/html",
            )

            with patch("app.connectors.common._is_private_host", return_value=False):
                _, text, _ = await fetch_httpx_text(
                    "https://example.com/test", engine=FETCH_ENGINE_CURL_CFFI, retries=1
                )

        assert text == "<html>rendered</html>"
        render.assert_awaited_once()

    async def test_429_feeds_the_domain_budget_backoff(self) -> None:
        budget = MagicMock()
        # Un MagicMock no se puede comparar con ``>``: el funnel consulta
        # delay_for() y acquire() antes de la petición, así que el mock tiene
        # que devolver valores usables. Las aserciones no cambian.
        budget.delay_for.return_value = 0
        budget.acquire.return_value = True
        with (
            patch("app.connectors.common._curl_cffi_request", new_callable=AsyncMock) as cffi,
            patch("app.scraper.domain_budget.get_domain_budget", return_value=budget),
            patch("app.connectors.common.render_page_html", new_callable=AsyncMock) as render,
        ):
            cffi.side_effect = _status_error(
                "https://example.com/test", 429, {"content-type": "text/html", "Retry-After": "120"}
            )
            render.return_value = ("u", "rendered", "text/html")

            with patch("app.connectors.common._is_private_host", return_value=False):
                await fetch_httpx_text(
                    "https://example.com/test", engine=FETCH_ENGINE_CURL_CFFI, retries=1
                )

        budget.handle_429.assert_called_once()
        assert budget.handle_429.call_args.args[1] == "120"


class TestMissingCurlCffi:
    """S5: a deployment without the optional dependency keeps working."""

    async def test_falls_back_to_httpx_and_logs(self) -> None:
        with (
            patch("app.connectors.common._engine_available", return_value=False),
            patch("app.connectors.common._curl_cffi_request", new_callable=AsyncMock) as cffi,
            patch("app.connectors.common.http_client", new_callable=AsyncMock) as http_client,
            patch("app.connectors.common.logger") as logger,
        ):
            client = AsyncMock()
            response = MagicMock()
            response.text = "plain body"
            response.headers = {"content-type": "text/html"}
            response.url = "https://example.com/result"
            response.status_code = 200
            response.raise_for_status = MagicMock()
            client.request = AsyncMock(return_value=response)
            http_client.return_value = client

            with patch("app.connectors.common._is_private_host", return_value=False):
                _, text, _ = await fetch_httpx_text(
                    "https://example.com/test", engine=FETCH_ENGINE_CURL_CFFI
                )

        assert text == "plain body"
        cffi.assert_not_awaited()
        assert logger.warning.called


class TestResolveFetchEngine:
    """S6: config resolution, including the typo-tolerant default."""

    @pytest.mark.parametrize(
        ("config", "expected_engine", "expected_impersonate"),
        [
            (None, FETCH_ENGINE_HTTPX, "chrome"),
            ({}, FETCH_ENGINE_HTTPX, "chrome"),
            ({"fetch_engine": "curl_cffi"}, FETCH_ENGINE_CURL_CFFI, "chrome"),
            (
                {"fetch_engine": "CURL_CFFI", "curl_impersonate": "safari17_0"},
                FETCH_ENGINE_CURL_CFFI,
                "safari17_0",
            ),
            ({"fetch_engine": "nonsense"}, FETCH_ENGINE_HTTPX, "chrome"),
        ],
    )
    def test_resolution_table(
        self, config: dict | None, expected_engine: str, expected_impersonate: str
    ) -> None:
        assert resolve_fetch_engine(config) == (expected_engine, expected_impersonate)

    def test_class_default_is_overridable_per_source(self) -> None:
        assert resolve_fetch_engine({}, default_engine=FETCH_ENGINE_CURL_CFFI) == (
            FETCH_ENGINE_CURL_CFFI,
            "chrome",
        )
        assert resolve_fetch_engine(
            {"fetch_engine": "httpx"}, default_engine=FETCH_ENGINE_CURL_CFFI
        ) == (FETCH_ENGINE_HTTPX, "chrome")


class TestConnectorWiring:
    """S7: only the sources proven to work over curl_cffi opt in."""

    def test_afdb_and_british_academy_declare_curl_cffi(self) -> None:
        from app.connectors.afdb import AfdbCurrentSolicitationsConnector
        from app.connectors.british_academy import BritishAcademyFundingConnector

        assert AfdbCurrentSolicitationsConnector.FETCH_ENGINE == FETCH_ENGINE_CURL_CFFI
        assert BritishAcademyFundingConnector.FETCH_ENGINE == FETCH_ENGINE_CURL_CFFI

    def test_canada_arc_ncn_engine_defaults(self) -> None:
        """Measured from prod 2026-11-22: cffi wins on canada/arc, not on ncn."""
        from app.connectors.arc import ArcAustraliaConnector
        from app.connectors.canada import CanadaResearchCalendarConnector
        from app.connectors.ncn import NcnPolandConnector

        assert CanadaResearchCalendarConnector.FETCH_ENGINE == FETCH_ENGINE_CURL_CFFI
        assert ArcAustraliaConnector.FETCH_ENGINE == FETCH_ENGINE_CURL_CFFI
        assert NcnPolandConnector.FETCH_ENGINE == FETCH_ENGINE_HTTPX

    async def test_canada_static_first_skips_the_browser(self, connector_factory) -> None:
        """The calendar table is SSR: the single Playwright slot stays free."""
        from app.connectors.canada import CanadaResearchCalendarConnector

        connector, mocks = connector_factory("canada-research-calendar")
        mocks["fetch_httpx_text"].return_value = (
            "https://canada.test/calendar",
            _canada_table_html(),
            "text/html",
        )

        result = await connector.fetch()

        assert CanadaResearchCalendarConnector._has_calendar_rows(result.content) is True
        assert 'id="dataset-filter"' in result.content
        assert mocks["fetch_httpx_text"].await_args is not None
        assert mocks["fetch_httpx_text"].await_args.kwargs["engine"] == FETCH_ENGINE_CURL_CFFI
        mocks["render_page_html"].assert_not_awaited()

    async def test_canada_falls_back_to_render_without_rows(self, connector_factory) -> None:
        connector, mocks = connector_factory("canada-research-calendar")
        mocks["fetch_httpx_text"].return_value = (
            "https://canada.test/shell",
            "<html><body>challenge</body></html>",
            "text/html",
        )
        mocks["render_page_html"].return_value = (
            "https://canada.test/rendered",
            _canada_table_html(),
            "text/html",
        )

        result = await connector.fetch()

        assert result.content == _canada_table_html()
        mocks["fetch_httpx_text"].assert_awaited_once()
        mocks["render_page_html"].assert_awaited_once()

    async def test_arc_passes_the_engine_to_the_funnel(self, connector_factory) -> None:
        connector, mocks = connector_factory("arc-australia")
        mocks["fetch_httpx_text"].return_value = ("https://arc.test", "<html/>", "text/html")

        await connector.fetch()

        assert mocks["fetch_httpx_text"].await_args is not None
        assert mocks["fetch_httpx_text"].await_args.kwargs["engine"] == FETCH_ENGINE_CURL_CFFI

    async def test_ncn_keeps_httpx_by_default_and_one_request(self, connector_factory) -> None:
        """Prod measured httpx 200: the WAF does not block the production IP."""
        connector, mocks = connector_factory("ncn-poland")
        mocks["fetch_httpx_text"].return_value = ("https://ncn.test", "<html/>", "text/html")

        await connector.fetch()

        assert mocks["fetch_httpx_text"].await_count == 1
        kwargs = mocks["fetch_httpx_text"].await_args.kwargs
        assert kwargs["engine"] == FETCH_ENGINE_HTTPX
        assert kwargs["playwright_fallback"] is False

    async def test_ncn_config_can_switch_to_curl_cffi(self, connector_factory) -> None:
        """Escape hatch if the WAF starts blocking the production IP."""
        connector, mocks = connector_factory("ncn-poland")
        connector._fetch_engine = FETCH_ENGINE_CURL_CFFI
        mocks["fetch_httpx_text"].return_value = ("https://ncn.test", "<html/>", "text/html")

        await connector.fetch()

        assert mocks["fetch_httpx_text"].await_args.kwargs["engine"] == FETCH_ENGINE_CURL_CFFI

    def test_adb_keeps_the_render_path(self) -> None:
        """ADB's listing is a SearchStax widget: the static body has no rows."""
        from app.connectors.adb import AdbBusinessOpportunitiesConnector

        assert AdbBusinessOpportunitiesConnector.FETCH_ENGINE == FETCH_ENGINE_HTTPX

    async def test_afdb_uses_cffi_first_and_skips_the_browser(self, connector_factory) -> None:
        connector, mocks = connector_factory("afdb-current-solicitations")
        mocks["fetch_httpx_text"].return_value = (
            "https://afdb.test/list",
            "<html>rows</html>",
            "text/html",
        )

        result = await connector.fetch()

        assert result.content == "<html>rows</html>"
        assert mocks["fetch_httpx_text"].await_args is not None
        assert mocks["fetch_httpx_text"].await_args.kwargs["engine"] == FETCH_ENGINE_CURL_CFFI
        mocks["render_page_html"].assert_not_awaited()

    async def test_afdb_default_engine_still_renders_first(self, connector_factory) -> None:
        connector, mocks = connector_factory("afdb-current-solicitations")
        connector._fetch_engine = FETCH_ENGINE_HTTPX
        mocks["render_page_html"].return_value = (
            "https://afdb.test/r",
            "<html>rendered</html>",
            "text/html",
        )

        result = await connector.fetch()

        assert result.content == "<html>rendered</html>"
        mocks["render_page_html"].assert_awaited_once()
        mocks["fetch_httpx_text"].assert_not_awaited()

    async def test_british_academy_passes_the_engine_to_the_funnel(self, connector_factory) -> None:
        connector, mocks = connector_factory("british-academy")
        mocks["fetch_httpx_text"].return_value = ("https://ba.test", "<html/>", "text/html")

        await connector.fetch()

        assert mocks["fetch_httpx_text"].await_args is not None
        assert mocks["fetch_httpx_text"].await_args.kwargs["engine"] == FETCH_ENGINE_CURL_CFFI

    async def test_afdb_cffi_both_paths_failing_still_degrades(self, connector_factory) -> None:
        """cffi first, render second, and never the same request twice."""
        connector, mocks = connector_factory("afdb-current-solicitations")
        mocks["fetch_httpx_text"].side_effect = RuntimeError("403 challenge")
        mocks["render_page_html"].side_effect = RuntimeError("no browser")

        result = await connector.fetch()

        assert result.content == ""
        assert result.metadata.get("degraded") == "httpx"
        assert mocks["fetch_httpx_text"].await_count == 1
        mocks["render_page_html"].assert_awaited_once()


class TestParityGaps:
    """Rules the first verification pass found unpinned."""

    async def test_403_json_body_refuses_playwright_fallback(self) -> None:
        """A 403 JSON API must not burn the single browser slot, cffi or not."""
        with (
            patch("app.connectors.common._curl_cffi_request", new_callable=AsyncMock) as cffi,
            patch("app.connectors.common.render_page_html", new_callable=AsyncMock) as render,
        ):
            cffi.side_effect = _status_error(
                "https://example.com/api", 403, {"content-type": "application/json"}
            )

            with patch("app.connectors.common._is_private_host", return_value=False):
                with pytest.raises(httpx.HTTPStatusError) as excinfo:
                    await fetch_httpx_text(
                        "https://example.com/api", engine=FETCH_ENGINE_CURL_CFFI, retries=1
                    )

        assert excinfo.value.response.status_code == 403
        render.assert_not_awaited()

    async def test_timeout_is_reported_in_the_httpx_vocabulary(self) -> None:
        """Connectors catch httpx.TimeoutException; the transport must not leak its own."""
        curl_cffi_exceptions = pytest.importorskip("curl_cffi.requests.exceptions")

        with patch(
            "app.connectors.common.asyncio.to_thread",
            side_effect=curl_cffi_exceptions.Timeout("boom"),
        ):
            with pytest.raises(httpx.TimeoutException):
                await common._curl_cffi_request(
                    "https://example.com/test",
                    method="GET",
                    payload=None,
                    headers={},
                    timeout=1.0,
                    proxy=None,
                    impersonate="chrome",
                )

    def test_connector_config_engine_override_reaches_connectors(self) -> None:
        """The documented per-source override must survive connector_for()."""
        from app.connectors.factory import connector_for

        for key in (
            "afdb-current-solicitations",
            "british-academy",
            "canada-research-calendar",
            "arc-australia",
            "ncn-poland",
        ):
            connector = connector_for(
                key,
                "https://example.com",
                None,
                connector_config={"fetch_engine": "httpx", "curl_impersonate": "safari17_0"},
            )
            resolved = (
                getattr(connector, "_fetch_engine", None),
                getattr(connector, "_curl_impersonate", None),
            )
            assert resolved == (FETCH_ENGINE_HTTPX, "safari17_0"), key

    def test_unknown_engine_value_is_logged(self) -> None:
        """A typo falls back safely, but never silently."""
        with patch("app.connectors.common.logger") as logger:
            assert resolve_fetch_engine({"fetch_engine": "curl"}) == (
                FETCH_ENGINE_HTTPX,
                "chrome",
            )

        logger.warning.assert_called_once()
        assert logger.warning.call_args.args[0] == "fetch_engine_unknown_value"
