"""Personal knowledge system: document ingestion, chunking, embeddings, hybrid retrieval, memory.

Vectors live in SQLite as float32 blobs and are searched by brute-force cosine with numpy.
At personal scale (tens of thousands of chunks) this is a few milliseconds and removes a whole
service dependency; swap `VectorIndex` for a real ANN store if the corpus outgrows it.
"""
from __future__ import annotations

import hashlib
import re
import time
import zlib
from pathlib import Path
from typing import Protocol

import numpy as np

from .config import tls
from .db import Database, new_id

STOP = set("a an and are as at be by for from has have in is it its of on or that the this to was were will with what which who how why when "
           "do does can could should would i you we they he she me my your our about into than then there their them these those not no".split())
_WORD = re.compile(r"[a-z0-9][a-z0-9_\-]*")


def tokenize(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        if w in STOP or len(w) < 2:
            continue
        for suffix in ("ations", "ation", "ingly", "ings", "ing", "ies", "ed", "es", "s"):  # crude stemming
            if w.endswith(suffix) and len(w) - len(suffix) >= 4:
                w = w[: -len(suffix)]
                break
        out.append(w)
    return out


def lexical_scores(query: str, documents: list[str]) -> list[float]:
    """IDF-weighted lexical relevance in [0, 1], with adjacent-token matches.

    This is deliberately cheap and deterministic: it complements hashing embeddings, which capture
    word overlap but cannot understand paraphrases. Rare query terms count more than generic ones.
    """
    q = tokenize(query)
    if not q or not documents:
        return [0.0] * len(documents)
    q_terms = set(q)
    docs = [set(tokenize(doc)) for doc in documents]
    df: dict[str, int] = {}
    for terms in docs:
        for term in terms:
            df[term] = df.get(term, 0) + 1
    n = len(docs)
    weights = {term: 1.0 + float(np.log((n + 1) / (df.get(term, 0) + 1))) for term in q_terms}
    denom = sum(weights.values()) or 1.0
    q_bigrams = {f"{a}_{b}" for a, b in zip(q, q[1:])}
    doc_bigrams = [{f"{a}_{b}" for a, b in zip(tokens, tokens[1:])} for tokens in (tokenize(doc) for doc in documents)]
    scores = []
    for terms, bigrams in zip(docs, doc_bigrams):
        token_score = sum(weights[t] for t in q_terms & terms)
        bigram_score = 0.35 * sum(1.0 for b in q_bigrams if b in bigrams)
        scores.append(min(1.0, (token_score + bigram_score) / (denom + 0.35 * len(q_bigrams))))
    return scores


class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: list[str]) -> np.ndarray: ...


class QueryEmbeddingCache:
    """Lazy request-local vector reuse. Never stores text or vectors beyond the caller's turn."""
    UNAVAILABLE_FOR = 120.0  # seconds to skip an embedding server that just failed (a busy Ollama times out at 60 s)
    _down_until: dict[str, float] = {}

    def __init__(self) -> None:
        self._vectors: dict[tuple[int, str], np.ndarray] = {}

    def get(self, embedder: Embedder, query: str) -> np.ndarray:
        """The query's vector, or an empty one when the embedding server is down or too busy: recall then
        ranks by words alone (callers ignore vectors of another size) instead of failing the whole turn."""
        key = (id(embedder), query)
        if key not in self._vectors:
            name = getattr(embedder, "name", "")
            if time.time() < self._down_until.get(name, 0.0):
                self._vectors[key] = np.zeros(0, dtype=np.float32)
            else:
                try:
                    self._vectors[key] = embedder.embed([query])[0]
                except Exception:
                    QueryEmbeddingCache._down_until[name] = time.time() + self.UNAVAILABLE_FOR
                    self._vectors[key] = np.zeros(0, dtype=np.float32)
        return self._vectors[key]


class HashingEmbedder:
    """Dependency-free lexical embedding: signed feature hashing of stemmed unigrams, bigrams and
    character trigrams. It captures word overlap and morphology, NOT deep semantics - paraphrases
    with no shared vocabulary will not match. Set JARVIS_EMBEDDER to a neural provider for that."""

    name = "hashing-v1"
    dim = 1024

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            toks = tokenize(text)
            feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
            feats += [f"#{t[i:i + 3]}" for t in toks for i in range(len(t) - 2)]
            for f in feats:
                h = zlib.crc32(f.encode())
                weight = 0.4 if f.startswith("#") else 1.0
                out[row, h % self.dim] += weight if (h >> 16) & 1 else -weight
            norm = np.linalg.norm(out[row])
            if norm:
                out[row] /= norm
        return out


