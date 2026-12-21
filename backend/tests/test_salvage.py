"""Offline: a run that dies AFTER the Writer drafted returns the draft, not "too complex".

Run from backend/:  python -m tests.test_salvage
"""
import asyncio

from app import sources, streaming


class _DiesAfterDraft:
    async def stream_async(self, _prompt):
        sources.current().last_draft = "Terraria sold over 58 million copies [1]."
        raise RuntimeError("step limit reached (orchestrator: 5 model calls)")
        yield  # pragma: no cover — makes this an async generator


class _DiesBeforeDraft:
    async def stream_async(self, _prompt):
        raise RuntimeError("step limit reached")
        yield  # pragma: no cover


def _run(agent) -> str:
    async def go():
        sink: dict = {}
        async for _ in streaming.run_agent_sse(agent, "q", sink):
            pass
        return sink["text"]

    return asyncio.run(go())


def test_salvage():
    streaming.finalize_with_references = lambda t: (t + "\n\n## References", [])  # no network
    assert _run(_DiesAfterDraft()).startswith("Terraria sold over 58 million")
    assert "ran out of steps" in _run(_DiesBeforeDraft())  # named reason, not the generic one


if __name__ == "__main__":
    test_salvage()
    print("ok")


def test_draft_section_records_draft():
    """The real draft_section stores its output for salvage (it once crashed on a name clash)."""
    from app import agents

    class _FakeAgent:
        def __init__(self, **_):
            pass

        def __call__(self, _msg):
            return "draft text [1]"

    agents.Agent, agents._draft_models = _FakeAgent, lambda: [lambda: None]
    sources.reset_run()
    fn = getattr(agents.draft_section, "_tool_func", agents.draft_section)
    assert fn("req", "[1] src") == "draft text [1]"
    assert sources.current().last_draft == "draft text [1]"


if __name__ == "__main__":
    test_draft_section_records_draft()
    print("ok")


def test_research_keeps_sources_at_cap():
    """A Researcher that hits its step cap returns what it fetched, with the figure sentences."""
    from app import agents
    from app.sources import Source

    class _CappedAgent:
        def __init__(self, **_):
            pass

        def __call__(self, _msg):
            sources.current().add(Source(title="Stardew Valley (Wikipedia)", authors="", year="n.d.",
                                         venue="", doi="", url="https://w/Stardew",
                                         text="A farming game. It has sold over 41 million copies. Fun."))
            raise RuntimeError("step limit reached (researcher: 8 model calls)")

    agents.Agent = _CappedAgent
    sources.reset_run()
    fn = getattr(agents.research, "_tool_func", agents.research)
    out = fn("indie sales")
    assert "[1] Stardew Valley (Wikipedia) https://w/Stardew" in out and "41 million copies" in out, out
    assert "farming game" not in out  # only the figure-bearing sentence


if __name__ == "__main__":
    test_research_keeps_sources_at_cap()
    print("ok")


def test_writer_gets_full_text():
    """Papers/pages read this run reach the Writer even if the orchestrator pastes only a stub."""
    from app import agents
    from app.sources import Source

    got = {}

    class _Spy:
        def __init__(self, **_):
            pass

        def __call__(self, msg):
            got["msg"] = msg
            return "ok [1]"

    agents.Agent, agents._draft_models = _Spy, lambda: [lambda: None]
    sources.reset_run()
    sources.current().add(Source(title="LNMO review", authors="", year="2017", venue="", doi="10.1/x",
                                 text="Intro. ... capacity retention of 96.5% after 500 cycles ..."))
    fn = getattr(agents.draft_section, "_tool_func", agents.draft_section)
    fn("summarize", "[1] LNMO review (abstract only)")
    assert "96.5% after 500 cycles" in got["msg"] and "--- [1] LNMO review ---" in got["msg"]


