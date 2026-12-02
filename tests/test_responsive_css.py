"""Static guards for the 390px overflow fixes (complements tests/test_browser_responsive.py).

These do not replace a real browser measurement; they stop the specific width-forcing
rules found during browser verification from silently returning.
"""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "dashboard" / "templates" / "index.html").read_text(encoding="utf-8")
CC_CSS = (ROOT / "dashboard" / "static" / "command-centre.css").read_text(encoding="utf-8")


def media_block(css: str, width: int) -> str:
    blocks = re.findall(r"@media\(max-width:%dpx\)\{(.*?\})\}" % width, css)
    assert blocks, f"no max-width:{width}px block"
    return "".join(blocks)


def test_viewport_meta_present():
    assert '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' in PAGE


def test_four_column_grids_collapse_with_shrinkable_tracks():
    tablet = media_block(PAGE, 1080)
    phone = media_block(PAGE, 540)
    assert ".motion-kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}" in tablet.replace(".kpi-grid,", "")
    assert ".motion-kpi-grid{grid-template-columns:1fr}" in phone
    assert ".motion-readout-inner{grid-template-columns:1fr" in phone
    assert "repeat(2,minmax(0,1fr))" in media_block(PAGE, 960)


def test_benchmark_table_scrolls_inside_its_own_container():
    assert re.search(r"\.table-wrap\{overflow-x:auto", PAGE)
    assert re.search(r'<div class="table-wrap">\s*<table class="eval-table"', PAGE)
    assert ".plus-terminal-body{padding:24px;min-width:0;overflow-x:auto}" in PAGE


def test_no_bare_fr_tracks_in_phone_breakpoints():
    for width in (760, 640, 540):
        for block in re.findall(r"@media\(max-width:%dpx\)\{(.*?\})\}" % width, PAGE):
            for columns in re.findall(r"grid-template-columns:([^;}]+)", block):
                assert columns in {"1fr", "minmax(0,1fr)"} or "minmax(0" in columns, (width, columns)


def test_command_centre_scrolls_tabs_and_collapses_grids_on_phones():
    assert ".cc-tabs{display:flex;gap:4px;overflow-x:auto" in CC_CSS
    assert "@media(max-width:420px){.cc-grid,.cc-grid.four{grid-template-columns:1fr}" in CC_CSS
    assert "max-width:calc(100vw - 32px)" in CC_CSS  # toast can never widen the page
    assert "width:min(440px,calc(100% - 28px))" in CC_CSS  # sign-in dialog
