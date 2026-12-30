# TRY ytmusicapi for metadata

from typing import Literal
from urllib.parse import parse_qs, urlparse

from ytmusicapi import YTMusic

yt = YTMusic()

THUMBNAIL_SIZES = (60, 120, 180, 226, 302, 544)
ThumbnailSize = Literal[60, 120, 180, 226, 302, 544]


def _artist_names(artists: list[dict]) -> str:
    return ", ".join(artist["name"] for artist in artists if artist.get("name"))


def _best_thumbnail_url(
    thumbnails: list[dict], max_size: int | None = None
) -> str | None:
    thumbnails = thumbnails or []
    candidates = [
        (index, thumbnail)
        for index, thumbnail in enumerate(thumbnails)
        if thumbnail.get("url")
    ]
    if not candidates:
        return None

    def dimensions(item: tuple[int, dict]) -> tuple[int, int, int]:
        index, thumbnail = item
        try:
            width = int(thumbnail.get("width") or 0)
            height = int(thumbnail.get("height") or 0)
        except (TypeError, ValueError):
            width = height = 0
        return width, height, index

    sized_candidates = [item for item in candidates if min(dimensions(item)[:2]) > 0]
    if sized_candidates:
        candidates = sized_candidates

    if max_size is not None and sized_candidates:
        within_limit = [
            item for item in candidates if max(dimensions(item)[:2]) <= max_size
        ]
        candidates = within_limit or [
            min(
                candidates,
                key=lambda item: (
                    max(dimensions(item)[:2]),
                    dimensions(item)[0] * dimensions(item)[1],
                    item[0],
                ),
            )
        ]

    _, thumbnail = max(
        candidates,
        key=lambda item: (
            dimensions(item)[0] * dimensions(item)[1],
            dimensions(item)[2],
        ),
    )
    return thumbnail["url"]


def fetch_track_metadata(url: str, thumbnail_size: int | None = None) -> dict:
    video_ids = parse_qs(urlparse(url).query).get("v")
    if not video_ids or not video_ids[0]:
        raise ValueError("YouTube Music URL is missing a video ID.")
    video_id = video_ids[0]

    watch: dict = yt.get_watch_playlist(video_id)
    track = watch["tracks"][0]

    artists = track.get("artists", [])
    artist = artists[0] if artists else {}

    metadata = {
        "video_id": video_id,
        "url": f"https://music.youtube.com/watch?v={video_id}",
        "title": track.get("title"),
        "artist": _artist_names(artists) if artists else None,
        "album": None,
        "album_artist": None,
        "track": None,
        "track_total": None,
        "album_id": None,
        "playlist_id": None,
        "year": None,
        "artist_id": artist.get("id"),
        "artist_name": artist.get("name"),
        "artist_url": (
            f"https://music.youtube.com/channel/{artist['id']}"
            if artist.get("id")
            else None
        ),
        "track_thumbbest": _best_thumbnail_url(
            track.get("thumbnail", []), max_size=thumbnail_size
        ),
        "thumbnails_urls": track.get("thumbnail", []),
    }

    album_info = track.get("album")

    # Not an album release
    if not album_info:
        return metadata

    album_id = album_info.get("id")

    if not album_id:
        return metadata

    try:
        album = yt.get_album(album_id)
    except (KeyError, TypeError, ValueError):
        return metadata

    metadata.update(
        {
            "album": album.get("title"),
            "album_artist": (
                _artist_names(album["artists"]) if album.get("artists") else None
            ),
            "track_total": album.get("trackCount"),
            "album_id": album_id,
            "playlist_id": album.get("audioPlaylistId"),
            "year": album.get("year"),
        }
    )

    metadata["track"] = next(
        (
            index
            for index, album_track in enumerate(
                album.get("tracks", []),
                start=1,
            )
            if album_track.get("videoId") == video_id
        ),
        None,
    )
    if metadata["track"] is None:
        metadata["track"] = next(
            (
                i
                for i, album_track in enumerate(album["tracks"], start=1)
                if album_track.get("title") == track.get("title")
            ),
            None,
        )

    return metadata
