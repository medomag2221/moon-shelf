import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import aiosqlite

from .config import settings


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS items (
    source_id INTEGER PRIMARY KEY,
    favorite_id INTEGER,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    image_url TEXT,
    description TEXT,
    author TEXT,
    series TEXT,
    translator TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]',
    favorited_at TEXT,
    published_at TEXT,
    views INTEGER NOT NULL DEFAULT 0,
    downloads INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    rating INTEGER NOT NULL DEFAULT 0,
    indexed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_favorited ON items(favorited_at);
CREATE INDEX IF NOT EXISTS idx_items_published ON items(published_at);
CREATE INDEX IF NOT EXISTS idx_items_views ON items(views);
CREATE INDEX IF NOT EXISTS idx_items_rating ON items(rating);

CREATE TABLE IF NOT EXISTS sync_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    status TEXT NOT NULL DEFAULT 'never',
    started_at TEXT,
    finished_at TEXT,
    item_count INTEGER NOT NULL DEFAULT 0,
    page_count INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

INSERT OR IGNORE INTO sync_state(id) VALUES (1);
"""


def seeded_hash(source_id: int, seed: int) -> int:
    """Stable 63-bit SplitMix hash used for deterministic random ordering."""
    value = (int(source_id) ^ int(seed)) & 0xFFFFFFFFFFFFFFFF
    value = (value + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    return (value ^ (value >> 31)) & 0x7FFFFFFFFFFFFFFF


@asynccontextmanager
async def connect():
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(settings.db_path) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys=ON")
        await db.create_function("seeded_hash", 2, seeded_hash, deterministic=True)
        yield db


async def init_db() -> None:
    async with connect() as db:
        await db.executescript(SCHEMA)
        # Favorites pages can expose a legacy URL without ``-online``.  That
        # route loads the reader poorly, so migrate previously indexed rows to
        # the canonical reader URL without requiring a full remote sync.
        await db.execute(
            """
            UPDATE items
            SET url = replace(
                url,
                '/' || source_id || '--',
                '/' || source_id || '-online--'
            )
            WHERE url LIKE '%/' || source_id || '--%'
            """
        )
        await db.commit()


async def set_sync_state(**fields: Any) -> None:
    if not fields:
        return
    assignments = ", ".join(f"{key} = ?" for key in fields)
    async with connect() as db:
        await db.execute(
            f"UPDATE sync_state SET {assignments} WHERE id = 1", tuple(fields.values())
        )
        await db.commit()


async def replace_items(items: list[dict[str, Any]], page_count: int) -> None:
    now = datetime.now(timezone.utc).isoformat()
    rows = [
        (
            item["source_id"],
            item.get("favorite_id"),
            item["title"],
            item["url"],
            item.get("image_url"),
            item.get("description"),
            item.get("author"),
            item.get("series"),
            item.get("translator"),
            json.dumps(item.get("tags", []), ensure_ascii=False),
            item.get("favorited_at"),
            item.get("published_at"),
            item.get("views", 0),
            item.get("downloads", 0),
            item.get("comments", 0),
            item.get("rating", 0),
            now,
        )
        for item in items
    ]
    async with connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute("DELETE FROM items")
        await db.executemany(
            """
            INSERT INTO items(
                source_id, favorite_id, title, url, image_url, description,
                author, series, translator, tags_json, favorited_at,
                published_at, views, downloads, comments, rating, indexed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        await db.execute(
            """
            UPDATE sync_state SET status='ok', finished_at=?, item_count=?,
                page_count=?, error=NULL WHERE id=1
            """,
            (now, len(rows), page_count),
        )
        await db.commit()
