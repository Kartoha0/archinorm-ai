"""Versioned, rebuildable SQLite knowledge catalogue; no network calls.

The JSON file is the reviewed source of truth. The local database contains only
public source metadata/cards, never project files, secrets or visitor messages.
FTS5 uses safely constructed prefix terms; installations without FTS5 use the
same transparent lexical ranking in Python.
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent
SOURCE_PATH = BASE_DIR / "knowledge_base.json"
_STOP = {"что", "как", "для", "или", "это", "при", "нужно", "мне", "мой", "моя", "его", "все", "по", "из", "на", "до", "от", "не", "со", "об", "про", "чем", "где"}


def _read_source(source_path: str | Path | None = None) -> tuple[dict, str]:
    data = Path(source_path or SOURCE_PATH).read_bytes()
    if len(data) > 4_000_000:
        raise ValueError("База знаний превышает допустимый размер.")
    source = json.loads(data)
    if not isinstance(source, dict) or not isinstance(source.get("cards"), list):
        raise ValueError("Некорректная структура базы знаний.")
    ids = [c.get("id") for c in source["cards"] if isinstance(c, dict)]
    if len(ids) != len(source["cards"]) or any(not isinstance(x, str) or not x for x in ids) or len(set(ids)) != len(ids):
        raise ValueError("Карточки базы должны иметь уникальные идентификаторы.")
    return source, sha256(data).hexdigest()


def _tokens(query: str) -> list[str]:
    # Prefix search intentionally does not pretend to provide Russian morphology.
    words = re.findall(r"[a-zа-яё0-9]{2,}", str(query).casefold()[:1200])
    out = []
    for word in words:
        if word in _STOP:
            continue
        # Short stems improve matches for озеленение/озеленения and коридор/коридора.
        if re.fullmatch(r"[а-яё]+", word) and len(word) > 5:
            word = word[:-2] if word.endswith(("ие", "ия", "ий", "ых", "ам", "ов", "ах", "ой", "ая", "ую", "ом", "ые")) else word[:-1]
        if word not in out:
            out.append(word)
    return out[:16]


def rank_cards(query: str, cards: list[dict], limit: int = 4) -> list[dict]:
    """Transparent fallback ranking; useful for a supplied subset of cards."""
    tokens = _tokens(query)
    if not tokens:
        return []
    scored = []
    for card in cards:
        score = 0
        for key, weight in (("title", 4), ("tags", 3), ("text", 2), ("scope", 1), ("clause", 1)):
            haystack = str(card.get(key, "")).casefold()
            score += weight * sum(token in haystack for token in tokens)
        if score:
            scored.append((score, card))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    return [dict(card) for _, card in scored[:max(1, min(int(limit), 100))]]


def _database_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    directory = Path(os.environ.get("ARCHINORM_DATA_DIR", str(BASE_DIR / "data"))).expanduser()
    return directory / "knowledge.sqlite3"


def _setup(connection: sqlite3.Connection, source: dict, content_hash: str) -> bool:
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, edition TEXT NOT NULL,
            url TEXT NOT NULL, verified_on TEXT, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cards (
            id TEXT PRIMARY KEY, document_id TEXT REFERENCES documents(id),
            kind TEXT NOT NULL, verified INTEGER NOT NULL CHECK(verified IN (0,1)),
            title TEXT NOT NULL, text TEXT NOT NULL, tags TEXT NOT NULL,
            scope TEXT NOT NULL, clause TEXT NOT NULL, payload TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS cards_kind_verified ON cards(kind, verified);
        CREATE INDEX IF NOT EXISTS cards_document ON cards(document_id);
    """)
    fts = True
    try:
        connection.execute("CREATE VIRTUAL TABLE IF NOT EXISTS cards_fts USING fts5(id UNINDEXED, title, tags, text, scope, clause, tokenize='unicode61')")
    except sqlite3.OperationalError:
        fts = False
    prior = connection.execute("SELECT value FROM metadata WHERE key=?", ("content_hash",)).fetchone()
    if prior and prior[0] == content_hash:
        return fts
    # Transaction keeps concurrent readers on the previous complete revision.
    with connection:
        connection.execute("DELETE FROM cards")
        connection.execute("DELETE FROM documents")
        if fts:
            connection.execute("DELETE FROM cards_fts")
        for doc in source.get("documents", []):
            connection.execute("INSERT INTO documents VALUES (?,?,?,?,?,?)", (
                doc["id"], doc["title"], doc.get("edition", ""), doc.get("url", ""),
                doc.get("verified_on"), json.dumps(doc, ensure_ascii=False)))
        for card in source["cards"]:
            values = (card["id"], card.get("document_id"), card.get("kind", "metadata"),
                int(card.get("verified") is True), card.get("title", ""), card.get("text", ""),
                card.get("tags", ""), card.get("scope", ""), card.get("clause", ""),
                json.dumps(card, ensure_ascii=False))
            connection.execute("INSERT INTO cards VALUES (?,?,?,?,?,?,?,?,?,?)", values)
            if fts:
                connection.execute("INSERT INTO cards_fts(id,title,tags,text,scope,clause) VALUES (?,?,?,?,?,?)", (
                    card["id"], card.get("title", ""), card.get("tags", ""), card.get("text", ""),
                    card.get("scope", ""), card.get("clause", "")))
        for key, value in (("content_hash", content_hash), ("version", source.get("version", "")), ("checked_on", source.get("checked_on", ""))):
            connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)", (key, str(value)))
    return fts


