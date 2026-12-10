# LangChain + LangGraph integration

The API recommendation endpoint runs a LangGraph workflow:

1. `retrieve` calls the existing hybrid dense/BM25 retrieval and reranking service.
2. `enrich` attaches system-of-record data and applies the configured confidence gate.
3. Low-confidence and empty results exit without asking a model to justify them.
4. `justify` uses LangChain to call the configured chat provider with a Pydantic structured-output schema.
5. `finish` assembles the existing response shape and expands allied-standard graph references.

The LLM is explanatory only: it cannot select a standard. The structured response is validated, every emitted IS identifier is allow-listed against retrieval, and missing explanations are supplied using the deterministic template. Provider and schema failures degrade to the deterministic template rather than failing recommendation requests.

## Configure a provider

Install dependencies with `pip install -r requirements.txt` (or `pip install -r api/requirements.txt` for an API-only deployment). Configure the existing `IS_LLM_PROVIDER`, `IS_LLM_MODEL`, and `IS_LLM_API_KEY` settings:

```dotenv
# Offline deterministic mode; no provider credentials required
IS_LLM_PROVIDER=stub

# Or choose anthropic, openai, or local (Ollama-compatible)
IS_LLM_PROVIDER=anthropic
IS_LLM_MODEL=claude-sonnet-4-6
IS_LLM_API_KEY=...
```

For local Ollama, set `IS_LLM_PROVIDER=local`, `IS_LLM_MODEL` to an installed model, and `IS_LOCAL_LLM_URL` to the Ollama generate endpoint (default `http://localhost:11434/api/generate`). Tender text may be sensitive; use local mode where policy requires data to stay within the deployment boundary.

The graph is compiled lazily on the first recommendation call and keeps the existing public `/api/v1/recommend` request and response contract. Run focused tests with `pytest tests/test_recommendation_graph.py tests/test_langchain_reasoning.py -q`, or the complete suite with `make test`.
