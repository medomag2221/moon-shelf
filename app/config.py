from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    nude_moon_username: str = ""
    nude_moon_password: str = ""
    base_url: str = Field(
        default="https://nude-moon.org",
        validation_alias="NUDE_MOON_BASE_URL",
    )
    favorites_url: str = Field(default="", validation_alias="NUDE_MOON_FAVORITES_URL")
    data_dir: Path = Path("data")
    timezone: str = Field(default="Asia/Krasnoyarsk", validation_alias="TZ")
    sync_hour: int = 4
    sync_minute: int = 0
    sync_on_start: bool = False
    headless: bool = True
    request_delay_seconds: float = 1.5

    def favorites_page_url(self, rowstart: int | None = None) -> str:
        url = self.favorites_url.strip() or f"{self.base_url.rstrip('/')}/favorites"
        if rowstart is None:
            return url
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query["rowstart"] = str(rowstart)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "favorites.sqlite3"

    @property
    def browser_profile(self) -> Path:
        return self.data_dir / "browser-profile"

    @property
    def browser_state_path(self) -> Path:
        return self.data_dir / "browser-state.json"

    @property
    def browser_metadata_path(self) -> Path:
        return self.data_dir / "browser-metadata.json"

    @property
    def thumbnail_dir(self) -> Path:
        return self.data_dir / "thumbnails"


settings = Settings()
