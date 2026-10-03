import asyncio
import logging
from datetime import datetime, timezone

from playwright.async_api import Page, async_playwright

from .config import settings
from .db import replace_items, set_sync_state
from .parser import parse_favorites_page


logger = logging.getLogger(__name__)
_sync_lock = asyncio.Lock()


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


async def run_sync() -> int:
    if _sync_lock.locked():
        raise SyncError("Sync is already running")

    async with _sync_lock:
        started = datetime.now(timezone.utc).isoformat()
        await set_sync_state(status="running", started_at=started, error=None)
        settings.browser_profile.mkdir(parents=True, exist_ok=True)
        try:
            async with async_playwright() as playwright:
                context = await playwright.chromium.launch_persistent_context(
                    str(settings.browser_profile),
                    headless=settings.headless,
                    locale="ru-RU",
                    timezone_id=settings.timezone,
                    viewport={"width": 1440, "height": 1000},
                    args=["--disable-dev-shm-usage"],
                )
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

                first_html = await page.content()
                first_items, total_pages = parse_favorites_page(first_html, settings.base_url)
                if not first_items:
                    raise SyncError("No favorite cards were found on the first page")

                by_id = {item["source_id"]: item for item in first_items}
                for page_number in range(2, total_pages + 1):
                    rowstart = (page_number - 1) * 30
                    await asyncio.sleep(max(settings.request_delay_seconds, 0))
                    await page.goto(
                        settings.favorites_page_url(rowstart),
                        wait_until="domcontentloaded",
                    )
                    await _challenge_guard(page)
                    items, _ = parse_favorites_page(await page.content(), settings.base_url)
                    if not items:
                        raise SyncError(f"Page {page_number} returned no favorite cards")
                    by_id.update((item["source_id"], item) for item in items)
                    logger.info("Indexed favorites page %s/%s", page_number, total_pages)

                await context.close()
                await replace_items(list(by_id.values()), total_pages)
                return len(by_id)
        except Exception as exc:
            logger.exception("Favorites sync failed")
            await set_sync_state(
                status="error",
                finished_at=datetime.now(timezone.utc).isoformat(),
                error=str(exc)[:1000],
            )
            raise


if __name__ == "__main__":
    from .db import init_db

    async def main() -> None:
        await init_db()
        count = await run_sync()
        print(f"Indexed {count} favorites")

    asyncio.run(main())
