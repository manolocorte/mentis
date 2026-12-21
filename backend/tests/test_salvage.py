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
    assert _run(_DiesBeforeDraft()) == streaming.TOO_COMPLEX


if __name__ == "__main__":
    test_salvage()
    print("ok")
