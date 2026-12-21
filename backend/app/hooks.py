"""User-approved hooks: a fixed menu of check types plus the user's settings, enforced in code.

The agent may PROPOSE a hook (tools.propose_change) but never write one: Mentis reads untrusted
pages all day, and agent-authored code that runs every turn would let a page install a
persistent injection. Hooks only ADD restrictions; built-in safety (URL guard, paywall block,
figure check) lives elsewhere and is not in this menu, so it can't be weakened from here.

The policy for the current run is process-global, like sources.active_sources (runs are
serialized by the server).
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

# type -> (value kind, what it does, example value)
HOOK_TYPES: dict[str, tuple[str, str, str]] = {
    "block_domains": ("list", "Never fetch or cite these sites", "mdpi.com, researchgate.net"),
    "exclude_venues": ("list", "Drop papers whose journal, publisher or DOI prefix contains",
                       "MDPI, 10.3390"),
    "year_range": ("years", "Only sources published in this range", "2015-2026"),
    "min_sources": ("int", "Answers must cite at least N different sources", "5"),
    "max_web_share": ("int", "At most N % of cited sources may be web pages (no DOI)", "20"),
    "forbidden_terms": ("list", "The answer must not contain these terms", "°F, psi, BTU"),
}

_policy: dict = {"rules": [], "hooks": [], "skills": {}}

# Scopus results carry no publisher, so "MDPI" must also match its DOI prefix.
# ponytail: hand list of common open-access mega-publishers; extend when a user excludes another.
_PUBLISHER_DOI = {"mdpi": "10.3390", "frontiers": "10.3389", "hindawi": "10.1155", "plos": "10.1371",
                  "bentham": "10.2174", "scirp": "10.4236", "omics": "10.4172"}


def _venue_terms(p: dict) -> list[str]:
    return p["values"] + [_PUBLISHER_DOI[t] for t in p["values"] if t in _PUBLISHER_DOI]


def set_policy(p: dict) -> None:
    global _policy
    _policy = {"rules": list(p.get("rules", [])), "hooks": list(p.get("hooks", [])),
               "skills": dict(p.get("skills", {}))}


def policy() -> dict:
    return _policy


def parse(hook_type: str, value: str) -> dict:
    """User/agent text -> params. Raises ValueError with a message fit to show the user."""
    if hook_type not in HOOK_TYPES:
        raise ValueError("unknown hook type; choose one of: " + ", ".join(HOOK_TYPES))
    kind, v = HOOK_TYPES[hook_type][0], (value or "").strip()
    if kind == "list":
        items = [x.strip().lower() for x in re.split(r"[,;\n]", v) if x.strip()]
        if not items:
            raise ValueError("give at least one value, comma-separated")
        return {"values": items[:30]}
    if kind == "int":
        m = re.search(r"\d+", v)
        if not m:
            raise ValueError("give a number")
        return {"n": int(m.group())}
    m = re.fullmatch(r"(\d{4})?\s*(?:-|–|to)?\s*(\d{4})?", v)
    if not m or not (m.group(1) or m.group(2)):
        raise ValueError("give a year range like 2015-2026, 2015- or -2020")
    lo, hi = m.group(1), m.group(2)
    if lo and not hi and not re.search(r"-|–|to", v):
        hi = lo  # a single year
    return {"from": int(lo) if lo else None, "to": int(hi) if hi else None}


def describe(hook_type: str, params: dict) -> str:
    what = HOOK_TYPES.get(hook_type, ("", hook_type, ""))[1]
    if "values" in params:
        return f"{what}: {', '.join(params['values'])}"
    if "n" in params:
        return f"{what} (N = {params['n']})"
    return f"{what}: {params.get('from') or '…'}–{params.get('to') or '…'}"


def _of(hook_type: str) -> list[dict]:
    return [h["params"] for h in _policy["hooks"] if h.get("hook_type") == hook_type]


def _host_blocked(host: str) -> str | None:
    host = host.lower()
    for p in _of("block_domains"):
        for d in p["values"]:
            d = d.removeprefix("www.")
            if host == d or host.endswith("." + d):
                return d
    return None


def url_blocked(url: str) -> str | None:
    """Reason string if a user hook forbids fetching this URL. Checked on every redirect hop, so
    exclude_venues also catches a DOI link that lands on the publisher (doi.org/10.3390/… -> mdpi.com)."""
    host = (urlsplit(url).hostname or "").lower()
    d = _host_blocked(host)
    if not d:
        for p in _of("exclude_venues"):
            d = next((t for t in _venue_terms(p) if t in host or (t.startswith("10.") and t in url.lower())), None)
            if d:
                break
    return f"refusing: {d} is excluded by one of the user's rules" if d else None


def source_rejection(src) -> str | None:
    """Reason a retrieved source must be dropped under the user's hooks, else None."""
    if src.url and _host_blocked(urlsplit(src.url).hostname or ""):
        return "blocked domain"
    hay = f"{src.venue} {getattr(src, 'publisher', '')} {src.doi}".lower()
    for p in _of("exclude_venues"):
        if any(t in hay for t in _venue_terms(p)):
            return "excluded venue"
    y = str(src.year)[:4]
    if y.isdigit():
        for p in _of("year_range"):
            if (p["from"] and int(y) < p["from"]) or (p["to"] and int(y) > p["to"]):
                return "outside year range"
    return None


def _term_re(t: str) -> re.Pattern:
    # word boundaries only where the term starts/ends with a word char ("psi" must not hit "psychology")
    b1 = r"\b" if re.match(r"\w", t) else ""
    b2 = r"\b" if re.search(r"\w$", t) else ""
    return re.compile(b1 + re.escape(t) + b2, re.I)


def draft_problems(text: str, sources: list) -> list[str]:
    """Rule violations in an answer body (before the References list is appended)."""
    from .citations import _cited_numbers, _normalize_cites

    text = _normalize_cites(text)
    out: list[str] = []
    for p in _of("forbidden_terms"):
        hit = [t for t in p["values"] if _term_re(t).search(text)]
        if hit:
            out.append("uses forbidden terms: " + ", ".join(hit))
    cited = sorted({n for n in _cited_numbers(text) if 1 <= n <= len(sources)})
    for p in _of("min_sources"):
        if len(cited) < p["n"]:
            out.append(f"cites {len(cited)} different sources; the rule needs at least {p['n']}")
    for p in _of("max_web_share"):
        if cited:
            web = sum(1 for n in cited if sources[n - 1].url and not sources[n - 1].doi)
            share = 100 * web / len(cited)
            if share > p["n"]:
                out.append(f"{web} of {len(cited)} cited sources are web pages ({share:.0f} %); "
                           f"the rule allows at most {p['n']} %")
    return out


def rules_text() -> str:
    rules = _policy["rules"]
    return ("USER RULES (set by the user; follow them, they override defaults):\n"
            + "\n".join(f"- {r}" for r in rules)) if rules else ""
