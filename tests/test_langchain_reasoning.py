"""Tests for structured LangChain justification and its safe fallback."""
from __future__ import annotations

from api.services import langchain_reasoning


CANDIDATES = [
    {"is_number": "IS 1234", "title": "Cable", "scope": "Cable scope"},
    {"is_number": "IS 5678", "title": "Cable test", "scope": "Test scope"},
]


class _StructuredModel:
    def __init__(self, result):
        self.result = result

    def with_structured_output(self, schema):
        assert schema is langchain_reasoning.JustificationResponse
        return self

    def invoke(self, messages):
        assert len(messages) == 2
        return self.result


def test_stub_provider_uses_existing_deterministic_reasoning(monkeypatch):
    monkeypatch.setattr(langchain_reasoning.settings, "llm_provider", "stub")
    result = langchain_reasoning.generate_justifications("cable", CANDIDATES)

    assert len(result["justifications"]) == len(CANDIDATES)
    assert {item["is_number"] for item in result["justifications"]} == {
        "IS 1234", "IS 5678"
    }
    assert "template mode" in result["caveat"]


def test_langchain_filters_unknown_ids_and_fills_missing_retrieved_ids(monkeypatch):
    monkeypatch.setattr(langchain_reasoning.settings, "llm_provider", "openai")
    monkeypatch.setattr(
        langchain_reasoning,
        "_chat_model",
        lambda: _StructuredModel(
            {
                "sufficient": True,
                "justifications": [
                    {"is_number": "IS 1234", "justification": "Matches cable scope.", "key_attributes": ["cable"]},
                    {"is_number": "IS 9999", "justification": "Not retrieved.", "key_attributes": []},
                ],
                "caveat": None,
            }
        ),
    )

    result = langchain_reasoning.generate_justifications("cable", CANDIDATES)

    assert {item["is_number"] for item in result["justifications"]} == {
        "IS 1234", "IS 5678"
    }
    assert next(item for item in result["justifications"] if item["is_number"] == "IS 1234")["justification"] == "Matches cable scope."


def test_provider_error_degrades_to_deterministic_output(monkeypatch):
    monkeypatch.setattr(langchain_reasoning.settings, "llm_provider", "anthropic")
    monkeypatch.setattr(
        langchain_reasoning,
        "_chat_model",
        lambda: _StructuredModel(RuntimeError("provider unavailable")),
    )

    result = langchain_reasoning.generate_justifications("cable", CANDIDATES)

    assert len(result["justifications"]) == len(CANDIDATES)
    assert "template mode" in result["caveat"]


def test_ollama_endpoint_is_converted_to_base_url():
    assert langchain_reasoning._ollama_base_url("http://localhost:11434/api/generate") == "http://localhost:11434"
    assert langchain_reasoning._ollama_base_url("http://localhost:11434/custom") == "http://localhost:11434/custom"
