"""LLM provider 어댑터 (SPEC §9.3). 기본 provider=none — 추가 의존성 없이 동작.

SDK는 provider를 켤 때만 지연 import 한다(AGENTS §6: provider별 공식 SDK 1개 선택 설치).
HTTP 쓰기 호출을 이 저장소 코드에 두지 않기 위해 raw HTTP 대신 공식 SDK를 쓴다.
"""

from __future__ import annotations

from typing import Protocol

from hub.config import Settings

DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"


class LlmError(RuntimeError):
    pass


class LlmClient(Protocol):
    def complete(self, system: str, user: str) -> str: ...


class AnthropicLlm:
    def __init__(self, settings: Settings) -> None:
        try:
            import anthropic
        except ImportError as e:  # pragma: no cover - 선택 의존성
            raise LlmError("provider=anthropic 사용 시 `uv add anthropic` 필요") from e
        cfg = settings.llm
        self.model = cfg.model or DEFAULT_ANTHROPIC_MODEL
        self.client = anthropic.Anthropic(
            api_key=settings.token("hub_llm_api_key"),
            base_url=cfg.base_url or None,
            timeout=float(cfg.timeout_s),
        )

    def complete(self, system: str, user: str) -> str:
        # 현재 모델은 temperature를 받지 않는다(400) → 결정성은 effort=low + 고정 프롬프트 + 캐시로 확보.
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=16000,
            system=system,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": user}],
        )
        if resp.stop_reason == "refusal":
            raise LlmError("model refusal")
        return "".join(b.text for b in resp.content if b.type == "text")


class OpenAICompatLlm:
    """사내 게이트웨이(OpenAI 호환) 용."""

    def __init__(self, settings: Settings) -> None:
        try:
            import openai
        except ImportError as e:  # pragma: no cover - 선택 의존성
            raise LlmError("provider=openai-compatible 사용 시 `uv add openai` 필요") from e
        cfg = settings.llm
        if not cfg.model or not cfg.base_url:
            raise LlmError("openai-compatible은 llm.model과 llm.base_url이 필요")
        self.cfg = cfg
        self.client = openai.OpenAI(
            api_key=settings.token("hub_llm_api_key"), base_url=cfg.base_url, timeout=cfg.timeout_s
        )

    def complete(self, system: str, user: str) -> str:
        resp = self.client.chat.completions.create(
            model=self.cfg.model,
            temperature=self.cfg.temperature,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        )
        return resp.choices[0].message.content or ""


def make_llm(settings: Settings) -> LlmClient | None:
    if not settings.llm.active:
        return None
    if settings.llm.provider == "anthropic":
        return AnthropicLlm(settings)
    return OpenAICompatLlm(settings)
