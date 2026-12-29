"""Swappable LLM client (official google-genai SDK by default, mockable in tests)."""

from __future__ import annotations

import json
import re
from typing import Protocol, Type, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMClientProtocol(Protocol):
    def generate_structured(self, system_prompt: str, user_payload: str, schema: Type[T]) -> T: ...


def _strip_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


class GeminiLLMClient:
    def __init__(self, api_key: str, model_name: str) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required in .env for live LLM calls.")
        from google import genai
        from google.genai import types

        self._client = genai.Client(api_key=api_key)
        self._types = types
        self.model_name = model_name

    def generate_structured(self, system_prompt: str, user_payload: str, schema: Type[T]) -> T:
        resp = self._client.models.generate_content(
            model=self.model_name,
            contents=user_payload,
            config=self._types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.0,
                response_mime_type="application/json",
                response_schema=schema,
            ),
        )
        raw = _strip_fences(resp.text or "")
        return schema.model_validate(json.loads(raw))
