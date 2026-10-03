from app.config import Settings


def test_favorites_page_url_preserves_profile_and_sets_pagination():
    settings = Settings(
        _env_file=None,
        NUDE_MOON_FAVORITES_URL="https://example.test/favorites?user=12345",
    )

    assert settings.favorites_page_url() == "https://example.test/favorites?user=12345"
    assert settings.favorites_page_url(30) == (
        "https://example.test/favorites?user=12345&rowstart=30"
    )
