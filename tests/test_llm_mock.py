"""MockSuggestionProvider branches and OpenAICompatibleProvider with mocked httpx."""
from unittest.mock import MagicMock, patch

from inbox_demo.llm import (
    MockSuggestionProvider,
    OpenAICompatibleProvider,
    RateLimiter,
    SuggestionResult,
    build_provider,
    format_transcript,
)


def _provider() -> MockSuggestionProvider:
    return MockSuggestionProvider()


def test_mock_delivery_branch():
    r = _provider().suggest("Клиент: Доставка в Казань?")
    assert "достав" in r.text.lower()
    assert r.provider == "mock"


def test_mock_engraving_branch():
    r = _provider().suggest("Клиент: Есть гравировка имени?")
    assert "гравир" in r.text.lower() or "инициал" in r.text.lower()


def test_mock_initials_branch():
    r = _provider().suggest("Клиент: Можно с инициалами?")
    assert "гравир" in r.text.lower() or "инициал" in r.text.lower()


def test_mock_price_branch():
    r = _provider().suggest("Клиент: Сколько стоит эта модель?")
    assert "предложен" in r.text.lower() or "модель" in r.text.lower()


def test_mock_price_cena_keyword():
    r = _provider().suggest("Клиент: Какая цена?")
    assert r.provider == "mock"
    assert len(r.text) > 10


def test_mock_default_branch():
    r = _provider().suggest("Клиент: Привет!")
    assert "срок" in r.text.lower() or "бюджет" in r.text.lower() or "подбор" in r.text.lower()


def test_mock_offer_stage_suffix():
    r = _provider().suggest("Клиент: Привет!", pipeline_stage="offer")
    assert "коммерческое предложение" in r.text.lower()
    plain = _provider().suggest("Клиент: Привет!", pipeline_stage="new")
    assert "коммерческое предложение" not in plain.text.lower()


def test_format_transcript():
    text = format_transcript(
        [
            {"direction": "inbound", "text": "Вопрос"},
            {"direction": "outbound", "text": "Ответ"},
        ]
    )
    assert "Клиент: Вопрос" in text
    assert "Менеджер: Ответ" in text


def test_build_provider_mock_without_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    p = build_provider()
    assert isinstance(p, MockSuggestionProvider)


def test_build_provider_openai_with_key(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("LLM_MODEL", "demo-model")
    p = build_provider()
    assert isinstance(p, OpenAICompatibleProvider)


def test_openai_compatible_provider_mocked_httpx():
    limiter = RateLimiter(60)
    provider = OpenAICompatibleProvider(
        "https://example.test/v1", "sk-test", "demo-model", limiter
    )
    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()
    fake_response.json.return_value = {
        "choices": [{"message": {"content": "  Подсказка от API  "}}]
    }
    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.__exit__.return_value = None
    fake_client.post.return_value = fake_response

    with patch("inbox_demo.llm.httpx.Client", return_value=fake_client):
        result = provider.suggest("Клиент: Привет", pipeline_stage="qualified")

    assert isinstance(result, SuggestionResult)
    assert result.text == "Подсказка от API"
    assert result.provider == "openai:demo-model"
    fake_client.post.assert_called_once()
    args, kwargs = fake_client.post.call_args
    assert args[0].endswith("/chat/completions")
    assert kwargs["headers"]["Authorization"] == "Bearer sk-test"
