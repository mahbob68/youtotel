import datetime
import hashlib
import json
import os
import random
import re
import socket
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import requests
import yt_dlp

socket.setdefaulttimeout(60)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "tg_config.json"
HISTORY_FILE = BASE_DIR / "tg_sent_history.json"

TELEGRAM_MAX_MB = 49.5  # سقف ارسال ربات تلگرام ۵۰ مگابایت است
TELEGRAM_MAX_CAPTION = 1024


def log_out(text: str) -> None:
    now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3, minutes=30)
    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')} IRST] {text}", flush=True)


def load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def append_unique(lst: list, value: str, max_len: int = 10000) -> list:
    if value and value not in lst:
        lst.append(value)
    return lst[-max_len:]


def file_sha256(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def prepare_yt_cookies(raw_text: str, out_path: Path) -> Path | None:
    text = (raw_text or "").lstrip("\ufeff").strip()
    if not text:
        return None

    if text.startswith("["):
        try:
            items = json.loads(text)
            if isinstance(items, list):
                lines = ["# Netscape HTTP Cookie File"]
                count = 0
                for c in items:
                    if not isinstance(c, dict):
                        continue
                    domain = str(c.get("domain") or "").strip()
                    name = str(c.get("name") or "").strip()
                    value = str(c.get("value") or "")
                    if not domain or not name:
                        continue
                    if not c.get("hostOnly", False) and not domain.startswith("."):
                        domain = "." + domain
                    flag = "TRUE" if domain.startswith(".") else "FALSE"
                    path = str(c.get("path") or "/")
                    secure = "TRUE" if c.get("secure") else "FALSE"
                    try:
                        exp = int(float(c.get("expirationDate") or 0))
                    except (ValueError, TypeError):
                        exp = 0
                    lines.append(f"{domain}\t{flag}\t{path}\t{secure}\t{exp}\t{name}\t{value}")
                    count += 1
                if count > 0:
                    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    log_out(f"[YT] کوکی یوتیوب از JSON بارگذاری شد ({count} رکورد).")
                    return out_path
        except Exception as e:
            log_out(f"[WARN] خطا در خواندن JSON کوکی یوتیوب: {e}")

    normalized_lines = [ln.rstrip("\r") for ln in text.splitlines() if ln.strip()]
    has_header = any(
        ln.startswith("# Netscape") or ln.startswith("# HTTP Cookie File")
        for ln in normalized_lines[:3]
    )
    if not has_header:
        normalized_lines.insert(0, "# Netscape HTTP Cookie File")

    valid_rows = sum(
        1 for ln in normalized_lines
        if (not ln.startswith("#") or ln.startswith("#HttpOnly_")) and len(ln.split("\t")) >= 7
    )
    if valid_rows == 0:
        log_out("[WARN] متن YT_COOKIES_TXT معتبر نیست؛ ادامه بدون کوکی.")
        return None

    out_path.write_text("\n".join(normalized_lines) + "\n", encoding="utf-8")
    log_out(f"[YT] کوکی یوتیوب بارگذاری شد ({valid_rows} رکورد معتبر).")
    return out_path


def build_telegram_caption(
    raw_title: str,
    remove_terms: list,
    post_hashtags: str,
    channel_footer: str = "",
) -> str:
    text = (raw_title or "").strip()

    for term in remove_terms or []:
        t = (term or "").strip()
        if t:
            text = re.sub(re.escape(t), "", text, flags=re.IGNORECASE)

    for tag in (post_hashtags or "").split():
        if tag.startswith("#"):
            text = re.sub(re.escape(tag), "", text, flags=re.IGNORECASE)

    lines = []
    for ln in text.splitlines():
        ln = re.sub(r"[ \t]+", " ", ln).strip()
        if ln:
            lines.append(ln)
    clean_title = "\n".join(lines).strip()

    footer_parts = []
    if (post_hashtags or "").strip():
        footer_parts.append(post_hashtags.strip())
    if (channel_footer or "").strip():
        footer_parts.append(channel_footer.strip())
    footer_block = "\n\n".join(footer_parts)

    if clean_title and footer_block:
        max_title_len = TELEGRAM_MAX_CAPTION - len(footer_block) - 4
        if len(clean_title) > max_title_len:
            clean_title = clean_title[: max(10, max_title_len - 3)].rstrip() + "..."
        return f"{clean_title}\n\n{footer_block}"

    final_text = clean_title or footer_block
    return final_text[:TELEGRAM_MAX_CAPTION]


# ======================= ۱. استخراج ویدیوهای یوتیوب از روی هشتگ =======================

def _extract_flat_entries(source_url: str, limit: int, yt_cookie_file: Path | None) -> list:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "extract_flat": True,
        "ignoreerrors": True,
        "playlistend": limit,
    }
    if yt_cookie_file and yt_cookie_file.exists():
        opts["cookiefile"] = str(yt_cookie_file)

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(source_url, download=False)

    results = []
    for entry in (info or {}).get("entries") or []:
        if not isinstance(entry, dict):
            continue
        vid = str(entry.get("id") or "").strip()
        if not vid or len(vid) < 8:
            continue
        if entry.get("live_status") in ("is_live", "is_upcoming"):
            continue
        url = entry.get("url") or f"https://www.youtube.com/watch?v={vid}"
        if not str(url).startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid}"
        results.append({
            "id": vid,
            "key": f"yt:{vid}",
            "title": str(entry.get("title") or "").strip(),
            "duration": entry.get("duration"),
            "url": str(url),
        })
    return results


