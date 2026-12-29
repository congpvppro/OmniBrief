"""TDD tests for Ticket 1: LlamaIndex RAG News lifecycle & keyword fallback."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from agent.contracts.actor import AgentActor
from agent.contracts.rag import RagFilters, compute_content_hash
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import InMemoryChunkStore, RagIndexer
from agent.rag.ingestion import build_news_document
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.retriever import HybridRagRetriever


class FakeSemanticEmbeddingPort:
    """Deterministic semantic vector adapter mapping topic clusters into 768 dims."""

    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.calls: list[str] = []

    @property
    def is_configured(self) -> bool:
        return True

    @property
    def version(self) -> str:
        return "fake-semantic:768"

    def _vectorize(self, text: str) -> list[float]:
        lowered = text.lower()
        vec = [0.0] * 768
        # Topic cluster 0: sparse mixture-of-experts / architecture / model routing
        if any(
            kw in lowered
            for kw in (
                "mixture",
                "experts",
                "moe",
                "routing",
                "sparsely",
                "activated",
                "kiến trúc",
                "chuyên gia",
            )
        ):
            vec[0] = 1.0
        # Topic cluster 1: inference throughput / speculative decoding / latency
        if any(
            kw in lowered
            for kw in ("speculative", "decoding", "latency", "throughput", "tokens/sec")
        ):
            vec[1] = 1.0
        # Fallback non-zero basis so cosine distance stays well-defined
        if sum(abs(x) for x in vec) == 0.0:
            vec[2] = 1.0
        return vec

    async def embed_text(self, text: str) -> list[float] | None:
        self.calls.append(text)
        if self.should_fail:
            raise RuntimeError("Simulated embedding provider timeout")
        return self._vectorize(text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        result: list[list[float]] = []
        for item in texts:
            vec = await self.embed_text(item)
            assert vec is not None
            result.append(vec)
        return result


def _make_actor() -> AgentActor:
    return AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )


async def test_news_rag_lifecycle_paraphrase_idempotent_update_delete_and_fallback() -> None:
    actor = _make_actor()
    store = InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    indexer = RagIndexer(
        chunk_store=store,
        embedding_port=embedder,
        chunk_size=40,
        chunk_overlap=8,
    )
    retriever = HybridRagRetriever(chunk_store=store, embedding_port=embedder)
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(sink=sink)
    engine = OmniBriefQueryEngine(retriever=retriever, tracer=tracer)

    article_id = uuid4()
    body_v1 = (
        "DeepSeek R2 shifts to a sparsely activated routing mechanism with shared experts. "
        "During inference only two of sixteen expert feed-forward blocks run per token, "
        "cutting active FLOPs by 70 percent without hurting reasoning benchmarks. "
        "Longer context evaluation confirms stable throughput up to 128k tokens."
    )
    doc_v1 = build_news_document(
        owner_id=actor.user_id,
        article_id=article_id,
        title="Lab Benchmark Summary 2026",
        canonical_url="https://ai.example.com/deepseek-r2",
        summary="Tóm tắt phát hành mô hình mới.",
        raw_content=body_v1,
        source_name="AI Lab Blog",
        source_type="rss",
        tags=("llm", "moe"),
        published_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
    )

    # 1. Initial index
    res1 = await indexer.upsert_document(doc_v1)
    assert res1.status == "indexed"
    assert res1.chunk_count >= 2
    initial_embed_calls = len(embedder.calls)

    # 2. Re-index same version -> idempotent, does not re-embed
    res2 = await indexer.upsert_document(doc_v1)
    assert res2.status == "skipped_unchanged"
    assert len(embedder.calls) == initial_embed_calls

    # 3. Paraphrased semantic query distinct from the title ("Lab Benchmark Summary 2026")
    paraphrase_result = await engine.query(
        actor=actor,
        query="Which model uses Mixture of Experts routing to save compute?",
        filters=RagFilters(domains=("news",)),
        top_k=3,
    )
    assert paraphrase_result.status == "ok"
    assert paraphrase_result.rag_empty is False
    assert len(paraphrase_result.evidence) >= 1
    top_hit = paraphrase_result.evidence[0]
    assert top_hit.source_id == article_id
    assert top_hit.domain == "news"
    assert top_hit.content_hash == compute_content_hash(f"Lab Benchmark Summary 2026\n\n{body_v1}")
    assert top_hit.canonical_url == "https://ai.example.com/deepseek-r2"
    assert "shared experts" in top_hit.excerpt or "routing" in top_hit.excerpt

    # 4. Update article body -> replaces old chunks with new content_hash
    body_v2 = (
        "Updated speculative decoding pipeline doubles token throughput on single GPU nodes "
        "with draft verification latency below 4ms per step."
    )
    doc_v2 = build_news_document(
        owner_id=actor.user_id,
        article_id=article_id,
        title="Lab Benchmark Summary 2026",
        canonical_url="https://ai.example.com/deepseek-r2",
        summary="Cập nhật speculative decoding.",
        raw_content=body_v2,
        source_name="AI Lab Blog",
        source_type="rss",
        tags=("inference",),
        published_at=datetime(2026, 12, 10, 9, 0, tzinfo=UTC),
    )
    res3 = await indexer.upsert_document(doc_v2)
    assert res3.status == "indexed"
    assert res3.content_hash == doc_v2.content_hash

    updated_chunks = await store.list_source_chunks(
        owner_id=actor.user_id, domain="news", source_id=article_id
    )
    assert all(chunk.content_hash == doc_v2.content_hash for chunk in updated_chunks)
    assert all("DeepSeek R2" not in chunk.chunk_text for chunk in updated_chunks)

    # 5. Embedding error degrades gracefully on both indexing and querying (keyword fallback)
    embedder.should_fail = True
    fallback_article_id = uuid4()
    fallback_doc = build_news_document(
        owner_id=actor.user_id,
        article_id=fallback_article_id,
        title="Fallback Keyword Article",
        canonical_url="https://ai.example.com/keyword-only",
        summary="Bài kiểm thử fallback từ khóa.",
        raw_content="FlashAttention4 kernel reduces HBM memory traffic on Blackwell GPUs.",
        source_name="Systems Blog",
        source_type="rss",
        tags=("cuda",),
        published_at=datetime(2026, 12, 11, 8, 0, tzinfo=UTC),
    )
    degraded_index = await indexer.upsert_document(fallback_doc)
    assert degraded_index.status == "degraded_keyword_only"

    keyword_result = await engine.query(
        actor=actor,
        query="FlashAttention4 Blackwell HBM",
        filters=RagFilters(domains=("news",)),
        top_k=3,
    )
    assert keyword_result.status == "degraded_keyword_only"
    assert keyword_result.retrieval_mode == "keyword"
    assert any(item.source_id == fallback_article_id for item in keyword_result.evidence)

    # Retry indexing after embedding recovers -> upgrades vector embeddings
    embedder.should_fail = False
    recovered_index = await indexer.upsert_document(fallback_doc)
    assert recovered_index.status == "indexed"

    # 6. Delete / expiry removes chunks cleanly
    deleted_count = await indexer.delete_source(
        owner_id=actor.user_id, domain="news", source_id=fallback_article_id
    )
    assert deleted_count >= 1
    post_delete = await engine.query(
        actor=actor,
        query="FlashAttention4 Blackwell",
        filters=RagFilters(domains=("news",)),
        top_k=3,
    )
    assert all(item.source_id != fallback_article_id for item in post_delete.evidence)

    # Prune missing/expired sources keeps only active source_ids
    pruned = await indexer.prune_missing_sources(
        owner_id=actor.user_id, domain="news", active_source_ids=set()
    )
    assert pruned >= 1
    empty_after_prune = await engine.query(
        actor=actor,
        query="speculative decoding throughput",
        filters=RagFilters(domains=("news",)),
        top_k=3,
    )
    assert empty_after_prune.rag_empty is True
    assert empty_after_prune.status == "empty"
