# /// script
# requires-python = ">=3.15"
# dependencies = ["mutagen>=1.48.1", "rich>=15.0.0", "typer>=0.29.2", "yt-dlp>=2026.10.26"]
# ///

import base64
import logging
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

import typer
from mutagen import File as MutagenFILE
from mutagen import MutagenError
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from platformdirs import user_cache_path, user_music_path
from rich.console import Console
from rich.logging import RichHandler
from rich.pretty import pretty_repr
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TaskID,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.prompt import Confirm
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError, PagedList, sanitize_filename

from .ytmapi import fetch_track_metadata

app = typer.Typer(
    context_settings={
        "help_option_names": ["-h", "--help"],
    }
)
console = Console(stderr=True, force_terminal=True)
logger = logging.getLogger(__name__)


class YtDlpLogger:
    def debug(self, message: str) -> None:
        logger.debug("%s", message)

    def info(self, message: str) -> None:
        logger.info("%s", message)

    def warning(self, message: str) -> None:
        if message.startswith(
            "[youtube:tab] YouTube Music is not directly supported."
        ):
            return
        logger.warning("%s", message)

    def error(self, message: str) -> None:
        logger.error("%s", message)


class AudioFormat(str, Enum):
    mp3 = "mp3"
    m4a = "m4a"
    flac = "flac"
    opus = "opus"
    vorbis = "vorbis"


AUDIO_FILE_EXTENSIONS = {".mp3", ".m4a", ".flac", ".opus", ".ogg"}


def has_audio_extension(path: Path) -> bool:
    return (
        path.suffix.lower() in AUDIO_FILE_EXTENSIONS
        and not (path.exists() and path.is_dir())
    )


class SourceQuality(str, Enum):
    # Video + Audio
    video_high = "video_high"
    video_medium = "video_medium"
    video_low = "video_low"
    # Audio Only
    audio_high = "audio_high"
    audio_medium = "audio_medium"
    audio_low = "audio_low"


@dataclass(frozen=True)
class DownloadedTrack:
    track_index: int
    track_url: str
    info: Mapping[Any, Any]
    track_temp: Path
    source_path: Path


ALLOWED_HOSTNAMES = {
    "music.youtube.com",
    # "www.youtube.com",
    # "youtube.com",
    # "youtu.be"
}
SOURCE_FORMATS = {
    # Video + Audio
    SourceQuality.video_high: "247+bestaudio[ext=webm]/best",
    SourceQuality.video_medium: "247+bestaudio[ext=webm]/best",
    SourceQuality.video_low: "247+bestaudio[ext=webm]/worst",
    # Audio Only
    SourceQuality.audio_high: "bestaudio[ext=webm]/best",
    SourceQuality.audio_medium: "bestaudio[ext=webm]/best",
    SourceQuality.audio_low: "bestaudio[ext=webm]/worst",
}
AUDIO_ONLY_SOURCE_FORMATS = {
    SourceQuality.video_high: "bestaudio[ext=webm]/best",
    SourceQuality.video_medium: "bestaudio[ext=webm]/best",
    SourceQuality.video_low: "bestaudio[ext=webm]/worst",
    SourceQuality.audio_high: "bestaudio[ext=webm]/best",
    SourceQuality.audio_medium: "bestaudio[ext=webm]/best",
    SourceQuality.audio_low: "bestaudio[ext=webm]/worst",
}


def run_ffmpeg(ffmpeg: str, arguments: list[str], action: str) -> None:
    try:
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", *arguments],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as error:
        details = error.stderr.strip() or str(error)
        raise RuntimeError(f"{action} failed: {details}") from error


def download_cover(url: str) -> tuple[bytes, str]:
    try:
        with urlopen(url, timeout=30) as response:
            cover_data = response.read()
            content_type = response.headers.get_content_type()
    except (OSError, URLError) as error:
        raise RuntimeError(f"Cover download failed: {error}") from error

    if cover_data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif cover_data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    else:
        raise RuntimeError(
            f"Unsupported cover image type: {content_type or 'unknown'}."
        )
    return cover_data, mime