@contextmanager
def _connect(db_path: str | Path | None = None, source_path: str | Path | None = None) -> Iterator[tuple[sqlite3.Connection, dict, bool, str]]:
    source, content_hash = _read_source(source_path)
    conn = None
    try:
        try:
            path = _database_path(db_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(path, timeout=5)
            fts = _setup(conn, source, content_hash)
            storage = "SQLite (локальный индекс)"
        except (OSError, sqlite3.Error):
            if conn is not None:
                conn.close()
            conn = sqlite3.connect(":memory:")
            fts = _setup(conn, source, content_hash)
            storage = "SQLite в памяти (диск недоступен)"
        yield conn, source, fts, storage
    finally:
        if conn is not None:
            conn.close()


def knowledge_stats(db_path: str | Path | None = None, source_path: str | Path | None = None) -> dict[str, Any]:
    try:
        with _connect(db_path, source_path) as (conn, source, fts, storage):
            return {
                "total_cards": conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0],
                "verified_cards": conn.execute("SELECT COUNT(*) FROM cards WHERE verified=1").fetchone()[0],
                "rule_cards": conn.execute("SELECT COUNT(*) FROM cards WHERE verified=1 AND kind='rule'").fetchone()[0],
                "documents": conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
                "version": source.get("version", ""), "checked_on": source.get("checked_on", ""),
                "storage": storage, "search_mode": "SQLite FTS5 / BM25" if fts else "Лексический поиск", "available": True,
            }
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return {"total_cards": 0, "verified_cards": 0, "rule_cards": 0, "documents": 0,
            "version": "", "checked_on": "", "storage": "База недоступна", "search_mode": "Недоступен", "available": False}


def ensure_database(db_path: str | Path | None = None, source_path: str | Path | None = None) -> dict[str, Any]:
    """Build/update the local index from the packaged JSON, returning safe metadata."""
    return knowledge_stats(db_path, source_path)


init_knowledge_db = ensure_database


def list_documents(db_path: str | Path | None = None) -> list[dict]:
    try:
        with _connect(db_path) as (conn, _, _, _):
            return [json.loads(row[0]) for row in conn.execute("SELECT payload FROM documents ORDER BY title")]
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return []


def search_knowledge(query: str = "", kind: str | None = None, verified_only: bool = False,
                     limit: int = 50, document_id: str | None = None,
                     db_path: str | Path | None = None, source_path: str | Path | None = None) -> list[dict]:
    """Return catalogue cards, ranked by BM25 for nonempty queries.

    All user strings are parameter values; the FTS expression is built only from
    alphanumeric tokens and cannot inject SQL or FTS operators. Empty queries list
    cards; punctuation-only/stopword-only nonempty queries return no results.
    """
    limit = max(1, min(int(limit), 100))
    filters, params = [], []
    if kind:
        filters.append("c.kind = ?")
        params.append(kind)
    if verified_only:
        filters.append("c.verified = 1")
    if document_id:
        filters.append("c.document_id = ?")
        params.append(document_id)
    tokens = _tokens(query)
    if query.strip() and not tokens:
        return []
    try:
        with _connect(db_path, source_path) as (conn, _, fts, _):
            if tokens and fts:
                expression = " OR ".join('"' + token + '"*' for token in tokens)
                where = " AND ".join(["cards_fts MATCH ?"] + filters)
                rows = conn.execute(
                    "SELECT c.payload FROM cards_fts JOIN cards c ON c.id=cards_fts.id WHERE " + where +
                    " ORDER BY bm25(cards_fts,0,4,3,2,1,1), c.id LIMIT ?", [expression, *params, limit])
                return [json.loads(row[0]) for row in rows]
            where = " WHERE " + " AND ".join(filters) if filters else ""
            cards = [json.loads(row[0]) for row in conn.execute("SELECT c.payload FROM cards c" + where + " ORDER BY c.id", params)]
            return rank_cards(query, cards, limit) if tokens else cards[:limit]
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return []
