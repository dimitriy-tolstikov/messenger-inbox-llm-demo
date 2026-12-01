from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from threading import Lock
from typing import Protocol

import httpx

from .config import llm_config

SYSTEM_PROMPT = (
    "Ты помощник менеджера интернет-магазина кастомных/именных часов. "
    "Каналы продаж — мессенджеры (VK, Max и др.). "
    "Предложи короткий вежливый ответ клиенту (1–3 предложения). "
    "Не выдумывай цены, сроки изготовления и доставки; "
    "при нехватке данных — задай один уточняющий вопрос."
)


@dataclass
class SuggestionResult:
    text: str
    provider: str


class SuggestionProvider(Protocol):
    def suggest(self, transcript: str, pipeline_stage: str = "new") -> SuggestionResult: ...


class RateLimiter:
    def __init__(self, max_per_minute: int) -> None:
        self._max = max(1, max_per_minute)
        self._hits: deque[float] = deque()
        self._lock = Lock()

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            while self._hits and now - self._hits[0] > 60.0:
                self._hits.popleft()
            if len(self._hits) >= self._max:
                sleep_for = 60.0 - (now - self._hits[0])
                if sleep_for > 0:
                    time.sleep(sleep_for)
            self._hits.append(time.monotonic())


class MockSuggestionProvider:
    def suggest(self, transcript: str, pipeline_stage: str = "new") -> SuggestionResult:
        last_line = transcript.strip().splitlines()[-1] if transcript.strip() else ""
        lower = last_line.lower()
        if "достав" in lower:
            hint = (
                "Добрый день! Уточню стоимость и срок доставки в ваш город "
                "и сразу вернусь с точными цифрами."
            )
        elif "гравир" in lower or "инициал" in lower:
            hint = (
                "Здравствуйте! Гравировку и инициалы можем сделать на ряде моделей — "
                "напишите желаемый текст и модель, подберу варианты."
            )
        elif "цена" in lower or "стоит" in lower:
            hint = (
                "Здравствуйте! Подскажите модель и желаемый вариант — "
                "соберу персональное предложение."
            )
        else:
            hint = (
                "Добрый день! Спасибо за сообщение — готов помочь с подбором, "
                "уточните, пожалуйста, что для вас важнее: срок или бюджет?"
            )
        if pipeline_stage == "offer":
            hint += " (этап: коммерческое предложение)"
        return SuggestionResult(text=hint, provider="mock")


class OpenAICompatibleProvider:
    def __init__(self, base_url: str, api_key: str, model: str, limiter: RateLimiter) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._limiter = limiter

    def suggest(self, transcript: str, pipeline_stage: str = "new") -> SuggestionResult:
        self._limiter.acquire()
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Этап воронки: {pipeline_stage}\n"
                        f"Диалог:\n{transcript}\n\nПредложи ответ менеджера:"
                    ),
                },
            ],
            "temperature": 0.35,
            "max_tokens": 320,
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
        return SuggestionResult(text=text, provider=f"openai:{self._model}")


def build_provider() -> SuggestionProvider:
    cfg = llm_config()
    limiter = RateLimiter(int(cfg["rpm"] or "30"))
    if cfg["api_key"]:
        return OpenAICompatibleProvider(cfg["base_url"], cfg["api_key"], cfg["model"], limiter)
    return MockSuggestionProvider()


def format_transcript(messages: list[dict]) -> str:
    lines: list[str] = []
    for m in messages:
        who = "Клиент" if m["direction"] == "inbound" else "Менеджер"
        lines.append(f"{who}: {m['text']}")
    return "\n".join(lines)