# Messenger inbox + LLM reply suggestions (demo)

Упрощённый **публичный срез** идей из личного event-driven ассистента (приватный репозиторий):
единый инбокс входящих сообщений, очередь обработки, HTTP-хуки, подсказки ответов через LLM API.

Собран под демонстрацию навыков для CRM/продаж в мессенджерах: карточка диалога, воронка статусов, прототип «подсказки менеджеру».

**Не входит:** персональные данные, промпты, `workspace/`, конфиги продакшена, интеграции с hh/почтой/VacancyMonitor.

## Стек

- Python 3.11+
- SQLite (очередь и история диалогов)
- FastAPI (вебхуки + REST для операторского UI)
- httpx (вызов LLM API; в демо — mock-провайдер)
- pytest

## Быстрый старт

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env   # опционально: OPENAI_API_KEY для живых подсказок
.venv/bin/uvicorn inbox_demo.api:app --reload --port 8080
```

```bash
# входящее сообщение (как вебхук мессенджера)
curl -s -X POST http://127.0.0.1:8080/hooks/inbound-message \
  -H 'Content-Type: application/json' \
  -H 'X-Demo-Token: dev-token-change-me' \
  -d '{"channel":"telegram","customer_id":"c-42","text":"Сколько стоит доставка в Казань?"}'

# подсказка ответа менеджеру
curl -s -X POST http://127.0.0.1:8080/api/suggest-reply \
  -H 'Content-Type: application/json' \
  -d '{"conversation_id":1}'
```

Тесты: `.venv/bin/python -m pytest -q`

## Архитектура (кратко)

| Модуль | Роль |
|--------|------|
| `conversation_queue.py` | Очередь `pending → processing → done` (паттерн из production hook-очереди) |
| `api.py` | Авторизованные хуки + API подсказок |
| `llm.py` | Интерфейс провайдера, mock и OpenAI-compatible реализация |
| `store.py` | Диалоги, сообщения, SQLite |

## Лицензия

MIT — можно смотреть и цитировать в откликах; не использовать как готовый прод без доработки.