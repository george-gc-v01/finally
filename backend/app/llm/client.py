"""LiteLLM → OpenRouter (Cerebras) client, per .claude/skills/cerebras/SKILL.md.

``complete(messages)`` returns a parsed ``LLMResponse`` or raises ``LLMError``
with a friendly, user-facing message. It uses LiteLLM's async API so inference
never blocks the event loop; callers must not hold the coordinator lock.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from pydantic import ValidationError

from app.llm.schema import LLMResponse

logger = logging.getLogger(__name__)

MODEL = "openrouter/openai/gpt-oss-120b"
EXTRA_BODY = {"provider": {"order": ["cerebras"]}}
TIMEOUT_SECONDS = 30.0

MSG_NO_KEY = (
    "The AI assistant isn't configured yet (OPENROUTER_API_KEY is missing). "
    "Add it to .env and restart FinAlly."
)
MSG_UNREACHABLE = "Sorry, I couldn't reach the AI service. Please try again."
MSG_BAD_OUTPUT = "Sorry, the AI service sent a response I couldn't understand. Please try again."


class LLMError(Exception):
    """Inference failed; ``user_message`` is safe to show to the user."""

    def __init__(self, user_message: str, detail: str = "") -> None:
        super().__init__(detail or user_message)
        self.user_message = user_message


def is_mock_mode() -> bool:
    return os.environ.get("LLM_MOCK", "").strip().lower() in ("1", "true", "yes", "on")


async def _acompletion(**kwargs: Any) -> Any:
    # Imported lazily: litellm is slow to import and unit tests patch this function.
    from litellm import acompletion

    return await acompletion(**kwargs)


async def complete(messages: list[dict[str, str]]) -> LLMResponse:
    if not os.environ.get("OPENROUTER_API_KEY", "").strip():
        raise LLMError(MSG_NO_KEY, "OPENROUTER_API_KEY not set")

    try:
        response = await asyncio.wait_for(
            _acompletion(
                model=MODEL,
                messages=messages,
                response_format=LLMResponse,
                reasoning_effort="low",
                # This LiteLLM version does not list reasoning_effort for OpenRouter
                # gpt-oss; allow it explicitly so it is forwarded as the skill requires.
                allowed_openai_params=["reasoning_effort"],
                extra_body=EXTRA_BODY,
                timeout=TIMEOUT_SECONDS,
            ),
            timeout=TIMEOUT_SECONDS + 5,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # timeouts, network, auth, provider errors
        logger.warning("LLM call failed: %s: %s", type(exc).__name__, exc)
        raise LLMError(MSG_UNREACHABLE, repr(exc)) from exc

    try:
        content = response.choices[0].message.content
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        logger.warning("LLM response had no content: %r", response)
        raise LLMError(MSG_BAD_OUTPUT, "no content") from exc
    if not content:
        raise LLMError(MSG_BAD_OUTPUT, "empty content")

    try:
        return LLMResponse.model_validate_json(content)
    except ValidationError as exc:
        logger.warning("LLM output failed schema validation: %s", exc)
        raise LLMError(MSG_BAD_OUTPUT, str(exc)) from exc
