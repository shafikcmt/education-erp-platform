"""HTML -> PDF with bundled fonts and no network (Phase 9 M7; ADR-086).

* **Engine:** WeasyPrint (Pango + HarfBuzz shape Bengali conjuncts and joined, right-to-left
  Arabic).
* **Fonts:** Noto Sans, Noto Sans Bengali and Noto Naskh Arabic (SIL OFL 1.1), shipped in
  ``apps/core/fonts`` and pinned by ``SHA256SUMS``; the stylesheet below declares one family per
  script and sets the stack on ``body``. Nothing else is loadable.
* **No network:** the URL fetcher serves the bundled font files only and refuses every other
  URL (``http(s):``, ``file:`` outside the font folder, ``data:``), so a template can never
  reach the network or the file system.
* **Limits:** at most ``MAX_HTML`` characters in and ``MAX_PAGES`` pages out.

Templates arrive already rendered and escaped by the sandboxed engine (ADR-056); this module
only lays them out.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Any

FONT_DIR = Path(__file__).resolve().parent / "fonts"
MAX_HTML = 2_000_000
MAX_PAGES = 200

# One family per script, used as a stack: each file covers only its script, and Pango falls
# back character by character. (One shared family name would merge the files into one
# embedded font, and their glyph ids would collide.)
FAMILIES = (
    ("ERP Latin", "noto-sans-latin-{w}-normal.woff"),
    ("ERP Bengali", "noto-sans-bengali-bengali-{w}-normal.woff"),
    ("ERP Arabic", "noto-naskh-arabic-arabic-{w}-normal.woff"),
)
STACK = "'ERP Latin', 'ERP Bengali', 'ERP Arabic'"


class PdfError(ValueError):
    """The document cannot be rendered (too large, too many pages, or a refused resource)."""


@lru_cache(maxsize=1)
def _checked_fonts() -> dict[str, Path]:
    """The bundled font files, verified against ``SHA256SUMS`` once per process."""
    expected = {}
    for line in (FONT_DIR / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        expected[name.strip()] = digest
    files: dict[str, Path] = {}
    for name, digest in expected.items():
        path = FONT_DIR / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise PdfError(f"Font file {name} does not match its checksum.")
        files[path.as_uri()] = path
    return files


def font_css() -> str:
    rules = []
    for family, pattern in FAMILIES:
        for weight in (400, 700):
            uri = (FONT_DIR / pattern.format(w=weight)).as_uri()
            rules.append(
                f"@font-face {{ font-family: '{family}'; font-weight: {weight}; "
                f"src: url('{uri}') format('woff'); }}"
            )
    # ``@page`` too: margin boxes (page numbers) don't inherit from ``body``.
    stack = f"body {{ font-family: {STACK}; }}\n@page {{ font-family: {STACK}; }}"
    return "\n".join(rules) + "\n" + stack


def _fetcher() -> Any:
    """Serves the bundled fonts and refuses everything else; a refused URL stops the rendering
    (fail closed) instead of being silently skipped."""
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    class BundledFonts(URLFetcher):  # type: ignore[misc]  # untyped base class
        def __init__(self) -> None:
            super().__init__(fail_on_errors=True)

        def fetch(self, url: str, headers: Any = None) -> Any:
            path = _checked_fonts().get(url)
            if path is None:
                raise PdfError(f"Resource not allowed in documents: {url[:80]}")
            return URLFetcherResponse(
                url, body=path.read_bytes(), headers={"Content-Type": "font/woff"}
            )

    return BundledFonts()


def render(html: str, *, base_css: str = "") -> bytes:
    """Lay out sandbox-rendered HTML as a PDF with the bundled fonts only."""
    from weasyprint import CSS, HTML
    from weasyprint.text.fonts import FontConfiguration
    from weasyprint.urls import FatalURLFetchingError

    if len(html) > MAX_HTML:
        raise PdfError("The document is too large.")
    fetcher = _fetcher()
    fonts = FontConfiguration()  # @font-face rules load only through a font configuration
    try:
        stylesheets = [CSS(string=font_css(), url_fetcher=fetcher, font_config=fonts)]
        if base_css:
            stylesheets.append(CSS(string=base_css, url_fetcher=fetcher, font_config=fonts))
        document = HTML(string=html, url_fetcher=fetcher, base_url=None).render(
            stylesheets=stylesheets, font_config=fonts
        )
    except FatalURLFetchingError as exc:
        raise PdfError("The document refers to a resource that is not allowed.") from exc
    if len(document.pages) > MAX_PAGES:
        raise PdfError(f"The document has more than {MAX_PAGES} pages.")
    pdf: bytes = document.write_pdf()
    return pdf
