# Единый инбокс + ИИ-подсказки менеджеру

Прототип **единого инбокса** продаж и **ИИ-подсказок ответа** для менеджеров. Контекст — переписки в **VK / Max** при объёме порядка **1000–2000 диалогов в день**.

Дорожная карта: сначала подсказки менеджеру → затем типовые автоответы → затем более полный ИИ-продавец. Этот репозиторий — **первый шаг** (инбокс, очередь, suggest-reply). По объёму близок к оплачиваемому прототипу на 1–2 дня.

Стек: **Python 3.11+** (Docker-образ — **3.12**), FastAPI, SQLite, httpx, pytest. Есть простой веб-UI оператора.

## Что это / чего нет

| Есть | Нет (намеренно) |
|------|-----------------|
| Вебхук входящих, диалоги, история | Реальные адаптеры API VK/Max |
| Очередь + worker + LLM-подсказки менеджеру | Полноценная CRM (оплаты, склад, роли) |
| Воронка на диалоге, метрики coverage/latency | Прод-нагрузка / multi-node |
| Mock LLM или OpenAI-compatible API | Автоответы без участия менеджера |

Честная граница: ядро инбокса и подсказок, не CRM и не прод-интеграции с мессенджерами.

## Возможности

- **Вебхуки** с токеном и идемпотентностью по `external_id`
- **Очередь** `pending → processing → done | skipped | failed`, reclaim зависших `processing`
- **Claim батчами** одним SQL (`UPDATE … RETURNING`)
- **Воронка**: `new → qualified → offer → won | lost`
- **LLM-подсказки** — mock или OpenAI-compatible API (кэш ~120 с)
- **Worker** пишет подсказку и закрывает задачу
- **Метрики** `/api/metrics` — coverage, очередь, latency подсказки
- **UI** на `/` — список диалогов и кнопка «Сгенерировать»

## Архитектура

```
Мессенджер ──POST /hooks/inbound-message──► FastAPI
                                              │
                    ┌─────────────────────────┼─────────────────────────┐
                    ▼                         ▼                         ▼
              conversations               messages                 message_queue
                    │                         │                         │
                    └──────── transcript ─────┴──────► worker / suggest-reply
                                                              │
                                                              ▼
                                                         suggestions
```

## Быстрый старт

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
export HOOK_TOKEN=dev-secret
.venv/bin/python -m inbox_demo.seed          # обезличенные диалоги (часы)
.venv/bin/uvicorn inbox_demo.api:app --reload --port 8080
```

UI: <http://127.0.0.1:8080/>

Воркер очереди (второй терминал):

```bash
.venv/bin/python -m inbox_demo.worker --once
# или цикл: .venv/bin/python -m inbox_demo.worker --interval 3
```

Docker Compose (seed → api + worker, общая SQLite на volume):

```bash
docker compose up --build
```

### Вебхук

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

### Подсказка

```bash
curl -s -X POST http://127.0.0.1:8080/api/conversations/1/suggest-reply
```

Пример ответа:

```json
{
  "conversation_id": 1,
  "suggestion_id": 3,
  "channel": "vk",
  "customer_id": "vk-anon-101",
  "pipeline_stage": "qualified",
  "suggestion": "Добрый день! Уточню стоимость и срок доставки…",
  "provider": "mock",
  "cached": false
}
```

Живой LLM: `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` — см. `.env.example`.

Операторский REST **без auth** (удобно для локального демо). Хуки и claim очереди защищены `X-Hook-Token`.

## API

| Метод | Путь | Назначение |
|-------|------|------------|
| GET | `/` | UI оператора |
| GET | `/health` | Статус + счётчики очереди |
| GET | `/api/metrics` | Coverage, pipeline, latency |
| POST | `/hooks/inbound-message` | Входящее (auth) |
| GET | `/api/conversations` | Список диалогов |
| GET | `/api/conversations/{id}` | Карточка |
| GET | `/api/conversations/{id}/messages` | История |
| POST | `/api/conversations/{id}/suggest-reply` | Подсказка LLM |
| PATCH | `/api/conversations/{id}/pipeline` | Смена этапа воронки |
| GET | `/api/queue` | Страница очереди |
| POST | `/api/queue/claim` | Забрать batch (auth) |
| POST | `/api/queue/{id}/status` | Смена статуса (auth) |

## Тесты

```bash
.venv/bin/python -m pytest -q
```

## Автор

Димитрий Толстиков — Python backend, интеграции, прототипы LLM в продуктовых контурах.

MIT License.