def fetch_videos_for_hashtag(
    raw_tag: str,
    limit: int,
    sent_ids: set,
    yt_cookie_file: Path | None,
) -> list:
    tag_clean = (raw_tag or "").strip().lstrip("#")
    if not tag_clean:
        return []

    encoded = urllib.parse.quote(tag_clean, safe="")
    sources = [
        f"https://www.youtube.com/hashtag/{encoded}/shorts",
        f"https://www.youtube.com/hashtag/{encoded}",
        f"ytsearch{limit}:#{tag_clean} #shorts",
    ]

    collected = []
    seen = set()

    for src in sources:
        try:
            entries = _extract_flat_entries(src, limit, yt_cookie_file)
        except Exception as e:
            log_out(f"[WARN] خطا در خواندن {src}: {e}")
            entries = []

        for item in entries:
            if item["key"] in sent_ids or item["id"] in seen:
                continue
            seen.add(item["id"])
            item["source_tag"] = f"#{tag_clean}"
            collected.append(item)

        if len(collected) >= 3:
            break

    log_out(f"[YT] هشتگ #{tag_clean} -> {len(collected)} ویدیوی جدید و ارسال‌نشده پیدا شد.")
    return collected


class _CaptureLogger:
    """ضبط هشدارها و خطاهای yt-dlp برای عیب‌یابی دقیق بدون شلوغ کردن لاگ"""

    def __init__(self):
        self.warnings = []
        self.errors = []

    def debug(self, msg):
        pass

    def warning(self, msg):
        self.warnings.append(str(msg))

    def error(self, msg):
        self.errors.append(str(msg))


