"""Offline check of the LLM_PROVIDER switch (no network, no tokens).

Run from backend/:  python -m tests.test_llm_provider
"""
from types import SimpleNamespace

from strands.models.bedrock import BedrockModel
from strands.models.openai import OpenAIModel

from app import models
from app.config import get_settings


def test_switch():
    s = get_settings()
    s.llm_provider, s.llm_api_key, s.model_supervisor = "openai", "k", "gpt-oss-120b"
    m = models.supervisor_model()
    assert isinstance(m, OpenAIModel)
    assert m.get_config()["model_id"] == "gpt-oss-120b"
    assert m.client_args["base_url"] == "https://api.scaleway.ai/v1"

    # converse_text: first model fails, falls back to the second; uses the OpenAI client.
    calls = []

    def create(model, **_):
        calls.append(model)
        if model == "bad":
            raise RuntimeError("boom")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    models._oa_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    assert models.converse_text("sys", "hi", ["bad", "good"]) == "ok"
    assert calls == ["bad", "good"]

    s.llm_provider = "bedrock"
    assert isinstance(models.supervisor_model(), BedrockModel)

    # research() is capped per answer: past the cap it returns a stop note without calling a model.
    from app import agents, sources
    run = sources.reset_run()
    run.research_calls = agents.MAX_RESEARCH_CALLS
    research = getattr(agents.research, "_tool_func", agents.research)
    assert "do NOT call research() again" in research("anything")


if __name__ == "__main__":
    test_switch()
    print("ok")