class OpenAICompatEmbedder:
    """Integration point for neural embeddings via any OpenAI-compatible /v1/embeddings server
    (OpenAI, Ollama, LM Studio, text-embeddings-inference). Not exercised in CI - needs a server."""

    def __init__(self, base_url: str, model: str, api_key: str | None):
        self.base_url, self.model, self.api_key = base_url.rstrip("/"), model, api_key
        self.name, self.dim = f"openai:{model}", 0

    def embed(self, texts: list[str]) -> np.ndarray:
        import httpx

        r = httpx.post(f"{self.base_url}/embeddings", verify=tls(), json={"model": self.model, "input": texts},
                       headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {},
                       timeout=15 if len(texts) == 1 else 60)  # one query/memory: don't hold a chat turn 60 s on a busy Ollama
        r.raise_for_status()
        vecs = np.array([d["embedding"] for d in r.json()["data"]], dtype=np.float32)
        self.dim = vecs.shape[1]
        return vecs / np.clip(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9, None)


def make_embedder(settings) -> Embedder:
    if settings.embedder.startswith("openai:") and settings.openai_base_url:
        from .config import get_secret

        return OpenAICompatEmbedder(settings.openai_base_url, settings.embedder.split(":", 1)[1], get_secret("OPENAI_API_KEY"))
    return HashingEmbedder()


# ---------------------------------------------------------------- extraction + chunking
SUPPORTED = {".pdf", ".docx", ".txt", ".md", ".markdown", ".rst", ".py", ".ts", ".tsx", ".js", ".json", ".yaml", ".yml", ".toml", ".html", ".csv"}


