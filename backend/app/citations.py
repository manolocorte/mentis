"""Deterministic, DOI-verified, claim-checked reference handling.

After the agent drafts, we:
  1. find the [n] markers it actually cited,
  2. map them to the REAL retrieved sources (app.sources collector, with abstracts),
  3. verify each DOI resolves (OpenAlex),
  4. run the Validator: does each source's abstract actually support how it's cited?
  5. strip the model's own References and append our verified, claim-checked one.

This is the safeguard against hallucinated AND off-topic citations.
"""
from __future__ import annotations

import json
import re

import httpx

from . import models, prompts
from .sources import current

_CITE_GROUP = re.compile(r"\[([0-9][0-9,\s–—-]*)\]")
_REF_HEADING = re.compile(r"(?im)^\s*(?:#+\s*)?(?:\*\*)?\s*references\s*(?:\*\*)?\s*:?\s*$")
_UA = {"User-Agent": "Mentis/0.1 (mailto:research@example.org)"}


_FULLWIDTH_CITE = re.compile(r"【\s*(\d[\d,\s–—-]*)(?:†[^】]*)?】")


def _normalize_cites(text: str) -> str:
    """gpt-oss cites as 【1】 or 【1†source】: rewrite to [1] so references and checks run."""
    return _FULLWIDTH_CITE.sub(lambda m: f"[{m.group(1).strip()}]", text)


def _cited_numbers(text: str) -> list[int]:
    """Extract all cited indices, handling grouped/ranged forms: [1], [1, 2], [3-5]."""
    nums: set[int] = set()
    for group in _CITE_GROUP.findall(text):
        for part in re.split(r"[,\s]+", group.strip()):
            if not part:
                continue
            if part.isdigit():
                nums.add(int(part))
                continue
            m = re.match(r"^(\d+)[–—-](\d+)$", part)
            if m:
                lo, hi = int(m.group(1)), int(m.group(2))
                if 0 < hi - lo < 50:
                    nums.update(range(lo, hi + 1))
    return sorted(nums)


def _resolve(doi: str) -> tuple[bool, str]:
    """Resolve a DOI via OpenAlex; return (resolves, abstract). Lets us both verify the DOI
    and back-fill abstracts for sources (e.g. Scopus) that didn't include one."""
    if not doi:
        return False, ""
    try:
        r = httpx.get(f"https://api.openalex.org/works/doi:{doi}", headers=_UA, timeout=12)
        if r.status_code != 200:
            return False, ""
        idx = r.json().get("abstract_inverted_index")
        if not idx:
            return True, ""
        pos = sorted((loc, w) for w, locs in idx.items() for loc in locs)
        return True, " ".join(w for _, w in pos)[:600]
    except Exception:  # noqa: BLE001
        return False, ""


def _strip_model_refs(text: str) -> str:
    last = None
    for m in _REF_HEADING.finditer(text):
        last = m
    return text[: last.start()].rstrip() if last else text.rstrip()


def _check_support(draft: str, pairs: list[tuple[int, object]]) -> dict[int, bool | None]:
    """Validator: for each cited source with an abstract, does it support the citation?"""
    with_abs = [(n, s) for n, s in pairs if getattr(s, "abstract", "")]
    if not with_abs:
        return {}
    src_text = "\n\n".join(f"[{n}] {s.title}\nAbstract: {s.abstract}" for n, s in with_abs)
    prompt = (
        f"DRAFT:\n{draft[:6000]}\n\nCITED SOURCES (abstracts):\n{src_text}\n\n"
        "Return ONLY a JSON object mapping each source number to true/false/null."
    )
    try:
        raw = models.converse_text(
            prompts.VALIDATOR_SYSTEM, prompt, models.validator_models(), max_tokens=400
        )
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        data = json.loads(m.group(0)) if m else {}
        return {int(k): (None if v is None else bool(v)) for k, v in data.items()}
    except Exception:  # noqa: BLE001
        return {}


_NUM = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:\s*(?:(million|billion|thousand|M|B|bn|k)\b|(%)))?",
)
_MULT = {"million": 1e6, "m": 1e6, "billion": 1e9, "b": 1e9, "bn": 1e9, "thousand": 1e3, "k": 1e3}
_UNVERIFIED = " *(not in source)*"


def _figures(text: str) -> list[tuple[re.Match, float]]:
    """Numbers worth checking, with their value. Years and small bare counts are skipped:
    they're nearly always present in a long page, so checking them proves nothing."""
    out = []
    for m in _NUM.finditer(text):
        v = float(m.group(1).replace(",", ""))
        unit = m.group(2)
        if unit:
            v *= _MULT[unit.lower()]
        elif m.group(3):  # percentages: the key figures in papers (retention, efficiency)
            pass
        elif v < 100 or (1900 <= v <= 2100 and "." not in m.group(1)):
            continue  # ponytail: bare ranks/counts/years unchecked; tighten if they get faked
        out.append((m, v))
    return out


