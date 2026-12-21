"""Whitepaper PDF: glyphs the built-in fonts lack, table widths, numbering, title fallback."""
from app import export


def test_whitepaper_pdf():
    assert export._fix_glyphs("CO₂ kg⁻¹ high‑pressure") == "CO<sub>2</sub> kg<sup>-1</sup> high-pressure"
    html = ("<table><thead><tr><th>A</th><th>B</th></tr></thead><tbody>"
            "<tr><td>x</td><td>" + "long text " * 40 + "</td></tr></tbody></table>")
    w = [int(x) for x in __import__("re").findall(r'width="(\d+)%"', export._size_tables(html))]
    assert len(w) == 2 and w[1] > 2 * w[0], w
    out = export._number_sections("<h2>Intro</h2><h3>Sub</h3><h2>Results</h2><p><strong>References</strong></p><p>[1] x</p>")
    assert "1&nbsp;&nbsp;Intro" in out and "1.1&nbsp;&nbsp;Sub" in out and "2&nbsp;&nbsp;Results" in out
    assert '<div class="refs"><h2>References</h2>' in out and out.endswith("</div>")
    export_title = export._doc_title("# My Paper\n\ntext", None)
    assert export_title == "My Paper"
    pdf = export.build_pdf("# My Paper\n\nCO₂ text [1].\n\n**References**\n\n[1] A (2020). T. J.", None)
    assert pdf.startswith(b"%PDF") and len(pdf) > 1000


if __name__ == "__main__":
    test_whitepaper_pdf()
    print("ok")
