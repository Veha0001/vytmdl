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

By default, the highest-resolution YouTube Music thumbnail is downloaded and
embedded with Mutagen. Use `--video-frame` / `-vf` to extract cover art from
the video instead.
Playlist URLs download all source tracks first, then process them into a
playlist/album-named folder without track-number prefixes. For playlists,
`--output` sets the destination root. For a single track, `--output` is a file
only when it has a recognized audio extension; otherwise it is a directory.
Pass `--cookies PATH` to use a Netscape-format cookies file with yt-dlp. Audio
conversion still requires FFmpeg.
