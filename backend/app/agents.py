"""Agent team (Strands "agents-as-tools"):

  Orchestrator (Nova)  → plans, delegates, returns the result
    ├─ research(topic)        → Researcher (Nova): focused queries + relevant gathering
    ├─ analyze(task)          → Analyst (Claude → Nova fallback): computes/plots via run_python
    └─ draft_section(...)      → Writer (Claude Sonnet → Nova fallback): grounded prose

The Validator runs deterministically after the draft (app/citations.py), so it always
runs rather than at the orchestrator's discretion.
"""
from __future__ import annotations

import json
import logging
import re

from strands import Agent, tool
from strands.event_loop._retry import ModelRetryStrategy
from strands.hooks import BeforeModelCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry

from . import models, prompts, sandbox, sources, tools
from . import hooks
from .citations import figure_problems
from .sources import current as run_state  # draft_section has a parameter named "sources"
from .config import get_settings

logger = logging.getLogger(__name__)


class StepLimiter(HookProvider):
    """Abort a single agent run after `max_steps` model calls.

    Strands' event loop recurses for as long as the model keeps requesting tools —
    there is no native cap. A wedged or looping agent (e.g. retrying a failing tool)
    therefore re-feeds an ever-growing context to the model on every cycle, which
    bills huge INPUT-token counts for almost no output. One BeforeModelCallEvent
    fires per cycle, so counting them and raising past the cap is a hard stop on
    that runaway. Each Agent gets its own fresh limiter (agents are built per call).
    """

    def __init__(self, max_steps: int, label: str) -> None:
        self.max_steps = max_steps
        self.label = label
        self.count = 0

    def register_hooks(self, registry: HookRegistry, **_: object) -> None:
        registry.add_callback(BeforeModelCallEvent, self._on_model_call)
        registry.add_callback(BeforeToolCallEvent, self._on_tool_call)

    def _on_tool_call(self, event: BeforeToolCallEvent) -> None:
        """One log line per tool call, for every agent: debugging is 'check the logs'."""
        tu = event.tool_use
        args = json.dumps(tu.get("input"), ensure_ascii=False, default=str)
        logger.info("[%s] step %d tool %s %s", self.label, self.count, tu.get("name"), args[:200])

    def _on_model_call(self, _event: BeforeModelCallEvent) -> None:
        self.count += 1
        if self.count > self.max_steps:
            raise RuntimeError(
                f"step limit reached ({self.label}: {self.max_steps} model calls) — "
                "stopping to prevent a runaway loop"
            )


def _limiter(label: str, steps: int | None = None) -> StepLimiter:
    s = get_settings()
    return StepLimiter(steps if steps is not None else s.max_agent_steps, label)


def _retry() -> ModelRetryStrategy:
    # max_attempts = first attempt + N retries; stateful, so build a fresh one per agent.
    return ModelRetryStrategy(max_attempts=get_settings().max_model_retries + 1)

# Claude (model_draft / model_verify) is unavailable until the Anthropic use-case
# form is accepted for the account — every call raises ResourceNotFoundException
# ("use case details have not been submitted"). Once we've seen that once, skip the
# doomed Claude attempt on every later analyze()/draft_section() call: it wastes a
# Bedrock round-trip and the failed stream is correlated with run stalls. Cleared on
# process restart, so accepting the form + restarting re-enables Claude automatically.
_claude_unavailable = False


def _note_model_failure(exc: Exception) -> None:
    """Latch Claude-unavailable when we see the Bedrock 'use case not submitted' signal."""
    global _claude_unavailable
    msg = str(exc).lower()
    if "use case" in msg or "have not been submitted" in msg or "resourcenotfound" in msg:
        _claude_unavailable = True


def _draft_models() -> list:
    """Claude → Nova, skipping Claude once it's proven unavailable this process."""
    return [models.supervisor_model] if _claude_unavailable else [models.draft_model, models.supervisor_model]

# Registry of source providers (key -> tool). Add new providers here.
SOURCE_TOOLS = {
    "openalex": tools.search_literature,
    "scopus": tools.scopus_search,
    "arxiv": tools.search_arxiv,
}

# Metadata for the UI (key, label, whether it needs a configured key).
AVAILABLE_SOURCES = [
    {"key": "openalex", "label": "OpenAlex", "free": True},
    {"key": "arxiv", "label": "arXiv (preprints)", "free": True},
    {"key": "scopus", "label": "Scopus — Univ. Valladolid", "free": False, "requires": "scopus_api_key"},
]


MAX_RESEARCH_CALLS = 3  # allows one parallel batch of 2-3 sub-questions  # ponytail: fixed cap; make it a setting if 3 proves tight
ORCHESTRATOR_STEPS = 8  # plan updates ride along with work calls, but give planned runs some room
RESEARCHER_STEPS = 8  # search + fetch a few pages; the cap still stops a loop


