import docx
from reportlab.pdfgen import canvas

from conftest import run
from jarvis.knowledge import chunk_sections, extract_text

RAFT = """# Raft consensus

## Leader election
Raft elects a single leader per term. A follower becomes a candidate when its election timeout
expires without hearing from a leader, increments its term and requests votes from its peers.
A candidate that receives votes from a majority of the cluster becomes the leader.

## Log replication
The leader appends client commands to its log and replicates them to followers with AppendEntries
RPCs. An entry is committed once it is stored on a majority of servers.
"""


def make_docs(home):
    (home / "kb").mkdir()
    (home / "kb" / "raft.md").write_text(RAFT)
    (home / "kb" / "cooking.txt").write_text("To make sourdough bread you need a starter, flour, water and salt. Ferment overnight and bake in a hot dutch oven.")
    c = canvas.Canvas(str(home / "kb" / "vectors.pdf"))
    c.drawString(72, 720, "Vector databases store embeddings and answer nearest neighbour queries.")
    c.showPage()
    c.drawString(72, 720, "HNSW is a graph based index that trades memory for fast approximate search.")
    c.save()
    d = docx.Document()
    d.add_heading("Caching strategy", level=1)
    d.add_paragraph("Write-through caching updates the cache and the database in the same operation, keeping them consistent.")
    d.save(str(home / "kb" / "caching.docx"))
    return home / "kb"


def test_extractors_keep_locators(home):
    kb = make_docs(home)
    assert [loc for loc, _ in extract_text(kb / "vectors.pdf")] == ["p.1", "p.2"]
    assert extract_text(kb / "caching.docx")[0][0] == "Caching strategy"
    assert "Leader election" in [loc for loc, _ in extract_text(kb / "raft.md")]
    assert all(len(t) <= 1100 for _l, t in chunk_sections([("", "word " * 2000)]))


def test_ingest_all_formats_and_retrieve_with_sources(jarvis, ctx, home):
    kb = make_docs(home)
    res = run(jarvis.executor.call("kb_ingest", {"path": str(kb), "space": "tech"}, ctx))
    assert res.ok and res.data["indexed"] == 4
    assert run(jarvis.executor.call("kb_ingest", {"path": str(kb), "space": "tech"}, ctx)).data["new_or_updated"] == 0  # idempotent

    top = jarvis.kb.search("how does a raft node become leader", "tech")[0]
    assert top["title"] == "raft.md" and top["locator"] == "Leader election"
    top = jarvis.kb.search("graph index for approximate nearest neighbour search")[0]
    assert top["title"] == "vectors.pdf" and top["locator"] == "p.2"
    assert jarvis.kb.search("keeping cache and database consistent")[0]["title"] == "caching.docx"
    assert jarvis.kb.search("how to bake bread")[0]["title"] == "cooking.txt"
    assert jarvis.kb.search("raft leader", space="empty-space") == []  # spaces are isolated


def test_rag_answer_cites_indexed_documents(jarvis, home):
    kb = make_docs(home)
    jarvis.kb.ingest_directory(kb, "tech", jarvis.guard)
    r = run(jarvis.chat("Explain how leader election works according to my indexed documents"))
    assert "majority" in r["text"] and "[1]" in r["text"] and "raft.md" in r["text"] and "Leader election" in r["text"]
    r = run(jarvis.chat("What do my documents say about quantum chromodynamics lattice gauge?"))
    assert "raft.md" not in r["text"] or "Nothing in your indexed documents" in r["text"]


def test_memory_and_conversation_search(jarvis):
    run(jarvis.chat("remember that I prefer TypeScript over JavaScript for frontends", "c1"))
    assert jarvis.memory.recall("which language for the frontend?")[0]["content"].startswith("I prefer TypeScript")
    r = run(jarvis.chat("what do you remember about TypeScript", "c2"))
    assert "TypeScript over JavaScript" in r["text"]
    r = run(jarvis.chat("search previous conversations for TypeScript", "c3"))
    assert "TypeScript" in r["text"]


def test_memory_recall_uses_lexical_evidence_to_beat_recent_unrelated_memories(jarvis):
    preferred = jarvis.memory.remember("I prefer TypeScript over JavaScript for frontend projects", kind="preference")
    jarvis.memory.remember("My preferred code editor is Visual Studio Code", kind="preference")
    hits = jarvis.memory.recall("which programming language do I favor for frontend development?", k=3)
    assert hits and hits[0]["id"] == preferred["id"]
    assert hits[0]["lexical_score"] > 0


def test_semantic_only_memory_recall_rejects_weak_neural_embedding_matches(jarvis):
    import numpy as np

    class FixedEmbedder:
        name = "fixed-test"
        dim = 3

        def __init__(self):
            self.vectors = {
                "query": np.array([1.0, 0.0, 0.0], dtype=np.float32),
                "I use a strongly related concept": np.array([0.70, (1 - 0.70**2) ** 0.5, 0.0], dtype=np.float32),
                "A completely unrelated personal detail": np.array([0.38, (1 - 0.38**2) ** 0.5, 0.0], dtype=np.float32),
            }

        def embed(self, texts):
            return np.stack([self.vectors.get(text, self.vectors["query"]) for text in texts])

    jarvis.memory.embedder = FixedEmbedder()
    relevant = jarvis.memory.remember("I use a strongly related concept", kind="fact")
    unrelated = jarvis.memory.remember("A completely unrelated personal detail", kind="fact")
    hits = jarvis.memory.recall("query", k=5)

    assert [item["id"] for item in hits] == [relevant["id"]]
    assert all(item["id"] != unrelated["id"] for item in hits)


def test_a_busy_embedding_server_does_not_fail_the_turn(jarvis):
    """Live 2026-12-08: Ollama was too busy to embed the query, the 60 s timeout escaped recall and every
    chat request (even 'change the colour to green', a rule) answered HTTP 500. Recall now uses words alone."""
    import numpy as np
    from jarvis.knowledge import QueryEmbeddingCache

    saved = jarvis.memory.remember("I prefer TypeScript over JavaScript for frontend projects", kind="preference")

    class BusyEmbedder:
        name, dim, calls, fail = "busy-test", 3, 0, False

        def embed(self, texts):
            BusyEmbedder.calls += 1
            if BusyEmbedder.fail:
                raise TimeoutError("timed out")
            return np.ones((len(texts), 3), dtype=np.float32) / 3 ** 0.5

    jarvis.memory.embedder = BusyEmbedder()
    BusyEmbedder.fail = True
    QueryEmbeddingCache._down_until.pop("busy-test", None)
    try:
        hits = jarvis.memory.recall("which language for frontend projects?", query_cache=QueryEmbeddingCache())
        assert hits and hits[0]["id"] == saved["id"]
        assert BusyEmbedder.calls == 1
        jarvis.memory.recall("frontend language", query_cache=QueryEmbeddingCache())
        assert BusyEmbedder.calls == 1  # skipped for a while instead of waiting on the busy server again
    finally:
        QueryEmbeddingCache._down_until.pop("busy-test", None)
