"""LangChain-backed, schema-validated LLM justifications.

The recommendation system—not the language model—selects standards. This
adapter gives the existing reasoning layer a LangChain provider abstraction
while preserving the project's deterministic fallback behavior.
"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field

from api.services import reasoning
from pipeline.config import settings

logger = logging.getLogger(__name__)


class Justification(BaseModel):
    """One grounded explanation for one retrieved standard."""

    is_number: str
    justification: str
    key_attributes: list[str] = Field(default_factory=list)


class JustificationResponse(BaseModel):
    """Structured LLM response; standard IDs are checked against retrieval."""

    sufficient: bool
    justifications: list[Justification] = Field(default_factory=list)
    caveat: Optional[str] = None


def _ollama_base_url(endpoint: str) -> str:
    """Convert the legacy Ollama /api/generate URL to its server base URL."""
    parsed = urlsplit(endpoint)
    path = parsed.path.removesuffix("/api/generate").rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _chat_model():
    """Create the configured LangChain chat model lazily.

    Lazy construction keeps importing API modules safe for offline/stub
    deployments and avoids initializing provider clients at process startup.
    """
    provider = settings.llm_provider.lower()
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        options = {"model": settings.llm_model, "temperature": 0.1, "max_tokens": 1200}
        if settings.llm_api_key:
            options["api_key"] = settings.llm_api_key
        return ChatAnthropic(**options)
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        options = {"model": settings.llm_model, "temperature": 0.1, "max_tokens": 1200}
        if settings.llm_api_key:
            options["api_key"] = settings.llm_api_key
        return ChatOpenAI(**options)
    if provider == "local":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            model=settings.llm_model,
            base_url=_ollama_base_url(settings.local_llm_url),
            temperature=0.1,
        )
    raise ValueError(f"Unsupported LangChain LLM provider: {settings.llm_provider}")


def generate_justifications(
    query: str, candidates: list[dict], language: str = "en"
) -> dict:
    """Generate and validate justifications for already-retrieved standards.

    The provider returns a Pydantic-validated structure. We then apply a second
    allow-list check to ensure it cannot add or substitute an IS number. Errors
    degrade to the existing deterministic template, never to an API failure.
    """
    if not candidates:
        return reasoning._stub(candidates, query)
    if settings.llm_provider.lower() == "stub":
        return reasoning._stub(candidates, query)

    try:
        from langchain_core.messages import HumanMessage, SystemMessage

        structured_model = _chat_model().with_structured_output(JustificationResponse)
        result = structured_model.invoke(
            [
                SystemMessage(content=reasoning.SYSTEM_PROMPT),
                HumanMessage(content=reasoning.build_user_prompt(query, candidates, language)),
            ]
        )
        if isinstance(result, JustificationResponse):
            parsed = result.model_dump()
        elif isinstance(result, dict):
            parsed = JustificationResponse.model_validate(result).model_dump()
        else:
            parsed = JustificationResponse.model_validate(result).model_dump()

        allowed = {candidate["is_number"] for candidate in candidates}
        parsed["justifications"] = [
            item for item in parsed["justifications"] if item["is_number"] in allowed
        ]
        if not parsed["justifications"]:
            logger.warning("LangChain response contained no retrieved standard IDs; using template")
            return reasoning._stub(candidates, query)
        return parsed
    except Exception:
        logger.exception("LangChain justification failed; using deterministic template")
        return reasoning._stub(candidates, query)
