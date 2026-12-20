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
from urllib.parse import urlparse

import typer
from mutagen import File as MutagenFILE
from mutagen import MutagenError
from mutagen.flac import Picture
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from platformdirs import user_cache_path, user_music_path
from rich.console import Console
from rich.logging import RichHandler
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


class Quality(str, Enum):
    # Video + Audio
    vhi = "vid_high"
    vme = "vid_medium"
    vlw = "vid_low"
    # Audio Only
    ahi = "adi_high"
    ame = "adi_medium"
    alw = "adi_low"


ALLOWED_HOSTNAMES = {
    "music.youtube.com",
    # "www.youtube.com",
    # "youtube.com",
    # "youtu.be"
}
SOURCE_FORMATS = {
    # Video + Audio
    Quality.vhi: "136+bestaudio[ext=webm]/best",
    Quality.vme: "136+bestaudio[ext=webm]/best",
    Quality.vlw: "136+bestaudio[ext=webm]/worst",
    # Audio Only
    Quality.ahi: "bestaudio[ext=webm]/best",
    Quality.ame: "bestaudio[ext=webm]/best",
    Quality.alw: "bestaudio[ext=webm]/worst",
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


def downloader(
    url: str,
    audio_format: AudioFormat,
    quality: Quality,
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
        with tempfile.TemporaryDirectory(
            prefix="ytmusic-", dir=user_cache_path("vytmdl", ensure_exists=True)
        ) as temporary_dir:
            temporary_path = Path(temporary_dir)
            logger.info("Downloading source audio, video, and metadata.")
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
                    "format": source_format or SOURCE_FORMATS[quality],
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
            ffmpeg_embeds_cover = audio_format in {
                AudioFormat.mp3,
                AudioFormat.m4a,
                AudioFormat.flac,
            }
            cover_codec = ""
            conversion_args = ["-n", "-i", str(source_path)]
            if ffmpeg_embeds_cover:
                cover_codec = (
                    "mjpeg"
                    if audio_format in {AudioFormat.mp3, AudioFormat.m4a}
                    else "copy"
                )
                conversion_args.extend(
                    [
                        "-i",
                        str(cover_path),
                        "-map",
                        "0:a:0",
                        "-map",
                        "1:v:0",
                    ]
                )
            else:
                conversion_args.extend(["-map", "0:a:0"])

            conversion_args.extend(
                [
                    "-map_metadata",
                    "0",
                    *audio_codecs[audio_format],
                ]
            )
            if ffmpeg_embeds_cover:
                conversion_args.extend(
                    [
                        "-c:v",
                        cover_codec,
                        "-disposition:v:0",
                        "attached_pic",
                        "-metadata:s:v:0",
                        "title=Album cover",
                        "-metadata:s:v:0",
                        "comment=Cover (front)",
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
                if not ffmpeg_embeds_cover:
                    picture = Picture()
                    picture.type = 3
                    picture.mime = "image/png"
                    picture.desc = "Cover (front)"
                    picture.data = cover_path.read_bytes()
                    audio = (
                        OggOpus(converted_path)
                        if audio_format is AudioFormat.opus
                        else OggVorbis(converted_path)
                    )
                    audio["metadata_block_picture"] = [
                        base64.b64encode(picture.write()).decode("ascii")
                    ]
                    audio.save()
            except (MutagenError, OSError) as error:
                raise RuntimeError(f"Cover embedding failed:WARNING {error}") from error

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

        songinfo: dict = fetch_track_metadata(url)
        logger.debug(songinfo.keys())
        if songinfo != None:
            metsong: Any = MutagenFILE(output_path, easy=True)
            metsong["title"] = songinfo["title"]
            if (songinfo["track"] or songinfo["albumartist"] or songinfo["year"]) != None:
                metsong["tracknumber"] = str(songinfo["track"])
                metsong["albumartist"] = songinfo["album_artist"]
                metsong["date"] = str(songinfo["year"])
            metsong.save()

        logger.info(
            "Download complete: "
            f"[cyan bold][link='{Path(output_path)}']{output_path}[/]"
        )

    except (DownloadError, RuntimeError) as error:
        console.print(f"[bold red]Download failed:[/] {error}")
        raise typer.Exit(code=1) from error


@app.command()
def vytmdl(
    url: str = typer.Argument(..., help="YT Music URL Link."),
    audio_format: Annotated[
        AudioFormat, typer.Option("--format", "-F", help="Output audio format.")
    ] = AudioFormat.m4a,
    quality: Annotated[
        Quality,
        typer.Option(
            "--quality",
            "-Q",
            help="Presets for source quality.",
        ),
    ] = Quality.vhi,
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
        source_format=source_format,
        output=output,
        force=force,
        debug=debug,
    )


def main():
    app()


if __name__ == "__main__":
    app()
