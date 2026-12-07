import asyncio
import os
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import yt_dlp

DOWNLOAD_ROOT = Path("downloads")
TELEGRAM_MAX_BYTES = 49 * 1024 * 1024  # 49 MB safe margin under Telegram's 50 MB bot limit

YOUTUBE_URL_RE = re.compile(
    r"^(https?://)?(www\.|m\.|music\.)?(youtube\.com/(watch\?v=|shorts/|live/|embed/)|youtu\.be/)[\w\-]+",
    re.IGNORECASE,
)


@dataclass
class VideoInfo:
    url: str
    title: str
    duration: int
    uploader: str
    thumbnail: Optional[str]
    available_heights: list[int]


@dataclass
class DownloadResult:
    file_path: Path
    job_dir: Path
    title: str
    uploader: str
    duration: int
    is_audio: bool
    compressed: bool = False


def is_valid_youtube_url(text: str) -> bool:
    return bool(YOUTUBE_URL_RE.match(text.strip()))


def extract_youtube_url(text: str) -> Optional[str]:
    for token in text.strip().split():
        if is_valid_youtube_url(token):
            if not token.startswith(("http://", "https://")):
                return f"https://{token}"
            return token
    return None


def _get_cookie_file() -> Optional[str]:
    env_path = os.getenv("COOKIES_FILE")
    if env_path and Path(env_path).is_file():
        return env_path
    default_path = Path("cookies.txt")
    if default_path.is_file():
        return str(default_path)
    return None


def _base_ydl_opts() -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    cookie_file = _get_cookie_file()
    if cookie_file:
        opts["cookiefile"] = cookie_file
    return opts


def format_duration(seconds: int) -> str:
    if not seconds:
        return "0:00"
    hrs, rem = divmod(int(seconds), 3600)
    mins, secs = divmod(rem, 60)
    if hrs:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _fetch_info_sync(url: str) -> VideoInfo:
    opts = _base_ydl_opts()
    opts["skip_download"] = True

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    heights = sorted(
        {
            int(fmt["height"])
            for fmt in info.get("formats", [])
            if fmt.get("height") and fmt.get("vcodec") != "none"
        },
        reverse=True,
    )

    return VideoInfo(
        url=info.get("webpage_url") or url,
        title=info.get("title") or "YouTube Video",
        duration=int(info.get("duration") or 0),
        uploader=info.get("uploader") or "YouTube",
        thumbnail=info.get("thumbnail"),
        available_heights=heights,
    )


async def fetch_video_info(url: str) -> VideoInfo:
    return await asyncio.to_thread(_fetch_info_sync, url)


def _compress_to_fit_telegram(input_path: Path, duration: int) -> Path:
    """Re-encode video with ffmpeg so the output fits under Telegram's 50 MB limit."""
    if duration <= 0:
        duration = 60

    # Target ~44 MB total (video + 96kbps audio)
    target_total_bits = 44 * 1024 * 1024 * 8
    audio_bitrate = 96_000
    video_bitrate = max(int((target_total_bits / duration) - audio_bitrate), 120_000)

    compressed_path = input_path.with_name(f"{input_path.stem}_tg.mp4")
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-b:v",
        str(video_bitrate),
        "-maxrate",
        str(int(video_bitrate * 1.2)),
        "-bufsize",
        str(video_bitrate * 2),
        "-vf",
        "scale='min(1280,iw)':-2",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-movflags",
        "+faststart",
        str(compressed_path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return compressed_path


def _download_sync(
    url: str,
    quality: str,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> DownloadResult:
    job_dir = DOWNLOAD_ROOT / uuid.uuid4().hex
    job_dir.mkdir(parents=True, exist_ok=True)
    out_tmpl = str(job_dir / "%(title).80s.%(ext)s")

    last_reported = {"pct": -1}

    def hook(d: dict) -> None:
        if not progress_cb:
            return
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            if total > 0:
                pct = int(downloaded * 100 / total)
                if pct - last_reported["pct"] >= 15 or pct == 100:
                    last_reported["pct"] = pct
                    progress_cb(f"⏳ Downloading... {pct}%")
        elif status == "finished":
            progress_cb("🔧 Processing with ffmpeg...")

    opts = _base_ydl_opts()
    opts["outtmpl"] = out_tmpl
    opts["progress_hooks"] = [hook]
    opts["restrictfilenames"] = True

    is_audio = quality == "audio"

    if is_audio:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    elif quality == "best_50mb":
        opts["format"] = (
            "bestvideo[filesize<42M][ext=mp4]+bestaudio[filesize<8M][ext=m4a]/"
            "best[filesize<48M][ext=mp4]/bestvideo[height<=720]+bestaudio/best"
        )
        opts["merge_output_format"] = "mp4"
    else:
        height = int(quality)
        opts["format"] = (
            f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best"
        )
        opts["merge_output_format"] = "mp4"

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)

    files = [p for p in job_dir.iterdir() if p.is_file()]
    if not files:
        raise FileNotFoundError("Download finished but no output file was found.")

    output_file = max(files, key=lambda p: p.stat().st_size)
    duration = int(info.get("duration") or 0)
    compressed = False

    if not is_audio and output_file.stat().st_size > TELEGRAM_MAX_BYTES:
        if progress_cb:
            progress_cb("📦 File > 50 MB — compressing with ffmpeg for Telegram...")
        compressed_file = _compress_to_fit_telegram(output_file, duration)
        if compressed_file.stat().st_size <= TELEGRAM_MAX_BYTES:
            output_file.unlink(missing_ok=True)
            output_file = compressed_file
            compressed = True
        else:
            compressed_file.unlink(missing_ok=True)
            raise ValueError(
                "Video is still larger than Telegram's 50 MB bot limit even after compression. "
                "Try a lower quality or Audio (MP3)."
            )

    if is_audio and output_file.stat().st_size > TELEGRAM_MAX_BYTES:
        raise ValueError(
            "Audio file exceeds Telegram's 50 MB bot upload limit."
        )

    return DownloadResult(
        file_path=output_file,
        job_dir=job_dir,
        title=info.get("title") or "YouTube Video",
        uploader=info.get("uploader") or "YouTube",
        duration=duration,
        is_audio=is_audio,
        compressed=compressed,
    )


async def download_media(
    url: str,
    quality: str,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> DownloadResult:
    return await asyncio.to_thread(_download_sync, url, quality, progress_cb)


def cleanup_job(job_dir: Path) -> None:
    shutil.rmtree(job_dir, ignore_errors=True)
