from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pluto = load_module("test_pluto_provider", ROOT / "Provider Scripts" / "pluto.py")
base = load_module("test_pluto_base", ROOT / "Base Script" / "media_metadata_and_extras_getter_base.py")
URL = "https://pluto.tv/us/movies/5f88acce377682001a58c3cf/#open"
MOVIE = {
    "@type": "Movie", "@id": URL, "name": "Bad Santa",
    "description": "A movie synopsis.", "dateCreated": "2003-11-26T00:00:00Z",
    "duration": "PT1H32M", "contentRating": "R", "genre": "Comedy",
    "director": [{"name": "Terry Zwigoff"}],
    "actor": [{"name": "Billy Thornton"}],
    "image": {"url": "https://images.example/backdrop.jpg"},
}
HTML = (
    '<meta property="og:image" content="https://images.example/thumb.jpg">'
    f'<script type="application/ld+json">{json.dumps(MOVIE)}</script>'
)
PORTRAIT = "https://wwwimage-us.plutostatic.tv/thumbnails/photos/w800-q80/pplcrn/ptvm/episodes/604187c84a69b8001a394040/poster.jpg?format=webp"
MOVIE_WITH_ART = HTML + (
    '<script id="__NEXT_DATA__" type="application/json">'
    + json.dumps({"props": {"pageProps": {"dehydratedState": {"queries": [{"state": {"data": {
        "movieDetail": {"movie": {"id": "5f88acce377682001a58c3cf", "logo": ""},
                        "hero": {"srcSetPortrait": PORTRAIT, "standardImgForAllScreens": "https://images.example/backdrop.jpg"}}
    }}}]}}}})
    + '</script>'
)
SHOW_URL = "https://pluto.tv/us/shows/example-show/season/1/"
EPISODE_URL = "https://pluto.tv/us/shows/1550011/episode/60f5f9fe0bb675001324c3ee/"
SHOW_HTML = (
    '<meta property="og:image" content="https://images.example/wide.jpg">'
    '<script id="__NEXT_DATA__" type="application/json">'
    + json.dumps({"props": {"pageProps": {"episodeId": "", "dehydratedState": {"queries": [
        {"state": {"data": {"showHome": {"show": {"id": "1550011", "slug": "example-show",
            "title": "Example Show", "description": "Show plot", "genre": "Comedy",
            "regionalRatings": [{"rating": "TV-G"}]},
            "hero": {"standardImgForAllScreens": "https://images.example/backdrop.jpg",
                     "srcSetPortrait": "https://images.example/poster.jpg", "logo": "https://images.example/logo.png"}}}}},
        {"queryKey": ["full-episodes-pagination"], "state": {"data": {"pages": [
            {"fullEpisodes": {"episodes": [{"contentId": "60f5f9fe0bb675001324c3ee",
                "seasonNum": "1", "episodeNum": "1", "title": "Beginning", "description": "Episode plot",
                "airDateISO": "1960-10-02T16:00:00-08:00", "duration": "1560",
                "thumb": "https://images.example/episode.jpg",
                "href": "/shows/1550011/episode/60f5f9fe0bb675001324c3ee/"}]}}]}}},
    ]}}}})
    + '</script>'
)