@tool
def research(topic: str) -> str:
    """Gather and curate the most relevant peer-reviewed sources for a topic. Returns a
    numbered list of sources (with [n] citation indices) plus relevance notes. Call this
    before writing anything that needs grounding.
    """
    run = sources.current()
    run.research_calls += 1
    if run.research_calls > MAX_RESEARCH_CALLS:
        # gpt-oss re-searches with reworded queries when results are thin (e.g. non-academic
        # topics) until it hits the step cap; Nova just answered. Force the answer instead.
        return ("Search budget for this answer is used up: do NOT call research() again. Answer now "
                "from the sources already found (or general knowledge, clearly labelled as such) and "
                "say plainly where the data was thin.")
    active = sources.active_sources()
    tool_list = [SOURCE_TOOLS[k] for k in active if k in SOURCE_TOOLS] or [tools.search_literature]
    tool_list += [tools.web_search, tools.fetch_url]  # non-academic facts (market data, sales, …)
    researcher = Agent(
        model=models.worker_model(),
        system_prompt=prompts.RESEARCHER_PROMPT + f"\n\nEnabled sources this run: {', '.join(active)}.",
        callback_handler=None,
        tools=tool_list,
        hooks=[_limiter("researcher", RESEARCHER_STEPS)],
        retry_strategy=_retry(),
    )
    first_new = len(run.items)
    try:
        return str(researcher(f"Topic: {topic}"))
    except Exception as e:  # noqa: BLE001 — step cap etc.: don't throw away what was found
        if "step limit" not in str(e) or len(run.items) == first_new:
            raise
        logger.info("researcher hit its step cap: returning the %d sources it found",
                    len(run.items) - first_new)
        return _found_digest(run.items, first_new)


_FIGURE_HINT = re.compile(r"\b(sold|copies|sales|revenue|owners|players|units|million|billion)\b", re.I)


def _found_digest(items: list, start: int) -> str:
    """Numbered sources from this research() call, with the sentences that carry figures
    (the Researcher ran out of steps before writing its own summary)."""
    out = ["Sources found (researcher stopped at its step cap; excerpts are verbatim):"]
    for n, s in enumerate(items[start:], start + 1):
        out.append(f"[{n}] {s.title} {s.url or s.doi}".rstrip())
        body = s.text or s.abstract
        hits = [x.strip() for x in re.split(r"(?<=[.!?])\s+", body) if _FIGURE_HINT.search(x) and re.search(r"\d", x)]
        out.append("  " + (" ".join(hits[:6])[:900] if hits else body[:400]))
    return "\n".join(out)


FULL_TEXT_BUDGET = 100_000  # chars (~25k tokens) of read papers/pages handed to the Writer


def _full_texts() -> str:
    """Full text of every paper/page read this run, so the Writer isn't limited to what the
    orchestrator chose to paste (it once passed only an abstract of a 98k-char paper)."""
    read = [(n, s) for n, s in enumerate(run_state().items, 1) if s.text]
    if not read:
        return ""
    per = FULL_TEXT_BUDGET // len(read)  # ponytail: even split; rank by relevance if it gets crowded
    parts = [f"--- [{n}] {s.title} ---\n{s.text[:per]}" for n, s in read]
    return ("\n\nFULL TEXT OF SOURCES READ (cite by the [n] shown; prefer exact figures from here):\n"
            + "\n\n".join(parts))


def _computed() -> str:
    """Everything the Analyst computed this run, so calculated results reach the Writer even if
    the orchestrator doesn't paste them (it once didn't, and the Writer refused for lack of data)."""
    done = run_state().computed
    if not done:
        return ""
    return ("\n\nCOMPUTED BY THE ANALYST THIS RUN (sandboxed Python; report these values as computed "
            "results, state the inputs and property sources, no [n] needed):\n"
            + "\n\n".join(c[:6000] for c in done[-4:]))


