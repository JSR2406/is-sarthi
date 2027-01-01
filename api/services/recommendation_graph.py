"""LangGraph workflow for standards recommendations.

The graph makes the existing deterministic stages explicit and observable:
retrieve -> enrich -> confidence gate -> justify/assemble. The LLM only
explains candidates selected by the hybrid retrieval system; it never chooses
or adds standards.
"""
from __future__ import annotations

import time
from typing import Any, Optional, TypedDict

from api.services import langchain_reasoning, recommender, retrieval
from pipeline.config import settings


class RecommendationState(TypedDict, total=False):
    query: str
    top_k: Optional[int]
    include_withdrawn: bool
    started_at: float
    language: str
    candidates: list[Any]
    enriched: list[dict]
    retrieval_ms: int
    state: str
    result: dict
    reasoning_output: dict


def _retrieve(state: RecommendationState) -> dict:
    started = state.get("started_at", time.perf_counter())
    language = recommender._detect_language(state["query"])
    candidates = retrieval.retrieve(
        state["query"],
        top_k=state.get("top_k"),
        include_withdrawn=state.get("include_withdrawn", False),
    )
    return {
        "language": language,
        "candidates": candidates,
        "retrieval_ms": int((time.perf_counter() - started) * 1000),
        "state": "no_results" if not candidates else "retrieved",
    }


def _enrich(state: RecommendationState) -> dict:
    enriched = [recommender._enrich(candidate) for candidate in state["candidates"]]
    if enriched[0]["confidence"] < settings.min_confidence:
        return {"enriched": enriched, "state": "low_confidence"}
    return {"enriched": enriched, "state": "ready"}


def _route_after_retrieval(state: RecommendationState) -> str:
    return "finish" if state.get("state") == "no_results" else "enrich"


def _route_after_enrichment(state: RecommendationState) -> str:
    return "finish" if state.get("state") == "low_confidence" else "justify"


def _justify(state: RecommendationState) -> dict:
    return {
        "reasoning_output": langchain_reasoning.generate_justifications(
            state["query"], state["enriched"], state["language"]
        )
    }


def _finish(state: RecommendationState) -> dict:
    started = state.get("started_at", time.perf_counter())
    retrieval_ms = state.get("retrieval_ms", 0)
    status = state.get("state")

    if status == "no_results":
        return {
            "result": {
                "query": state["query"],
                "language": state.get("language", "en"),
                "state": "no_results",
                "message": "No standards in the current corpus matched this specification.",
                "recommendations": [],
                "timing_ms": {"retrieval": retrieval_ms, "total": retrieval_ms},
            }
        }

    enriched = state["enriched"]
    if status == "low_confidence":
        return {
            "result": {
                "query": state["query"],
                "language": state["language"],
                "state": "low_confidence",
                "message": (
                    "No confident match. Consider adding technical detail such as "
                    "material, rating, dimensions or intended application."
                ),
                "recommendations": [
                    {key: value for key, value in item.items() if not key.startswith("_")}
                    for item in enriched[:3]
                ],
                "timing_ms": {
                    "retrieval": retrieval_ms,
                    "total": int((time.perf_counter() - started) * 1000),
                },
            }
        }

    reasoning_output = state.get("reasoning_output", {})
    if reasoning_output.get("sufficient") is False:
        return {"result": {"query": state["query"], "language": state["language"],
                           "state": "low_confidence", "recommendations": [],
                           "message": "Evidence insufficient; verify specification and source."}}
    justification_map = {
        item["is_number"]: item for item in reasoning_output.get("justifications", [])
    }
    recommendations = []
    for record in enriched:
        justification = justification_map.get(record["is_number"], {})
        recommendations.append(
            {
                "is_number": record["is_number"],
                "title": record["title"],
                "year": record["year"],
                "status": record["status"],
                "superseded_by": record["superseded_by"],
                "division": record["division"],
                "confidence": record["confidence"],
                "confidence_band": record["confidence_band"],
                "justification": justification.get("justification"),
                "key_attributes": justification.get("key_attributes", []),
                "amendments": record["amendments"],
                "latest_version": recommender._latest_version(record),
                "certification": recommender._certification(record),
                "allied_standards": recommender._allied(record["is_number"], state["query"]),
                "scope_excerpt": (record["scope"] or "")[:400],
                "source_url": record["source_url"],
                "corpus_version": record["corpus_version"],
            }
        )

    return {
        "result": {
            "query": state["query"],
            "language": state["language"],
            "state": "ok",
            "recommendations": recommendations,
            "caveat": reasoning_output.get("caveat"),
            "timing_ms": {
                "retrieval": retrieval_ms,
                "total": int((time.perf_counter() - started) * 1000),
            },
        }
    }


def build_recommendation_graph():
    """Compile the workflow on demand so imports remain light for CLI tools."""
    from langgraph.graph import END, START, StateGraph

    graph = StateGraph(RecommendationState)
    graph.add_node("retrieve", _retrieve)
    graph.add_node("enrich", _enrich)
    graph.add_node("justify", _justify)
    graph.add_node("finish", _finish)
    graph.add_edge(START, "retrieve")
    graph.add_conditional_edges(
        "retrieve", _route_after_retrieval, {"enrich": "enrich", "finish": "finish"}
    )
    graph.add_conditional_edges(
        "enrich", _route_after_enrichment, {"justify": "justify", "finish": "finish"}
    )
    graph.add_edge("justify", "finish")
    graph.add_edge("finish", END)
    return graph.compile()


_compiled_graph = None


def recommend_with_graph(
    query: str, top_k: Optional[int] = None, include_withdrawn: bool = False
) -> dict:
    """Run the compiled recommendation graph and return the established API shape."""
    global _compiled_graph
    if _compiled_graph is None:
        _compiled_graph = build_recommendation_graph()
    state = _compiled_graph.invoke(
        {
            "query": query,
            "top_k": top_k,
            "include_withdrawn": include_withdrawn,
            "started_at": time.perf_counter(),
        }
    )
    return state["result"]
