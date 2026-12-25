"""Small async client for Jina's document embedding endpoint."""

import httpx

from talent_api.core.config import Settings
from talent_api.services.document_parser import ResumeChunk


class JinaEmbeddingClient:
    def __init__(self, settings: Settings) -> None:
        if not settings.jina_api_key:
            raise RuntimeError("Jina API key is not configured.")
        self._api_key = settings.jina_api_key
        self._model = settings.jina_embedding_model
        self._dimensions = settings.jina_embedding_dimensions

    async def embed_passages(self, chunks: list[ResumeChunk]) -> list[list[float]]:
        if not chunks:
            return []
        return await self._embed([chunk.text for chunk in chunks], task="retrieval.passage")

    async def embed_query(self, query: str) -> list[float]:
        vectors = await self._embed([query], task="retrieval.query")
        return vectors[0]

    async def _embed(self, inputs: list[str], task: str) -> list[list[float]]:
        payload = {
            "model": self._model,
            "task": task,
            "dimensions": self._dimensions,
            "input": inputs,
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0)) as client:
            try:
                response = await client.post(
                    "https://api.jina.ai/v1/embeddings",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=payload,
                )
            except httpx.HTTPError as exc:
                raise RuntimeError("Jina embeddings service is unavailable.") from exc
        if response.is_error:
            raise RuntimeError(f"Jina embeddings request failed ({response.status_code}).")
        items = response.json().get("data", [])
        items.sort(key=lambda item: item.get("index", 0))
        vectors = [item["embedding"] for item in items]
        if len(vectors) != len(inputs) or any(len(vector) != self._dimensions for vector in vectors):
            raise RuntimeError("Jina returned an unexpected embedding count or dimension.")
        return vectors
