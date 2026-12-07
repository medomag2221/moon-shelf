import asyncio
import json
import logging
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException
from fastapi.responses import FileResponse
from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from .config import settings
from .db import connect


logger = logging.getLogger(__name__)
CACHE_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}
cache_progress = {"cache_status": "idle", "cached_thumbnails": 0, "total_thumbnails": 0}


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)


def _cached_image(source_id: int) -> tuple[Path, str] | None:
    image_path = settings.thumbnail_dir / f"{source_id}.img"
    metadata_path = settings.thumbnail_dir / f"{source_id}.json"
    if not image_path.is_file() or not metadata_path.is_file():
        return None
    try:
        media_type = json.loads(metadata_path.read_text(encoding="utf-8"))["content_type"]
    except (OSError, KeyError, json.JSONDecodeError):
        return None
    return image_path, media_type


def _user_agent() -> str:
    if settings.browser_metadata_path.is_file():
        metadata = json.loads(settings.browser_metadata_path.read_text(encoding="utf-8"))
        return metadata.get("user_agent") or DEFAULT_USER_AGENT
    return DEFAULT_USER_AGENT


class ChromiumImageFetcher:
    """Fetch protected images with Chromium's TLS/browser fingerprint."""

    def __init__(self) -> None:
        self.playwright: Playwright | None = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.start_lock = asyncio.Lock()
        self.slots = asyncio.Semaphore(4)

    async def _ensure_context(self) -> BrowserContext:
        if self.context:
            return self.context
        if not settings.browser_state_path.is_file():
            raise HTTPException(status_code=424, detail="Требуется проверка Cloudflare")
        async with self.start_lock:
            if self.context:
                return self.context
            self.playwright = await async_playwright().start()
            self.browser = await self.playwright.chromium.launch(
                headless=True,
                args=["--disable-dev-shm-usage"],
            )
            self.context = await self.browser.new_context(
                storage_state=str(settings.browser_state_path),
                user_agent=_user_agent(),
                locale="ru-RU",
                extra_http_headers={"Referer": f"{settings.base_url.rstrip('/')}/"},
            )
        return self.context

    async def fetch(self, url: str) -> tuple[bytes, str]:
        async with self.slots:
            context = await self._ensure_context()
            page = await context.new_page()
            try:
                response = await page.goto(url, wait_until="load", timeout=30000)
                if response is None:
                    raise HTTPException(status_code=502, detail="Источник превью не ответил")
                content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                if response.status != 200 or not content_type.startswith("image/"):
                    raise HTTPException(status_code=424, detail="Требуется проверка Cloudflare")
                return await response.body(), content_type
            finally:
                await page.close()

    async def close(self) -> None:
        if self.context:
            await self.context.close()
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
        self.context = None
        self.browser = None
        self.playwright = None


image_fetcher = ChromiumImageFetcher()


async def _cache_image(
    source_id: int,
    image_url: str,
    context: BrowserContext | None = None,
) -> tuple[Path, str]:
    cached = _cached_image(source_id)
    if cached:
        return cached
    if context is None:
        content, content_type = await image_fetcher.fetch(image_url)
    else:
        page = await context.new_page()
        try:
            response = await page.goto(image_url, wait_until="load", timeout=30000)
            if response is None:
                raise HTTPException(status_code=502, detail="Источник превью не ответил")
            content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
            if response.status != 200 or not content_type.startswith("image/"):
                raise HTTPException(status_code=424, detail="Требуется проверка Cloudflare")
            content = await response.body()
        finally:
            await page.close()
    settings.thumbnail_dir.mkdir(parents=True, exist_ok=True)
    image_path = settings.thumbnail_dir / f"{source_id}.img"
    metadata_path = settings.thumbnail_dir / f"{source_id}.json"
    image_path.write_bytes(content)
    metadata_path.write_text(
        json.dumps({"content_type": content_type}, ensure_ascii=False),
        encoding="utf-8",
    )
    return image_path, content_type


async def warm_thumbnail_cache(context: BrowserContext | None = None) -> None:
    """Persist all missing thumbnails without deleting existing files."""
    async with connect() as db:
        rows = await (
            await db.execute(
                "SELECT source_id, image_url FROM items WHERE image_url IS NOT NULL ORDER BY source_id DESC"
            )
        ).fetchall()
    cached_count = sum(bool(_cached_image(row["source_id"])) for row in rows)
    missing = [row for row in rows if not _cached_image(row["source_id"])]
    cache_progress.update(
        cache_status="running" if missing else "ok",
        cached_thumbnails=cached_count,
        total_thumbnails=len(rows),
    )
    if not missing:
        return

    queue: asyncio.Queue = asyncio.Queue()
    for row in missing:
        queue.put_nowait(row)
    stop = asyncio.Event()
    consecutive_failures = 0
    state_lock = asyncio.Lock()

    async def worker() -> None:
        nonlocal consecutive_failures
        while not queue.empty() and not stop.is_set():
            row = await queue.get()
            try:
                await _cache_image(row["source_id"], row["image_url"], context=context)
                async with state_lock:
                    consecutive_failures = 0
                    cache_progress["cached_thumbnails"] += 1
                await asyncio.sleep(0.2)
            except Exception as exc:
                logger.warning("Thumbnail %s was not cached: %s", row["source_id"], exc)
                async with state_lock:
                    consecutive_failures += 1
                    if consecutive_failures >= 5:
                        cache_progress["cache_status"] = "paused"
                        stop.set()
            finally:
                queue.task_done()

    logger.info("Caching %s missing thumbnails permanently", len(missing))
    await asyncio.gather(*(worker() for _ in range(2)))
    if not stop.is_set():
        cache_progress["cache_status"] = "ok"
    logger.info(
        "Thumbnail cache pass finished: %s/%s",
        cache_progress["cached_thumbnails"],
        cache_progress["total_thumbnails"],
    )


async def image_response(source_id: int) -> FileResponse:
    cached = _cached_image(source_id)
    if cached:
        path, media_type = cached
        return FileResponse(path, media_type=media_type, headers=CACHE_HEADERS)

    async with connect() as db:
        row = await (
            await db.execute("SELECT image_url FROM items WHERE source_id = ?", (source_id,))
        ).fetchone()
    if not row or not row["image_url"]:
        raise HTTPException(status_code=404, detail="Превью не найдено")

    image_url = row["image_url"]
    source_host = (urlsplit(settings.base_url).hostname or "").lower()
    image_host = (urlsplit(image_url).hostname or "").lower()
    if image_host != source_host and not image_host.endswith(f".{source_host}"):
        raise HTTPException(status_code=400, detail="Недопустимый источник превью")

    image_path, content_type = await _cache_image(source_id, image_url)
    return FileResponse(image_path, media_type=content_type, headers=CACHE_HEADERS)
