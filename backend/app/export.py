"""Render a whitepaper (markdown) to a presentable academic document — PDF (default)
or Word (.docx). Pure-Python (markdown + xhtml2pdf + python-docx): no LaTeX, no headless
browser, so it runs the same locally and on Lambda.
"""
from __future__ import annotations

import io
import re
from pathlib import Path
from urllib.parse import unquote

import markdown as md
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor
from xhtml2pdf import pisa

from .sandbox import workspace_for

# Resolve markdown image refs like "/projects/<pid>/files/<name>" to the local
# workspace file, so figures the Analyst produced embed in the document.
_ASSET_RE = re.compile(r"/projects/([^/]+)/files/(.+)$")


def _resolve_asset(uri: str) -> str | None:
    m = _ASSET_RE.search(uri or "")
    if m:
        p = workspace_for(m.group(1)) / Path(unquote(m.group(2))).name
        if p.is_file():
            return str(p)
    return None


def _pdf_link_callback(uri: str, rel: str) -> str:
    return _resolve_asset(uri) or uri

# --- PDF (whitepaper) ---
_ACCENT = "#27553e"  # the app's pine green
_CSS = """
@page {
    size: a4;
    margin: 2.6cm 2.4cm 2.6cm 2.4cm;
    @frame header { -pdf-frame-content: headerContent; top: 1.2cm; margin-left: 2.4cm; margin-right: 2.4cm; height: 0.8cm; }
    @frame footer { -pdf-frame-content: footerContent; bottom: 1.1cm; margin-left: 2.4cm; margin-right: 2.4cm; height: 0.8cm; }
}
body { font-family: Times, serif; font-size: 10.5pt; line-height: 1.5; text-align: justify; color: #1a1a1a; }
.kicker { font-family: Helvetica, sans-serif; font-size: 8.5pt; letter-spacing: 2pt; color: ACCENT; margin: 0; }
.doc-title { font-family: Helvetica, sans-serif; font-size: 21pt; font-weight: bold; line-height: 1.2; color: #111; margin: 6pt 0 8pt 0; text-align: left; }
.meta { font-family: Helvetica, sans-serif; font-size: 8.5pt; color: #666; margin: 0 0 4pt 0; text-align: left; }
hr.rule { color: ACCENT; background-color: ACCENT; height: 1.2pt; border: 0; margin: 4pt 0 16pt 0; }
h2, h3 { -pdf-keep-with-next: true; }
h2 { font-family: Helvetica, sans-serif; font-size: 12.5pt; font-weight: bold; color: ACCENT; margin: 16pt 0 6pt 0; text-align: left; }
h3 { font-family: Helvetica, sans-serif; font-size: 10.5pt; font-weight: bold; color: #222; margin: 12pt 0 4pt 0; text-align: left; }
p { margin: 0 0 7pt 0; }
a { color: ACCENT; text-decoration: none; }
ol, ul { margin: 2pt 0 8pt 14pt; }
li { margin: 0 0 4pt 0; }
code { font-family: Courier, monospace; font-size: 9pt; }
img { max-width: 100%; }
table { width: 100%; margin: 6pt 0 12pt 0; border-top: 1pt solid #333; border-bottom: 1pt solid #333; }
th { font-family: Helvetica, sans-serif; font-size: 8.5pt; font-weight: bold; text-align: left; vertical-align: bottom;
     padding: 4pt 5pt 3pt 5pt; border-bottom: 0.6pt solid #333; background-color: #eef3f0; }
td { font-size: 9pt; line-height: 1.35; text-align: left; vertical-align: top; padding: 4pt 5pt 4pt 5pt; border-bottom: 0.3pt solid #ccc; }
.refs p { font-size: 8.8pt; line-height: 1.35; text-align: left; margin: 0 0 4pt 0; }
#headerContent { font-family: Helvetica, sans-serif; font-size: 7.5pt; color: #888; }
#footerContent { font-family: Helvetica, sans-serif; font-size: 7.5pt; color: #888; text-align: center; }
""".replace("ACCENT", _ACCENT)

# The built-in PDF fonts lack these glyphs (they printed as black boxes): map to what renders.
_SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
_SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")


def _fix_glyphs(html: str) -> str:
    html = re.sub("[\u2010\u2011\u2012\u2212]", "-", html)
    html = re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+", lambda m: f"<sup>{m.group(0).translate(_SUP)}</sup>", html)
    return re.sub("[₀₁₂₃₄₅₆₇₈₉]+", lambda m: f"<sub>{m.group(0).translate(_SUB)}</sub>", html)


def _size_tables(html: str) -> str:
    """xhtml2pdf splits columns equally, so a long 'findings' column got squeezed: give each
    column a width share by how much text it holds (sqrt-damped, min 12 %)."""
    def one(m: re.Match) -> str:
        t = m.group(0)
        rows = [re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, re.S) for r in re.findall(r"<tr>(.*?)</tr>", t, re.S)]
        n = max((len(r) for r in rows), default=0)
        if n < 2:
            return t
        lens = [sum(len(re.sub(r"<[^>]+>", "", r[i])) for r in rows if i < len(r)) / len(rows) for i in range(n)]
        w = [max(x, 1) ** 0.5 for x in lens]
        pct = [max(12, round(100 * x / sum(w))) for x in w]
        first = re.search(r"<tr>(.*?)</tr>", t, re.S)
        cells = iter(pct)
        head = re.sub(r"<(t[hd])(\s|>)", lambda c: f'<{c.group(1)} width="{next(cells, 12)}%"{c.group(2)}', first.group(1))
        return t[:first.start(1)] + head + t[first.end(1):]
    return re.sub(r"<table>.*?</table>", one, html, flags=re.S)