def download_video_for_telegram(
    item: dict,
    save_dir: Path,
    max_duration_sec: int,
    max_video_mb: float,
    yt_cookie_file: Path | None,
) -> tuple:
    """
    دانلود با چند استراتژی کلاینت یوتیوب برای دور زدن خطای Requested format is not available / SABR.
    خروجی: (filepath_or_None, meta_dict, reason)
    """
    vid = item["id"]
    safe_mb = min(float(max_video_mb), TELEGRAM_MAX_MB)
    max_bytes = int(safe_mb * 1024 * 1024)

    flat_dur = item.get("duration")
    if flat_dur is not None and max_duration_sec > 0 and float(flat_dur) > max_duration_sec:
        log_out(f"[SKIP] ویدیوی {vid} طولانی است ({int(float(flat_dur))}s > {max_duration_sec}s).")
        return None, {}, "too_long"

    # تعریف استراتژی‌های کلاینت یوتیوب (از پایدارترین برای گیت‌هاب اکشنز)
    strategies = []
    if yt_cookie_file and yt_cookie_file.exists():
        strategies.append(("cookie+default", True, None))
        strategies.append(("cookie+tv_safari", True, ["tv", "web_safari", "mweb"]))
    strategies.append(("nocookie+android_vr", False, ["android_vr", "tv", "web_safari"]))

    last_err = ""
    last_warnings = []

    for strat_name, use_cookie, clients in strategies:
        for p in save_dir.glob(f"yt_{vid}.*"):
            p.unlink(missing_ok=True)

        filter_state = {"reason": "", "detail": ""}
        logger = _CaptureLogger()

        def video_filter(info_dict, *args, **kwargs):
            if info_dict.get("is_live") or info_dict.get("live_status") in ("is_live", "is_upcoming"):
                filter_state["reason"] = "live"
                return "live stream skipped"
            dur = info_dict.get("duration")
            if dur is not None and max_duration_sec > 0 and float(dur) > max_duration_sec:
                filter_state["reason"] = "too_long"
                filter_state["detail"] = f"{int(float(dur))}s"
                return f"duration {int(float(dur))}s exceeds {max_duration_sec}s"
            return None

        dl_opts = {
            "quiet": True,
            "noprogress": True,
            "noplaylist": True,
            "logger": logger,
            # فرمت منعطف تا در هر حالتی (MP4/HLS/VP9) بهترین کیفیت زیر 1080p دانلود شود
            "format": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/bestvideo+bestaudio/best",
            "format_sort": ["vcodec:h264", "acodec:aac", "ext:mp4:m4a", "res:720", f"filesize:{int(safe_mb)}M"],
            "merge_output_format": "mp4",
            "outtmpl": str(save_dir / f"yt_{vid}.%(ext)s"),
            "max_filesize": max_bytes,
            "match_filter": video_filter,
            "remote_components": ["ejs:github"],
        }
        if use_cookie and yt_cookie_file and yt_cookie_file.exists():
            dl_opts["cookiefile"] = str(yt_cookie_file)
        if clients:
            dl_opts["extractor_args"] = {"youtube": {"player_client": clients}}

        try:
            with yt_dlp.YoutubeDL(dl_opts) as ydl:
                vinfo = ydl.extract_info(item["url"], download=True)

            if filter_state["reason"] == "too_long":
                log_out(f"[SKIP] ویدیوی {vid} طولانی بود ({filter_state['detail']} > {max_duration_sec}s)؛ دانلود نشد.")
                return None, {}, "too_long"
            if filter_state["reason"] == "live":
                return None, {}, "live"

            fpath = None
            if isinstance(vinfo, dict):
                req_dls = vinfo.get("requested_downloads") or []
                if req_dls and isinstance(req_dls[0], dict):
                    cand = req_dls[0].get("filepath")
                    if cand and os.path.exists(cand):
                        fpath = Path(cand)

            if not fpath:
                for p in save_dir.glob(f"yt_{vid}.*"):
                    if p.suffix.lower() not in (".part", ".ytdl"):
                        fpath = p
                        break

            if not fpath or not fpath.exists():
                log_out(f"[WARN] فایل ویدیو برای {vid} ساخته نشد (احتمالاً حجم بالای {safe_mb}MB).")
                return None, {}, "too_large"

            fsize = fpath.stat().st_size
            if fsize < 10000:
                fpath.unlink(missing_ok=True)
                return None, {}, "too_small"

            if fsize > max_bytes:
                log_out(f"[SKIP] حجم فایل {vid} زیاد است ({round(fsize / (1024 * 1024), 2)} MB > {safe_mb} MB).")
                fpath.unlink(missing_ok=True)
                return None, {}, "too_large"

            meta = {
                "title": str((vinfo or {}).get("title") or "").strip() or item["title"],
                "duration": int(float((vinfo or {}).get("duration") or 0)) or None,
                "width": int((vinfo or {}).get("width") or 0) or None,
                "height": int((vinfo or {}).get("height") or 0) or None,
            }
            return fpath, meta, "ok"

        except Exception as e:
            last_err = f"[{strat_name}] {e}"
            last_warnings = logger.warnings[-2:]
            for p in save_dir.glob(f"yt_{vid}.*"):
                p.unlink(missing_ok=True)
            err_low = str(e).lower()
            # اگر خطا از نوع فرمت یا سشن بود، استراتژی بعدی را امتحان کن
            if any(k in err_low for k in ("requested format", "sabr", "sign in", "bot", "403", "unavailable")):
                continue
            break

    log_out(f"[WARN] دانلود {vid} با همه روش‌ها ناموفق بود: {last_err}")
    for w in last_warnings:
        log_out(f"   [YT-WARN] {w[:220]}")
    return None, {}, "format_error" if "requested format" in last_err.lower() else "error"