def check_figures(body: str, sources: list) -> tuple[str, int]:
    """Code check (not a model): every figure next to an [n] citation must appear in the text
    actually retrieved from source n, within 3% (rounding). Figures that don't are marked
    "(not in source)". Only sources with retrieved text are judged (web pages; academic
    abstracts are too short to hold a paper's numbers). Returns (body, n_flagged)."""
    flagged = 0
    out_lines = []
    for line in body.split("\n"):
        # sentences within the line (table rows stay whole: one row = one claim)
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z])", line) if "|" not in line else [line]
        new_parts = []
        for seg in parts:
            evidence = []
            for n in _cited_numbers(seg):
                if 1 <= n <= len(sources):
                    s = sources[n - 1]
                    ev = s.text or (s.abstract if s.url else "")
                    if ev:
                        evidence.append(ev)
            if not evidence:
                new_parts.append(seg)
                continue
            known = [v for ev in evidence for _, v in _figures(ev)]
            plain = _CITE_GROUP.sub(lambda m: " " * len(m.group(0)), seg)  # don't check the [n] markers
            for m, v in reversed(_figures(plain)):
                # %: within rounding (94 vs 94.1); others: within 3% (58 million vs 58.7 million)
                tol = (lambda k: 0.15) if m.group(3) else (lambda k: 0.03 * max(v, k))
                if not any(abs(v - k) <= tol(k) for k in known):
                    seg = seg[: m.end()] + _UNVERIFIED + seg[m.end():]
                    flagged += 1
            new_parts.append(seg)
        out_lines.append(" ".join(new_parts))
    return "\n".join(out_lines), flagged


def figure_problems(draft: str) -> list[str]:
    """Sentences/rows of a draft whose cited figures aren't in the retrieved text (cheap, no
    network): feedback for the Writer's one revision pass."""
    out, n = check_figures(_normalize_cites(draft), current().items)
    if not n:
        return []
    return [seg.strip() for seg in re.split(r"(?<=[.!?])\s+|\n", out) if _UNVERIFIED.strip() in seg]


def finalize_with_references(text: str) -> tuple[str, list[dict]]:
    """Return (text_with_verified_references, citation_records). Network-bound — call via to_thread."""
    coll = current()
    text = _normalize_cites(text)
    cited = _cited_numbers(text)
    body = _strip_model_refs(text)
    body, n_flagged = check_figures(body, coll.items)
    if n_flagged:
        body += (f"\n\n> ⚠ {n_flagged} figure(s) marked *(not in source)* do not appear in the text "
                 "retrieved from the cited source. Treat them as unverified.")

    pairs = [(n, coll.items[n - 1]) for n in cited if 1 <= n <= len(coll.items)]
    for _, s in pairs:
        ok, abstract = _resolve(s.doi)
        s.verified = ok
        if not s.abstract and abstract:  # back-fill abstracts (e.g. Scopus) so the Validator can check
            s.abstract = abstract
    verdicts = _check_support(body, pairs)

    records: list[dict] = []
    lines = ["", "## References", ""]
    for n in cited:
        if 1 <= n <= len(coll.items):
            s = coll.items[n - 1]
            supp = verdicts.get(n)
            s.supported = supp
            doi_txt = f" https://doi.org/{s.doi}" if s.doi else (f" {s.url}" if s.url else "")
            if supp is False:
                flag = "  *[⚠ source may not support this claim]*"
            elif supp is None:
                flag = "  *[not auto-verified — no abstract available]*"
            elif s.url and not s.doi:
                flag = "  *[web source]*"
            elif not s.verified:
                flag = "  *[DOI unverified]*" if s.doi else "  *[no DOI]*"
            else:
                flag = ""
            lines.append(f"[{n}] {s.authors} ({s.year}). {s.title.rstrip(' .')}. {s.venue}.{doi_txt}{flag}")
            records.append(
                {
                    "n": n, "title": s.title, "authors": s.authors, "year": s.year,
                    "doi": s.doi, "url": s.url, "verified": s.verified, "supported": supp,
                }
            )
        else:
            lines.append(f"[{n}] *(unsupported — not in retrieved sources)*")
            records.append({"n": n, "title": None, "verified": False, "supported": False, "unsupported": True})

    if len(lines) <= 3:
        return body, records
    # blank line between entries: Markdown merges single-newline lines into one paragraph
    return body + "\n\n" + "\n\n".join(ln for ln in lines if ln), records
