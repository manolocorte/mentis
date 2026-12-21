"""Model factory — one helper per cost tier, plus a direct single-call helper (with model
fallback) used by the Validator. Backed by Bedrock, or by any OpenAI-compatible API
(Scaleway) when LLM_PROVIDER=openai.
"""
from __future__ import annotations

import boto3
from strands.models import Model
from strands.models.bedrock import BedrockModel

from .config import get_settings

_client = None
_oa_client = None


def _runtime():
    global _client
    if _client is None:
        _client = boto3.client("bedrock-runtime", region_name=get_settings().aws_region)
    return _client


def _openai():
    global _oa_client
    if _oa_client is None:
        import openai

        s = get_settings()
        _oa_client = openai.OpenAI(base_url=s.llm_base_url, api_key=s.llm_api_key)
    return _oa_client


def _call_once(system: str, prompt: str, model_id: str, max_tokens: int) -> str:
    if get_settings().llm_provider == "openai":
        r = _openai().chat.completions.create(
            model=model_id,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            max_tokens=max_tokens,
            temperature=0.0,
        )
        return r.choices[0].message.content or ""
    r = _runtime().converse(
        modelId=model_id,
        system=[{"text": system}],
        messages=[{"role": "user", "content": [{"text": prompt}]}],
        inferenceConfig={"maxTokens": max_tokens, "temperature": 0.0},
    )
    return r["output"]["message"]["content"][0]["text"]


def converse_text(system: str, prompt: str, model_ids: list[str], *, max_tokens: int = 600) -> str:
    """Single non-streaming call; tries each model in order (Claude → Nova fallback)."""
    last: Exception | None = None
    for mid in model_ids:
        try:
            return _call_once(system, prompt, mid, max_tokens)
        except Exception as e:  # noqa: BLE001
            last = e
    raise last if last else RuntimeError("no models configured")


def validator_models() -> list[str]:
    s = get_settings()
    return [s.model_verify, s.model_worker]  # Claude Haiku → Nova Lite fallback


def _model(model_id: str, *, temperature: float, max_tokens: int) -> Model:
    s = get_settings()
    if s.llm_provider == "openai":
        from strands.models.openai import OpenAIModel

        return OpenAIModel(
            client_args={"base_url": s.llm_base_url, "api_key": s.llm_api_key},
            model_id=model_id,
            params={"temperature": temperature, "max_tokens": max_tokens},
        )
    return BedrockModel(
        model_id=model_id,
        region_name=s.aws_region,
        temperature=temperature,
        max_tokens=max_tokens,
        streaming=True,
    )


def supervisor_model() -> Model:
    return _model(get_settings().model_supervisor, temperature=0.2, max_tokens=6000)  # gpt-oss reasons before it acts


def worker_model() -> Model:
    return _model(get_settings().model_worker, temperature=0.2, max_tokens=4000)  # room for gpt-oss reasoning


def draft_model() -> Model:
    return _model(get_settings().model_draft, temperature=0.3, max_tokens=8000)  # room for gpt-oss reasoning


def verify_model() -> Model:
    return _model(get_settings().model_verify, temperature=0.0, max_tokens=800)


def editor_model() -> Model:
    return _model(get_settings().model_draft, temperature=0.3, max_tokens=6000)  # Claude, full paper


def editor_fallback_model() -> Model:
    return _model(get_settings().model_supervisor, temperature=0.3, max_tokens=8000)  # fallback; gpt-oss spends part of it on reasoning
