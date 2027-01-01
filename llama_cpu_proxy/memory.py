"""Persistent cross-chat long-term memory backed by SQLite FTS5 (stdlib only)."""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_MEMORY_DB = Path.home() / ".local" / "share" / "llama-cpu-proxy" / "memory.db"
MAX_FACT_CHARS = 1000
MAX_TAGS_CHARS = 200
MAX_MEMORIES = 5000
DEFAULT_SEARCH_LIMIT = 5
DEFAULT_AUTO_RECALL_TOP_K = 3

_FTS_TOKEN_RE = re.compile(r"[a-zA-Z0-9àèéìòùÀÈÉÌÒÙ_]{2,}")
_STOPWORDS = frozenset(
    {
        "che", "chi", "con", "del", "della", "delle", "dello", "degli", "per",
        "una", "uno", "gli", "nel", "nella", "sul", "sulla", "come", "cosa",
        "qual", "quale", "sono", "era", "stato", "non", "piu", "più", "dopo",
        "anche", "questo", "questa", "quello", "quella", "essere", "avere",
        "the", "and", "for", "with", "that", "this", "what", "how", "are",
        "from", "have", "has", "was", "were", "you", "your", "about", "into",
    }
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_fts_query(raw_query: str) -> str:
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _FTS_TOKEN_RE.findall(raw_query.lower()):
        if match in _STOPWORDS or match in seen:
            continue
        seen.add(match)
        tokens.append(f'"{match}"*')
        if len(tokens) >= 12:
            break
    return " OR ".join(tokens)


class MemoryStore:
    """Thread-safe SQLite FTS5 store for persistent user/agent facts across chats."""

    def __init__(self, db_path: str | Path = DEFAULT_MEMORY_DB) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self._lock = threading.Lock()
        self._conn = self._open_db()

    def _open_db(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.db_path.parent, 0o700)
        except OSError:
            pass
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fact TEXT NOT NULL,
                fact_norm TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_memories_fact_norm ON memories(fact_norm);
            CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                fact,
                tags,
                content='memories',
                content_rowid='id',
                tokenize='unicode61'
            );
            CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                INSERT INTO memories_fts(rowid, fact, tags) VALUES (new.id, new.fact, new.tags);
            END;
            CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                INSERT INTO memories_fts(memories_fts, rowid, fact, tags)
                VALUES ('delete', old.id, old.fact, old.tags);
            END;
            CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                INSERT INTO memories_fts(memories_fts, rowid, fact, tags)
                VALUES ('delete', old.id, old.fact, old.tags);
                INSERT INTO memories_fts(rowid, fact, tags) VALUES (new.id, new.fact, new.tags);
            END;
            """
        )
        conn.commit()
        return conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM memories").fetchone()
            return int(row["c"]) if row else 0

    def save(self, fact: str, tags: str = "") -> dict[str, Any]:
        if not isinstance(fact, str):
            raise ValueError("fact must be a string")
        cleaned = " ".join(fact.strip().split())
        if not cleaned:
            raise ValueError("fact cannot be empty")
        if len(cleaned) > MAX_FACT_CHARS:
            raise ValueError(f"fact too long (max {MAX_FACT_CHARS} chars)")

        clean_tags = ""
        if isinstance(tags, list):
            clean_tags = ", ".join(str(t).strip() for t in tags if str(t).strip())
        elif isinstance(tags, str):
            clean_tags = " ".join(tags.strip().split())
        if len(clean_tags) > MAX_TAGS_CHARS:
            clean_tags = clean_tags[:MAX_TAGS_CHARS]

        norm = cleaned.lower()
        now = _utc_now()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id, fact, tags, created_at FROM memories WHERE fact_norm = ?",
                (norm,),
            ).fetchone()
            if existing is not None:
                merged_tags = clean_tags or str(existing["tags"])
                self._conn.execute(
                    "UPDATE memories SET fact = ?, tags = ?, updated_at = ? WHERE id = ?",
                    (cleaned, merged_tags, now, int(existing["id"])),
                )
                self._conn.commit()
                return {
                    "id": int(existing["id"]),
                    "fact": cleaned,
                    "tags": merged_tags,
                    "updated_at": now,
                    "deduplicated": True,
                }

            total_row = self._conn.execute("SELECT COUNT(*) AS c FROM memories").fetchone()
            if total_row and int(total_row["c"]) >= MAX_MEMORIES:
                raise ValueError(f"memory store full (max {MAX_MEMORIES} entries)")

            cur = self._conn.execute(
                "INSERT INTO memories(fact, fact_norm, tags, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (cleaned, norm, clean_tags, now, now),
            )
            self._conn.commit()
            return {
                "id": int(cur.lastrowid),
                "fact": cleaned,
                "tags": clean_tags,
                "created_at": now,
                "deduplicated": False,
            }

    def search(self, query: str = "", limit: int = DEFAULT_SEARCH_LIMIT) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 20))
        q_text = query.strip() if isinstance(query, str) else ""
        with self._lock:
            if not q_text:
                rows = self._conn.execute(
                    "SELECT id, fact, tags, updated_at FROM memories ORDER BY id DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
                return [dict(r) for r in rows]

            fts_q = _build_fts_query(q_text)
            if not fts_q:
                rows = self._conn.execute(
                    "SELECT id, fact, tags, updated_at FROM memories ORDER BY id DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
                return [dict(r) for r in rows]

            rows = self._conn.execute(
                """
                SELECT m.id, m.fact, m.tags, m.updated_at
                FROM memories_fts f
                JOIN memories m ON m.id = f.rowid
                WHERE memories_fts MATCH ?
                ORDER BY bm25(memories_fts), m.id DESC
                LIMIT ?
                """,
                (fts_q, safe_limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete(self, memory_id: int) -> bool:
        mid = int(memory_id)
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories WHERE id = ?", (mid,))
            self._conn.commit()
            return cur.rowcount > 0

    def recall_message(
        self,
        query: str,
        *,
        top_k: int = DEFAULT_AUTO_RECALL_TOP_K,
        max_item_chars: int = 220,
    ) -> dict[str, Any] | None:
        if top_k <= 0 or not query or not query.strip():
            return None
        fts_q = _build_fts_query(query)
        if not fts_q:
            return None
        matches = self.search(query, limit=top_k)
        if not matches:
            return None
        lines: list[str] = []
        for item in matches:
            fact = str(item["fact"])
            if len(fact) > max_item_chars:
                fact = fact[: max_item_chars - 1].rstrip() + "…"
            tags = str(item.get("tags", "")).strip()
            suffix = f" [{tags}]" if tags else ""
            lines.append(f"- (#{item['id']}) {fact}{suffix}")
        return {
            "role": "system",
            "content": "Memoria persistente (fatti salvati da chat precedenti):\n" + "\n".join(lines),
        }
