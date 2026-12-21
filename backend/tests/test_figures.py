"""Offline: cited figures that aren't in the retrieved source text get marked.

Run from backend/:  python -m tests.test_figures
"""
from app.citations import check_figures
from app.sources import Source

PAGE = ("Terraria has sold over 58.7 million copies as of 2024. Stardew Valley sold more than "
        "41 million copies. Released in 2016.")


def test_check_figures():
    src = [Source(title="t", authors="", year="n.d.", venue="", doi="", url="u", text=PAGE),
           Source(title="paper", authors="", year="2020", venue="", doi="10.1/x", abstract="COP 0.7")]
    table = ("| Terraria | 58 million [1] | Sandbox |\n"   # rounded from 58.7 → ok (within 3%)
             "| Stardew Valley | 15 million [1] | Farming |\n"  # invented → flagged
             "Released in 2016 [1]. Sold 41,000,000 copies [1].\n"  # year skipped; 41M = 41,000,000
             "The COP reached 0.41 and 950 kW [2].")  # academic abstract-only: not judged
    out, n = check_figures(table, src)
    assert n == 1, out
    assert "15 million *(not in source)* [1]" in out
    assert "58 million [1]" in out and "41,000,000 copies [1]" in out and "950 kW [2]" in out


if __name__ == "__main__":
    test_check_figures()
    print("ok")
