"""PDF rendering (Phase 9 M7; ADR-086): the bundled fonts are checksummed and embedded per script;
Latin text round-trips exactly and Bengali text keeps every character (PDF extraction may
reorder a conjunct's characters); Bengali is shaped (a conjunct is narrower than its parts kept
apart by a zero-width non-joiner) and Arabic is laid out right to left; any other resource
(network, file system) stops the rendering; the page limit holds.

Needs the poppler tools (``pdffonts``, ``pdftotext``, ``pdftoppm``): CI installs them; a run
without them fails rather than skipping silently."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import pytest

from apps.core import pdf

TOOLS = ("pdffonts", "pdftotext", "pdftoppm")


@pytest.fixture(autouse=True)
def _poppler():
    missing = [t for t in TOOLS if shutil.which(t) is None]
    if missing:
        pytest.fail(f"Install poppler-utils for the PDF checks (missing: {', '.join(missing)})")


def _run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout  # noqa: S603


def _file(data: bytes) -> Path:
    handle = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)  # noqa: SIM115
    handle.write(data)
    handle.close()
    return Path(handle.name)


def _ink_box(data: bytes) -> tuple[int, int, int]:
    """(left, right, width) in pixels of the dark area of page 1 (a 50 dpi greyscale raster,
    parsed from the PGM the tool writes)."""
    path = _file(data)
    raw = subprocess.run(  # noqa: S603
        ["pdftoppm", "-r", "50", "-gray", "-f", "1", "-l", "1", str(path)],  # noqa: S607
        check=True, capture_output=True,
    ).stdout  # fmt: skip
    _, dims, _maxval, pixels = raw.split(b"\n", 3)
    width, height = (int(x) for x in dims.split())
    columns = [x for x in range(width) if any(pixels[y * width + x] < 128 for y in range(height))]
    return columns[0], columns[-1], width


def test_the_bundled_fonts_are_checksummed_and_embedded_per_script():
    assert len(pdf._checked_fonts()) == 6
    html = "<p>Result</p><p>ফলাফল</p><p dir='rtl'>النتيجة</p><p><b>Bold</b></p>"
    fonts = _run("pdffonts", str(_file(pdf.render(html))))
    for family in ("ERP-Latin", "ERP-Latin-Bold", "ERP-Bengali", "ERP-Arabic"):
        assert family in fonts, fonts
    assert "DejaVu" not in fonts and "FreeSans" not in fonts  # no system font fallback


def test_text_round_trips():
    latin = "Report card GPA 4.75 A+ Position 1"
    bengali = "ক্ষমা শিক্ষার্থী সংখ্যা ঙ্গ ন্ত্র কৃতকার্য"
    text = _run("pdftotext", str(_file(pdf.render(f"<p>{latin}</p><p>{bengali}</p>"))), "-")
    assert latin in text
    lines = [line for line in text.splitlines() if any("ঀ" <= c <= "৿" for c in line)]
    # Extraction may reorder a conjunct's characters (``ন্ত্র``), never drop or change one.
    assert Counter(c for c in "".join(lines) if not c.isspace()) == Counter(
        c for c in bengali if not c.isspace()
    )


def test_bengali_is_shaped_and_arabic_runs_right_to_left():
    zwnj = "‌"
    joined = pdf.render("<p style='font-size:60px'>ক্ষ</p>")
    apart = pdf.render(f"<p style='font-size:60px'>ক্{zwnj}ষ</p>")
    assert _ink_box(joined)[2] == _ink_box(apart)[2]  # same page
    joined_width = _ink_box(joined)[1] - _ink_box(joined)[0]
    apart_width = _ink_box(apart)[1] - _ink_box(apart)[0]
    assert joined_width < apart_width  # the conjunct is one shaped glyph
    left, _, width = _ink_box(pdf.render("<p dir='rtl'>النتيجة</p>"))
    assert left > width / 2  # right-aligned, right-to-left paragraph


@pytest.mark.parametrize(
    "markup",
    [
        "<img src='https://example.com/logo.png'>",
        "<img src='file:///etc/passwd'>",
        "<link rel='stylesheet' href='http://example.com/x.css'>",
        "<p style=\"background: url('http://example.com/x.png')\">x</p>",
    ],
)
def test_any_other_resource_stops_the_rendering(markup):
    with pytest.raises(pdf.PdfError, match="not allowed"):
        pdf.render(f"<p>x</p>{markup}")


def test_size_and_page_limits(monkeypatch):
    monkeypatch.setattr(pdf, "MAX_PAGES", 1)
    with pytest.raises(pdf.PdfError, match="pages"):
        pdf.render("<p style='page-break-after: always'>1</p><p>2</p>")
    monkeypatch.setattr(pdf, "MAX_HTML", 10)
    with pytest.raises(pdf.PdfError, match="too large"):
        pdf.render("<p>more than ten characters</p>")