def extract_text(path: Path) -> list[tuple[str, str]]:
    """Returns (locator, text) sections so citations can point at a page or heading."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        return [(f"p.{i}", page.extract_text() or "") for i, page in enumerate(PdfReader(str(path)).pages, 1)]
    if ext == ".docx":
        import docx

        sections, heading, buf = [], "start", []
        for para in docx.Document(str(path)).paragraphs:
            if para.style is not None and para.style.name.lower().startswith("heading") and para.text.strip():
                if buf:
                    sections.append((heading, "\n".join(buf)))
                heading, buf = para.text.strip(), []
            elif para.text.strip():
                buf.append(para.text)
        if buf:
            sections.append((heading, "\n".join(buf)))
        return sections
    text = path.read_text(errors="replace")
    if ext == ".html":
        from bs4 import BeautifulSoup

        text = BeautifulSoup(text, "html.parser").get_text("\n")
    if ext in (".md", ".markdown"):
        sections, heading, buf = [], "intro", []
        for line in text.splitlines():
            m = re.match(r"^#{1,4}\s+(.*)", line)
            if m:
                if "".join(buf).strip():
                    sections.append((heading, "\n".join(buf)))
                heading, buf = m.group(1).strip(), [line]
            else:
                buf.append(line)
        if "".join(buf).strip():
            sections.append((heading, "\n".join(buf)))
        return sections
    return [("", text)]


def chunk_sections(sections: list[tuple[str, str]], size: int = 900, overlap: int = 150) -> list[tuple[str, str]]:
    chunks = []
    for locator, text in sections:
        text = re.sub(r"[ \t]+", " ", text).strip()
        if not text:
            continue
        paras, buf = re.split(r"\n\s*\n", text), ""
        for para in paras:
            while len(para) > size:  # a single huge paragraph: hard split on sentence-ish boundary
                cut = para.rfind(". ", 0, size)
                cut = cut + 1 if cut > size // 2 else size
                paras_head, para = para[:cut], para[cut:]
                if buf:
                    chunks.append((locator, buf))
                    buf = ""
                chunks.append((locator, paras_head.strip()))
            if len(buf) + len(para) + 2 > size and buf:
                chunks.append((locator, buf))
                buf = buf[-overlap:] + "\n\n" + para
            else:
                buf = f"{buf}\n\n{para}" if buf else para
        if buf.strip():
            chunks.append((locator, buf.strip()))
    return chunks


def _fts_query(text: str) -> str:
    toks = list(dict.fromkeys(w for w in re.findall(r"[A-Za-z0-9]+", text.lower()) if w not in STOP and len(w) > 1))
    return " OR ".join(f'"{t}"*' for t in toks[:24])


class KnowledgeBase:
    def __init__(self, db: Database, embedder: Embedder):
        self.db, self.embedder = db, embedder

    # -- ingestion -------------------------------------------------------------
    def ingest_file(self, path: Path, space: str = "general") -> dict:
        if path.suffix.lower() not in SUPPORTED:
            raise ValueError(f"Unsupported file type {path.suffix}; supported: {', '.join(sorted(SUPPORTED))}")
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        existing = self.db.one("SELECT id, sha FROM kb_documents WHERE source=? AND space=?", (str(path), space))
        if existing and existing["sha"] == sha:
            return {"document_id": existing["id"], "status": "unchanged", "title": path.name}
        if existing:
            self.delete_document(existing["id"])
        return self._store(path.name, str(path), path.suffix.lower().lstrip("."), sha, extract_text(path), space)

    def ingest_text(self, title: str, text: str, space: str = "general", source: str = "note") -> dict:
        return self._store(title, source, "note", hashlib.sha256(text.encode()).hexdigest(), [("", text)], space)

    def ingest_directory(self, root: Path, space: str, guard) -> dict:
        from .tools.files import walk

        done, skipped = [], []
        for p in walk(root, guard, max_files=3000):
            if p.suffix.lower() in SUPPORTED and p.stat().st_size < 5_000_000:
                try:
                    done.append(self.ingest_file(p, space))
                except Exception as e:
                    skipped.append({"file": str(p), "error": str(e)})
        return {"space": space, "indexed": len(done), "new_or_updated": sum(d["status"] == "indexed" for d in done), "skipped": skipped[:20]}

    def _store(self, title: str, source: str, kind: str, sha: str, sections: list[tuple[str, str]], space: str) -> dict:
        chunks = chunk_sections(sections)
        if not chunks:
            raise ValueError(f"No extractable text in {title}")
        vectors = self.embedder.embed([f"{title}\n{t}" for _l, t in chunks])
        doc_id = new_id("doc_")
        self.db.insert("kb_documents", {"id": doc_id, "space": space, "title": title, "source": source, "kind": kind, "sha": sha, "chunks": len(chunks), "created": time.time()})
        for i, ((locator, text), vec) in enumerate(zip(chunks, vectors)):
            cid = new_id("ch_")
            self.db.insert("kb_chunks", {"id": cid, "document_id": doc_id, "space": space, "ord": i, "locator": locator, "text": text, "vector": vec.astype(np.float32).tobytes()})
            self.db.execute("INSERT INTO kb_fts(text, chunk_id, space) VALUES (?,?,?)", (text, cid, space))
        return {"document_id": doc_id, "status": "indexed", "title": title, "chunks": len(chunks), "space": space}

    def delete_document(self, doc_id: str) -> None:
        self.db.execute("DELETE FROM kb_fts WHERE chunk_id IN (SELECT id FROM kb_chunks WHERE document_id=?)", (doc_id,))
        self.db.execute("DELETE FROM kb_chunks WHERE document_id=?", (doc_id,))
        self.db.execute("DELETE FROM kb_documents WHERE id=?", (doc_id,))

    # -- retrieval ---------------------------------------------------------------
    def search(self, query: str, space: str | None = None, k: int = 6, *,
               query_cache: QueryEmbeddingCache | None = None) -> list[dict]:
        """Hybrid retrieval: BM25 (FTS5) and vector cosine, fused with reciprocal-rank fusion.
        
        A caller handling multiple authorized spaces can share one request-local cache so
        the same query is embedded only once across those searches.
        """
        where, params = ("WHERE space=?", [space]) if space else ("", [])
        with self.db._lock:
            rows = self.db._conn.execute(f"SELECT id, vector FROM kb_chunks {where}", params).fetchall()
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        matrix = np.frombuffer(b"".join(r["vector"] for r in rows), dtype=np.float32).reshape(len(rows), -1)
        try:
            qvec = query_cache.get(self.embedder, query) if query_cache is not None else self.embedder.embed([query])[0]
            sims = matrix @ qvec if matrix.shape[1] == qvec.shape[0] else np.zeros(len(rows))
        except Exception:
            # Neural embedding services can be temporarily busy or offline. Keep search available
            # through deterministic FTS retrieval rather than failing the entire agent request.
            sims = np.zeros(len(rows), dtype=np.float32)
        vec_rank = [ids[i] for i in np.argsort(-sims)[: k * 4] if sims[i] > 0.02]
        fts_rank: list[str] = []
        fq = _fts_query(query)
        if fq:
            sql = "SELECT chunk_id FROM kb_fts WHERE kb_fts MATCH ?" + (" AND space=?" if space else "") + " ORDER BY bm25(kb_fts) LIMIT ?"
            fts_rank = [r["chunk_id"] for r in self.db.query(sql, [fq, *([space] if space else []), k * 4])]
        sim_by_id_all = sim_by_id = dict(zip(ids, np.asarray(sims).tolist()))
        scores: dict[str, float] = {}
        for ranking in (vec_rank, fts_rank):
            for rank, cid in enumerate(ranking):
                scores[cid] = scores.get(cid, 0.0) + 1.0 / (60 + rank)
        results = []
        # Relevance floor: a passage must share a real term (FTS hit) or be clearly similar. Without it,
        # weak vector noise would surface unrelated passages and invite a confident wrong answer.
        fts_set = set(fts_rank)
        scores = {cid: sc for cid, sc in scores.items() if cid in fts_set or sim_by_id_all.get(cid, 0.0) >= 0.18}
        for cid in sorted(scores, key=scores.get, reverse=True)[:k]:
            row = self.db.one("SELECT c.id, c.text, c.locator, c.space, d.title, d.source, d.kind FROM kb_chunks c JOIN kb_documents d ON d.id=c.document_id WHERE c.id=?", (cid,))
            if row:
                results.append({"chunk_id": cid, "title": row["title"], "source": row["source"], "locator": row["locator"], "space": row["space"],
                                "score": round(scores[cid], 4), "similarity": round(sim_by_id.get(cid, 0.0), 3), "text": row["text"]})
        return results

    def spaces(self) -> list[dict]:
        return self.db.query("SELECT space, COUNT(*) AS documents, SUM(chunks) AS chunks FROM kb_documents GROUP BY space ORDER BY space")

    def documents(self, space: str | None = None) -> list[dict]:
        if space:
            return self.db.query("SELECT * FROM kb_documents WHERE space=? ORDER BY created DESC", (space,))
        return self.db.query("SELECT * FROM kb_documents ORDER BY created DESC")


class Memory:
    """Long-term memory: durable facts/preferences, recalled by similarity and injected into context."""

    def __init__(self, db: Database, embedder: Embedder):
        self.db, self.embedder = db, embedder

    def remember(self, content: str, kind: str = "fact") -> dict:
        row = {"id": new_id("m_"), "kind": kind, "content": content, "vector": self.embedder.embed([content])[0].tobytes(), "created": time.time()}
        self.db.insert("memories", row)
        return {"id": row["id"], "kind": kind, "content": content}

    def propose(self, content: str, kind: str = "fact", *, source_conversation_id: str = "", confidence: float = 0.5, evidence: dict | None = None) -> dict:
        """Queue inferred personal knowledge. Pending items are excluded from recall."""
        content = str(content or "").strip()
        if not content or len(content) > 1000:
            raise ValueError("memory proposal must contain 1-1000 characters")
        if kind not in {"fact", "preference", "project", "lesson", "pattern"}:
            raise ValueError("invalid memory proposal kind")
        confidence = max(0.0, min(1.0, float(confidence)))
        evidence = evidence or {}
        with self.db._lock:
            duplicate = self.db._conn.execute(
                "SELECT id, status FROM memory_proposals WHERE lower(content)=lower(?) AND status='pending' LIMIT 1", (content,)
            ).fetchone()
            if duplicate:
                return {"id": duplicate["id"], "status": duplicate["status"], "duplicate": True}
        row = {"id": new_id("mp_"), "kind": kind, "content": content, "source_conversation_id": source_conversation_id,
               "confidence": confidence, "evidence": evidence, "status": "pending", "created": time.time(),
               "reviewed_at": None, "review_note": "", "vector": self.embedder.embed([content])[0].tobytes()}
        self.db.insert("memory_proposals", row)
        return {k: v for k, v in row.items() if k != "vector"}

    def pending(self, limit: int = 50) -> list[dict]:
        return self.db.query(
            "SELECT id, kind, content, source_conversation_id, confidence, evidence, status, created FROM memory_proposals WHERE status='pending' ORDER BY created DESC LIMIT ?",
            (max(1, min(int(limit), 100)),)
        )

    def review(self, memory_id: str, decision: str, note: str = "") -> dict:
        if decision not in {"approve", "reject"}:
            raise ValueError("decision must be approve or reject")
        with self.db._lock:
            conn = self.db._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM memory_proposals WHERE id=?", (memory_id,)).fetchone()
                if not row or row["status"] != "pending":
                    raise ValueError("pending memory proposal not found")
                now = time.time()
                if decision == "approve":
                    self.db.insert("memories", {"id": new_id("m_"), "kind": row["kind"], "content": row["content"],
                                                 "vector": row["vector"], "created": now})
                status = "approved" if decision == "approve" else "rejected"
                conn.execute(
                    "UPDATE memory_proposals SET status=?, reviewed_at=?, review_note=? WHERE id=? AND status='pending'",
                    (status, now, str(note or "")[:500], memory_id)
                )
                conn.execute("COMMIT")
                return {"id": memory_id, "status": status, "content": row["content"], "kind": row["kind"]}
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def recall(self, query: str, k: int = 5, min_sim: float = 0.08, *,
               query_cache: QueryEmbeddingCache | None = None) -> list[dict]:
        """Hybrid recall: lexical evidence protects against hash collisions; vectors retain fuzzy overlap.

        The corpus is intentionally scanned in one batch. Personal memory is small, and this avoids
        introducing a second index/service whose lifecycle could drift from SQLite.
        """
        with self.db._lock:
            rows = self.db._conn.execute("SELECT id, kind, content, vector, created FROM memories").fetchall()
        if not rows:
            return []
        contents = [str(r["content"] or "") for r in rows]
        lexical = lexical_scores(query, contents)
        qvec = query_cache.get(self.embedder, query) if query_cache is not None else self.embedder.embed([query])[0]
        vectors = []
        for row in rows:
            raw = row["vector"]
            vec = np.frombuffer(raw, dtype=np.float32) if raw else np.zeros_like(qvec)
            vectors.append(float(vec @ qvec) if vec.shape == qvec.shape else 0.0)
        now = time.time()
        ranked = []
        for i, row in enumerate(rows):
            sim, lex = vectors[i], lexical[i]
            # Neural embedding baselines can assign ~0.28-0.38 cosine to unrelated personal facts.
            # Require strong semantic evidence when there is no lexical support; lexical matches still
            # preserve exact and lightly paraphrased recall.
            if lex < 0.12 and sim < max(float(min_sim), 0.42):
                continue
            age_days = max(0.0, (now - float(row["created"] or now)) / 86400.0)
            recency = 0.02 * np.exp(-age_days / 365.0)
            score = 0.62 * lex + 0.38 * max(0.0, sim) + recency
            ranked.append({"id": row["id"], "kind": row["kind"], "content": contents[i], "created": float(row["created"] or 0),
                           "similarity": round(sim, 3), "lexical_score": round(lex, 3), "relevance": round(float(score), 4)})
        ranked.sort(key=lambda item: (item["relevance"], item["created"]), reverse=True)
        return ranked[:max(1, min(int(k), 50))]

    def all(self) -> list[dict]:
        return self.db.query("SELECT id, kind, content, created FROM memories ORDER BY created DESC")

    def forget(self, id_: str) -> None:
        self.db.execute("DELETE FROM memories WHERE id=?", (id_,))


def search_conversations(db: Database, query: str, limit: int = 10) -> list[dict]:
    fq = _fts_query(query)
    if not fq:
        return []
    return db.query(
        "SELECT m.id, m.conversation_id, m.role, m.created, c.title, snippet(messages_fts, 0, '[', ']', ' ... ', 24) AS snippet "
        "FROM messages_fts JOIN messages m ON m.id = messages_fts.message_id JOIN conversations c ON c.id = m.conversation_id "
        "WHERE messages_fts MATCH ? ORDER BY bm25(messages_fts) LIMIT ?", (fq, limit))
