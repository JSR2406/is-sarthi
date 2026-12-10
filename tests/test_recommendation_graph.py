"""Tests for the LangGraph recommendation control flow."""
from __future__ import annotations

from api.services import recommendation_graph, retrieval


def test_graph_returns_existing_no_results_contract(monkeypatch):
    monkeypatch.setattr(retrieval, "retrieve", lambda *args, **kwargs: [])
    recommendation_graph._compiled_graph = None

    result = recommendation_graph.recommend_with_graph("industrial cable")

    assert result["state"] == "no_results"
    assert result["recommendations"] == []
    assert result["query"] == "industrial cable"
    assert set(result["timing_ms"]) == {"retrieval", "total"}


def test_graph_routes_retrieval_result_into_enrichment(monkeypatch):
    class Candidate:
        is_number = "IS 1234"

    monkeypatch.setattr(retrieval, "retrieve", lambda *args, **kwargs: [Candidate()])
    monkeypatch.setattr(
        recommendation_graph.recommender,
        "_enrich",
        lambda candidate: {"confidence": 0.1},
    )
    monkeypatch.setattr(recommendation_graph.settings, "min_confidence", 0.35)
    recommendation_graph._compiled_graph = None

    result = recommendation_graph.recommend_with_graph("industrial cable")

    assert result["state"] == "low_confidence"
    assert result["recommendations"] == [{"confidence": 0.1}]
