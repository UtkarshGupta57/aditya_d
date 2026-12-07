# YouTube Video Downloader Telegram Bot

A Telegram bot built with **Python**, **yt-dlp**, **ffmpeg**, and **python-telegram-bot** that downloads YouTube videos (with resolution picker) or MP3 audio, automatically compresses videos over Telegram's 50 MB bot upload limit, and includes an HTTP health endpoint for free cloud hosting.

## Features
- Send any YouTube URL (`youtube.com`, `youtu.be`, `youtube.com/shorts`)
- Inline buttons for **Auto Best (≤50 MB)**, **1080p / 720p / 480p / 360p (MP4)**, and **Audio (MP3 192 kbps)**
- Automatic `ffmpeg` audio+video merging and smart re-encoding if a video exceeds 49 MB
- Automatic cleanup of temporary files after sending
- Built-in `/health` HTTP server (port `7860` by default, or `$PORT`) so it runs on free PaaS platforms

---

## 1. Create Your Telegram Bot Token
1. Open [@BotFather](https://t.me/BotFather) on Telegram.
2. Send `/newbot`, choose a name and username.
3. Copy the **Bot Token**.

---

## 2. Run Locally

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux/macOS:
# source .venv/bin/activate

pip install -r requirements.txt
copy .env.example .env
# Edit .env and set BOT_TOKEN=your_token_here
python bot.py
```

*(Requires `ffmpeg` installed and on your `PATH`.)*

---

## 3. Host for Free (Recommended: Hugging Face Spaces)

Hugging Face Spaces gives you a **free Docker container** (2 vCPU, 16 GB RAM, no credit card required) which easily handles `ffmpeg` video merging and compression.

1. Create a free account on [Hugging Face](https://huggingface.co/).
2. Click **New Space** → choose **Docker** (Blank) → **Public** or **Private** → **Free CPU basic**.
3. Upload all project files (`bot.py`, `downloader.py`, `requirements.txt`, `Dockerfile`) to the Space (via web UI or `git push`).
4. Go to **Space Settings → Variables and secrets → New secret**:
   - Name: `BOT_TOKEN`
   - Value: your Telegram bot token
5. *(Optional, if YouTube blocks cloud IP)*: Add another secret named `YOUTUBE_COOKIES` containing your Netscape-format `cookies.txt` content.
6. Wait ~2 minutes for the Docker build to finish. Your bot is now live!
   - *(Tip: Free Spaces sleep after 48 hours without HTTP traffic. You can add a free monitor on [UptimeRobot](https://uptimerobot.com/) pinging your Space's `https://<user>-<space>.hf.space/health` URL every 30 minutes to keep it awake.)*

### Alternative Free Host: Render
1. Push this repo to GitHub.
2. On [Render](https://render.com/), create a **New Web Service** → connect your repo → choose **Docker** → **Free** plan.
3. Add environment variable `BOT_TOKEN`.
4. Note: Render's free tier has 512 MB RAM and sleeps after 15 minutes of inactivity (use 480p/720p or MP3 to stay within 512 MB RAM, and UptimeRobot on `/health` if you want it awake).
