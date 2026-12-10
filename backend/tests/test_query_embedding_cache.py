from conftest import ScriptedLLM, make, run
from jarvis.knowledge import HashingEmbedder, QueryEmbeddingCache


class CountingEmbedder(HashingEmbedder):
    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(list(texts))
        return super().embed(texts)


def test_chat_reuses_one_embedding_across_personal_and_project_memory(home, tmp_path):
    provider = ScriptedLLM([("Here are the decisions.", []), ("Here are the decisions.", [])])
    j = make(home, tmp_path, providers=[provider])
    e = CountingEmbedder()
    j.embedder = j.memory.embedder = j.shared_memory.embedder = e
    j.memory.remember("I prefer concise reports about Alpha and Beta", kind="preference")
    for project in ("Alpha", "Beta", "Gamma"):
        row = j.shared_memory.propose(f"{project} uses SQLite for reports", scope="project", project=project, source_agent="user")
        j.shared_memory.review(row["id"], "approve")
    e.calls.clear()
    question = "Compare Alpha and Beta SQLite reports"
    run(j.chat(question, "c-cache"))
    assert e.calls == [[question]], e.calls
    # The same text in another turn still gets a new vector.
    run(j.chat(question, "c-cache"))
    assert e.calls == [[question], [question]], e.calls


def test_empty_stores_do_not_embed(jarvis):
    e = CountingEmbedder()
    jarvis.memory.embedder = jarvis.shared_memory.embedder = e
    cache = QueryEmbeddingCache()
    assert jarvis.memory.recall("Synthetic query", query_cache=cache) == []
    assert jarvis.shared_memory.search("Synthetic query", query_cache=cache) == []
    assert e.calls == []


def test_cache_does_not_mix_embedding_models():
    a, b = CountingEmbedder(), CountingEmbedder()
    cache = QueryEmbeddingCache()
    cache.get(a, "query")
    cache.get(a, "query")
    cache.get(b, "query")
    cache.get(a, "different query")
    assert a.calls == [["query"], ["different query"]]
    assert b.calls == [["query"]]



def test_exact_offline_small_talk_does_not_invoke_memory_embedding(home, tmp_path):
    provider = ScriptedLLM([("Answer from model.", [])])
    j = make(home, tmp_path, providers=[provider])
    j.llm.providers = [provider, j.offline]
    e = CountingEmbedder()
    j.embedder = j.memory.embedder = j.shared_memory.embedder = e
    j.memory.remember("My sample preference is short reports")
    shared = j.shared_memory.propose("Sample approved report format", source_agent="user")
    j.shared_memory.review(shared["id"], "approve")
    e.calls.clear()
    for question in ("Hello", "What time is it?", "Thank you"):
        r = run(j.chat(question))
        assert r["provider"] == "offline"
    assert e.calls == []
    j.db.set_setting("fast_path", False)
    r = run(j.chat("Hello"))
    assert r["provider"] == "scripted"
    assert e.calls == [["Hello"]]


def test_knowledge_search_reuses_query_embedding_across_spaces(jarvis):
    e = CountingEmbedder()
    jarvis.kb.ingest_text("Global note", "The query covers project reliability and embeddings", space="global-test")
    jarvis.kb.ingest_text("Project note", "The query covers project reliability and retrieval", space="project-test")
    jarvis.kb.embedder = e
    cache = QueryEmbeddingCache()
    assert jarvis.kb.search("project reliability embeddings", "global-test", query_cache=cache)
    assert jarvis.kb.search("project reliability embeddings", "project-test", query_cache=cache)
    assert e.calls == [["project reliability embeddings"]], e.calls
