import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import websockets
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI, HTTPException, Query, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .browser_session import interactive_browser
from .db import connect, init_db
from .images import cache_progress, image_fetcher, image_response, warm_thumbnail_cache
from .sync import SyncError, run_sync, sync_progress


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC_DIR = Path(__file__).parent / "static"
NOVNC_DIR = Path("/usr/share/novnc")
active_sync_task: asyncio.Task | None = None
thumbnail_cache_task: asyncio.Task | None = None


async def run_thumbnail_cache(context=None) -> None:
    owns_browser = context is None
    if owns_browser:
        await interactive_browser.start()
        context = await interactive_browser.context_for_sync()
    try:
        await context.unroute("**/*")
        await warm_thumbnail_cache(context=context)
    finally:
        if owns_browser:
            await interactive_browser.finish(context)


def start_thumbnail_cache(context=None) -> None:
    global thumbnail_cache_task
    if not thumbnail_cache_task or thumbnail_cache_task.done():
        thumbnail_cache_task = asyncio.create_task(run_thumbnail_cache(context))


async def scheduled_sync() -> None:
    try:
        await run_sync()
        start_thumbnail_cache()
    except Exception:
        pass


async def interactive_sync(context) -> None:
    succeeded = False
    try:
        await run_sync(context=context)
        succeeded = True
    except Exception:
        pass
    try:
        if succeeded:
            await run_thumbnail_cache(context)
    finally:
        await interactive_browser.finish(context)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global active_sync_task, thumbnail_cache_task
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
    async with connect() as db:
        previous = await (await db.execute("SELECT status FROM sync_state WHERE id=1")).fetchone()
    interrupted_sync = bool(previous and previous["status"] == "running")
    if settings.sync_on_start or interrupted_sync:
        active_sync_task = asyncio.create_task(scheduled_sync())
    elif previous and previous["status"] == "ok":
        start_thumbnail_cache()
    yield
    await interactive_browser.close()
    if thumbnail_cache_task and not thumbnail_cache_task.done():
        thumbnail_cache_task.cancel()
        await asyncio.gather(thumbnail_cache_task, return_exceptions=True)
    await image_fetcher.close()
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
    if item.get("image_url"):
        item["source_image_url"] = item["image_url"]
        item["image_url"] = f"api/images/{item['source_id']}"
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
    result.update(sync_progress)
    result.update(cache_progress)
    return result


@app.get("/api/images/{source_id}")
async def get_image(source_id: int):
    return await image_response(source_id)


@app.get("/api/browser-session")
async def browser_session_status():
    return interactive_browser.status()


@app.post("/api/browser-session", status_code=202)
async def start_browser_session():
    if active_sync_task and not active_sync_task.done():
        raise HTTPException(status_code=409, detail="Синхронизация уже выполняется")
    try:
        await interactive_browser.start()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logging.getLogger(__name__).exception("Interactive browser failed to start")
        raise HTTPException(status_code=503, detail="Интерактивный браузер недоступен") from exc
    return interactive_browser.status()


@app.post("/api/browser-session/complete", status_code=202)
async def complete_browser_session():
    global active_sync_task
    if active_sync_task and not active_sync_task.done():
        raise HTTPException(status_code=409, detail="Синхронизация уже выполняется")
    try:
        context = await interactive_browser.context_for_sync()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    active_sync_task = asyncio.create_task(interactive_sync(context))
    return {"status": "sync_started"}


@app.delete("/api/browser-session")
async def close_browser_session():
    await interactive_browser.close()
    return {"status": "closed"}


@app.websocket("/browser/websockify")
async def browser_websocket(websocket: WebSocket):
    requested = websocket.headers.get("sec-websocket-protocol", "")
    subprotocol = "binary" if "binary" in requested.lower() else None
    await websocket.accept(subprotocol=subprotocol)
    try:
        async with websockets.connect(
            "ws://127.0.0.1:6080/websockify",
            subprotocols=[subprotocol] if subprotocol else None,
        ) as upstream:
            async def to_vnc() -> None:
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    payload = message.get("bytes")
                    if payload is None:
                        payload = message.get("text", "")
                    await upstream.send(payload)

            async def from_vnc() -> None:
                async for payload in upstream:
                    if isinstance(payload, bytes):
                        await websocket.send_bytes(payload)
                    else:
                        await websocket.send_text(payload)

            tasks = [asyncio.create_task(to_vnc()), asyncio.create_task(from_vnc())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*done, *pending, return_exceptions=True)
    except Exception:
        logging.getLogger(__name__).exception("Browser WebSocket proxy closed")


@app.post("/api/sync", status_code=202)
async def start_sync():
    global active_sync_task
    if interactive_browser.active:
        raise HTTPException(status_code=409, detail="Сначала завершите проверку Cloudflare")
    if active_sync_task and not active_sync_task.done():
        raise HTTPException(status_code=409, detail="Sync is already running")
    active_sync_task = asyncio.create_task(scheduled_sync())
    return {"status": "started"}


if NOVNC_DIR.is_dir():
    app.mount("/browser", StaticFiles(directory=NOVNC_DIR, html=True), name="browser")
