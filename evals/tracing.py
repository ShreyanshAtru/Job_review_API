"""Optional Langfuse instrumentation with local JSON trace fallback.

Controlled by LANGFUSE_ENABLED=false (default). When Langfuse is disabled or
not installed, records the exact same trace/span hierarchy in local JSON dicts
without adding any dependency to requirements.txt.

Trace tree:
  match -> embed_jd -> retrieve -> skill_diff -> qwen_review -> judge
Tags:
  parser_version, chunking_version=v1_section, prompt_version
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import logging
import os
import time
from typing import Any
import uuid

from talent_api.services.resume_coach_service import SYSTEM_PROMPT as COACH_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

CHUNKING_VERSION = "v1_section"
_LANGFUSE_MISSING_WARNED = False


def compute_prompt_version(prefix: str = "coach_v1") -> str:
    digest = hashlib.sha256(COACH_SYSTEM_PROMPT.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}:{digest}"


def is_langfuse_enabled() -> bool:
    return os.getenv("LANGFUSE_ENABLED", "false").strip().casefold() in {"1", "true", "yes", "on"}


def _try_build_langfuse_client() -> Any | None:
    global _LANGFUSE_MISSING_WARNED
    if not is_langfuse_enabled():
        return None
    try:
        from langfuse import Langfuse  # type: ignore[import-not-found]
    except ImportError:
        if not _LANGFUSE_MISSING_WARNED:
            logger.warning(
                "LANGFUSE_ENABLED=true but 'langfuse' package is not installed; falling back to local JSON traces."
            )
            _LANGFUSE_MISSING_WARNED = True
        return None
    try:
        return Langfuse()
    except Exception as exc:
        logger.warning("Failed to initialize Langfuse client (%s); falling back to local JSON traces.", type(exc).__name__)
        return None


class EvalTracer:
    """Lightweight local JSON tracer with optional Langfuse mirroring."""

    def __init__(
        self,
        *,
        case_id: str,
        category: str,
        resume_id: str,
        parser_version: str,
        chunking_version: str = CHUNKING_VERSION,
        prompt_version: str | None = None,
        repeat_index: int = 0,
    ) -> None:
        self.trace_id = str(uuid.uuid4())
        self.started_at = datetime.now(timezone.utc).isoformat()
        self._start_mono = time.perf_counter()
        self.tags = {
            "parser_version": parser_version,
            "chunking_version": chunking_version,
            "prompt_version": prompt_version or compute_prompt_version(),
        }
        self.metadata = {
            "case_id": case_id,
            "category": category,
            "resume_id": resume_id,
            "repeat_index": repeat_index,
        }
        self.spans: list[dict[str, Any]] = []
        self._langfuse = _try_build_langfuse_client()
        self._lf_trace = None
        if self._langfuse is not None:
            try:
                self._lf_trace = self._langfuse.trace(
                    id=self.trace_id,
                    name="match",
                    metadata={**self.metadata, **self.tags},
                    tags=[
                        f"parser_version:{self.tags['parser_version']}",
                        f"chunking_version:{self.tags['chunking_version']}",
                        f"prompt_version:{self.tags['prompt_version']}",
                    ],
                )
            except Exception as exc:
                logger.warning("Langfuse trace creation failed: %s", type(exc).__name__)
                self._lf_trace = None

    def record_span(
        self,
        name: str,
        *,
        duration_ms: int,
        status: str = "ok",
        attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        span = {
            "name": name,
            "parent": "match",
            "status": status,
            "duration_ms": int(duration_ms),
            "attributes": attributes or {},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self.spans.append(span)
        if self._lf_trace is not None:
            try:
                lf_span = self._lf_trace.span(
                    name=name,
                    metadata={**(attributes or {}), **self.tags, "status": status},
                )
                lf_span.end()
            except Exception as exc:
                logger.warning("Langfuse span '%s' failed: %s", name, type(exc).__name__)
        return span

    def finish(self, *, status: str = "ok", summary: dict[str, Any] | None = None) -> dict[str, Any]:
        total_ms = int((time.perf_counter() - self._start_mono) * 1000)
        if self._langfuse is not None:
            try:
                if self._lf_trace is not None and summary:
                    self._lf_trace.update(output=summary)
                self._langfuse.flush()
            except Exception as exc:
                logger.warning("Langfuse flush failed: %s", type(exc).__name__)
        return {
            "trace_id": self.trace_id,
            "name": "match",
            "langfuse_active": self._lf_trace is not None,
            "langfuse_enabled_env": is_langfuse_enabled(),
            "started_at": self.started_at,
            "total_duration_ms": total_ms,
            "status": status,
            "tags": self.tags,
            "metadata": self.metadata,
            "spans": self.spans,
        }
