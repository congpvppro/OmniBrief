# OmniBrief Agentic RAG Evaluation Suite (RAGAS v0.4+)

Two-tier evaluation harness separating **Component RAG** retrieval quality from **End-to-End Agentic** graph execution over a fixed, versioned Golden Synthetic Corpus (`datasets/corpus.json`). See [ADR-0011](../../docs/adr/0011-agentic-rag-evaluation-with-ragas.md) for the design rationale.

## Install optional evaluation dependencies

```powershell
uv pip install --python .\.venv\Scripts\python.exe -e "agent[eval]"
```

## Configure Judge LLM & Embeddings (optional overrides)

By default, RAGAS Judge calls reuse `LLM_*` (`openai/gpt-oss-120b` on Groq) and `EMBEDDING_*` (`gemini-embedding-001`, 768 dims) from `.env` with bounded concurrency (`EVAL_MAX_WORKERS=2`, `EVAL_MAX_RETRIES=4`). To use an independent Judge model (mitigating self-preference bias), set these in `.env`:

```env
EVAL_LLM_BASE_URL=
EVAL_LLM_API_KEY=
EVAL_LLM_MODEL=
EVAL_EMBEDDING_BASE_URL=
EVAL_EMBEDDING_API_KEY=
EVAL_EMBEDDING_MODEL=
EVAL_MAX_WORKERS=2
EVAL_MAX_RETRIES=4
```

## Common Commands (Windows PowerShell 5.1)

Run the full 2-tier suite (16 Component RAG + 28 End-to-End Agentic cases):

```powershell
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite all
```

Run a targeted smoke test on specific cases:

```powershell
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite all --case-id comp-news-01 --case-id e2e-sh-news-01
```

Filter by category or tier:

```powershell
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite component
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite e2e --category crag_recovery
```

A/B test enabling LLM subnodes (`DocumentGrader`, `QueryRewriter`, `reflection_node`):

```powershell
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite e2e --enable-llm-subnodes
```

Run against isolated PostgreSQL `pgvector` or live Tavily API:

```powershell
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite all --backend postgres
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite e2e --category crag_recovery --live-tavily
```

Save a versioned baseline and compare future runs for regressions:

```powershell
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite all --save-baseline
.\.venv\Scripts\python.exe -m agent.evaluation.runner --suite all --compare-baseline --fail-on-gate
```

Generated reports are written to `agent/evaluation/reports/` (gitignored) as both JSON and Markdown. Routine offline tests for the harness live in `agent/tests/test_evaluation_suite.py` and run automatically inside `.\scripts\check.ps1`.