def embed_cover(audio_path: Path, cover_data: bytes, mime: str) -> None:
    if not isinstance(audio_path, Path):
        raise TypeError("audio_path must be a pathlib.Path.")
    if not isinstance(cover_data, bytes):
        raise TypeError("cover_data must be bytes.")
    if mime not in {"image/jpeg", "image/png"}:
        raise TypeError("mime must be image/jpeg or image/png.")

    audio = MutagenFILE(audio_path)
    if audio is None:
        raise TypeError(f"Unsupported audio file type: {audio_path}")

    if isinstance(audio, MP3):
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        if tags is None:
            raise TypeError("Mutagen did not initialize MP3 ID3 tags.")
        tags.delall("APIC")
        tags.add(
            APIC(
                encoding=3,
                mime=mime,
                type=3,
                desc="Cover (front)",
                data=cover_data,
            )
        )
        audio.save(v2_version=3)
    elif isinstance(audio, MP4):
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        if tags is None:
            raise TypeError("Mutagen did not initialize MP4 tags.")
        image_format = (
            MP4Cover.FORMAT_JPEG if mime == "image/jpeg" else MP4Cover.FORMAT_PNG
        )
        tags["covr"] = [MP4Cover(cover_data, imageformat=image_format)]
        audio.save()
    elif isinstance(audio, FLAC):
        picture = Picture()
        picture.type = 3
        picture.mime = mime
        picture.desc = "Cover (front)"
        picture.data = cover_data
        audio.clear_pictures()
        audio.add_picture(picture)
        audio.save()
    elif isinstance(audio, (OggOpus, OggVorbis)):
        picture = Picture()
        picture.type = 3
        picture.mime = mime
        picture.desc = "Cover (front)"
        picture.data = cover_data
        audio["metadata_block_picture"] = [
            base64.b64encode(picture.write()).decode("ascii")
        ]
        audio.save()
    else:
        raise TypeError(
            f"Cover embedding is not supported for {audio_path.suffix} files."
        )


def playlist_video_id(entry: Mapping[Any, Any]) -> str | None:
    video_id = entry.get("id")
    if video_id:
        return str(video_id)

    entry_url = entry.get("url") or entry.get("webpage_url")
    if not entry_url:
        return None
    video_ids = parse_qs(urlparse(str(entry_url)).query).get("v")
    return video_ids[0] if video_ids and video_ids[0] else None


def download_track_source(
    track_url: str,
    track_index: int,
    ydl_options: dict[str, Any],
    temporary_path: Path,
) -> DownloadedTrack:
    track_temp = temporary_path / f"track-{track_index:04d}"
    track_temp.mkdir()
    options = {**ydl_options, "outtmpl": str(track_temp / "%(title)s.%(ext)s")}
    with YoutubeDL(cast(Any, options)) as ydl:
        info = ydl.extract_info(track_url, download=True)

    logger.debug("yt-dlp track info:\n%s", pretty_repr(info))
    if not isinstance(info, Mapping):
        raise TypeError(f"yt-dlp returned invalid track metadata for {track_url}.")
    if info.get("_type") == "playlist":
        raise RuntimeError("Expected one track, but yt-dlp returned a playlist.")

    source_path = None
    source_candidates: list[object] = [info.get("filepath"), info.get("_filename")]
    requested_downloads = info.get("requested_downloads") or []
    if isinstance(requested_downloads, list):
        source_candidates.extend(
            download.get("filepath")
            for download in requested_downloads
            if isinstance(download, Mapping)
        )
    for candidate in source_candidates:
        if not isinstance(candidate, (Path, str)) or not candidate:
            continue
        path = Path(candidate)
        if not path.is_absolute():
            path = track_temp / path
        if path.is_file():
            source_path = path
            break
    if source_path is None:
        source_files = [
            path
            for path in track_temp.iterdir()
            if path.is_file() and path.suffix != ".part"
        ]
        if not source_files:
            raise RuntimeError(f"yt-dlp produced no media file for {track_url}.")
        source_path = source_files[0]

    return DownloadedTrack(
        track_index=track_index,
        track_url=track_url,
        info=info,
        track_temp=track_temp,
        source_path=source_path,
    )


