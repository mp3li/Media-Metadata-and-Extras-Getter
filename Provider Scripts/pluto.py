#!/usr/bin/env python3
"""On-demand metadata from Pluto TV's public title pages."""

from __future__ import annotations

import json
import re
import subprocess
import urllib.parse
from html.parser import HTMLParser
from typing import Any


NAME = "Pluto TV"
TITLE_PATH = re.compile(r"/(?:[a-z]{2}/)?movies/([0-9a-f]{24})/?$", re.I)
SHOW_PATH = re.compile(r"/(?:[a-z]{2}/)?shows/([^/]+)(?:/season/(\d+)|/episode/([0-9a-f]{24}))?/?$", re.I)


def is_supported_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and parsed.netloc.casefold() in {"pluto.tv", "www.pluto.tv"} and bool(TITLE_PATH.fullmatch(parsed.path) or SHOW_PATH.fullmatch(parsed.path))


class PageData(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_json = False
        self.json_blocks: list[str] = []
        self.current_json: list[str] = []
        self.meta: dict[str, str] = {}
        self.next_data = ""
        self.in_next_data = False

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        values = dict(attributes)
        if tag == "script" and values.get("type") == "application/ld+json":
            self.in_json = True
            self.current_json = []
        if tag == "script" and values.get("id") == "__NEXT_DATA__":
            self.in_next_data = True
            self.current_next_data: list[str] = []
        if tag == "meta":
            key = values.get("property") or values.get("name") or ""
            if key and values.get("content"):
                self.meta[key] = values["content"] or ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            if self.in_json:
                self.json_blocks.append("".join(self.current_json))
            self.in_json = False
            if self.in_next_data:
                self.next_data = "".join(self.current_next_data)
            self.in_next_data = False

    def handle_data(self, data: str) -> None:
        if self.in_json:
            self.current_json.append(data)
        if self.in_next_data:
            self.current_next_data.append(data)


def _page_data(page: PageData) -> dict[str, Any]:
    if not page.next_data:
        return {}
    try:
        return json.loads(page.next_data)["props"]["pageProps"]
    except (ValueError, KeyError, TypeError):
        return {}


def _query_data(props: dict[str, Any], key: str) -> Any:
    for query in (props.get("dehydratedState") or {}).get("queries", []):
        data = (query.get("state") or {}).get("data") or {}
        if isinstance(data, dict) and key in data:
            return data[key]
    return {}


def _actual_art(value: Any) -> str:
    url = str(value or "")
    return url if url.startswith("https://") and "carousel-fallback" not in url else ""


def _people(value: Any) -> list[str]:
    records = value if isinstance(value, list) else [value]
    return [record["name"].strip() for record in records if isinstance(record, dict) and isinstance(record.get("name"), str) and record["name"].strip()]


def _minutes(value: Any) -> str:
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?", str(value or ""))
    return str(int(match.group(1) or 0) * 60 + int(match.group(2) or 0)) if match else ""


def parse_movie_html(url: str, html: str) -> dict[str, Any]:
    if not TITLE_PATH.fullmatch(urllib.parse.urlparse(url).path):
        raise ValueError("Pluto TV metadata requires a movie title URL.")
    identifier = TITLE_PATH.fullmatch(urllib.parse.urlparse(url).path).group(1)
    page = PageData()
    page.feed(html)
    detail = _query_data(_page_data(page), "movieDetail")
    movie_detail = detail.get("movie") or {} if isinstance(detail, dict) else {}
    hero = detail.get("hero") or {} if isinstance(detail, dict) else {}
    if movie_detail and str(movie_detail.get("id")) != identifier:
        movie_detail, hero = {}, {}
    movies: list[dict[str, Any]] = []
    for block in page.json_blocks:
        try:
            record = json.loads(block)
        except json.JSONDecodeError:
            continue
        records = record if isinstance(record, list) else [record]
        movies.extend(item for item in records if isinstance(item, dict) and item.get("@type") == "Movie")
    matching = [item for item in movies if identifier in str(item.get("@id") or item.get("url") or "")]
    if len(matching) != 1 or not str(matching[0].get("name") or "").strip():
        raise ValueError("Pluto TV did not expose one matching movie record on this page.")
    movie = matching[0]
    image = movie.get("image")
    fanart = image.get("url", "") if isinstance(image, dict) else image if isinstance(image, str) else ""
    date = str(movie.get("dateCreated") or "")
    genre = movie.get("genre")
    genres = [x.strip() for x in (genre if isinstance(genre, list) else [genre]) if isinstance(x, str) and x.strip()]
    title = str(movie["name"]).strip()
    plot = str(movie.get("description") or "").strip()
    return {
        "source_url": url, "source_site": NAME, "media_kind": "movie", "title": title,
        "plot": plot, "outline": plot, "year": date[:4] if re.match(r"^\d{4}", date) else "",
        "runtime_minutes": _minutes(movie.get("duration")),
        "content_rating": str(movie.get("contentRating") or "").strip(),
        "genres": genres, "directors": _people(movie.get("director")),
        "actors": [{"name": name, "role": ""} for name in _people(movie.get("actor"))],
        "fanart_url": _actual_art(hero.get("standardImgForAllScreens")) or str(fanart or ""),
        "thumb_url": page.meta.get("og:image", ""),
        "poster_url": _actual_art(hero.get("srcSetPortrait")),
        "logo_url": _actual_art(movie_detail.get("logo")) or _actual_art(hero.get("logo")),
        "trailer_url": "", "production_label": "Provider",
        "tags": [NAME, "Provider: Pluto TV"],
        "unique_ids": {"pluto": identifier},
        "extra_fields": {"Pluto TV movie ID": [identifier]},
    }


def parse_show_html(url: str, html: str) -> dict[str, Any]:
    path = urllib.parse.urlparse(url).path
    match = SHOW_PATH.fullmatch(path)
    if not match or not is_supported_url(url):
        raise ValueError("Pluto TV metadata requires a show or episode title URL.")
    page = PageData()
    page.feed(html)
    props = _page_data(page)
    detail = _query_data(props, "showHome")
    show = detail.get("show") or {} if isinstance(detail, dict) else {}
    hero = detail.get("hero") or {} if isinstance(detail, dict) else {}
    if not show or not show.get("title") or not show.get("id"):
        raise ValueError("Pluto TV did not expose a matching show record on this page.")
    if match.group(1) not in {str(show.get("id")), str(show.get("slug"))}:
        raise ValueError("Pluto TV show identity did not match the requested page.")
    episodes: list[dict[str, str]] = []
    pagination: dict[str, Any] = {}
    for query in (props.get("dehydratedState") or {}).get("queries", []):
        if (query.get("queryKey") or [None])[0] == "full-episodes-pagination":
            pagination = (query.get("state") or {}).get("data") or {}
            break
    for batch in pagination.get("pages", []) if isinstance(pagination, dict) else []:
        for item in (batch.get("fullEpisodes") or {}).get("episodes", []):
            if not isinstance(item, dict) or not str(item.get("seasonNum") or "").isdigit() or not str(item.get("episodeNum") or "").isdigit():
                continue
            href = str(item.get("href") or "")
            episodes.append({
                "id": str(item.get("contentId") or ""), "season": str(item["seasonNum"]),
                "episode": str(item["episodeNum"]), "title": str(item.get("title") or ""),
                "description": str(item.get("description") or ""),
                "date": str(item.get("airDateISO") or ""),
                "duration": str(int(item.get("duration") or 0) // 60) if str(item.get("duration") or "").isdigit() else "",
                "image": _actual_art(item.get("thumb")),
                "url": urllib.parse.urljoin(url, href),
            })
    dates = sorted(x["date"][:4] for x in episodes if re.match(r"^\d{4}", x["date"]))
    year = str(show.get("premiereDate") or "")[:4] or (dates[0] if dates else "")
    rating = (show.get("regionalRatings") or [{}])[0]
    series_url = urllib.parse.urljoin(url, f"/us/shows/{show.get('slug') or show['id']}/")
    series = {
        "source_url": series_url, "source_site": NAME, "media_kind": "series",
        "title": str(show["title"]), "show_title": str(show["title"]),
        "plot": str(show.get("description") or ""), "outline": str(show.get("description") or ""),
        "year": year, "series_start_year": year, "series_end_year": "",
        "genres": [show["genre"]] if show.get("genre") else [],
        "content_rating": str(rating.get("rating") or "") if isinstance(rating, dict) else "",
        "poster_url": _actual_art(hero.get("srcSetPortrait")),
        "fanart_url": _actual_art(hero.get("standardImgForAllScreens")),
        "logo_url": _actual_art(show.get("logo")) or _actual_art(hero.get("logo")),
        "thumb_url": page.meta.get("og:image", ""),
        "production_label": "Provider", "tags": [NAME, "Provider: Pluto TV"],
        "unique_ids": {"pluto": str(show["id"])},
        "extra_fields": {"Pluto TV show ID": [str(show["id"])]},
        "series_episodes": episodes,
    }
    requested_id = match.group(3) or str(props.get("episodeId") or "")
    if requested_id:
        selected = next((item for item in episodes if item["id"] == requested_id), None)
        if not selected:
            raise ValueError("Pluto TV did not expose the requested episode and its season placement.")
        return {
            **series, "source_url": url, "media_kind": "episode",
            "season_number": selected["season"], "episode_number": selected["episode"],
            "episode_title": selected["title"], "plot": selected["description"],
            "outline": selected["description"], "thumb_url": selected["image"],
            "unique_ids": {"pluto": selected["id"]}, "series_metadata": series,
        }
    return series


def extract_metadata(url: str, timeout: int = 25) -> dict[str, Any]:
    if not is_supported_url(url):
        raise ValueError("Pluto TV metadata requires an on-demand title URL.")
    completed = subprocess.run(
        ["/usr/bin/curl", "--fail", "--location", "--silent", "--show-error", "--compressed", "--max-time", str(timeout), url],
        capture_output=True, text=True, timeout=timeout + 5, check=False,
    )
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or "Pluto TV did not return a public title page.")
    return parse_movie_html(url, completed.stdout) if TITLE_PATH.fullmatch(urllib.parse.urlparse(url).path) else parse_show_html(url, completed.stdout)
