# Vytmdl

**noreply**

### Install
```bash
pip install git+https://github.com/Veha0001/vytmdl
```

### Usage
```bash
vytmdl "https://music.youtube.com/watch?v=VIDEO_ID"
```

By default, only the source audio is downloaded, and the highest-resolution
YouTube Music thumbnail is embedded as cover art. Use `--iframe` / `-vf` to
download video with its audio and extract a frame for the cover instead.

Tracks are saved under `~/Music/vytmdl/{album_artists}/{album_name}` by
default.
Customize the folder structure with `--template-folder`, for example:

```bash
vytmdl --template-folder "{album_artists}/{album_name}" "https://music.youtube.com/watch?v=VIDEO_ID"
```

The template supports `{artist_name}`, `{artist}`, `{album_name}`, `{album}`,
`{album_artist}`, and `{album_artists}`. Both album-artist fields use YouTube
Music's album artist, falling back to the track artist. Missing album metadata
falls back to the track title.
Use `--cover-quality PIXELS` to select a thumbnail dimension reported by
ytmusicapi. Accepted values are `60`, `120`, `180`, `226`, `302`, and `544`.
For example, `--cover-quality 226` selects up to a 226-pixel thumbnail. The
default is `544`. If that exact size is unavailable for a track, the largest
available size below it is used (or the smallest available size if none are
below). This setting does not alter video-frame covers selected with `--iframe`.

`--format` supports `mp3`, `m4a`, `flac`, `opus`, and `vorbis` (default:
`m4a`).

Settings can also be stored in the platform's user config directory as
`vytmdl\config.json` on Windows or `vytmdl/config.json` on macOS/Linux:

```json
{
  "template_folder": "{album_artists}/{album_name}",
  "cover_quality": 226
}
```

Pass `--config-path PATH` to load a config from another location or
`--no-config-file` to ignore the config file. Command-line options override
config values. Playlist URLs use the same per-track folder template. For a
playlist, `--output` sets the destination root. For a single track, `--output`
is a file only when it has a recognized audio extension; otherwise it is a
directory. Pass `--cookies PATH` to use a Netscape-format cookies file with
yt-dlp. Audio conversion still requires FFmpeg.
