"""
SQLRAGManager
- 저장 : 중복 제거 → Chroma(벡터) + SQLite FTS5(키워드) 동시 저장
- 검색 : 벡터 + 키워드 하이브리드 → 사용빈도 / 성공률 / 시간감쇠 재정렬
- 피드백: SQL 실행 성공/실패 → 품질 점수 자동 조정
- 통계 : 저장 현황 및 자주 쓰인 쌍 출력
"""

import math
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Optional

from langchain_chroma import Chroma
from langchain_ollama import OllamaEmbeddings

# ── 경로 / 모델 설정 ─────────────────────────────────────────────────────────
CHROMA_DIR  = Path("/notebooks/datajeonpart/files/chroma_db")
STATS_DB    = Path("/notebooks/datajeonpart/files/rag_stats.db")
LLM_MODEL    = "qwen3.6-27b"
EMBED_MODEL  = "bge-m3"

# ── 하이브리드 가중치 ─────────────────────────────────────────────────────────
ALPHA          = 0.6    # 벡터 유사도 비중
BETA           = 0.4    # BM25 키워드 비중
USAGE_BONUS    = 0.05   # log(사용횟수+1) 에 곱하는 보너스
QUALITY_BONUS  = 0.10   # 성공률에 곱하는 보너스
TIME_BONUS     = 0.05   # 시간감쇠에 곱하는 보너스
TIME_HALF_DAYS = 60     # 이 일수 지나면 시간 보너스 절반
DEDUP_THRESHOLD = 0.87  # 이 이상 유사하면 중복으로 판단


