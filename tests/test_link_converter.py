"""
tests/test_link_converter.py
────────────────────────────
Pruebas unitarias para la lógica central de LinkConverter.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

from PIL import Image

from apps.link_converter.downloader import (
    DownloadStatus,
    DownloadWorker,
    MetadataWorker,
    build_format_selector,
    convert_and_save_image,
    ensure_unique_path,
    format_duration,
    parse_error,
    sanitize_filename,
)
from apps.link_converter.i18n import set_language, t
from apps.link_converter.link_converter_window import extract_valid_urls
from apps.link_converter.platform_detector import detect_platform, is_audio_only
from core.config import APP_VERSION
from core.updater import (
    _select_release_asset,
    extract_version_from_tag,
    get_current_version,
    is_newer_version,
    parse_version_tuple,
)


# ── platform_detector ────────────────────────────────────────────────────────
def test_detect_platform_no_false_positives():
    # netflix.com y box.com contienen "x.com" como subcadena, pero NO son X/Twitter
    name, icon, ctype, _ = detect_platform("https://www.netflix.com/watch/12345")
    assert name == "URL detectada"
    assert icon is None
    assert ctype == "any"

    name_box, _, _, _ = detect_platform("https://app.box.com/s/abcdef")
    assert name_box == "URL detectada"


def test_detect_platform_known_hosts():
    assert detect_platform("https://www.twitch.tv/videos/123")[1] == "twitch.png"
    assert detect_platform("https://x.com/user/status/123")[0] == "X / Twitter"
    assert detect_platform("https://youtu.be/dQw4w9WgXcQ")[0] == "YouTube"
    assert is_audio_only("https://soundcloud.com/artist/track") is True
    assert detect_platform("https://example.com/photo.webp?size=lg")[2] == "image"


# ── downloader: format selector & helpers ────────────────────────────────────
def test_format_selector_prioritizes_bestvideo_over_progressive():
    sel_best = build_format_selector("video", "mp4", "best", has_ffmpeg=True)
    assert sel_best.index("bestvideo") < sel_best.index("/best[ext=mp4]")

    sel_1080 = build_format_selector("video", "mp4", "1080", has_ffmpeg=True)
    assert "bestvideo[height<=1080]" in sel_1080
    assert sel_1080.index("bestvideo") < sel_1080.index("/best[height<=1080]")

    sel_no_ff = build_format_selector("video", "mp4", "720", has_ffmpeg=False)
    assert "bestvideo" not in sel_no_ff
    assert "height<=720" in sel_no_ff

    assert build_format_selector("audio", "mp3", "best", has_ffmpeg=True) == "bestaudio/best"


def test_convert_and_save_image_real_transcoding(tmp_path: Path):
    # Crear un PNG RGBA en memoria
    buf = io.BytesIO()
    Image.new("RGBA", (32, 32), (255, 0, 0, 128)).save(buf, format="PNG")
    raw_png = buf.getvalue()

    jpg_dest = str(tmp_path / "out.jpg")
    convert_and_save_image(raw_png, jpg_dest, "jpg")
    with Image.open(jpg_dest) as saved:
        assert saved.format == "JPEG"
        assert saved.mode == "RGB"

    webp_dest = str(tmp_path / "out.webp")
    convert_and_save_image(raw_png, webp_dest, "webp")
    with Image.open(webp_dest) as saved:
        assert saved.format == "WEBP"


def test_filename_and_duration_helpers(tmp_path: Path):
    assert sanitize_filename('Video: "Test" / 2026?') == "Video_ _Test_ _ 2026_"
    assert sanitize_filename("   ...") == "archivo"

    first = tmp_path / "clip.mp4"
    first.write_bytes(b"123")
    unique = ensure_unique_path(str(first))
    assert os.path.basename(unique) == "clip (1).mp4"

    assert format_duration(0) == ""
    assert format_duration(65) == "1:05"
    assert format_duration(3661) == "1:01:01"


def test_parse_error_extracts_human_message():
    assert "privado" in parse_error("ERROR: Sign in to confirm your age or login required").lower()
    assert "red" in parse_error("URLError: timed out").lower()
    assert parse_error("WARNING: foo\nERROR: Custom failure") == "Custom failure"


def test_metadata_playlist_non_youtube_does_not_fabricate_yt_url():
    worker = MetadataWorker("https://vimeo.com/showcase/123")
    info = {
        "title": "Showcase",
        "extractor_key": "VimeoShowcase",
        "entries": [
            {"id": "999", "title": "Missing URL entry"},
            {"id": "888", "url": "https://vimeo.com/888", "title": "Valid Vimeo"},
        ],
    }
    items = worker._parse_info_dict(info)
    assert len(items) == 1
    assert items[0].url == "https://vimeo.com/888"


def test_download_status_enum_members():
    assert DownloadStatus.PENDING != DownloadStatus.DOWNLOADING
    assert DownloadStatus.DONE.value == "done"


# ── URL extraction ───────────────────────────────────────────────────────────
def test_extract_valid_urls_preserves_commas_and_deduplicates():
    raw = (
        "https://example.com/img/w_800,h_600/pic.jpg\n"
        "httpxyz://bad\n"
        "not-a-url\n"
        "https://example.com/img/w_800,h_600/pic.jpg "
        "https://youtu.be/abc123"
    )
    urls = extract_valid_urls(raw)
    assert urls == [
        "https://example.com/img/w_800,h_600/pic.jpg",
        "https://youtu.be/abc123",
    ]


# ── i18n ─────────────────────────────────────────────────────────────────────
def test_i18n_languages_and_formatting():
    set_language("en")
    assert t("btn_download_all", count=3) == "Download All (3)"
    set_language("es")
    assert t("btn_download_all", count=3) == "Descargar Todo (3)"
    set_language(None)


# ── updater ──────────────────────────────────────────────────────────────────
def test_updater_version_and_asset_selection():
    assert parse_version_tuple("v1.2.10-beta") == (1, 2, 10)
    assert is_newer_version("1.1.8", "1.2.0") is True
    assert is_newer_version("1.1.8", "1.1.8") is False
    assert extract_version_from_tag("release-v2.0.1") == "2.0.1"

    assets = [
        {"name": "LinkConverter.zip", "browser_download_url": "https://example.com/app.zip", "size": 1024},
        {"name": "LinkConverter-Setup.exe", "browser_download_url": "https://example.com/setup.exe", "size": 2048},
    ]
    url_std, name_std, _ = _select_release_asset(assets, portable_mode=False)
    assert name_std == "LinkConverter-Setup.exe" and url_std.endswith("setup.exe")

    url_port, name_port, _ = _select_release_asset(assets, portable_mode=True)
    assert name_port == "LinkConverter.zip" and url_port.endswith("app.zip")


def test_config_version_matches_version_json():
    assert APP_VERSION == f"v{get_current_version()}"


def test_cleanup_partial_files_only_removes_matching_stem(tmp_path: Path):
    target_part = tmp_path / "My Video [abc].mp4.part"
    target_ytdl = tmp_path / "My Video [abc].mp4.ytdl"
    sibling_part = tmp_path / "Other Video [xyz].mp4.part"
    final_file = tmp_path / "My Video [abc].mp4"
    for p in (target_part, target_ytdl, sibling_part, final_file):
        p.write_bytes(b"data")

    worker = DownloadWorker("https://youtu.be/abc", output_dir=str(tmp_path))
    worker._handle_output_line(f"TARGET:{final_file}")
    worker._cleanup_partial_files()

    assert not target_part.exists()
    assert not target_ytdl.exists()
    assert sibling_part.exists()
    assert final_file.exists()


def test_worker_done_guard_prevents_double_error():
    worker = DownloadWorker("https://youtu.be/abc")
    errors: list[str] = []
    worker.error.connect(errors.append)

    worker._on_ytdlp_proc_error(None)
    worker._on_ytdlp_finished(1, None)
    assert len(errors) == 1
