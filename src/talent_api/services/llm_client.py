"""Small async client for OpenAI-compatible chat endpoints (Puter, FreeLLMAPI, etc.)."""

import logging
import time

import httpx

from talent_api.core.config import Settings

logger = logging.getLogger(__name__)


class LLMClientError(RuntimeError):
    pass


class OpenAICompatibleLLMClient:
    def __init__(self, settings: Settings) -> None:
        if not settings.llm_api_key:
            raise LLMClientError("LLM API token is not configured.")
        self._api_key = settings.llm_api_key
        self._base_url = settings.llm_base_url.rstrip("/")
        self._model = settings.llm_model
        self._timeout = settings.llm_timeout_seconds

    @property
    def model(self) -> str:
        return self._model

    async def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        payload = {
            "model": self._model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        url = f"{self._base_url}/chat/completions"
        started = time.perf_counter()
        logger.info("LLM request start | url=%s model=%s prompt_chars=%d", url, self._model, len(user_prompt))
        async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout, connect=10.0)) as client:
            try:
                response = await client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            except httpx.HTTPError as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                logger.warning(
                    "LLM request failed | model=%s duration_ms=%d error=%s",
                    self._model,
                    duration_ms,
                    type(exc).__name__,
                )
                raise LLMClientError("LLM service is unavailable.") from exc
        duration_ms = int((time.perf_counter() - started) * 1000)
        if response.is_error:
            logger.warning(
                "LLM request failed | model=%s status=%d duration_ms=%d",
                self._model,
                response.status_code,
                duration_ms,
            )
            raise LLMClientError(f"LLM request failed ({response.status_code}).")
        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            logger.warning(
                "LLM response parse failed | model=%s status=%d duration_ms=%d error=%s",
                self._model,
                response.status_code,
                duration_ms,
                type(exc).__name__,
            )
            raise LLMClientError("LLM returned an unexpected response shape.") from exc
        if isinstance(content, list):
            parts = [
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") in {"text", None}
            ]
            content = "".join(parts)
        if not isinstance(content, str) or not content.strip():
            logger.warning(
                "LLM response empty | model=%s status=%d duration_ms=%d",
                self._model,
                response.status_code,
                duration_ms,
            )
            raise LLMClientError("LLM returned an empty response.")
        cleaned = content.strip()
        logger.info(
            "LLM request ok | model=%s status=%d duration_ms=%d response_chars=%d",
            self._model,
            response.status_code,
            duration_ms,
            len(cleaned),
        )
        return cleaned
