from app.db import seeded_hash
from app.parser import canonical_content_url, parse_favorites_page, parse_ru_date


def test_parse_ru_date():
    assert parse_ru_date("19 Сентября 2026 в 19:10") == "2026-09-19T19:10:00"
    assert parse_ru_date("11 Июня 2016") == "2016-06-11T00:00:00"
    assert parse_ru_date("31 Февраля 2026") is None


def test_favorites_card_with_missing_and_grouped_counters():
    html = """
    <table class="tbl2"><tr>
      <td rowspan="6"><a href="/7046--example.html">Example</a></td>
      <td>Просмотров: Загрузок: 12&#8239;345 Комментариев: 7</td>
    </tr></table>
    """
    items, _ = parse_favorites_page(html, "https://nude-moon.org")
    assert len(items) == 1
    assert items[0]["views"] == 0
    assert items[0]["downloads"] == 12345
    assert items[0]["comments"] == 7


def test_favorites_card_without_title_or_thumbnail_source():
    html = """
    <table class="tbl2"><tr><td rowspan="6">
      <a href="/7046--example.html"><img class="news_pic2"></a>
    </td></tr></table>
    """
    items, _ = parse_favorites_page(html, "https://nude-moon.org")
    assert items[0]["title"] == "Работа №7046"
    assert items[0]["image_url"] is None


def test_seeded_hash_changes_order():
    first = sorted(range(1, 500), key=lambda value: seeded_hash(value, 101))
    second = sorted(range(1, 500), key=lambda value: seeded_hash(value, 202))
    assert first[:12] != second[:12]


def test_canonical_content_url_adds_online_reader_segment():
    base = "https://nude-moon.org"
    legacy = "/22870--kamizu_kun-kachiku-inma--domacniy-sukkub.html"
    canonical = "/22870-online--kamizu_kun-kachiku-inma--domacniy-sukkub.html"

    assert canonical_content_url(legacy, base) == base + canonical
    assert canonical_content_url(canonical, base) == base + canonical


def test_parse_favorites_card():
    html = """
    <div>Страница 1 из 3</div>
    <table class="tbl2"><tr>
      <td rowspan="6"><a href="/7046--translator-example.html" title="Example title"><img class="news_pic2" src="/images/thumb/example.jpg"></a></td>
      <td>
        <table><tr><td><span>Добавлен: 19 Сентября 2026 в 19:10</span></td><td><a href="favorites?del=13169049">Удалить</a></td></tr></table>
        <div id="tags"><a href="/tag/one">one</a><a href="/tag/two">two</a></div>
        <div class="description">Description</div>
        Автор: <a href="/mangaka/author">Author</a>
        Серия: <a href="/seria/series">Series</a>
        Перевод: <a href="/perevod/person">Person</a><br>
        Дата: 11 Июня 2016 Просмотров: 80511 Загрузок: 2152 Комментариев: 21
        <img src="/pda/images/like.png">248
      </td>
    </tr></table>
    """
    items, pages = parse_favorites_page(html, "https://nude-moon.org")
    assert pages == 3
    assert len(items) == 1
    item = items[0]
    assert item["source_id"] == 7046
    assert item["favorite_id"] == 13169049
    assert item["title"] == "Example title"
    assert item["url"] == "https://nude-moon.org/7046-online--translator-example.html"
    assert item["tags"] == ["one", "two"]
    assert item["views"] == 80511
    assert item["rating"] == 248