class SQLRAGManager:
    def __init__(self):
        self.embeddings = OllamaEmbeddings(model=EMBED_MODEL)
        self.vectorstore = Chroma(
            collection_name="sql_pairs",
            embedding_function=self.embeddings,
            persist_directory=str(CHROMA_DIR),
            collection_metadata={"hnsw:space": "cosine"},
        )
        self._init_db()

    # ── DB 초기화 ─────────────────────────────────────────────────────────────
    def _init_db(self):
        self.conn = sqlite3.connect(str(STATS_DB))
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS rag_pairs (
                id            TEXT PRIMARY KEY,
                question      TEXT NOT NULL,
                sql           TEXT NOT NULL,
                file          TEXT DEFAULT '',
                highlight     TEXT DEFAULT '',
                use_count     INTEGER DEFAULT 0,
                success_count INTEGER DEFAULT 0,
                fail_count    INTEGER DEFAULT 0,
                created_at    REAL,
                last_used     REAL
            )
        """)
        # FTS5 가상 테이블 — 키워드 BM25 검색용
        self.conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts
            USING fts5(id UNINDEXED, question, tokenize='unicode61')
        """)
        self.conn.commit()

    # ── 저장 ─────────────────────────────────────────────────────────────────
    def add(self, question: str, sql: str, file: str = "", highlight: str = "") -> Optional[str]:
        results = self.vectorstore.similarity_search_with_relevance_scores(question, k=1)
        if results:
            doc, score = results[0]
            if score >= DEDUP_THRESHOLD:
                print(f"  [중복 스킵] 유사도 {score:.3f} → {doc.page_content[:60]}")
                return None

        doc_id = str(uuid.uuid4())
        now = time.time()

        self.vectorstore.add_texts(
            texts=[question],
            ids=[doc_id],
            metadatas=[{"id": doc_id, "sql": sql, "file": file, "highlight": highlight}],
        )
        self.conn.execute(
            "INSERT INTO rag_pairs VALUES (?,?,?,?,?,0,0,0,?,?)",
            (doc_id, question, sql, file, highlight, now, now),
        )
        self.conn.execute(
            "INSERT INTO rag_fts(id, question) VALUES (?,?)",
            (doc_id, question),
        )
        self.conn.commit()
        return doc_id

    # ── 검색 ─────────────────────────────────────────────────────────────────
    def search(self, question: str, k: int = 5) -> list[dict]:
        """
        하이브리드 검색 후 다중 가중치 재정렬.
        반환: [{"id", "question", "sql", "score", ...}, ...]
        """
        fetch = k * 3  # 충분히 뽑아서 재정렬

        # 1) 벡터 검색
        vector_hits = self.vectorstore.similarity_search_with_relevance_scores(question, k=fetch)
        vector_scores: dict[str, float] = {
            doc.metadata["id"]: score for doc, score in vector_hits
        }

        # 2) FTS5 키워드 검색
        bm25_scores = self._fts_search(question, k=fetch)

        all_ids = list(set(vector_scores) | set(bm25_scores))
        if not all_ids:
            return []

        # 3) 통계 조회
        ph = ",".join("?" * len(all_ids))
        rows = self.conn.execute(
            f"SELECT id, question, sql, highlight, use_count, success_count, fail_count, last_used "
            f"FROM rag_pairs WHERE id IN ({ph})",
            all_ids,
        ).fetchall()
        stats = {r[0]: r for r in rows}

        # 4) 최종 점수 계산
        scored = []
        now = time.time()
        for doc_id in all_ids:
            if doc_id not in stats:
                continue
            _, q_text, sql, highlight, use_count, success, fail, last_used = stats[doc_id]

            v = vector_scores.get(doc_id, 0.0)
            b = bm25_scores.get(doc_id, 0.0)
            hybrid = ALPHA * v + BETA * b

            usage     = math.log1p(use_count) * USAGE_BONUS
            total     = success + fail
            quality   = (success / total * QUALITY_BONUS) if total > 0 else 0.0
            days_old  = (now - last_used) / 86400
            time_w    = math.exp(-days_old / TIME_HALF_DAYS) * TIME_BONUS

            scored.append({
                "id":           doc_id,
                "question":     q_text,
                "sql":          sql,
                "highlight":    highlight,
                "score":        hybrid + usage + quality + time_w,
                "vector_score": round(v, 4),
                "bm25_score":   round(b, 4),
            })

        scored.sort(key=lambda x: x["score"], reverse=True)
        top = scored[:k]

        # 5) 사용 횟수 업데이트
        for item in top:
            self.conn.execute(
                "UPDATE rag_pairs SET use_count = use_count+1, last_used=? WHERE id=?",
                (now, item["id"]),
            )
        self.conn.commit()

        return top

    # ── 피드백 ───────────────────────────────────────────────────────────────
    def feedback(self, doc_id: str, success: bool):
        """Oracle 실행 결과를 반영해 품질 점수 조정."""
        col = "success_count" if success else "fail_count"
        self.conn.execute(
            f"UPDATE rag_pairs SET {col} = {col}+1 WHERE id=?", (doc_id,)
        )
        self.conn.commit()

    # ── 통계 ─────────────────────────────────────────────────────────────────
    def stats(self):
        total = self.conn.execute("SELECT COUNT(*) FROM rag_pairs").fetchone()[0]
        top5 = self.conn.execute(
            "SELECT question, use_count, success_count, fail_count "
            "FROM rag_pairs ORDER BY use_count DESC LIMIT 5"
        ).fetchall()

        print(f"\n총 저장 쌍: {total:,}개")
        if top5:
            print("자주 쓰인 Top 5:")
            for q, u, s, f in top5:
                rate = f"{s/(s+f)*100:.0f}%" if (s+f) > 0 else "-"
                print(f"  [{u:>4}회 | 성공률 {rate}] {q[:60]}")

    # ── FTS5 내부 메서드 ──────────────────────────────────────────────────────
    def _fts_search(self, query: str, k: int) -> dict[str, float]:
        """FTS5 BM25 검색. 점수를 0~1로 정규화해 반환."""
        # FTS5 MATCH 쿼리 — 특수문자 제거 후 사용
        clean = " ".join(
            w for w in query.split() if len(w) >= 2
        )
        if not clean:
            return {}
        try:
            rows = self.conn.execute(
                "SELECT id, bm25(rag_fts) FROM rag_fts WHERE question MATCH ? "
                "ORDER BY bm25(rag_fts) LIMIT ?",
                (clean, k),
            ).fetchall()
        except Exception:
            return {}

        if not rows:
            return {}

        # bm25()는 음수(낮을수록 관련성 높음) → 양수로 반전 후 정규화
        raw = [(r[0], -r[1]) for r in rows]
        max_s = max(s for _, s in raw) or 1.0
        return {doc_id: s / max_s for doc_id, s in raw}
