# Messenger Inbox & LLM Sales Assistant

Backend для **единого инбокса** переписок (Telegram, VK, Max и др.) и **подсказок ответов менеджеру** через LLM API.  
Стек: Python 3.11, FastAPI, SQLite, httpx, pytest.

Подходит как референс для CRM с мессенджерами: карточка клиента, история диалога, очередь событий, асинхронная обработка, API подсказок перед автоответом.

## Возможности

- **Вебхуки** входящих сообщений с токеном и идемпотентностью по `external_id`
- **Очередь обработки** со статусами `pending → processing → done | skipped | failed`, reclaim зависших `processing`
- **Claim батчами** одним SQL (`UPDATE … RETURNING`), как в high-load event-driven сервисах
- **Воронка сделки** на диалоге: `new → qualified → offer → won | lost`
- **LLM-подсказки** — mock для демо или OpenAI-compatible API
- **Worker** — забирает очередь, пишет подсказку в БД, закрывает задачу
- **REST** для операторской панели: диалоги, история, ручной запрос подсказки

## Архитектура

```
Мессенджер ──POST /hooks/inbound──► FastAPI
                                      │
                    ┌─────────────────┼─────────────────┐
                    ▼                 ▼                 ▼
              conversations      messages        message_queue
                    │                 │                 │
                    └──────── transcript ────────► worker /api/suggest
                                                      │
                                                      ▼
                                                 suggestions
```

## Быстрый старт

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
export HOOK_TOKEN=dev-secret          # заголовок X-Hook-Token
.venv/bin/uvicorn inbox_demo.api:app --reload --port 8080
```

Во втором терминале — воркер очереди:

```bash
.venv/bin/python -m inbox_demo.worker --once
```

Пример вебхука:

```bash
curl -s -X POST http://127.0.0.1:8080/hooks/inbound-message \
  -H 'Content-Type: application/json' \
  -H 'X-Hook-Token: dev-secret' \
  -d '{
    "channel": "vk",
    "customer_id": "vk-100500",
    "external_id": "msg-1",
    "text": "Сколько стоит доставка в Казань?"
  }'
```

Подсказка для оператора:

```bash
curl -s http://127.0.0.1:8080/api/conversations/1/suggest-reply
```

Живой LLM (опционально): `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` — см. `.env.example`.

## API (основное)

| Метод | Путь | Назначение |
|-------|------|------------|
| GET | `/health` | Статус + счётчики очереди |
| POST | `/hooks/inbound-message` | Входящее сообщение (auth) |
| GET | `/api/conversations` | Список диалогов |
| GET | `/api/conversations/{id}/messages` | История |
| POST | `/api/conversations/{id}/suggest-reply` | Подсказка LLM |
| GET | `/api/queue` | Страница очереди |
| POST | `/api/queue/claim` | Забрать batch (auth) |
| POST | `/api/queue/{id}/status` | Смена статуса (auth) |

## Тесты

```bash
.venv/bin/python -m pytest -q
```

## Автор

Димитрий Толстиков — Python backend, интеграции, LLM в продакшен-контурах.

MIT License.