# /// script
# requires-python = ">=3.15"
# dependencies = ["mutagen>=1.48.1", "rich>=15.0.0", "typer>=0.29.2", "yt-dlp>=2026.10.26"]
# ///

import base64
import logging
import shutil
import subprocess
import tempfile
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.error import URLError
from urllib.parse import urlparse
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
from yt_dlp.utils import DownloadError, sanitize_filename

from .ytmapi import fetch_track_metadata

app = typer.Typer(
    context_settings={
        "help_option_names": ["-h", "--help"],
    }
)
console = Console(stderr=True, force_terminal=True)
logger = logging.getLogger(__name__)


class AudioFormat(str, Enum):
    mp3 = "mp3"
    m4a = "m4a"
    flac = "flac"
    opus = "opus"
    vorbis = "vorbis"


class SourceQuality(str, Enum):
    # Video + Audio
    video_high = "video_high"
    video_medium = "video_medium"
    video_low = "video_low"
    # Audio Only
    audio_high = "audio_high"
    audio_medium = "audio_medium"
    audio_low = "audio_low"


ALLOWED_HOSTNAMES = {
    "music.youtube.com",
    # "www.youtube.com",
    # "youtube.com",
    # "youtu.be"
}
SOURCE_FORMATS = {
    # Video + Audio
    SourceQuality.video_high: "136+bestaudio[ext=webm]/best",
    SourceQuality.video_medium: "136+bestaudio[ext=webm]/best",
    SourceQuality.video_low: "136+bestaudio[ext=webm]/worst",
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


def downloader(
    url: str,
    audio_format: AudioFormat,
    quality: SourceQuality,
    mcover: bool,
    source_format: str | None,
    output: Path | None,
    force: bool,
    debug: bool,
):
    parsed_url = urlparse(url)

    if (
        parsed_url.scheme not in {"http", "https"}
        or parsed_url.hostname not in ALLOWED_HOSTNAMES
    ):
        raise typer.BadParameter(
            "URL must be a YouTube Music link on music.youtube.com."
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

    output_dir = output.parent if output is not None else user_music_path() / "vytmdl"

    output_dir.mkdir(parents=True, exist_ok=True)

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

    try:
        songinfo = fetch_track_metadata(url)
        with tempfile.TemporaryDirectory(
            prefix="ytmusic-", dir=user_cache_path("vytmdl", ensure_exists=True)
        ) as temporary_dir:
            temporary_path = Path(temporary_dir)
            logger.info("Downloading source audio and metadata.")
            with Progress(
                TextColumn("[green bold]DL[reset] {task.description}"),
                BarColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                TimeRemainingColumn(),
                console=console,
            ) as progress:
                tasks: dict[str, TaskID] = {}

                def update_progress(data: dict) -> None:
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

                options: dict[str, Any] = {
                    "format": source_format
                    or (
                        AUDIO_ONLY_SOURCE_FORMATS[quality]
                        if mcover
                        else SOURCE_FORMATS[quality]
                    ),
                    "outtmpl": str(temporary_path / "%(title)s.%(ext)s"),
                    "postprocessors": [{"key": "FFmpegMetadata"}],
                    "progress_hooks": [update_progress],
                    "logger": logging,
                    "quiet": True,
                    "colors": False,
                    "verbose": debug,
                    "noplaylist": True,
                    "playlist_items": "1",
                    "remote_components": ["ejs:github"],
                    "js_runtimes": {js_runtime: {}} if js_runtime else {},
                }

                with YoutubeDL(cast(Any, options)) as ydl:
                    info = ydl.extract_info(url, download=True)

            if info.get("_type") == "playlist":
                raise RuntimeError(
                    "Playlist URLs are not supported yet; provide a single track URL."
                )

            source_files = [path for path in temporary_path.iterdir() if path.is_file()]
            if not source_files:
                raise RuntimeError("yt-dlp did not produce a media file.")
            source_path = source_files[0]
            if mcover:
                cover_url = songinfo.get("track_thumbbest")
                if not cover_url:
                    raise RuntimeError(
                        "YouTube Music did not provide a cover thumbnail."
                    )
                logger.info("Downloading the highest-resolution YouTube Music cover.")
                cover_data, cover_mime = download_cover(cover_url)
            else:
                cover_path = temporary_path / "cover.png"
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
                sanitize_filename(str(info.get("title") or source_path.stem)).strip()
                or "audio"
            )
            extension = (
                "ogg" if audio_format is AudioFormat.vorbis else audio_format.value
            )
            if output is None:
                output_path = output_dir / f"{title}.{extension}"
            elif output.suffix.lower() == f".{extension}":
                output_path = output
            elif output.suffix:
                output_path = output.with_suffix(f".{extension}")
            else:
                output_path = output.with_name(f"{output.name}.{extension}")
            converted_path = temporary_path / f"converted.{extension}"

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
            except (MutagenError, OSError) as error:
                raise RuntimeError(f"Cover embedding failed: {error}") from error

            if output_path.exists():
                logger.warning("File already exists: [cyan]%s", output_path)
                if not force and not Confirm.ask(
                    f"[bold yellow]QN[reset] [red bold]Overwrite[reset] [yellow]{output_path}[/]?",
                    console=console,
                    default=True,
                ):
                    console.print("[yellow]Cancelled; the existing file was kept.[/]")
                    return
                if force:
                    logger.warning("Replacing existing output because --force was set.")
            converted_path.replace(output_path)

        logger.debug("songinfo:\n%s", pretty_repr(songinfo))
        if songinfo:
            metsong: Any = MutagenFILE(output_path, easy=True)
            if metsong is None:
                raise RuntimeError(f"Could not read converted audio: {output_path}")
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

        logger.info(
            "Download complete: "
            f"[cyan bold][link='{Path(output_path)}']{output_path}[/]"
        )

    except (DownloadError, RuntimeError, TypeError, ValueError) as error:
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
                "for frame covers; -m uses audio-only."
            ),
        ),
    ] = SourceQuality.video_high,
    mcover: bool = typer.Option(
        False,
        "--mcover",
        "-m",
        help="Use the highest-resolution YouTube Music thumbnail instead of a video frame.",
    ),
    source_format: str | None = typer.Option(
        None,
        "--source-format",
        "-S",
        help="Custom yt-dlp source selector, e.g. '248+251'.",
    ),
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output file path; its extension follows --format.",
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
        mcover=mcover,
        source_format=source_format,
        output=output,
        force=force,
        debug=debug,
    )


def main():
    app()


if __name__ == "__main__":
    app()
