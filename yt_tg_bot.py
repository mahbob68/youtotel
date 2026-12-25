name: YouTube Hashtags to Telegram Channel

on:
  schedule:
    - cron: '0 */3 * * *'   # اجرای خودکار هر ۳ ساعت یک بار
  workflow_dispatch:
    inputs:
      tag:
        description: 'جستجوی یک هشتگ خاص (اختیاری - خالی بماند همه ۵ هشتگ بررسی می‌شوند)'
        required: false
        default: ''
      max_videos:
        description: 'حداکثر تعداد ویدیو در این اجرا (پیش‌فرض 5)'
        required: false
        default: ''

permissions:
  contents: write

concurrency:
  group: yt-hashtags-telegram
  cancel-in-progress: false

jobs:
  run-tg-bot:
    runs-on: ubuntu-latest
    timeout-minutes: 25
    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.12'

      - name: Set up Deno (JS runtime for yt-dlp)
        uses: denoland/setup-deno@v2

      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip "yt-dlp[default]" requests
          command -v ffmpeg >/dev/null 2>&1 || (sudo apt-get update && sudo apt-get install -y ffmpeg)

      - name: Run YouTube to Telegram Bot
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
          YT_COOKIES_TXT: ${{ secrets.YT_COOKIES_TXT }}
          OVERRIDE_TAG: ${{ github.event.inputs.tag }}
          OVERRIDE_MAX_VIDEOS: ${{ github.event.inputs.max_videos }}
        run: python yt_tg_bot.py

      - name: Save Sent History
        if: always()
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          if [ -f tg_sent_history.json ]; then
            git add tg_sent_history.json
          fi
          git diff --staged --quiet || (git commit -m "Update Telegram sent videos history" && git pull --rebase && git push)