class PlutoTests(unittest.TestCase):
    def test_public_movie_record_has_exact_title_and_id(self) -> None:
        item = pluto.parse_movie_html(URL, HTML)
        self.assertEqual(item["title"], "Bad Santa")
        self.assertEqual(item["year"], "2003")
        self.assertEqual(item["runtime_minutes"], "92")
        self.assertEqual(item["unique_ids"]["pluto"], "5f88acce377682001a58c3cf")
        self.assertEqual(item["thumb_url"], "https://images.example/thumb.jpg")
        self.assertEqual(pluto.parse_movie_html(URL, MOVIE_WITH_ART)["poster_url"], PORTRAIT)

    def test_rejects_unrelated_movie_record_and_series_url(self) -> None:
        unrelated = dict(MOVIE, **{"@id": "https://pluto.tv/us/movies/000000000000000000000000/"})
        html = f'<script type="application/ld+json">{json.dumps(unrelated)}</script>'
        with self.assertRaises(ValueError):
            pluto.parse_movie_html(URL, html)
        self.assertFalse(pluto.is_supported_url("https://pluto.tv/us/on-demand/series/example"))
        self.assertTrue(pluto.is_supported_url(SHOW_URL))
        self.assertTrue(pluto.is_supported_url(EPISODE_URL))

    def test_show_and_exact_episode_keep_poster_logo_and_placement(self) -> None:
        series = pluto.parse_show_html(SHOW_URL, SHOW_HTML)
        self.assertEqual(series["media_kind"], "series")
        self.assertEqual(series["poster_url"], "https://images.example/poster.jpg")
        self.assertEqual(series["logo_url"], "https://images.example/logo.png")
        self.assertEqual(series["series_episodes"][0]["episode"], "1")
        episode_html = SHOW_HTML.replace('"episodeId": ""', '"episodeId": "60f5f9fe0bb675001324c3ee"')
        episode = pluto.parse_show_html(EPISODE_URL, episode_html)
        self.assertEqual((episode["season_number"], episode["episode_number"]), ("1", "1"))
        self.assertEqual(episode["series_metadata"]["poster_url"], "https://images.example/poster.jpg")

    def test_normal_handoff_organizes_an_exact_show_episode(self) -> None:
        meta = base.metadata_from_provider_dict(pluto.parse_show_html(SHOW_URL, SHOW_HTML), detail_link=SHOW_URL)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            video = root / "Example Show.S01E01.mkv"
            video.write_bytes(b"video")
            with patch.object(base, "download_binary", return_value=None):
                saved = base.save_pluto_series_metadata(meta, {}, explicit_folder=str(video))
            self.assertTrue(saved)
            organized = root / "Example Show (1960)" / "Season 01" / "S01E01 Example Show - Beginning.mkv"
            self.assertEqual(organized.read_bytes(), b"video")
            self.assertTrue((root / "Example Show (1960)" / "tvshow.nfo").exists())
            self.assertTrue(organized.with_suffix(".nfo").exists())

    def test_movie_handoff_saves_portrait_poster_with_its_actual_webp_extension(self) -> None:
        meta = base.metadata_from_provider_dict(pluto.parse_movie_html(URL, MOVIE_WITH_ART), detail_link=URL)
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            with patch.object(base, "fetch_bytes", return_value=b"RIFFxxxxWEBPtest"):
                base.save_metadata_bundle_to_location(meta, folder, "Bad Santa (2003)")
            self.assertEqual((folder / "Bad Santa (2003)-poster.webp").read_bytes(), b"RIFFxxxxWEBPtest")
            self.assertFalse((folder / "Bad Santa (2003)-poster.jpg").exists())

    def test_handoff_places_movie_and_subtitle_in_normal_folder(self) -> None:
        meta = base.metadata_from_provider_dict(pluto.parse_movie_html(URL, HTML), detail_link=URL)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            video = root / "main_2026-12-03_10-57-05.mkv"
            subtitle = root / "main_2026-12-03_10-57-05.en.srt"
            video.write_bytes(b"video")
            subtitle.write_text("subtitle", encoding="utf-8")
            match = base.MediaMatch(root, video, video.stem, 100)
            organized = base.organize_pluto_movie(match, meta, {}, explicit_folder=str(video))
            self.assertEqual(organized.video_path, root / "Bad Santa (2003)" / "Bad Santa (2003).mkv")
            self.assertEqual(organized.video_path.read_bytes(), b"video")
            self.assertEqual((organized.folder / "Bad Santa (2003).en.srt").read_text(), "subtitle")


if __name__ == "__main__":
    unittest.main()
