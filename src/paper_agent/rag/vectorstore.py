"""Chroma 向量库封装：本地持久化 + 按论文整体覆盖的增量索引。

增量语义：一篇论文的块集合视为一个版本——校验后覆盖，删除多余尾块，
失败时恢复旧块；本进程读写互斥。块 id 形如 `{paper_id}::{chunk_index}`。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from threading import Lock, RLock

from paper_agent.rag.scope import where_scope

# Chroma publishes a process-wide system before its native bindings finish starting.
# Concurrent first requests must not obtain that partially initialized system.
_CLIENT_INIT_LOCK = Lock()
_STORE_LOCKS: dict[str, RLock] = {}
_STORE_GENERATIONS: dict[str, int] = {}
_BM25_CACHE: dict[str, tuple[tuple, object]] = {}
_EMBED_SIG_CACHE: dict[str, tuple[tuple, dict[str, set[str | None]]]] = {}
_PAPER_MODES_CACHE: dict[str, tuple[tuple, dict[str, str]]] = {}


@dataclass
class Hit:
    """一条检索命中。"""

    paper_id: str
    title: str
    section: str
    page: int
    text: str
    distance: float
    chunk_id: str = ""
    relevance_score: float | None = None
    source_sha256: str = ""
    mode: str = ""
    embedding_fingerprint: str = ""
    bbox: str = ""
    kind: str = "text"


class VectorStore:
    """papers 集合的读写入口。查询侧只依赖 embedding，不内置嵌入模型。"""

    def __init__(self, path: Path):
        import chromadb

        path.mkdir(parents=True, exist_ok=True)
        # Windows HNSW 原生读取器无法重新打开中文绝对路径；相同文件使用
        # ASCII 相对路径可正确恢复。启动器固定 cwd 为项目根，避免全局 chdir。
        storage_path = str(path.resolve())
        if os.name == "nt" and not storage_path.isascii():
            try:
                relative = os.path.relpath(path.resolve(), Path.cwd())
                if relative.isascii():
                    storage_path = relative
            except ValueError:
                pass  # 不同盘符时保持原路径；可在配置中指定 ASCII 数据目录
        with _CLIENT_INIT_LOCK:
            self._path = path.resolve()
            self._key = str(self._path)
            self._lock = _STORE_LOCKS.setdefault(self._key, RLock())
            self.client = chromadb.PersistentClient(path=storage_path)
            self.collection = self.client.get_or_create_collection(
                "papers", metadata={"hnsw:space": "cosine"}
            )

    # ---- 写入 ----

    def upsert_paper_chunks(
        self,
        paper_id: str,
        texts: list[str],
        metadatas: list[dict],
        embeddings: list[list[float]],
    ) -> int:
        """覆盖式写入一篇论文的全部块，返回写入条数。"""
        if not texts:
            return 0
        if not (len(texts) == len(metadatas) == len(embeddings)):
            raise ValueError("索引文本、元数据和向量数量不一致")
        dimension = len(embeddings[0])
        if not dimension or any(len(v) != dimension or any(not math.isfinite(x) for x in v) for v in embeddings):
            raise ValueError("向量维度不一致或包含非有限值")
        if any(m.get("paper_id") != paper_id for m in metadatas):
            raise ValueError("索引块的论文 ID 不一致")
        ids = [f"{paper_id}::{i}" for i in range(len(texts))]
        with self._lock:
            old = self.collection.get(where={"paper_id": {"$eq": paper_id}},
                                      include=["documents", "metadatas", "embeddings"])
            try:
                self.collection.upsert(ids=ids, documents=texts, metadatas=metadatas, embeddings=embeddings)
                obsolete = [cid for cid in old["ids"] if cid not in ids]
                if obsolete:
                    self.collection.delete(ids=obsolete)
                _STORE_GENERATIONS[self._key] = _STORE_GENERATIONS.get(self._key, 0) + 1
                _BM25_CACHE.pop(self._key, None)
                _EMBED_SIG_CACHE.pop(self._key, None)
                _PAPER_MODES_CACHE.pop(self._key, None)
            except Exception:
                # Restore the previous generation before releasing process-local readers.
                try:
                    if old["ids"]:
                        self.collection.upsert(ids=old["ids"], documents=old["documents"],
                                               metadatas=old["metadatas"], embeddings=old["embeddings"])
                    added = [cid for cid in ids if cid not in old["ids"]]
                    if added:
                        self.collection.delete(ids=added)
                except Exception as rollback_error:
                    raise RuntimeError("索引更新及回滚失败，需检查或重建索引") from rollback_error
                raise
        return len(ids)

    def index_current(self, paper_id: str, signature: str, expected: int) -> bool:
        with self._lock:
            rows = self.collection.get(where={"paper_id": {"$eq": paper_id}}, include=["metadatas"])
        return len(rows["ids"]) == expected and all(
            m.get("index_fingerprint") == signature and m.get("expected_chunks") == expected
            for m in rows["metadatas"]
        )

    def _paper_embedding_signatures(self) -> dict[str, set[str | None]]:
        with self._lock:
            token = self._version_token()
            cached = _EMBED_SIG_CACHE.get(self._key)
            if cached is not None and cached[0] == token:
                return cached[1]
            rows = self.collection.get(include=["metadatas"])
            by_paper: dict[str, set[str | None]] = {}
            for m in rows["metadatas"]:
                pid = m.get("paper_id", "")
                by_paper.setdefault(pid, set()).add(m.get("embedding_fingerprint"))
            _EMBED_SIG_CACHE[self._key] = (token, by_paper)
            return by_paper

    def embedding_state(self, signature: str, **scope) -> str:
        by_paper = self._paper_embedding_signatures()
        paper_id = scope.get("paper_id")
        paper_ids = scope.get("paper_ids")
        if paper_ids is not None:
            targets = set(paper_ids)
        elif paper_id is not None:
            targets = {paper_id}
        else:
            targets = None
        signatures: set[str | None] = set()
        for pid, sigs in by_paper.items():
            if targets is None or pid in targets:
                signatures.update(sigs)
        if signatures - {signature, None}:
            return "mismatch"
        return "legacy" if None in signatures else "current"

    def remove_paper(self, paper_id: str) -> None:
        with self._lock:
            self.collection.delete(where={"paper_id": {"$eq": paper_id}})
            _STORE_GENERATIONS[self._key] = _STORE_GENERATIONS.get(self._key, 0) + 1
            _BM25_CACHE.pop(self._key, None)
            _EMBED_SIG_CACHE.pop(self._key, None)
            _PAPER_MODES_CACHE.pop(self._key, None)

    def count(self) -> int:
        return self.collection.count()

    def paper_modes(self) -> dict[str, str]:
        """库内各 paper_id 已索引的模式（fulltext/abstract），按库版本缓存，增量索引跳过判断用。

        同一论文混合两种块时以 fulltext 为准（覆盖式写入下不会混，防御性兜底）。
        """
        with self._lock:
            token = self._version_token()
            cached = _PAPER_MODES_CACHE.get(self._key)
            if cached is not None and cached[0] == token:
                return dict(cached[1])
            rows = self.collection.get(include=["metadatas"])
            out: dict[str, str] = {}
            for m in rows["metadatas"]:
                pid, mode = m.get("paper_id", ""), m.get("mode", "")
                if pid and (pid not in out or (out[pid] != "fulltext" and mode == "fulltext")):
                    out[pid] = mode
            _PAPER_MODES_CACHE[self._key] = (token, out)
            return dict(out)

    # ---- 查询 ----

    def all_hits(self, *, paper_id: str | None = None, paper_ids: list[str] | None = None) -> list[Hit]:
        """BM25 与向量索引共享同一份块，删除/重建无需同步第二份索引。"""
        with self._lock:
            rows = self.collection.get(
                where=where_scope(paper_id, paper_ids),
                include=["documents", "metadatas"],
            )
        return [Hit(
            paper_id=m.get("paper_id", ""), title=m.get("title", ""),
            section=m.get("section", ""), page=int(m.get("page", 0)),
            text=doc, distance=1.0, chunk_id=cid,
            source_sha256=m.get("source_sha256", ""), mode=m.get("mode", ""),
            embedding_fingerprint=m.get("embedding_fingerprint", ""),
            bbox=str(m.get("bbox", "") or ""), kind=str(m.get("kind", "text") or "text"),
        ) for cid, doc, m in zip(rows["ids"], rows["documents"], rows["metadatas"])]

    def _version_token(self) -> tuple:
        gen = _STORE_GENERATIONS.get(self._key, 0)
        count = self.collection.count()
        stats = []
        for name in ("chroma.sqlite3", "chroma.sqlite3-wal"):
            try:
                st = (self._path / name).stat()
                stats.append((st.st_mtime_ns, st.st_size))
            except OSError:
                stats.append((0, 0))
        return (gen, count, stats[0], stats[1])

    def bm25_index(self):
        """按库版本缓存的内存 BM25 倒排索引；写入或删除论文后自动失效重建。"""
        from paper_agent.rag.hybrid import BM25Index

        with self._lock:
            token = self._version_token()
            cached = _BM25_CACHE.get(self._key)
            if cached is not None and cached[0] == token:
                return cached[1]
            index = BM25Index.build(self.all_hits())
            _BM25_CACHE[self._key] = (token, index)
            return index

    def bm25_search(
        self,
        query: str,
        *,
        k: int = 5,
        paper_id: str | None = None,
        paper_ids: list[str] | None = None,
        expand_bilingual: bool = True,
        use_title: bool = True,
    ) -> list[Hit]:
        """利用缓存的倒排索引执行 BM25 检索，支持全库或按论文集合过滤。"""
        allowed = paper_ids if paper_ids is not None else ([paper_id] if paper_id else None)
        return self.bm25_index().search(
            query, k, allowed_paper_ids=allowed, expand_bilingual=expand_bilingual, use_title=use_title
        )

    def query(
        self,
        embedding: list[float],
        *,
        k: int = 5,
        paper_id: str | None = None,
        paper_ids: list[str] | None = None,
    ) -> list[Hit]:
        """按向量取 top-k；paper_id 限定范围时在该论文内检索。"""
        where = where_scope(paper_id, paper_ids)
        with self._lock:
            res = self.collection.query(
                query_embeddings=[embedding],
                n_results=k,
                where=where,
                include=["documents", "metadatas", "distances"],
            )
        hits: list[Hit] = []
        for cid, doc, meta, dist in zip(
            res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]
        ):
            hits.append(
                Hit(
                    paper_id=meta.get("paper_id", ""),
                    title=meta.get("title", ""),
                    section=meta.get("section", ""),
                    page=int(meta.get("page", 0)),
                    text=doc,
                    distance=float(dist),
                    chunk_id=cid,
                    source_sha256=meta.get("source_sha256", ""), mode=meta.get("mode", ""),
                    embedding_fingerprint=meta.get("embedding_fingerprint", ""),
                    bbox=str(meta.get("bbox", "") or ""), kind=str(meta.get("kind", "text") or "text"),
                )
            )
        return hits
