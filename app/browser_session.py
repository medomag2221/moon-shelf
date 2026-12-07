import asyncio
import json
import re
from datetime import datetime, timezone

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from .config import settings


browser_profile_lock = asyncio.Lock()


class InteractiveBrowserSession:
    def __init__(self) -> None:
        self.playwright: Playwright | None = None
        self.cdp_browser: Browser | None = None
        self.process: asyncio.subprocess.Process | None = None
        self.started_at: str | None = None
        self.user_agent = ""
        self.owns_lock = False

    @property
    def active(self) -> bool:
        return self.process is not None and self.process.returncode is None

    async def start(self) -> None:
        if self.active:
            return
        if browser_profile_lock.locked():
            raise RuntimeError("Профиль браузера сейчас занят синхронизацией")

        await browser_profile_lock.acquire()
        self.owns_lock = True
        try:
            settings.browser_profile.mkdir(parents=True, exist_ok=True)
            for marker in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                (settings.browser_profile / marker).unlink(missing_ok=True)

            # Only use Playwright to locate the bundled Chrome binary. The
            # interactive browser itself is a normal Chrome process: no CDP,
            # automation driver or --enable-automation flag is attached to it.
            self.playwright = await async_playwright().start()
            executable = self.playwright.chromium.executable_path
            version_process = await asyncio.create_subprocess_exec(
                executable,
                "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            version_output, _ = await version_process.communicate()
            version_match = re.search(r"(\d+(?:\.\d+){3})", version_output.decode(errors="replace"))
            chrome_version = version_match.group(1) if version_match else "158.0.0.0"
            self.user_agent = (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{chrome_version} Safari/537.36"
            )

            self.process = await asyncio.create_subprocess_exec(
                executable,
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--password-store=basic",
                "--no-first-run",
                "--no-default-browser-check",
                "--remote-debugging-address=127.0.0.1",
                "--remote-debugging-port=9222",
                "--window-position=0,0",
                "--window-size=1360,900",
                f"--user-data-dir={settings.browser_profile}",
                settings.favorites_page_url(),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.sleep(1)
            if self.process.returncode is not None:
                raise RuntimeError("Chrome завершился сразу после запуска")
            self.started_at = datetime.now(timezone.utc).isoformat()
        except Exception:
            await self._close()
            raise

    async def context_for_sync(self) -> BrowserContext:
        if not self.active or not self.playwright:
            raise RuntimeError("Интерактивный браузер не запущен")
        self.cdp_browser = await self.playwright.chromium.connect_over_cdp(
            "http://127.0.0.1:9222"
        )
        if not self.cdp_browser.contexts:
            raise RuntimeError("Не удалось подключиться к открытому Chrome")
        return self.cdp_browser.contexts[0]

    async def finish(self, context: BrowserContext) -> None:
        try:
            await context.storage_state(path=settings.browser_state_path)
            settings.browser_metadata_path.write_text(
                json.dumps({"user_agent": self.user_agent}, ensure_ascii=False),
                encoding="utf-8",
            )
        finally:
            await self._close()

    async def _stop_browser(self) -> None:
        if not self.process or self.process.returncode is not None:
            return
        self.process.terminate()
        try:
            await asyncio.wait_for(self.process.wait(), timeout=8)
        except asyncio.TimeoutError:
            self.process.kill()
            await self.process.wait()

    async def _close(self) -> None:
        try:
            await self._stop_browser()
        finally:
            self.process = None
            self.cdp_browser = None
            if self.playwright:
                await self.playwright.stop()
            self.playwright = None
            self.started_at = None
            self.user_agent = ""
            if self.owns_lock:
                browser_profile_lock.release()
                self.owns_lock = False

    async def close(self) -> None:
        await self._close()

    def status(self) -> dict:
        return {"active": self.active, "started_at": self.started_at}


interactive_browser = InteractiveBrowserSession()
