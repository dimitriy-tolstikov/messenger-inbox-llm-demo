from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol

import httpx

SYSTEM_PROMPT = (
    "Ты помощник менеджера интернет-магазина. "
    "Предложи короткий вежливый ответ клиенту (1–3 предложения), без выдуманных цен и сроков. "
    "Если данных не хватает — задай уточняющий вопрос."
)


@dataclass
class SuggestionResult:
    text: str
    provider: str


class SuggestionProvider(Protocol):
    def suggest(self, transcript: str) -> SuggestionResult: ...


class MockSuggestionProvider:
    """Без внешнего API — для CI и локальной демонстрации."""

    def suggest(self, transcript: str) -> SuggestionResult:
        last_line = transcript.strip().splitlines()[-1] if transcript.strip() else ""
        hint = (
            "Спасибо за вопрос! Уточню детали по доставке и стоимости и вернусь с ответом в течение часа."
            if "достав" in last_line.lower()
            else "Здравствуйте! Подскажите, пожалуйста, модель/размер — подготовлю точное предложение."
        )
        return SuggestionResult(text=hint, provider="mock")


class OpenAICompatibleProvider:
    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model

    def suggest(self, transcript: str) -> SuggestionResult:
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"Диалог с клиентом:\n{transcript}\n\nПредложи ответ менеджера:",
                },
            ],
            "temperature": 0.4,
            "max_tokens": 300,
        }
        with httpx.Client(timeout=60.0) as client:
            r = client.post(
                f"{self._base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=payload,
            )
            r.raise_for_status()
            data = r.json()
        text = data["choices"][0]["message"]["content"].strip()
        return SuggestionResult(text=text, provider=f"openai-compatible:{self._model}")


def build_provider() -> SuggestionProvider:
    key = os.environ.get("LLM_API_KEY", "").strip()
    base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").strip()
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini").strip()
    if key:
        return OpenAICompatibleProvider(base, key, model)
    return MockSuggestionProvider()


def format_transcript(messages: list[dict]) -> str:
    lines: list[str] = []
    for m in messages:
        who = "Клиент" if m["direction"] == "inbound" else "Менеджер"
        lines.append(f"{who}: {m['text']}")
    return "\n".join(lines)