def process_track(
    downloaded: DownloadedTrack,
    track_entry: Mapping[Any, Any],
    songinfo: Mapping[Any, Any],
    is_playlist: bool,
    audio_format: AudioFormat,
    mcover: bool,
    output: Path | None,
    output_dir: Path,
    force: bool,
    ffmpeg: str,
) -> Path | None:
    track_url = downloaded.track_url
    track_temp = downloaded.track_temp
    info = downloaded.info
    source_path = downloaded.source_path

    logger.debug("songinfo:\n%s", pretty_repr(songinfo))
    if mcover:
        cover_url = songinfo.get("track_thumbbest")
        if not isinstance(cover_url, str) or not cover_url:
            raise RuntimeError(
                f"YouTube Music did not provide a cover thumbnail for {track_url}."
            )
        logger.info("Downloading the highest-resolution YouTube Music cover.")
        cover_data, cover_mime = download_cover(cover_url)
    else:
        cover_path = track_temp / "cover.png"
        logger.info("Extracting the video frame as cover art.")
        run_ffmpeg(
            ffmpeg,
            [
                "-y",
                "-ss",
                "0",
                "-i",
                str(source_path),
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                str(cover_path),
            ],
            "Cover extraction",
        )
        cover_data = cover_path.read_bytes()
        cover_mime = "image/png"

    title = (
        sanitize_filename(
            str(info.get("title") or track_entry.get("title") or source_path.stem)
        ).strip()
        or "audio"
    )
    extension = "ogg" if audio_format is AudioFormat.vorbis else audio_format.value
    if is_playlist or output is None:
        output_path = output_dir / f"{title}.{extension}"
    elif has_audio_extension(output):
        output_path = (
            output
            if output.suffix.lower() == f".{extension}"
            else output.with_suffix(f".{extension}")
        )
    else:
        output_path = output_dir / f"{title}.{extension}"

    converted_path = track_temp / f"converted.{extension}"
    audio_codecs = {
        AudioFormat.mp3: ["-c:a", "libmp3lame", "-b:a", "192k"],
        AudioFormat.m4a: ["-c:a", "aac", "-b:a", "192k"],
        AudioFormat.flac: ["-c:a", "flac"],
        AudioFormat.opus: ["-c:a", "libopus", "-b:a", "160k"],
        AudioFormat.vorbis: ["-c:a", "libvorbis", "-q:a", "5"],
    }
    conversion_args = ["-n", "-i", str(source_path), "-map", "0:a:0"]
    conversion_args.extend(
        [
            "-map_metadata",
            "0",
            *audio_codecs[audio_format],
        ]
    )
    if audio_format is AudioFormat.mp3:
        conversion_args.extend(["-id3v2_version", "3"])
    conversion_args.append(str(converted_path))

    logger.info(
        "Converting to [green]%s[reset] and embedding metadata and cover art.",
        audio_format.value.upper(),
    )
    try:
        run_ffmpeg(ffmpeg, conversion_args, "Audio conversion")
        embed_cover(converted_path, cover_data, cover_mime)
        metsong: Any = MutagenFILE(converted_path, easy=True)
        if metsong is None:
            raise RuntimeError(f"Could not read converted audio: {converted_path}")
        metadata = {
            "title": songinfo.get("title"),
            "artist": songinfo.get("artist"),
            "album": songinfo.get("album"),
            "albumartist": songinfo.get("album_artist"),
            "tracknumber": songinfo.get("track"),
            "date": songinfo.get("year"),
        }
        for key, value in metadata.items():
            if value is not None:
                metsong[key] = str(value)
        metsong.save()
    except (MutagenError, OSError) as error:
        raise RuntimeError(f"Audio tagging failed for {track_url}: {error}") from error

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        logger.info("Output already exists: [cyan]%s", output_path)
        if not force and not Confirm.ask(
            f"[bold yellow]Overwrite[/] [yellow]{output_path}[/]?",
            console=console,
            default=True,
        ):
            console.print("[yellow]Skipped; the existing file was kept.[/]")
            return None
        if force:
            logger.warning("Replacing existing output because --force was set.")
    try:
        shutil.move(str(converted_path), str(output_path))
    except PermissionError as error:
        raise RuntimeError(
            f"Cannot replace {output_path}; close any app using it and retry."
        ) from error
    logger.info(
        "Download complete: "
        f"[cyan bold][link='{Path(output_path)}']{output_path}[/]"
    )
    return output_path


