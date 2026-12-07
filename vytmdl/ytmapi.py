# TRY ytmusicapi for metadata

from urllib.parse import parse_qs, urlparse

from ytmusicapi import YTMusic

yt = YTMusic()


def _artist_names(artists: list[dict]) -> str:
    return ", ".join(
        artist["name"]
        for artist in artists
        if artist.get("name")
    )


def fetch_track_metadata(url: str) -> dict:
    video_id = parse_qs(urlparse(url).query)["v"][0]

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
        "track_thumbbest": track["thumbnail"][-1]["url"],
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
                _artist_names(album["artists"])
                if album.get("artists")
                else None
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