def _number_sections(html: str) -> str:
    """Whitepaper numbering: 1, 1.1 … on h2/h3 (h1 inside the body is demoted to h2); the
    References heading stays unnumbered and starts the small-print block."""
    html = re.sub(r"<(/?)h1>", r"<\1h2>", html)
    # the reference builder writes a bold "**References**" line, not a heading
    html = re.sub(r"<p><strong>(References)</strong></p>", r"<h2>\1</h2>", html, flags=re.I)
    n = [0, 0]

    def num(m: re.Match) -> str:
        tag, text = m.group(1), m.group(2)
        if re.sub(r"<[^>]+>", "", text).strip().lower() == "references":
            return f'<div class="refs"><h2>{text}</h2>'
        if tag == "h2":
            n[0] += 1
            n[1] = 0
            return f"<h2>{n[0]}&nbsp;&nbsp;{text}</h2>"
        if n[0]:
            n[1] += 1
            return f"<h3>{n[0]}.{n[1]}&nbsp;&nbsp;{text}</h3>"
        return m.group(0)
    out = re.sub(r"<(h[23])>(.*?)</\1>", num, html, flags=re.S)
    return out + ("</div>" if '<div class="refs">' in out else "")


def _doc_title(markdown_text: str, title: str | None) -> str:
    """Explicit title > the document's own '# ' heading > a short title from the cheap model."""
    if title:
        return title
    if t := _extract_title(markdown_text):
        return t
    try:
        from .models import converse_text, validator_models

        t = converse_text("Write a concise, formal whitepaper title (max 12 words) for this text. "
                          "Reply with the title only, no quotes.", markdown_text[:2500],
                          validator_models(), max_tokens=40)
        t = t.strip().strip('"*# ').splitlines()[0]
        if 3 < len(t) < 160:
            return t
    except Exception:  # noqa: BLE001 — a title is a nicety; never fail the export for it
        pass
    return "Research brief"


def _extract_title(text: str) -> str | None:
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()
    return None


def build_pdf(markdown_text: str, title: str | None = None) -> bytes:
    from datetime import date
    from html import escape

    doc_title = _doc_title(markdown_text or "", title)
    text = markdown_text or ""
    if _extract_title(text) == doc_title:  # don't print the title twice
        text = re.sub(r"(?m)^#\s+" + re.escape(doc_title) + r"\s*$", "", text, count=1)
    body = md.markdown(text, extensions=["extra", "sane_lists"])
    body = _number_sections(_size_tables(_fix_glyphs(body)))
    t = escape(doc_title)
    cover = (f'<p class="kicker">WHITEPAPER</p><p class="doc-title">{t}</p>'
             f'<p class="meta">Prepared with Mentis · {date.today().strftime("%d %B %Y")}</p><hr class="rule"/>')
    frames = (f'<div id="headerContent">{escape(doc_title[:90])}</div>'
              '<div id="footerContent"><pdf:pagenumber/> / <pdf:pagecount/></div>')
    html = (f'<html><head><meta charset="utf-8"><style>{_CSS}</style></head>'
            f"<body>{frames}{cover}{body}</body></html>")
    out = io.BytesIO()
    if pisa.CreatePDF(src=html, dest=out, encoding="utf-8", link_callback=_pdf_link_callback).err:
        raise RuntimeError("PDF generation failed")
    return out.getvalue()


# --- Word (.docx, academic) ---
_INLINE = [
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"(?<!\*)\*(?!\*)(.+?)\*"), r"\1"),
    (re.compile(r"`(.+?)`"), r"\1"),
    (re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)"), r"\1 (\2)"),
]


def _clean_inline(text: str) -> str:
    for pat, repl in _INLINE:
        text = pat.sub(repl, text)
    return text.strip()


_IMG_LINE = re.compile(r"^!\[[^\]]*\]\(([^)]+)\)$")


def _add_image(doc: Document, uri: str) -> None:
    path = _resolve_asset(uri)
    if path:
        try:
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.add_run().add_picture(path, width=Inches(5.5))
            return
        except Exception:  # noqa: BLE001 — fall back to a caption if the image won't embed
            pass
    doc.add_paragraph(_clean_inline(uri))


def _heading(doc: Document, text: str, size: int) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(3)
    run = p.add_run(_clean_inline(text))
    run.bold = True
    run.font.size = Pt(size)
    run.font.color.rgb = RGBColor(0x11, 0x11, 0x11)


def build_docx(markdown_text: str, title: str | None = None) -> bytes:
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(11)
    pf = normal.paragraph_format
    pf.line_spacing = 1.5
    pf.space_after = Pt(6)
    pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    doc_title = title or _extract_title(markdown_text) or "Mentis Whitepaper"
    tp = doc.add_paragraph()
    tp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tr = tp.add_run(doc_title)
    tr.bold = True
    tr.font.size = Pt(16)

    for raw in (markdown_text or "").splitlines():
        line = raw.rstrip()
        s = line.strip()
        if not s:
            continue
        img = _IMG_LINE.match(s)
        if img:
            _add_image(doc, img.group(1))
            continue
        if s.startswith("# "):
            if s[2:].strip() == doc_title:
                continue
            _heading(doc, s[2:], 14)
        elif s.startswith("### "):
            _heading(doc, s[4:], 11)
        elif s.startswith("## "):
            _heading(doc, s[3:], 13)
        elif s.startswith(("- ", "* ")):
            doc.add_paragraph(_clean_inline(s[2:]), style="List Bullet")
        else:
            doc.add_paragraph(_clean_inline(s))

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
