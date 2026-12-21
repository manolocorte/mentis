"""Offline checks for the web tools: SSRF guard, HTML→text, web refs. No model calls.

Run from backend/:  python -m tests.test_web
"""
from app import citations, sources, tools


def test_web():
    # SSRF guard: the EC2 metadata endpoint, localhost, private ranges and odd schemes are refused.
    for bad in ["http://169.254.169.254/latest/meta-data/", "http://localhost:8080/", "http://127.0.0.1/",
                "http://10.0.0.5/", "http://192.168.1.1/", "file:///etc/passwd", "ftp://example.com/"]:
        assert not tools._public_url(bad), bad
    fetch = getattr(tools.fetch_url, "_tool_func", tools.fetch_url)
    assert "refusing non-public URL" in fetch("http://169.254.169.254/latest/meta-data/")
    pdf = getattr(tools.fetch_pdf_text, "_tool_func", tools.fetch_pdf_text)
    assert "refusing non-public URL" in pdf("http://169.254.169.254/latest/meta-data/")

    title, text = tools._html_to_text(
        "<html><head><title>Best sellers</title><script>x=1</script></head><body>"
        "<table><tr><td>Terraria</td><td>58 million</td></tr></table></body></html>")
    assert title == "Best sellers" and "Terraria | 58 million" in text and "x=1" not in text

    # A cited web source shows its URL and a [web source] flag, not "[no DOI]".
    coll = sources.reset_run()
    coll.add(sources.Source(title="List of best-selling games", authors="", year="n.d.", venue="Wikipedia",
                            doi="", abstract="", url="https://en.wikipedia.org/wiki/X"))
    citations._check_support = lambda body, pairs: {1: True}  # skip the Validator model call
    out, recs = citations.finalize_with_references("Terraria sold 58 million copies [1].")
    assert "https://en.wikipedia.org/wiki/X" in out and "[web source]" in out and recs[0]["url"]
    assert "## References\n\n[1]" in out  # blank-line separated, or Markdown merges the entries


if __name__ == "__main__":
    test_web()
    print("ok")


def test_pdf_via_citation_meta():
    """An article web page (not a PDF) is followed to the PDF its citation_pdf_url tag names."""
    import io

    from pypdf import PdfWriter

    buf = io.BytesIO()
    w = PdfWriter()
    w.add_blank_page(width=72, height=72)
    w.write(buf)

    class R:
        def __init__(self, content):
            self.content, self.text = content, content.decode("latin-1")

    page = b'<html><meta name="citation_pdf_url" content="https://pub.example/a.pdf"/></html>'
    seen = []
    real_get = tools._web_get
    tools._web_get = lambda u: seen.append(u) or R(page if not u.endswith(".pdf") else buf.getvalue())
    pdf = getattr(tools.fetch_pdf_text, "_tool_func", tools.fetch_pdf_text)
    out = pdf("https://pub.example/article/1")
    assert seen == ["https://pub.example/article/1", "https://pub.example/a.pdf"], seen
    assert "no extractable text" in out  # reached and parsed the (blank) PDF
    tools._web_get = lambda u: R(b"<html>paywall</html>")
    assert "not a PDF" in pdf("https://pub.example/article/2")
    tools._web_get = real_get


if __name__ == "__main__":
    test_pdf_via_citation_meta()
    print("ok")


def test_no_paywall_circumvention():
    fetch = getattr(tools.fetch_url, "_tool_func", tools.fetch_url)
    for u in ["https://sci-hub.se/10.1016/j.enconman.2015.11.009",
              "https://api.allorigins.win/raw?url=https://doi.org/10.1016/x",
              "https://libgen.is/scimag/10.1016/x",
              "https://example.org/fetch?u=https://sci-hub.ru/10.1/x"]:
        assert "refusing: shadow library or proxy" in fetch(u), u
    assert not tools._blocked_host("https://link.springer.com/content/pdf/10.1007/x.pdf")


if __name__ == "__main__":
    test_no_paywall_circumvention()
    print("ok")


def test_paywall_memory():
    from app import sources as S

    run = S.reset_run()
    pdf = getattr(tools.fetch_pdf_text, "_tool_func", tools.fetch_pdf_text)
    real_oa, real_get = tools._open_access_pdf, tools._web_get

    class _Page:
        content, text = b"<html>paywall</html>", "<html>paywall</html>"

    calls = []
    tools._open_access_pdf = lambda doi: ("", {"title": "Paper " + doi[-1]})
    tools._web_get = lambda u: calls.append(u) or _Page()
    try:
        first = pdf("https://doi.org/10.1016/j.x.2020.1")
        assert first.startswith("PAYWALLED") and "STOP" not in first
        again = pdf("https://doi.org/10.1016/j.x.2020.1")  # known: no second network hit
        assert "ALREADY FETCHED" in again and "PAYWALLED" in again and len(calls) == 1
        second = getattr(tools.fetch_url, "_tool_func", tools.fetch_url)("https://doi.org/10.1016/j.x.2020.2")
        assert "STOP fetching" in second  # DOI via fetch_url goes through the same path
        assert [p["title"] for p in run.paywalled] == ["Paper 1", "Paper 2"]
        from app.streaming import _rule_check
        from app import hooks

        hooks.set_policy({})
        note = _rule_check("Answer [1].")
        assert "Full text not accessible" in note and "*Paper 1*" in note and "Upload the PDFs" in note
    finally:
        tools._open_access_pdf, tools._web_get = real_oa, real_get


if __name__ == "__main__":
    test_paywall_memory()
    print("ok")


def test_repeat_fetch_guard():
    from app import sources as S

    S.reset_run()
    real_get, calls = tools._web_get, []

    class _R:
        headers = {"content-type": "text/plain"}
        text = "page body"

    tools._web_get = lambda u: calls.append(u) or _R()
    try:
        f = getattr(tools.fetch_url, "_tool_func", tools.fetch_url)
        assert "page body" in f("https://example.org/a")
        again = f("https://example.org/a")
        assert again.startswith("ALREADY FETCHED") and "page body" in again and len(calls) == 1
    finally:
        tools._web_get = real_get


if __name__ == "__main__":
    test_repeat_fetch_guard()
    print("ok")
