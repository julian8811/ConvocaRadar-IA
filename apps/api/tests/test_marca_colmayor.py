"""T6 Colmayor brand line in reports (TDD).

The HTML report must carry the Colegio Mayor institutional identity:
brand color tokens sampled from the shield, the resized logo embedded as
base64 (no network), and the membrete typeface with a system fallback.
"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from app.models import Opportunity
from app.services import export as export_mod
from app.services.export import generate_report_html

BRAND_DIR = Path(export_mod.__file__).resolve().parent.parent / "assets" / "brand" / "colmayor"

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _opp(title="Call A") -> Opportunity:
    # The generator only reads attributes, so a namespace stands in for a row;
    # the cast states that intent instead of weakening the real signature.
    return cast(
        Opportunity,
        SimpleNamespace(
            source_id="src-1",
            status="open",
            country="Colombia",
            title=title,
            entity="Test Entity",
            summary="Summary",
            description="",
            close_date=None,
            funding_amount_raw="",
            funding_amount_value=None,
            categories=[],
            official_url="",
            application_url=None,
        ),
    )


class TestBrandTokens:
    def test_primary_and_accent_are_valid_hex(self):
        for token in (
            export_mod._BRAND_PRIMARY,
            export_mod._BRAND_SECONDARY,
            export_mod._BRAND_ACCENT,
            export_mod._BRAND_GOLD,
        ):
            assert HEX_RE.match(token), f"not a hex color: {token!r}"

    def test_tokens_match_colmayor_shield(self):
        assert export_mod._BRAND_PRIMARY.lower() == "#018383"  # shield teal
        assert export_mod._BRAND_GOLD.lower() == "#fea101"  # shield gold
        assert export_mod._BRAND_ACCENT.lower() == "#015b5c"  # dark teal

    def test_font_is_membrete_typeface_with_system_fallback(self):
        font = export_mod._BRAND_FONT
        assert "calibri" in font.lower()
        assert "system-ui" in font


class TestBrandAssets:
    def test_logo_exists_and_is_lightweight(self):
        logo = BRAND_DIR / "logo.jpg"
        assert logo.is_file(), f"missing {logo}"
        assert logo.stat().st_size < 150 * 1024
        from PIL import Image

        with Image.open(logo) as im:
            assert im.width <= 800

    def test_favicon_exists_and_is_lightweight(self):
        favicon = BRAND_DIR / "favicon.png"
        assert favicon.is_file(), f"missing {favicon}"
        assert favicon.stat().st_size < 150 * 1024
        from PIL import Image

        with Image.open(favicon) as im:
            assert im.size == (64, 64)


class TestReportCarriesBrand:
    def test_html_embeds_colmayor_logo(self):
        html = generate_report_html("Report", SimpleNamespace(name="Org"), [_opp()])
        # The brand bar carries the institutional horizontal lockup: the 64x64
        # favicon used to win by being first in the loader and read as a
        # different shield once scaled to navbar height.
        assert "data:image/png;base64," in html
        assert "Colegio Mayor de Antioquia" in html

    def test_brand_bar_embeds_the_horizontal_lockup(self):
        html = generate_report_html("Report", SimpleNamespace(name="Org"), [_opp()])
        assert "data:image/jpeg;base64," not in html
        lockup = base64.b64encode((BRAND_DIR / "logo_horizontal.png").read_bytes()).decode("ascii")
        assert lockup in html
        assert "height:48px" in html
        assert "Colegio Mayor de Antioquia" in html

    def test_logo_loader_prefers_the_horizontal_lockup(self):
        lockup = base64.b64encode((BRAND_DIR / "logo_horizontal.png").read_bytes()).decode("ascii")
        assert export_mod._load_brand_logo() == (lockup, "image/png")

    def test_html_uses_brand_colors(self):
        html = generate_report_html("Report", SimpleNamespace(name="Org"), [_opp()])
        assert export_mod._BRAND_PRIMARY.lower() in html.lower()
        assert export_mod._BRAND_GOLD.lower() in html.lower()

    def test_html_needs_no_network(self):
        html = generate_report_html("Report", SimpleNamespace(name="Org"), [_opp()])
        assert "fonts.googleapis.com" not in html
        assert "fonts.gstatic.com" not in html

    def test_embedded_fallback_matches_the_shipped_lockup(self):
        # The fallback only renders when the asset is missing, so it must be the
        # same lockup: a stripped deployment must not show another logo. It is a
        # downscaled copy to keep the source light, so the aspect ratio is what
        # proves the identity.
        raw = base64.b64decode(export_mod._EMBEDDED_LOGO_B64)
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"  # PNG magic bytes
        from PIL import Image

        width = int.from_bytes(raw[16:20], "big")
        height = int.from_bytes(raw[20:24], "big")
        lockup = Image.open(BRAND_DIR / "logo_horizontal.png")
        assert width <= 400, f"fallback is {width}px wide, too heavy to embed"
        assert abs(width / height - lockup.width / lockup.height) < 0.05, (
            f"fallback aspect {width}x{height} is not the shipped lockup"
        )
