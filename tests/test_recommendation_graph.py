"""Tests for the LangGraph recommendation control flow."""
from __future__ import annotations

import pytest

from api.services import recommendation_graph, retrieval


@pytest.fixture(autouse=True)
def reset_compiled_graph():
    recommendation_graph._compiled_graph = None
    yield
    recommendation_graph._compiled_graph = None


def test_graph_returns_existing_no_results_contract(monkeypatch):
    monkeypatch.setattr(retrieval, "retrieve", lambda *args, **kwargs: [])

    result = recommendation_graph.recommend_with_graph("industrial cable")

    assert result["state"] == "no_results"
    assert result["recommendations"] == []
    assert result["query"] == "industrial cable"
    assert set(result["timing_ms"]) == {"retrieval", "total"}


def test_graph_routes_low_confidence_without_calling_llm(monkeypatch):
    class Candidate:
        is_number = "IS 1234"

    monkeypatch.setattr(retrieval, "retrieve", lambda *args, **kwargs: [Candidate()])
    monkeypatch.setattr(
        recommendation_graph.recommender, "_enrich", lambda candidate: {"confidence": 0.1}
    )
    monkeypatch.setattr(recommendation_graph.settings, "min_confidence", 0.35)
    monkeypatch.setattr(
        recommendation_graph.langchain_reasoning,
        "generate_justifications",
        lambda *args: pytest.fail("LLM must not run for low-confidence matches"),
    )

    result = recommendation_graph.recommend_with_graph("industrial cable")

    assert result["state"] == "low_confidence"
    assert result["recommendations"] == [{"confidence": 0.1}]


def test_graph_runs_justification_and_preserves_response_contract(monkeypatch):
    class Candidate:
        is_number = "IS 1234"

    enriched = {
        "is_number": "IS 1234",
        "title": "Industrial cable",
        "year": 2024,
        "status": "current",
        "superseded_by": None,
        "division": "Electrical",
        "confidence": 0.9,
        "confidence_band": "High",
        "amendments": [],
        "scope": "Scope text",
        "source_url": "https://example.test/standard",
        "corpus_version": 1,
    }
    monkeypatch.setattr(retrieval, "retrieve", lambda *args, **kwargs: [Candidate()])
    monkeypatch.setattr(recommendation_graph.recommender, "_enrich", lambda candidate: enriched)
    monkeypatch.setattr(recommendation_graph.settings, "min_confidence", 0.35)
    monkeypatch.setattr(
        recommendation_graph.langchain_reasoning,
        "generate_justifications",
        lambda query, candidates, language: {
            "justifications": [{"is_number": "IS 1234", "justification": "Scope matches.", "key_attributes": ["cable"]}],
            "caveat": None,
        },
    )
    monkeypatch.setattr(recommendation_graph.recommender, "_latest_version", lambda record: "IS 1234:2024")
    monkeypatch.setattr(recommendation_graph.recommender, "_certification", lambda record: None)
    monkeypatch.setattr(
        recommendation_graph.recommender,
        "_allied",
        lambda is_number, query: {"by_role": {}, "total": 0},
    )

    result = recommendation_graph.recommend_with_graph("industrial cable")

    assert result["state"] == "ok"
    assert result["recommendations"][0]["is_number"] == "IS 1234"
    assert result["recommendations"][0]["justification"] == "Scope matches."
    assert result["recommendations"][0]["latest_version"] == "IS 1234:2024"
    assert set(result["timing_ms"]) == {"retrieval", "total"}
