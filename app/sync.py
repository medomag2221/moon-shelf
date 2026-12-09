import asyncio
import json
import logging
from datetime import datetime, timezone

from playwright.async_api import BrowserContext, Page, TimeoutError as PlaywrightTimeout, async_playwright

from .config import settings
from .browser_session import browser_profile_lock
from .db import replace_items, set_sync_state
from .parser import parse_favorites_page


logger = logging.getLogger(__name__)
sync_progress = {"current_page": 0, "total_pages": 0}


class SyncError(RuntimeError):
    pass


async def _challenge_guard(page: Page) -> None:
    title = (await page.title()).lower()
    body = (await page.locator("body").inner_text()).lower()
    if "just a moment" in title or "verify you are human" in body:
        raise SyncError("Cloudflare requested an interactive browser check")


async def _ensure_login(page: Page) -> None:
    await page.goto(settings.favorites_page_url(), wait_until="domcontentloaded")
    await _challenge_guard(page)
    if "/favorites" in page.url and await page.locator("table.tbl2").count():
        return

    username = page.locator('input[placeholder*="Логин"]')
    password = page.locator('input[placeholder*="Пароль"]')
    if not await username.count() or not await password.count():
        raise SyncError("Login form was not found; the site layout may have changed")
    if not settings.nude_moon_username or not settings.nude_moon_password:
        raise SyncError("NUDE_MOON_USERNAME and NUDE_MOON_PASSWORD are required")

    await username.fill(settings.nude_moon_username)
    await password.fill(settings.nude_moon_password)
    async with page.expect_navigation(wait_until="domcontentloaded"):
        await page.get_by_role("button", name="Войти", exact=True).click()
    await page.wait_for_timeout(2000)
    await page.goto(settings.favorites_page_url(), wait_until="domcontentloaded")
    await _challenge_guard(page)
    if not await page.locator("table.tbl2").count():
        raise SyncError("Login failed or the favorites page is empty/unavailable")


async def _run_with_context(context: BrowserContext) -> int:
    started = datetime.now(timezone.utc).isoformat()
    page_number = 1
    total_pages = None
    sync_progress.update(current_page=0, total_pages=0)
    await set_sync_state(status="running", started_at=started, error=None)
    try:
        # The index needs thumbnail URLs, not the image bodies. Blocking heavy
        # resources keeps the daily crawl to roughly one HTML request per page.
        await context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in {"image", "media", "font"}
            else route.continue_(),
        )
        page = context.pages[0] if context.pages else await context.new_page()
        await _ensure_login(page)

        await context.storage_state(path=settings.browser_state_path)
        settings.browser_metadata_path.write_text(
            json.dumps(
                {"user_agent": await page.evaluate("navigator.userAgent")},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        first_items, total_pages = parse_favorites_page(await page.content(), settings.base_url)
        sync_progress.update(current_page=1, total_pages=total_pages)
        if not first_items:
            raise SyncError("No favorite cards were found on the first page")

        by_id = {item["source_id"]: item for item in first_items}
        for page_number in range(2, total_pages + 1):
            rowstart = (page_number - 1) * 30
            await asyncio.sleep(max(settings.request_delay_seconds, 0))
            url = settings.favorites_page_url(rowstart)
            for attempt in range(3):
                try:
                    await page.goto(url, wait_until="domcontentloaded")
                    break
                except PlaywrightTimeout:
                    if attempt == 2:
                        raise SyncError(f"Страница {page_number}/{total_pages} не загрузилась за три попытки") from None
                    logger.warning("Favorites page %s timed out, retrying", page_number)
                    await asyncio.sleep(5 * (attempt + 1))
            await _challenge_guard(page)
            items, _ = parse_favorites_page(await page.content(), settings.base_url)
            if not items:
                raise SyncError(f"Page {page_number} returned no favorite cards")
            by_id.update((item["source_id"], item) for item in items)
            sync_progress["current_page"] = page_number
            logger.info("Indexed favorites page %s/%s", page_number, total_pages)

        await replace_items(list(by_id.values()), total_pages)
        return len(by_id)
    except Exception as exc:
        page_label = f"{page_number}/{total_pages}" if total_pages else str(page_number)
        logger.exception("Favorites sync failed on page %s", page_label)
        await set_sync_state(
            status="error",
            finished_at=datetime.now(timezone.utc).isoformat(),
            error=f"Страница {page_label}: {exc}"[:1000],
        )
        raise


async def run_sync(context: BrowserContext | None = None) -> int:
    if context is not None:
        return await _run_with_context(context)
    if browser_profile_lock.locked():
        raise SyncError("Browser profile is already in use")

    async with browser_profile_lock:
        settings.browser_profile.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as playwright:
            user_agent = None
            if settings.browser_metadata_path.is_file():
                metadata = json.loads(settings.browser_metadata_path.read_text(encoding="utf-8"))
                user_agent = metadata.get("user_agent") or None
            context = await playwright.chromium.launch_persistent_context(
                str(settings.browser_profile),
                headless=settings.headless,
                user_agent=user_agent,
                locale="ru-RU",
                timezone_id=settings.timezone,
                viewport={"width": 1440, "height": 1000},
                args=["--disable-dev-shm-usage"],
            )
            try:
                return await _run_with_context(context)
            finally:
                await context.close()


if __name__ == "__main__":
    from .db import init_db

    async def main() -> None:
        await init_db()
        count = await run_sync()
        print(f"Indexed {count} favorites")

    asyncio.run(main())