def process_downloaded_tracks(
    downloaded_tracks: list[tuple[DownloadedTrack, Mapping[Any, Any]]],
    failures: list[str],
    track_count: int,
    is_playlist: bool,
    listing: Mapping[Any, Any],
    output_root: Path,
    output: Path | None,
    audio_format: AudioFormat,
    mcover: bool,
    force: bool,
    ffmpeg: str,
) -> None:
    for failure in failures:
        logger.error("Track download failed: %s", failure)

    if not downloaded_tracks:
        if failures:
            raise RuntimeError(
                f"Downloaded 0 tracks; {len(failures)} track(s) failed."
            )
        raise RuntimeError("No tracks were downloaded.")

    prepared_tracks: list[
        tuple[DownloadedTrack, Mapping[Any, Any], Mapping[Any, Any]]
    ] = []
    for downloaded, entry in downloaded_tracks:
        try:
            songinfo = fetch_track_metadata(downloaded.track_url)
            prepared_tracks.append((downloaded, entry, songinfo))
        except (
            DownloadError,
            MutagenError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as error:
            if not is_playlist:
                raise
            failure = f"{entry.get('title') or downloaded.track_url}: {error}"
            failures.append(failure)
            logger.error("Track metadata failed: %s", failure)

    if is_playlist and prepared_tracks:
        first_songinfo = prepared_tracks[0][2]
        folder_title = (
            listing.get("title")
            or first_songinfo.get("album")
            or first_songinfo.get("title")
            or "playlist"
        )
        folder_title = str(folder_title).strip()
        album_prefix = "Album - "
        if folder_title.casefold().startswith(album_prefix.casefold()):
            folder_title = folder_title[len(album_prefix) :].strip()
        folder_name = sanitize_filename(folder_title).strip() or "playlist"
        output_dir = output_root / folder_name
        output_dir.mkdir(parents=True, exist_ok=True)
    else:
        output_dir = output_root

    completed = 0
    skipped = 0
    for downloaded, entry, songinfo in prepared_tracks:
        logger.info(
            "Processing track %d of %d: %s",
            downloaded.track_index,
            track_count,
            entry.get("title") or downloaded.info.get("title") or "audio",
        )
        try:
            result = process_track(
                downloaded=downloaded,
                track_entry=entry,
                songinfo=songinfo,
                is_playlist=is_playlist,
                audio_format=audio_format,
                mcover=mcover,
                output=output,
                output_dir=output_dir,
                force=force,
                ffmpeg=ffmpeg,
            )
            if result is not None:
                completed += 1
            else:
                skipped += 1
        except (
            DownloadError,
            MutagenError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as error:
            if not is_playlist:
                raise
            failure = f"{entry.get('title') or downloaded.track_url}: {error}"
            failures.append(failure)
            logger.error("Track processing failed: %s", failure)

    if failures:
        raise RuntimeError(
            f"Processed {completed} track(s); {len(failures)} track(s) failed."
        )
    if completed == 0 and skipped == 0:
        raise RuntimeError("No tracks were processed.")
    if skipped and completed == 0:
        logger.info("All existing files were kept.")


def downloader(
    url: str,
    audio_format: AudioFormat,
    quality: SourceQuality,
    mcover: bool,
    source_format: str | None,
    output: Path | None,
    force: bool,
    debug: bool,
    cookies: Path | None,
):
    parsed_url = urlparse(url)

    if (
        parsed_url.scheme not in {"http", "https"}
        or parsed_url.hostname not in ALLOWED_HOSTNAMES
    ):
        raise typer.BadParameter(
            "URL must be a YouTube Music link on music.youtube.com."
        )
    is_playlist_url = (
        parsed_url.path.rstrip("/") == "/playlist"
        and bool(parse_qs(parsed_url.query).get("list"))
    )
    if (
        not mcover
        and source_format is None
        and quality
        in {
            SourceQuality.audio_high,
            SourceQuality.audio_medium,
            SourceQuality.audio_low,
        }
    ):
        raise typer.BadParameter(
            "Video-frame covers require a video_* quality; use --mcover for audio-only sources."
        )
    if cookies is not None and not cookies.is_file():
        raise typer.BadParameter(f"Cookie file does not exist: {cookies}")

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        console.print("[bold red]ffmpeg was not found on PATH.[/]")
        raise typer.Exit(code=1)

    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    logger.addHandler(
        RichHandler(console=console, show_time=False, show_path=False, markup=True)
    )
    logger.propagate = False
    js_runtime = next(
        (runtime for runtime in ("deno", "node", "bun") if shutil.which(runtime)),
        None,
    )
    if js_runtime is None:
        logger.warning(
            "No supported JavaScript runtime found; YouTube may require Deno or Node.js."
        )

    base_options: dict[str, Any] = {
        "logger": YtDlpLogger(),
        "quiet": True,
        "colors": False,
        "verbose": debug,
        "remote_components": ["ejs:github"],
        "js_runtimes": {js_runtime: {}} if js_runtime else {},
    }
    if cookies is not None:
        base_options["cookiefile"] = str(cookies)

    try:
        listing_options = {
            **base_options,
            "extract_flat": "in_playlist",
            "noplaylist": not is_playlist_url,
        }
        with YoutubeDL(cast(Any, listing_options)) as ydl:
            listing = ydl.extract_info(url, download=False)
        if not isinstance(listing, dict):
            raise TypeError("yt-dlp returned invalid playlist metadata.")
        logger.debug("yt-dlp listing:\n%s", pretty_repr(listing))

        is_playlist = is_playlist_url or listing.get("_type") == "playlist"
        if is_playlist:
            raw_entries = listing.get("entries") or []
            if isinstance(raw_entries, PagedList):
                entries = [
                    raw_entries[index] for index in range(len(raw_entries))
                ]
            else:
                entries = raw_entries
        else:
            entries = [listing]

        track_entries: list[tuple[int, Mapping[Any, Any], str]] = []
        for index, entry in enumerate(entries, start=1):
            if not isinstance(entry, Mapping):
                continue
            video_id = playlist_video_id(entry)
            if video_id:
                track_entries.append((index, entry, video_id))
        if not track_entries:
            raise RuntimeError("No downloadable tracks were found at this URL.")

        if is_playlist and output is not None:
            if has_audio_extension(output):
                raise typer.BadParameter(
                    "--output must be a directory when downloading a playlist."
                )
            output_root = output
        else:
            output_root = (
                output.parent
                if output is not None and has_audio_extension(output)
                else output or user_music_path() / "vytmdl"
            )
        output_root.mkdir(parents=True, exist_ok=True)

        logger.info("Found %d track(s).", len(track_entries))
        failures: list[str] = []
        downloaded_tracks: list[tuple[DownloadedTrack, Mapping[Any, Any]]] = []
        with tempfile.TemporaryDirectory(
            prefix="ytmusic-", dir=user_cache_path("vytmdl", ensure_exists=True)
        ) as temporary_dir:
            temporary_path = Path(temporary_dir)
            with Progress(
                TextColumn("[green bold]DL[reset] {task.description}"),
                BarColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                TimeRemainingColumn(),
                console=console,
            ) as progress:
                tasks: dict[str, TaskID] = {}

                def update_progress(data: dict[str, Any]) -> None:
                    filename = data.get("filename")
                    status = data.get("status")
                    if not filename or status not in {"downloading", "finished"}:
                        return

                    filename = str(filename)
                    downloaded = data.get("downloaded_bytes", 0)
                    total = data.get("total_bytes") or data.get("total_bytes_estimate")
                    if status == "finished" and not total:
                        total = downloaded
                    task_id = tasks.get(filename)
                    if task_id is None:
                        task_id = progress.add_task(Path(filename).name, total=total)
                        tasks[filename] = task_id
                    progress.update(task_id, total=total, completed=downloaded)

                ydl_options = {
                    **base_options,
                    "format": source_format
                    or (
                        AUDIO_ONLY_SOURCE_FORMATS[quality]
                        if mcover
                        else SOURCE_FORMATS[quality]
                    ),
                    "postprocessors": [{"key": "FFmpegMetadata"}],
                    "progress_hooks": [update_progress],
                    "noplaylist": True,
                }
                logger.info("Downloading source audio for %d track(s).", len(track_entries))
                for track_index, entry, video_id in track_entries:
                    track_url = f"https://music.youtube.com/watch?v={video_id}"
                    try:
                        downloaded = download_track_source(
                            track_url=track_url,
                            track_index=track_index,
                            ydl_options=ydl_options,
                            temporary_path=temporary_path,
                        )
                        downloaded_tracks.append((downloaded, entry))
                    except (
                        DownloadError,
                        MutagenError,
                        OSError,
                        RuntimeError,
                        TypeError,
                        ValueError,
                    ) as error:
                        if not is_playlist:
                            raise
                        failure = f"{entry.get('title') or video_id}: {error}"
                        failures.append(failure)
            process_downloaded_tracks(
                downloaded_tracks=downloaded_tracks,
                failures=failures,
                track_count=len(track_entries),
                is_playlist=is_playlist,
                listing=listing,
                output_root=output_root,
                output=output,
                audio_format=audio_format,
                mcover=mcover,
                force=force,
                ffmpeg=ffmpeg,
            )
    except (
        DownloadError,
        MutagenError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as error:
        console.print(f"[bold red]Download failed:[/] {error}")
        raise typer.Exit(code=1) from error


@app.command()
def vytmdl(
    url: str = typer.Argument(..., help="YT Music URL Link."),
    audio_format: Annotated[
        AudioFormat, typer.Option("--format", "-F", help="Output audio format.")
    ] = AudioFormat.m4a,
    quality: Annotated[
        SourceQuality,
        typer.Option(
            "--quality",
            "-Q",
            help=(
                "Source quality preset. Video+audio sources are only downloaded "
                "for video-frame covers; thumbnail covers use audio-only."
            ),
        ),
    ] = SourceQuality.video_high,
    video_frame: bool = typer.Option(
        False,
        "--video-frame",
        "-vf",
        help="Extract cover art from the video frame instead of using the YouTube Music thumbnail.",
    ),
    source_format: str | None = typer.Option(
        None,
        "--source-format",
        "-S",
        help="Custom yt-dlp source selector, e.g. '248+251'.",
    ),
    cookies: Annotated[
        Path | None,
        typer.Option(
            "--cookies",
            help="Path to a Netscape-format cookies file for yt-dlp.",
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Audio file path with an audio extension, or an output directory.",
        ),
    ] = None,
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Replace an existing output without asking.",
    ),
    debug: bool = typer.Option(False, "--debug", help="Show detailed yt-dlp logs."),
) -> None:
    """
    CLI to download YTM audio using yt-dlp. and embed with cover, metadata. like a good audio file.
    """
    downloader(
        url=url,
        audio_format=audio_format,
        quality=quality,
        mcover=not video_frame,
        source_format=source_format,
        output=output,
        force=force,
        debug=debug,
        cookies=cookies,
    )


def main():
    app()


if __name__ == "__main__":
    app()