# ======================= ۲. ارسال ویدیو به کانال تلگرام =======================

def send_video_to_telegram(
    bot_token: str,
    chat_id: str,
    video_path: Path,
    caption: str,
    meta: dict,
) -> tuple:
    api_url = f"https://api.telegram.org/bot{bot_token}/sendVideo"
    size_mb = round(video_path.stat().st_size / (1024 * 1024), 2)
    log_out(f"[TG] در حال ارسال ویدیو ({size_mb} MB) به کانال {chat_id} ...")

    data = {
        "chat_id": chat_id,
        "caption": caption,
        "supports_streaming": "true",
    }
    if meta.get("duration"):
        data["duration"] = str(meta["duration"])
    if meta.get("width"):
        data["width"] = str(meta["width"])
    if meta.get("height"):
        data["height"] = str(meta["height"])

    for attempt in range(3):
        try:
            with open(video_path, "rb") as vf:
                files = {"video": (video_path.name, vf, "video/mp4")}
                resp = requests.post(api_url, data=data, files=files, timeout=180)

            try:
                body = resp.json()
            except Exception:
                body = {"ok": False, "description": resp.text[:200]}

            if resp.status_code == 200 and body.get("ok"):
                msg_id = (body.get("result") or {}).get("message_id", "-")
                log_out(f"[OK] ویدیو با موفقیت در کانال تلگرام منتشر شد! (Message ID: {msg_id})")
                return True, str(msg_id)

            if resp.status_code == 429:
                retry_after = int((body.get("parameters") or {}).get("retry_after", 30)) + 2
                log_out(f"[LIMIT] محدودیت موقت تلگرام (429) | مکث {retry_after} ثانیه...")
                time.sleep(retry_after)
                continue

            desc = body.get("description") or resp.text[:200]
            log_out(f"[ERR] خطای تلگرام (HTTP {resp.status_code}): {desc}")
            if resp.status_code in (400, 401, 403, 413):
                return False, f"HTTP {resp.status_code}: {desc}"
            time.sleep(5)

        except requests.RequestException as net_err:
            log_out(f"[WARN] اختلال شبکه هنگام ارسال به تلگرام ({attempt + 1}/3): {net_err}")
            time.sleep(6)

    return False, "Max retry exceeded"


# ======================= ۳. اجرای اصلی =======================

