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

Use `-m` / `--mcover` to download the highest-resolution YouTube Music
thumbnail and embed it with Mutagen. By default, the video frame is used.
Playlist URLs download each track in order. For playlist downloads, `--output`
specifies the destination directory. Pass `--cookies PATH` to use a Netscape
cookies file with yt-dlp. Audio conversion still requires FFmpeg.
