import re
from datetime import datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag


RU_MONTHS = {
    "Января": 1,
    "Февраля": 2,
    "Марта": 3,
    "Апреля": 4,
    "Мая": 5,
    "Июня": 6,
    "Июля": 7,
    "Августа": 8,
    "Сентября": 9,
    "Октября": 10,
    "Ноября": 11,
    "Декабря": 12,
}


def parse_ru_date(value: str | None) -> str | None:
    if not value:
        return None
    match = re.search(
        r"(\d{1,2})\s+([А-Яа-яЁё]+)\s+(\d{4})(?:\s+в\s+(\d{1,2}):(\d{2}))?",
        value,
    )
    if not match:
        return None
    day, month_name, year, hour, minute = match.groups()
    normalized = month_name[:1].upper() + month_name[1:].lower()
    month = RU_MONTHS.get(normalized)
    if not month:
        return None
    try:
        return datetime(
            int(year), month, int(day), int(hour or 0), int(minute or 0)
        ).isoformat()
    except ValueError:
        return None


def _number(text: str, label: str) -> int:
    match = re.search(rf"{re.escape(label)}:\s*(\d+(?:[ \u00a0\u202f]\d{{3}}\b)*)", text, re.I)
    if not match:
        return 0
    return int(re.sub(r"\s", "", match.group(1)))


def _linked_value(card: Tag, prefix: str) -> str | None:
    link = card.select_one(f'a[href^="/{prefix}/"]')
    return link.get_text(" ", strip=True) if link else None


def canonical_content_url(href: str, base_url: str) -> str:
    """Convert legacy favorites links to the site's canonical online reader URL."""
    href = re.sub(r"(?<=/)(\d+)--", r"\1-online--", href, count=1)
    return urljoin(base_url, href)


def parse_card(card: Tag, base_url: str) -> dict | None:
    content_link = card.select_one('td[rowspan] a[href*="--"]') or card.select_one(
        'a[href*="--"]'
    )
    if not content_link:
        return None
    href = content_link.get("href", "")
    id_match = re.search(r"/(\d+)(?:-online)?--", href)
    if not id_match:
        return None

    link_image = content_link.find("img")
    title = (
        (content_link.get("title") or "").strip()
        or ((link_image.get("alt") or "").strip() if link_image else "")
        or content_link.get_text(" ", strip=True)
        or f"Работа №{id_match.group(1)}"
    )

    image = card.select_one("img.news_pic2")
    image_src = (image.get("src") or "").strip() if image else ""
    delete_link = card.select_one('a[href*="favorites?del="]')
    favorite_match = re.search(r"[?&]del=(\d+)", delete_link.get("href", "")) if delete_link else None
    tags = [a.get_text(" ", strip=True) for a in card.select("div#tags a")]
    text = card.get_text(" ", strip=True)

    added_match = re.search(r"Добавлен:\s*(.+?)(?=\s+Удалить|$)", text)
    published_match = re.search(r"Дата:\s*(.+?)(?=\s+Просмотров:|$)", text)

    rating = 0
    like_image = card.find("img", src=re.compile(r"/like\.png", re.I))
    if like_image:
        tail = " ".join(str(node).strip() for node in like_image.next_siblings)
        rating_match = re.search(r"(\d+)", tail)
        if rating_match:
            rating = int(rating_match.group(1))

    description = card.select_one(".description")
    return {
        "source_id": int(id_match.group(1)),
        "favorite_id": int(favorite_match.group(1)) if favorite_match else None,
        "title": title,
        "url": canonical_content_url(href, base_url),
        "image_url": urljoin(base_url, image_src) if image_src else None,
        "description": description.get_text(" ", strip=True) if description else None,
        "author": _linked_value(card, "mangaka"),
        "series": _linked_value(card, "seria"),
        "translator": _linked_value(card, "perevod"),
        "tags": tags,
        "favorited_at": parse_ru_date(added_match.group(1) if added_match else None),
        "published_at": parse_ru_date(published_match.group(1) if published_match else None),
        "views": _number(text, "Просмотров"),
        "downloads": _number(text, "Загрузок"),
        "comments": _number(text, "Комментариев"),
        "rating": rating,
    }


def parse_favorites_page(html: str, base_url: str) -> tuple[list[dict], int]:
    soup = BeautifulSoup(html, "html.parser")
    items = [item for card in soup.select("table.tbl2") if (item := parse_card(card, base_url))]

    total_pages = 1
    page_text = soup.get_text(" ", strip=True)
    match = re.search(r"Страница\s+\d+\s+из\s+(\d+)", page_text)
    if match:
        total_pages = int(match.group(1))
    return items, total_pages