def main() -> None:
    cfg = load_json(CONFIG_FILE, {})
    history = load_json(HISTORY_FILE, {"video_ids": [], "hashes": []})
    ids_list = list(history.get("video_ids", []))
    hashes_list = list(history.get("hashes", []))
    sent_ids = set(ids_list)
    sent_hashes = set(hashes_list)

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not bot_token or not chat_id:
        log_out("[ERR] متغیرهای TELEGRAM_BOT_TOKEN و TELEGRAM_CHAT_ID در Secrets گیت‌هاب تنظیم نشده‌اند!")
        sys.exit(1)

    default_tags = ["#طنز", "#کلیپ", "#خنده_دار", "#بامزه", "#فان"]
    override_tag = os.environ.get("OVERRIDE_TAG", "").strip()
    tags = [override_tag] if override_tag else list(cfg.get("hashtags_to_search", default_tags))
    tags = [t.strip() for t in tags if t and t.strip()]

    post_hashtags = str(cfg.get("post_hashtags", "#طنز #کلیپ #خنده_دار #بامزه #فان")).strip()
    channel_footer = str(cfg.get("channel_footer", "")).strip()
    max_per_run = int(os.environ.get("OVERRIDE_MAX_VIDEOS") or cfg.get("max_videos_per_run", 5))
    per_tag_limit = int(cfg.get("per_tag_check_limit", 15))
    max_duration_sec = int(cfg.get("max_duration_sec", 180))
    max_video_mb = float(cfg.get("max_video_mb", 48))
    min_delay = float(cfg.get("min_post_delay", 15))
    max_delay = float(cfg.get("max_post_delay", 30))
    remove_terms = cfg.get("remove_terms", ["#shorts", "#short", "#youtubeshorts", "#viral", "#trending"])

    raw_yt_cookies = (
        os.environ.get("YT_COOKIES_TXT", "").strip()
        or os.environ.get("YT_COOKIES", "").strip()
    )

    log_out(f"[START] شروع جستجو در یوتیوب برای هشتگ‌ها: {' '.join(tags)} (سقف ارسال: {max_per_run})")

    total_sent = 0
    consecutive_format_errors = 0

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        yt_cookie_file = prepare_yt_cookies(raw_yt_cookies, tmp_dir / "yt_cookies.txt")
        if not yt_cookie_file:
            log_out("[INFO] کوکی یوتیوب تنظیم نشده است؛ ادامه بدون کوکی...")

        random.shuffle(tags)
        tag_queues = []
        for tag in tags:
            items = fetch_videos_for_hashtag(tag, per_tag_limit, sent_ids, yt_cookie_file)
            if items:
                tag_queues.append(items)

        candidates = []
        seen_batch = set()
        while any(tag_queues):
            for q in tag_queues:
                if q:
                    it = q.pop(0)
                    if it["id"] not in seen_batch:
                        seen_batch.add(it["id"])
                        candidates.append(it)

        if not candidates:
            log_out("[INFO] هیچ ویدیوی جدید و ارسال‌نشده‌ای در این نوبت پیدا نشد.")
            return

        for item in candidates:
            if total_sent >= max_per_run:
                break

            vid = item["id"]
            vkey = item["key"]
            if vkey in sent_ids:
                continue

            log_out(f"[DL] بررسی و دانلود ({item['source_tag']}): {vid} | {item['title'][:55]}")
            video_path, meta, reason = download_video_for_telegram(
                item, tmp_dir, max_duration_sec, max_video_mb, yt_cookie_file
            )

            if not video_path:
                if reason in ("too_long", "too_large", "live"):
                    ids_list = append_unique(ids_list, vkey)
                    sent_ids.add(vkey)
                    save_json(HISTORY_FILE, {"video_ids": ids_list, "hashes": hashes_list})
                elif reason == "format_error":
                    consecutive_format_errors += 1
                    if consecutive_format_errors >= 6 and total_sent == 0:
                        log_out(
                            "[ERR] ۶ خطای متوالی فرمت یوتیوب! احتمالاً کوکی یوتیوب (YT_COOKIES_TXT) منقضی شده "
                            "یا نیاز به کوکی تازه است؛ توقف زودهنگام نوبت."
                        )
                        break
                continue

            consecutive_format_errors = 0

            vhash = file_sha256(video_path)
            if vhash in sent_hashes:
                log_out(f"[SKIP] ویدیوی {vid} تکراری است (فایل دقیقاً مشابه قبلاً ارسال شده)؛ رد شد.")
                ids_list = append_unique(ids_list, vkey)
                sent_ids.add(vkey)
                save_json(HISTORY_FILE, {"video_ids": ids_list, "hashes": hashes_list})
                video_path.unlink(missing_ok=True)
                continue

            caption = build_telegram_caption(
                meta.get("title") or item["title"],
                remove_terms,
                post_hashtags,
                channel_footer,
            )
            ok, detail = send_video_to_telegram(bot_token, chat_id, video_path, caption, meta)
            video_path.unlink(missing_ok=True)

            if ok:
                total_sent += 1
                ids_list = append_unique(ids_list, vkey)
                hashes_list = append_unique(hashes_list, vhash)
                sent_ids.add(vkey)
                sent_hashes.add(vhash)
                save_json(HISTORY_FILE, {"video_ids": ids_list, "hashes": hashes_list})

                if total_sent < max_per_run:
                    delay = round(random.uniform(min_delay, max_delay), 1)
                    log_out(f"[WAIT] مکث {delay} ثانیه تا ارسال بعدی...")
                    time.sleep(delay)
            else:
                if detail.startswith(("HTTP 401", "HTTP 403")):
                    log_out("[ERR] توکن ربات یا دسترسی ادمین در کانال نامعتبر است؛ توقف اجرا.")
                    sys.exit(1)

    log_out(f"[DONE] پایان نوبت | تعداد ویدیوهای جدید ارسال‌شده به تلگرام: {total_sent}")


if __name__ == "__main__":
    main()