@tool
def draft_section(request: str, sources: str) -> str:
    """Write grounded prose (adaptive register: brief answer, a section, or a full paper as
    the request warrants), in English following Spain/Elsevier conventions. `sources` is the
    numbered list from research(). Returns the draft. Do not call before research().
    """
    message = f"REQUEST:\n{request}\n\nSOURCES:\n{sources}" + _full_texts() + _computed()
    if rules := hooks.rules_text():
        message = rules + "\n\n" + message
    last_err: Exception | None = None
    for make_model in _draft_models():  # Claude → Nova fallback (Claude skipped if unavailable)
        try:
            writer = Agent(
                model=make_model(),
                system_prompt=prompts.WHITEPAPER_PROMPT,
                callback_handler=None,
                hooks=[_limiter("writer")],
                retry_strategy=_retry(),
            )
            draft = str(writer(message))
            run_state().last_draft = draft
            problems = figure_problems(draft)
            broken = hooks.draft_problems(draft, run_state().items)
            if problems or broken:  # verification loop: one revision with the exact failures (stop-hook style)
                logger.info("writer: %d figure(s) not in sources, %d rule(s) broken; asking for one revision",
                            len(problems), len(broken))
                fix = Agent(model=make_model(), system_prompt=prompts.WHITEPAPER_PROMPT,
                            callback_handler=None, hooks=[_limiter("writer-fix")], retry_strategy=_retry())
                why = ""
                if problems:
                    why += ("\n\nCHECK FAILED — these figures are not in the cited source text (marked "
                            "*(not in source)*):\n- " + "\n- ".join(problems) + "\nFor each, quote the exact "
                            "figure from the source text, or remove the claim, or state it as your own "
                            "calculation with the inputs shown.")
                if broken:
                    why += ("\n\nCHECK FAILED — the draft breaks the user's rules:\n- " + "\n- ".join(broken)
                            + "\nFix each one using only the SOURCES (if the sources can't satisfy a rule, "
                            "say so plainly instead).")
                revised = str(fix(message + "\n\nYOUR DRAFT:\n" + draft + why
                                  + "\n\nReturn the full corrected draft. Change nothing else."))
                if revised.strip():
                    draft = revised
                    run_state().last_draft = draft
            return draft
        except Exception as e:  # noqa: BLE001
            last_err = e
            _note_model_failure(e)
            logger.warning("writer model failed, trying fallback: %s", e)
    return f"drafting failed: {last_err}"


@tool
def analyze(task: str) -> str:
    """Compute numbers, process an uploaded data file (Excel/CSV/image), or generate a figure via
    the Analyst, who writes and runs Python (numpy/pandas/scipy/sympy/matplotlib/CoolProp) in a
    sandbox. Use for any quantity that should be COMPUTED rather than estimated. Returns the results
    and the names of any files saved to the project workspace.
    """
    files = _uploaded_files()
    file_note = (
        "Files already in your working directory (read them by these exact names): "
        + ", ".join(files)
        if files
        else "No files have been uploaded to the working directory yet."
    )
    full_task = f"{file_note}\n\n{task}"

    last_err: Exception | None = None
    for make_model in _draft_models():  # Claude → Nova fallback (Claude skipped if unavailable)
        try:
            analyst = Agent(
                model=make_model(),
                system_prompt=prompts.ANALYST_PROMPT,
                callback_handler=None,
                tools=[tools.run_python],
                hooks=[_limiter("analyst", get_settings().max_analyst_steps)],
                retry_strategy=_retry(),
            )
            result = str(analyst(full_task))
            run_state().computed.append(f"TASK: {task[:300]}\nRESULT:\n{result}")
            return result
        except Exception as e:  # noqa: BLE001
            last_err = e
            _note_model_failure(e)
            logger.warning("analyst model failed, trying fallback: %s", e)
    return f"analysis failed: {last_err}"


def _uploaded_files() -> list[str]:
    ws = sandbox.current_workspace()
    return sorted(p.name for p in ws.iterdir() if p.is_file()) if ws.exists() else []


def build_supervisor() -> Agent:
    """The Orchestrator: delegates to research(), analyze() and draft_section(), can read PDFs.
    Build it AFTER set_workspace(): it is told which files the user uploaded, so it reads them
    instead of asking for the filename (gpt-oss won't explore on its own; Nova did)."""
    files = _uploaded_files()
    system = prompts.SUPERVISOR_PROMPT
    skills = tools.list_skills()
    if skills:  # progressive disclosure: one line each; the body loads via use_skill()
        system += ("\n\nSKILLS — proven procedures. When a task matches one, call use_skill(name) FIRST "
                   "and follow it:\n" + "\n".join(f"- {n}: {d}" for n, d in skills))
    if files:
        system += (
            "\n\nFiles the user uploaded to this project: " + ", ".join(files)
            + ". When the user refers to their file/notes/paper/data, call read_file(name) on the"
            " matching one (or analyze() for spreadsheets/images) instead of asking."
        )
    return Agent(
        model=models.supervisor_model(),
        system_prompt=system,
        callback_handler=None,
        tools=[research, analyze, draft_section, tools.fetch_pdf_text, tools.read_file, tools.verify_doi,
               tools.update_plan, tools.remember, tools.use_skill, tools.propose_change],
        hooks=[_limiter("orchestrator", ORCHESTRATOR_STEPS)],
        retry_strategy=_retry(),
    )
