import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .db import connect, init_db
from .sync import SyncError, run_sync


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC_DIR = Path(__file__).parent / "static"
active_sync_task: asyncio.Task | None = None


async def scheduled_sync() -> None:
    try:
        await run_sync()
    except Exception:
        pass


@asynccontextmanager
async def lifespan(_: FastAPI):
    global active_sync_task
    await init_db()
    scheduler = AsyncIOScheduler(timezone=settings.timezone)
    scheduler.add_job(
        scheduled_sync,
        CronTrigger(hour=settings.sync_hour, minute=settings.sync_minute, timezone=settings.timezone),
        id="daily-favorites-sync",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    if settings.sync_on_start:
        active_sync_task = asyncio.create_task(scheduled_sync())
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="Moon Shelf", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health():
    return {"status": "ok"}


def _row_to_item(row) -> dict:
    item = dict(row)
    item["tags"] = json.loads(item.pop("tags_json"))
    return item


@app.get("/api/items")
async def list_items(
    q: str = "",
    tag: list[str] = Query(default=[]),
    tag_mode: str = Query(default="all", pattern="^(all|any)$"),
    sort: str = Query(default="favorited_at", pattern="^(favorited_at|published_at|views|downloads|comments|rating|title|random)$"),
    direction: str = Query(default="desc", pattern="^(asc|desc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=12, le=96),
    seed: int = 1,
):
    clauses: list[str] = []
    params: list[object] = []
    if q.strip():
        clauses.append("lower(title || ' ' || coalesce(author,'') || ' ' || coalesce(series,'') || ' ' || coalesce(translator,'')) LIKE ?")
        params.append(f"%{q.strip().lower()}%")
    if tag:
        if tag_mode == "all":
            for value in tag:
                clauses.append("EXISTS (SELECT 1 FROM json_each(items.tags_json) WHERE lower(value)=lower(?))")
                params.append(value)
        else:
            marks = ",".join("?" for _ in tag)
            clauses.append(f"EXISTS (SELECT 1 FROM json_each(items.tags_json) WHERE lower(value) IN ({marks}))")
            params.extend(value.lower() for value in tag)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    if sort == "random":
        order = "seeded_hash(source_id, ?) ASC"
        params_for_items = [*params, seed]
    else:
        order = f"{sort} {direction.upper()}, source_id DESC"
        params_for_items = list(params)

    offset = (page - 1) * page_size
    async with connect() as db:
        total_row = await (await db.execute(f"SELECT COUNT(*) AS n FROM items {where}", params)).fetchone()
        rows = await (
            await db.execute(
                f"SELECT * FROM items {where} ORDER BY {order} LIMIT ? OFFSET ?",
                [*params_for_items, page_size, offset],
            )
        ).fetchall()
    total = total_row["n"]
    return {
        "items": [_row_to_item(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
    }


@app.get("/api/tags")
async def list_tags(q: str = ""):
    pattern = f"%{q.strip().lower()}%"
    async with connect() as db:
        rows = await (
            await db.execute(
                """
                SELECT value AS name, COUNT(*) AS count
                FROM items, json_each(items.tags_json)
                WHERE lower(value) LIKE ?
                GROUP BY value ORDER BY count DESC, name COLLATE NOCASE LIMIT 250
                """,
                (pattern,),
            )
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/stats")
async def stats():
    async with connect() as db:
        state = await (await db.execute("SELECT * FROM sync_state WHERE id=1")).fetchone()
        tags = await (await db.execute("SELECT COUNT(DISTINCT value) AS n FROM items, json_each(items.tags_json)")).fetchone()
    result = dict(state)
    result["tag_count"] = tags["n"]
    result["schedule"] = f"{settings.sync_hour:02d}:{settings.sync_minute:02d} ({settings.timezone})"
    return result


@app.post("/api/sync", status_code=202)
async def start_sync():
    global active_sync_task
    if active_sync_task and not active_sync_task.done():
        raise HTTPException(status_code=409, detail="Sync is already running")
    active_sync_task = asyncio.create_task(scheduled_sync())
    return {"status": "started"}