def test_window():
    from app.tools import _window

    t = "abcdefghij"
    assert _window(t, 0, 4).startswith("abcd") and "offset=4" in _window(t, 0, 4)
    assert _window(t, 8, 4) == "ij"


if __name__ == "__main__":
    test_writer_gets_full_text()
    test_window()
    print("ok")


def test_writer_revises_unsupported_figures():
    """Verification loop: a draft citing a figure not in the source gets one revision pass."""
    from app import agents
    from app.sources import Source

    calls = []

    class _Writer:
        def __init__(self, **_):
            pass

        def __call__(self, msg):
            calls.append(msg)
            return "Loss fell to 25.5 % [1]." if len(calls) == 1 else "Retention was 74.5 % [1]."

    agents.Agent, agents._draft_models = _Writer, lambda: [lambda: None]
    sources.reset_run()
    sources.current().add(Source(title="p", authors="", year="", venue="", doi="10.1/p",
                                 text="74.5 % retention after 140 cycles"))
    fn = getattr(agents.draft_section, "_tool_func", agents.draft_section)
    out = fn("summarize", "[1] p")
    assert len(calls) == 2 and "CHECK FAILED" in calls[1] and "25.5 %" in calls[1], calls
    assert out == "Retention was 74.5 % [1]." and sources.current().last_draft == out
    calls.clear()  # a clean draft is not revised
    sources.current().last_draft = ""
    _Writer.__call__ = lambda self, msg: calls.append(msg) or "Retention was 74.5 % [1]."
    fn("summarize", "[1] p")
    assert len(calls) == 1


if __name__ == "__main__":
    test_writer_revises_unsupported_figures()
    print("ok")


def test_plan_streams():
    """update_plan's checklist reaches the UI as a 'plan' SSE event."""
    from app import tools

    up = getattr(tools.update_plan, "_tool_func", tools.update_plan)

    class _Planner:
        async def stream_async(self, _prompt):
            yield {"data": "Working"}
            up([{"step": "Search", "status": "done"}, {"step": "Draft", "status": "bogus"}, "Review"])
            yield {"data": " on it."}

    async def go():
        return [f async for f in streaming.run_agent_sse(_Planner(), "q", {})]

    streaming.finalize_with_references = lambda t: (t, [])
    frames = asyncio.run(go())
    plan = [f for f in frames if f.startswith("event: plan")]
    assert len(plan) == 1 and '"status": "done"' in plan[0] and '"step": "Review", "status": "pending"' in plan[0], plan
    assert '"step": "Draft", "status": "pending"' in plan[0]  # unknown status normalised


if __name__ == "__main__":
    test_plan_streams()
    print("ok")


def test_failure_reasons():
    m = streaming.failure_message
    assert "ran out of steps" in m("step limit reached (orchestrator: 8 model calls)")
    assert "spending limit" in m("Error code: 423 - Model Locked")
    assert "rate-limiting" in m("ThrottlingException: Too many tokens per day")
    assert "length limit" in m("Model stopped generating due to maximum token limit.")
    assert m("something odd") == streaming.TOO_COMPLEX


if __name__ == "__main__":
    test_failure_reasons()
    print("ok")


def test_writer_gets_computed_results():
    from app import agents

    got = {}

    class _Spy:
        def __init__(self, **_):
            pass

        def __call__(self, msg):
            got["msg"] = msg
            return "COP is 0.76 (computed)."

    agents.Agent, agents._draft_models = _Spy, lambda: [lambda: None]
    sources.reset_run()
    sources.current().computed.append("TASK: COP\nRESULT:\nCOP = 0.76, Q_gen = 13.2 kW")
    fn = getattr(agents.draft_section, "_tool_func", agents.draft_section)
    fn("report the COP", "(none)")
    assert "COMPUTED BY THE ANALYST" in got["msg"] and "COP = 0.76" in got["msg"]


if __name__ == "__main__":
    test_writer_gets_computed_results()
    print("ok")
