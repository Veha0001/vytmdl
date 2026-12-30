import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from vytmdl.app import (
    AUDIO_FILE_EXTENSIONS,
    AudioFormat,
    DEFAULT_FOLDER_TEMPLATE,
    app,
    confirm_overwrite,
    folder_for_track,
    load_config,
)
from vytmdl.ytmapi import THUMBNAIL_SIZES, _best_thumbnail_url


class FolderTemplateTests(unittest.TestCase):
    def test_default_template_uses_artist_and_album_folders(self):
        path = folder_for_track(
            DEFAULT_FOLDER_TEMPLATE,
            {
                "artist_name": "Track Artist",
                "album_artist": "Album Artist",
                "album": "Example Album",
            },
            Path("music"),
        )

        self.assertEqual(path, Path("music") / "Album Artist" / "Example Album")

    def test_album_artists_template_alias_uses_album_artist(self):
        path = folder_for_track(
            "{album_artists}/{album_name}",
            {
                "artist_name": "Track Artist",
                "album_artist": "Album Artist",
                "album": "Example Album",
            },
            Path("music"),
        )

        self.assertEqual(path, Path("music") / "Album Artist" / "Example Album")

    def test_template_falls_back_to_artist_and_track_title(self):
        path = folder_for_track(
            "{artist_name}/{album_name}",
            {"artist": "Example Artist", "title": "Single"},
            Path("music"),
        )

        self.assertEqual(path, Path("music") / "Example Artist" / "Single")

    def test_template_rejects_unknown_fields(self):
        with self.assertRaisesRegex(ValueError, "Invalid folder template"):
            folder_for_track("{missing}", {}, Path("music"))

    def test_template_cannot_escape_output_root(self):
        path = folder_for_track("../{album_name}", {"album": "Album"}, Path("music"))

        self.assertEqual(path, Path("music") / "Unknown" / "Album")


class ConfigTests(unittest.TestCase):
    def test_loads_folder_and_cover_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "template_folder": "{artist_name}/{album_name}",
                        "cover_quality": 226,
                    }
                ),
                encoding="utf-8",
            )

            config = load_config(config_path, no_config_file=False)

        self.assertEqual(config["template_folder"], "{artist_name}/{album_name}")
        self.assertEqual(config["cover_quality"], 226)


class ThumbnailTests(unittest.TestCase):
    thumbnails = [
        {"url": "small", "width": 60, "height": 60},
        {"url": "120", "width": 120, "height": 120},
        {"url": "180", "width": 180, "height": 180},
        {"url": "medium", "width": 226, "height": 226},
        {"url": "302", "width": 302, "height": 302},
        {"url": "large", "width": 544, "height": 544},
    ]

    def test_selects_largest_available_thumbnail_under_size_limit(self):
        self.assertEqual(_best_thumbnail_url(self.thumbnails, max_size=302), "302")

    def test_uses_largest_thumbnail_when_size_limit_is_omitted(self):
        self.assertEqual(_best_thumbnail_url(self.thumbnails), "large")

    def test_uses_smallest_available_thumbnail_below_smallest_limit(self):
        self.assertEqual(_best_thumbnail_url(self.thumbnails, max_size=30), "small")

    def test_supported_cover_quality_values_match_ytmusicapi_sizes(self):
        self.assertEqual(THUMBNAIL_SIZES, (60, 120, 180, 226, 302, 544))


class CliTests(unittest.TestCase):
    def test_rejects_cover_quality_not_reported_by_ytmusicapi(self):
        result = CliRunner().invoke(
            app,
            ["https://music.youtube.com/watch?v=video", "--cover-quality", "90"],
        )

        self.assertEqual(result.exit_code, 2)
        self.assertIn("Invalid value", result.output)

    def test_help_shows_cover_sizes_and_defaults_with_requested_metavars(self):
        result = CliRunner().invoke(app, ["--help"])
        help_output = re.sub(r"[\s│]+", " ", result.output)

        self.assertEqual(result.exit_code, 0)
        self.assertIn("<int>", help_output)
        self.assertIn("60, 120, 180, 226, 302, 544", help_output)
        self.assertIn("[default: 544]", help_output)
        self.assertIn("<mp3|m4a>", help_output)

    def test_config_quality_is_default_but_cli_value_overrides_it(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text('{"cover_quality": 226}', encoding="utf-8")
            runner = CliRunner()

            with patch("vytmdl.app.downloader") as downloader:
                configured_result = runner.invoke(
                    app,
                    [
                        "https://music.youtube.com/watch?v=video",
                        "--config",
                        str(config_path),
                    ],
                )
                explicit_result = runner.invoke(
                    app,
                    [
                        "https://music.youtube.com/watch?v=video",
                        "--config",
                        str(config_path),
                        "--cover-quality",
                        "120",
                    ],
                )

        self.assertEqual(configured_result.exit_code, 0)
        self.assertEqual(explicit_result.exit_code, 0)
        self.assertEqual(downloader.call_args_list[0].kwargs["thumbnail_size"], 226)
        self.assertEqual(downloader.call_args_list[1].kwargs["thumbnail_size"], 120)

    def test_overwrite_notice_and_prompt_are_separate(self):
        path = Path("song.m4a")
        with (
            patch("vytmdl.app.Confirm.ask", return_value=False) as confirm,
            patch("vytmdl.app.console") as console,
            self.assertLogs("vytmdl.app", level="INFO") as logs,
        ):
            result = confirm_overwrite(path)

        self.assertFalse(result)
        self.assertEqual(logs.output, ['INFO:vytmdl.app:File exists: "song.m4a".'])
        confirm.assert_called_once_with(
            "[bold green]〉[/] Would you like to overwrite?",
            console=console,
            default=False,
            show_default=False,
        )

class AudioFormatTests(unittest.TestCase):
    def test_supported_audio_formats_include_all_existing_types(self):
        self.assertEqual(
            {audio_format.value for audio_format in AudioFormat},
            {"mp3", "m4a", "flac", "opus", "vorbis"},
        )
        self.assertEqual(
            AUDIO_FILE_EXTENSIONS, {".mp3", ".m4a", ".flac", ".opus", ".ogg"}
        )


if __name__ == "__main__":
    unittest.main()
