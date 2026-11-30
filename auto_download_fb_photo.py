# -*- coding: utf-8 -*-
"""
Auto Download - FB Photo v4.1
- Tab "Link": dán link bài viết / album / ảnh / video / reel -> tải toàn bộ ảnh hoặc video.
- Tab "Video & Reels": dán link trang -> quét tab Video + Reels -> tick chọn -> tải video (yt-dlp + ffmpeg).
- Tab "Album của trang": dán link trang/hồ sơ -> lấy danh sách album -> tick chọn -> tải nguyên album.
- Chế độ chạy ẩn: khi tải không hiện cửa sổ trình duyệt (chỉ hiện khi đăng nhập).
- Nút Cập nhật: kiểm tra GitHub Releases, tải bản mới và tự thay thế.
"""
import os
import re
import sys
import time
import queue
import threading
import subprocess
import json
import shutil
import zipfile
import tempfile
import urllib.request
from urllib.parse import urlparse, parse_qs

APP_NAME = "Auto Download - FB Photo"
APP_VERSION = "4.2"
GITHUB_REPO = "laocuumon1982-cpu/Auto-Download-FB-Photo"
RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases"
EXE_ASSET = "Auto-Download-FB-Photo.exe"

# ---------------------------------------------------------------- đường dẫn
FROZEN = getattr(sys, "frozen", False)
RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
if FROZEN and sys.platform == "darwin":
    DATA_DIR = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "AutoDownloadFBPhoto")
elif FROZEN:
    DATA_DIR = os.path.dirname(os.path.abspath(sys.executable))  # portable: dữ liệu nằm cạnh file exe
else:
    DATA_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
os.makedirs(DATA_DIR, exist_ok=True)

PROFILE_DIR = os.path.join(DATA_DIR, "fb_profile")
LOGIN_MARK = os.path.join(PROFILE_DIR, ".logged_in")
BROWSERS_DIR = os.path.join(DATA_DIR, "browsers")
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", BROWSERS_DIR)
DEFAULT_OUT = os.path.join(os.path.expanduser("~"), "Downloads", "Facebook_Photos")
ICON_PNG = os.path.join(RES_DIR, "assets", "icon_256.png")
ICON_ICO = os.path.join(RES_DIR, "assets", "icon.ico")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
COOKIE_TMP = os.path.join(DATA_DIR, ".cookies_tmp.txt")
VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov")


def load_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(**kw):
    cfg = load_config()
    cfg.update(kw)
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

import tkinter as tk
from tkinter import filedialog, messagebox

try:
    import customtkinter as ctk
except ImportError:
    ctk = None

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

try:
    import yt_dlp
except ImportError:
    yt_dlp = None


def find_ffmpeg():
    """ffmpeg đi kèm (imageio-ffmpeg) -> ffmpeg trên máy -> None."""
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")

NEXT_LABELS = ["Next photo", "Ảnh tiếp theo"]
MAX_RECOVER = 5

if sys.platform == "darwin":
    REAL_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36")
else:
    REAL_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36")

LARGEST_IMG_JS = r"""
() => {
  let best = null, area = 0;
  for (const img of document.images) {
    const s = img.currentSrc || img.src;
    if (!s || !/fbcdn|scontent/.test(s)) continue;
    const r = img.getBoundingClientRect();
    if (r.width < 200 || r.height < 150) continue;
    if (r.bottom < 0 || r.top > window.innerHeight) continue;
    const a = r.width * r.height;
    if (a > area) { area = a; best = s; }
  }
  return best;
}
"""

# Tìm link ảnh trên TOÀN trang (bài viết nhóm/trang có thể nằm trong popup bất kỳ),
# bỏ qua bảng Thông báo và link ảnh đại diện.
PHOTO_LINKS_JS = r"""
() => {
  const out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    const h = a.href;
    if (!(/\/photo(\.php)?\/?\?/.test(h) || /\/photos\/[^?#]+\/\d+/.test(h))) continue;
    if (/notif_id=|notif_t=/.test(h)) continue;
    if (a.closest('[aria-label="Thông báo"], [aria-label="Notifications"]')) continue;
    out.push(h);
  }
  return out;
}
"""

# Link ảnh trong lưới ảnh (album / tab Ảnh của trang)
GRID_LINKS_JS = r"""
() => {
  const root = document.querySelector('[role="main"]') || document;
  const out = [];
  for (const a of root.querySelectorAll('a[href]')) {
    const h = a.href;
    if (/\/photo(\.php)?\/?\?.*fbid=\d+/.test(h) || /\/photos\/[^?#]+\/\d+/.test(h)) out.push(h);
  }
  return out;
}
"""

# Danh sách album trên trang photos_albums
ALBUMS_JS = r"""
() => {
  const root = document.querySelector('[role="main"]') || document;
  const out = [];
  for (const a of root.querySelectorAll('a[href*="set=a."]')) {
    const h = a.href;
    if (!/\/media\/set\/|\/media\/set\?/.test(h) && !/set=a\./.test(h)) continue;
    if (/fbid=/.test(h)) continue;
    let name = (a.innerText || a.getAttribute('aria-label') || '').trim().split('\n')[0];
    if (!name) {
      const img = a.querySelector('img[alt]');
      if (img) name = img.alt.trim();
    }
    let count = '';
    const lines = (a.innerText || '').trim().split('\n').map(s => s.trim()).filter(Boolean);
    for (const l of lines.slice(1)) if (/\d/.test(l)) { count = l; break; }
    out.push({href: h, name: name, count: count});
  }
  return out;
}
"""


# Link video / reel trên tab Video, Reels của trang
VIDEOS_JS = r"""
() => {
  const root = document.querySelector('[role="main"]') || document;
  const out = [];
  for (const a of root.querySelectorAll('a[href]')) {
    const h = a.href;
    const m = h.match(/\/reels?\/(\d{6,})/) || h.match(/\/videos\/(?:[^\/?#]+\/)?(\d{6,})/) || h.match(/\/watch\/?\?(?:.*&)?v=(\d{6,})/);
    if (!m) continue;
    if (a.closest('[aria-label="Thông báo"], [aria-label="Notifications"]')) continue;
    const kind = /\/reels?\//.test(h) ? 'reel' : 'video';
    const text = (a.innerText || '').trim();
    const label = (a.getAttribute('aria-label') || '').trim();
    const img = a.querySelector('img[alt]');
    out.push({id: m[1], kind: kind, text: text, label: label, alt: img ? img.alt.trim() : ''});
  }
  return out;
}
"""

SCROLL_JS = r"""
() => {
  const root = document.querySelector('[role="main"]') || document;
  const as = root.querySelectorAll('a[href*="/videos/"], a[href*="/reel/"], a[href*="/watch"]');
  if (as.length) as[as.length - 1].scrollIntoView({block: 'center'});
  const h = Math.max(document.body.scrollHeight, document.documentElement.scrollHeight);
  window.scrollTo(0, h);
  return h;
}
"""

LOGIN_DIALOG_JS = r"""
() => {
  for (const d of document.querySelectorAll('[role="dialog"]')) {
    if (d.querySelector('input[name="email"], input[name="pass"], input[type="password"]')) return true;
  }
  return false;
}
"""

# Link video trực tiếp có trong HTML trang video (dự phòng khi yt-dlp lỗi)
VIDEO_SRC_KEYS = ("browser_native_hd_url", "playable_url_quality_hd", "hd_src",
                  "browser_native_sd_url", "playable_url", "sd_src")


# ---------------------------------------------------------------- helpers
def _unesc(u):
    try:
        u = json.loads('"%s"' % u)
    except Exception:
        u = u.replace("\\/", "/")
    return u.replace("&amp;", "&")


def _near(text, pos, vid, span=60000):
    """Đoạn văn bản quanh vị trí pos có nhắc tới id video không."""
    return bool(vid) and vid in text[max(0, pos - span):pos + span]


def find_video_sources(texts, vid=None):
    """Tìm link video trong HTML + các phản hồi GraphQL của Facebook.
    Trả về dict: {"single": url} (file có cả tiếng) hoặc {"video": url, "audio": url} (DASH tách tiếng)."""
    best_single = None
    for key in VIDEO_SRC_KEYS:                # 1) link 1 file có cả hình + tiếng
        for text in texts:
            for m in re.finditer(r'"%s"\s*:\s*"(https:[^"]+)"' % key, text):
                u = _unesc(m.group(1))
                if _near(text, m.start(), vid):
                    return {"single": u}
                best_single = best_single or u
        if best_single and not vid:
            return {"single": best_single}
    vids, auds = [], []                       # 2) DASH: hình và tiếng tách riêng
    for text in texts:
        for m in re.finditer(r'\{[^{}]*?"base_url"\s*:\s*"(https:[^"]+)"[^{}]*\}', text):
            obj = m.group(0)
            mime = re.search(r'"mime_type"\s*:\s*"([^"]+)"', obj)
            mime = mime.group(1) if mime else ""
            num = lambda k: int((re.search(r'"%s"\s*:\s*(\d+)' % k, obj) or [0, 0])[1] or 0)
            rec = (1 if _near(text, m.start(), vid) else 0, num("height") or num("width"),
                   num("bandwidth"), _unesc(m.group(1)))
            if mime.startswith("audio"):
                auds.append(rec)
            elif mime.startswith("video"):
                vids.append(rec)
    if vids:
        v = max(vids)
        same = [x for x in auds if x[0] == v[0]] or auds
        a = max(same, key=lambda x: (x[2], x[1])) if same else None
        if best_single and not v[0]:
            return {"single": best_single}
        return {"video": v[3], "audio": a[3] if a else None}
    return {"single": best_single} if best_single else {}


def video_url_variants(url):
    """Các dạng link khác nhau của cùng 1 video (yt-dlp có lúc đọc được dạng này mà không đọc được dạng kia)."""
    vid = video_id(url)
    out = [url]
    if vid:
        for u in (f"https://www.facebook.com/reel/{vid}", f"https://www.facebook.com/watch/?v={vid}",
                  f"https://m.facebook.com/watch/?v={vid}"):
            if u not in out:
                out.append(u)
    return out


def get_fbid(url):
    for pat in (r"[?&]fbid=(\d+)", r"/photos/[^/?#]+/(\d+)", r"/photo/(\d+)"):
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def get_set(url):
    try:
        qs = parse_qs(urlparse(url).query)
        if "set" in qs:
            return qs["set"][0]
    except Exception:
        pass
    m = re.search(r"/media/set/\?set=([\w.\-]+)", url)
    return m.group(1) if m else None


def is_photo_url(url):
    return get_fbid(url) is not None and ("/photo" in url)


def is_album_url(url):
    return "/media/set" in url and not is_photo_url(url)


def is_grid_url(url):
    """Link lưới ảnh: album, tab Ảnh của trang/hồ sơ."""
    if is_album_url(url):
        return True
    p = urlparse(url)
    if re.search(r"/(photos|photos_by|photos_of|photos_all)/?$", p.path):
        return True
    if "sk=photos" in p.query and "albums" not in p.query:
        return True
    return False


def album_key(url):
    s = get_set(url) or ""
    m = re.match(r"a\.(\d+)", s)
    return m.group(1) if m else s


def albums_url(page_url):
    """Từ link trang/hồ sơ -> link trang danh sách album."""
    url = page_url.strip()
    p = urlparse(url)
    if "photos_albums" in url:
        return url
    if p.path.rstrip("/").endswith("profile.php"):
        qs = parse_qs(p.query)
        pid = qs.get("id", [""])[0]
        return f"https://www.facebook.com/profile.php?id={pid}&sk=photos_albums"
    parts = [x for x in p.path.split("/") if x]
    name = parts[0] if parts else ""
    return f"https://www.facebook.com/{name}/photos_albums"


def all_photos_url(page_url):
    p = urlparse(page_url.strip())
    if p.path.rstrip("/").endswith("profile.php"):
        pid = parse_qs(p.query).get("id", [""])[0]
        return f"https://www.facebook.com/profile.php?id={pid}&sk=photos_by"
    parts = [x for x in p.path.split("/") if x]
    name = parts[0] if parts else ""
    return f"https://www.facebook.com/{name}/photos_by"


def page_name(page_url):
    p = urlparse(page_url.strip())
    if p.path.rstrip("/").endswith("profile.php"):
        return "id_" + parse_qs(p.query).get("id", ["page"])[0]
    parts = [x for x in p.path.split("/") if x]
    return parts[0] if parts else "page"


def video_id(url):
    for pat in (r"/reels?/(\d{6,})", r"/videos/(?:[^/?#]+/)?(\d{6,})", r"[?&]v=(\d{6,})",
                r"/watch/(\d{6,})"):
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def is_video_url(url):
    u = url.lower()
    if "fb.watch/" in u or "/share/v/" in u or "/share/r/" in u:
        return True
    return video_id(url) is not None and not is_photo_url(url)


def page_tab_url(page_url, tab):
    """tab: 'videos' | 'reels' -> link tab Video / Reels của trang."""
    p = urlparse(page_url.strip())
    if p.path.rstrip("/").endswith("profile.php"):
        pid = parse_qs(p.query).get("id", [""])[0]
        sk = "videos" if tab == "videos" else "reels_tab"
        return f"https://www.facebook.com/profile.php?id={pid}&sk={sk}"
    parts = [x for x in p.path.split("/") if x]
    name = parts[0] if parts else ""
    return f"https://www.facebook.com/{name}/{tab}"


def video_watch_url(vid, kind):
    return f"https://www.facebook.com/reel/{vid}" if kind == "reel" else f"https://www.facebook.com/watch/?v={vid}"


DUR_RE = re.compile(r"^\d{1,2}(:\d{2}){1,2}$")


def dedupe_videos(raw):
    """Gộp theo id, chọn tiêu đề dài nhất, tách thời lượng."""
    order, data = [], {}
    for it in raw:
        vid = it.get("id")
        if not vid:
            continue
        d = data.get(vid)
        if d is None:
            d = data[vid] = {"id": vid, "kind": it.get("kind", "video"), "title": "", "dur": ""}
            order.append(vid)
        for t in (it.get("label"), it.get("alt"), *(it.get("text") or "").split("\n")):
            t = (t or "").strip()
            if not t:
                continue
            if DUR_RE.match(t):
                d["dur"] = d["dur"] or t
            elif len(t) > len(d["title"]) and not re.fullmatch(r"[\d.,]+\s*[KMkm]?( lượt xem| views)?", t):
                d["title"] = t
    out = []
    for vid in order:
        d = data[vid]
        d["title"] = re.sub(r"\s+", " ", d["title"])[:120] or f"{'Reel' if d['kind'] == 'reel' else 'Video'} {vid}"
        out.append(d)
    return out


def find_existing_video(folder, vid):
    if not vid or not os.path.isdir(folder):
        return None
    for n in os.listdir(folder):
        if f"_{vid}" in n and n.lower().endswith(VIDEO_EXTS):
            return os.path.join(folder, n)
    return None


def write_cookie_file(cookies, path):
    """Xuất cookie Playwright sang định dạng Netscape cho yt-dlp."""
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        d = c.get("domain", "")
        if "facebook" not in d and "fbcdn" not in d:
            continue
        exp = c.get("expires") or 0
        exp = int(exp) if exp and exp > 0 else 0
        lines.append("\t".join([d, "TRUE" if d.startswith(".") else "FALSE", c.get("path") or "/",
                                "TRUE" if c.get("secure") else "FALSE", str(exp), c["name"], c["value"]]))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def stream_download(url, dest, headers=None, progress=None, stop=None):
    req = urllib.request.Request(url, headers=headers or {})
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if stop is not None and stop.is_set():
                raise RuntimeError("Đã dừng")
            chunk = r.read(512 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    os.replace(tmp, dest)
    return dest


def safe_name(s):
    return re.sub(r"[^\w\-. ]+", "_", s).strip(" _.")[:80] or "fb"


def post_id_from(url):
    for pat in (r"/permalink/(\d+)", r"/posts/(\d+)", r"story_fbid=(\d+)", r"multi_permalinks=(\d+)"):
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def rank_post_photos(links, page_url, set_id=None):
    """Chọn ảnh đầu tiên thuộc đúng bài viết."""
    links = [l for l in links if "set=p." not in l]  # bỏ ảnh đại diện
    if not links:
        return None
    pid = post_id_from(page_url)
    keys = []
    if set_id:
        keys.append(set_id)
    if pid:
        keys += [f"set=pcb.{pid}", f"set=gm.{pid}", f"set=g.{pid}"]
    keys += ["set=pcb.", "set=gm.", "set=g.", "set=a."]
    for k in keys:
        pref = [l for l in links if k in l]
        if pref:
            return pref[0]
    return links[0]


def is_closed_error(e):
    s = str(e).lower()
    return "closed" in s or "disconnected" in s or "crashed" in s


def folder_key(first, url):
    k = get_set(first) or get_set(url)
    if k:
        return k
    m = re.search(r"facebook\.com/([^/?#]+)/posts/([\w]+)", url)
    if m:
        return f"{m.group(1)}_{m.group(2)[:24]}"
    m = re.search(r"facebook\.com/([^/?#]+)/(photos\w*)", url)
    if m:
        return f"{m.group(1)}_{m.group(2)}"
    return time.strftime("fb_%Y%m%d_%H%M%S")


def ext_from(url):
    path = urlparse(url).path.lower()
    for e in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        if path.endswith(e):
            return ".jpg" if e == ".jpeg" else e
    return ".jpg"


def dedupe_photos(links, set_filter=None):
    """Giữ thứ tự, loại trùng theo fbid; nếu có set_filter thì ưu tiên link thuộc album đó."""
    seen, out = set(), []
    for h in links:
        f = get_fbid(h)
        if f and f not in seen:
            seen.add(f)
            out.append(h)
    if set_filter:
        pref = [h for h in out if set_filter in h]
        if pref:
            return pref
    return out


def dedupe_albums(items):
    seen, out = set(), []
    for it in items:
        k = album_key(it.get("href", ""))
        if not k or k in seen:
            continue
        seen.add(k)
        name = (it.get("name") or "").strip() or f"Album {k}"
        out.append({"url": f"https://www.facebook.com/media/set/?set={get_set(it['href'])}&type=3",
                    "name": name, "count": (it.get("count") or "").strip()})
    return out


def open_folder(path):
    os.makedirs(path, exist_ok=True)
    if sys.platform == "darwin":
        subprocess.Popen(["open", path])
    elif os.name == "nt":
        os.startfile(path)
    else:
        subprocess.Popen(["xdg-open", path])


# ---------------------------------------------------------------- cập nhật
UA_UPDATER = "Auto-Download-FB-Photo-Updater"
SKIP_ON_UPDATE = {".git", ".github", ".venv", "fb_profile", "browsers", "Portable", "dist", "build", "__pycache__"}


def parse_ver(s):
    nums = re.findall(r"\d+", s or "")
    return tuple(int(x) for x in nums[:3]) or (0,)


def is_newer(latest, current=APP_VERSION):
    a, b = parse_ver(latest), parse_ver(current)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def fetch_latest():
    req = urllib.request.Request(f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": UA_UPDATER})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def download_file(url, dest, progress=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA_UPDATER, "Accept": "application/octet-stream"})
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    os.replace(tmp, dest)
    return dest


def pick_exe_asset(release):
    assets = release.get("assets") or []
    for a in assets:
        if a.get("name") == EXE_ASSET:
            return a
    for a in assets:
        if a.get("name", "").lower().endswith(".exe"):
            return a
    return None


def update_mode():
    """'exe' = tự thay file exe, 'source' = tự chép code mới, 'manual' = mở trang tải."""
    if FROZEN:
        return "exe" if os.name == "nt" else "manual"
    return "source"


def install_source_zip(zip_path, target_dir):
    """Giải nén mã nguồn bản mới và chép đè (giữ nguyên phiên đăng nhập, .venv...)."""
    tmp = tempfile.mkdtemp(prefix="adfb_")
    try:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(tmp)
        roots = [os.path.join(tmp, d) for d in os.listdir(tmp)]
        root = roots[0] if len(roots) == 1 and os.path.isdir(roots[0]) else tmp
        if not os.path.exists(os.path.join(root, "auto_download_fb_photo.py")):
            raise RuntimeError("Gói cập nhật không hợp lệ (thiếu auto_download_fb_photo.py)")
        for name in os.listdir(root):
            if name in SKIP_ON_UPDATE:
                continue
            src, dst = os.path.join(root, name), os.path.join(target_dir, name)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def launch_exe_swap(new_exe):
    """Windows: script chờ app thoát -> thay exe -> mở lại app."""
    exe = sys.executable
    bat = os.path.join(tempfile.gettempdir(), "adfb_update.bat")
    script = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "set n=0\r\n"
        ":wait\r\n"
        "timeout /t 1 /nobreak >nul\r\n"
        f'move /y "{new_exe}" "{exe}" >nul 2>&1\r\n'
        "if not errorlevel 1 goto ok\r\n"
        "set /a n+=1\r\n"
        "if %n% lss 60 goto wait\r\n"
        "goto end\r\n"
        ":ok\r\n"
        f'start "" "{exe}"\r\n'
        ":end\r\n"
        'del "%~f0"\r\n'
    )
    with open(bat, "w", encoding="utf-8") as f:
        f.write(script)
    subprocess.Popen(["cmd", "/c", bat], creationflags=0x08000000 | 0x00000200, close_fds=True)


def restart_source():
    main = os.path.join(APP_DIR, "auto_download_fb_photo.py")
    subprocess.Popen([sys.executable, main], cwd=APP_DIR, close_fds=True)


# ---------------------------------------------------------------- core
class Worker:
    def __init__(self, ui_queue, stop_event, headless=True):
        self.q = ui_queue
        self.stop = stop_event
        self.headless = headless
        self.p = self.ctx = self.page = None

    def log(self, msg):
        self.q.put(("log", msg))

    def status(self, msg):
        self.q.put(("status", msg))

    # ---- trình duyệt
    def install_chromium(self):
        self.log("Không thấy Chrome/Edge trên máy -> đang tải Chromium (chỉ lần đầu, ~150MB)...")
        self.status("Đang tải trình duyệt...")
        from playwright._impl._driver import compute_driver_executable, get_driver_env
        drv = compute_driver_executable()
        cmd = list(drv) if isinstance(drv, (tuple, list)) else [str(drv)]
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        subprocess.run(cmd + ["install", "chromium"], env=get_driver_env(), check=True, creationflags=flags)

    def open_context(self, p, headless=None):
        headless = self.headless if headless is None else headless
        os.makedirs(PROFILE_DIR, exist_ok=True)
        opts = dict(headless=headless, viewport={"width": 1280, "height": 900}, locale="vi-VN",
                    args=["--disable-blink-features=AutomationControlled"])
        if headless:
            opts["user_agent"] = REAL_UA  # tránh chuỗi "HeadlessChrome"
        for ch in ("chrome", "msedge"):
            try:
                return p.chromium.launch_persistent_context(PROFILE_DIR, channel=ch, **opts)
            except Exception:
                continue
        try:
            return p.chromium.launch_persistent_context(PROFILE_DIR, **opts)
        except Exception:
            self.install_chromium()
            return p.chromium.launch_persistent_context(PROFILE_DIR, **opts)

    def start_browser(self, p):
        self.p = p
        self.ctx = self.open_context(p)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()

    def close_browser(self):
        try:
            self.ctx.close()
        except Exception:
            pass

    def ensure_page(self):
        try:
            if self.page is not None and not self.page.is_closed():
                return
        except Exception:
            pass
        try:
            self.page = self.ctx.new_page()
            return
        except Exception:
            pass
        self.close_browser()
        self.ctx = self.open_context(self.p)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()

    def check_login_wall(self, page):
        u = page.url
        if "/login" in u or "checkpoint" in u:
            self.log("⚠ Facebook yêu cầu đăng nhập/xác minh. Bấm 'Đăng nhập lại' rồi thử lại.")
            return True
        return False

    # ---- đăng nhập (luôn hiện cửa sổ)
    def login(self):
        self.status("Chờ đăng nhập...")
        logged = False
        with sync_playwright() as p:
            ctx = self.open_context(p, headless=False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://www.facebook.com/login")
            self.log("Hãy đăng nhập Facebook trong cửa sổ trình duyệt.")
            self.log("Đăng nhập xong thì ĐÓNG cửa sổ trình duyệt đó (phiên được lưu lại).")
            while not self.stop.is_set():
                try:
                    if page.is_closed():
                        break
                    if any(c.get("name") == "c_user" for c in ctx.cookies("https://www.facebook.com")):
                        if not logged:
                            self.log("Đã nhận diện đăng nhập thành công. Bạn có thể đóng trình duyệt.")
                        logged = True
                    page.wait_for_timeout(1000)
                except Exception:
                    break
            try:
                ctx.close()
            except Exception:
                pass
        if logged:
            with open(LOGIN_MARK, "w") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M"))
            self.log("Đã lưu phiên đăng nhập.")
        else:
            self.log("Chưa thấy đăng nhập thành công.")
        self.q.put(("login", logged))

    # ---- lấy danh sách album
    def list_albums(self, page_url):
        url = albums_url(page_url)
        self.status("Đang lấy danh sách album...")
        self.log(f"\nĐang đọc album: {url}")
        albums = []
        with sync_playwright() as p:
            self.start_browser(p)
            try:
                page = self.page
                page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(4000)
                if not self.check_login_wall(page):
                    raw, stable, last = [], 0, -1
                    while stable < 3 and not self.stop.is_set():
                        raw = page.evaluate(ALBUMS_JS)
                        n = len(dedupe_albums(raw))
                        stable = stable + 1 if n == last else 0
                        last = n
                        self.status(f"Đã thấy {n} album...")
                        page.mouse.wheel(0, 2500)
                        page.wait_for_timeout(1800)
                    albums = dedupe_albums(raw)
            finally:
                self.close_browser()
        self.log(f"Tìm thấy {len(albums)} album.")
        self.q.put(("albums", {"page": page_url, "items": albums}))

    # ---- lấy danh sách video / reels của trang
    def has_login(self):
        try:
            return any(c.get("name") == "c_user" for c in self.ctx.cookies("https://www.facebook.com"))
        except Exception:
            return False

    def scroll_more(self, page):
        """Cuộn xuống cuối: kéo link cuối vào tầm nhìn + cuộn trang + phím End."""
        try:
            page.evaluate(SCROLL_JS)
        except Exception as e:
            if is_closed_error(e):
                raise
        try:
            page.mouse.move(640, 500)
            page.mouse.wheel(0, 2500)
            page.keyboard.press("End")
        except Exception as e:
            if is_closed_error(e):
                raise

    def scan_video_tab(self, url, max_n):
        page = self.page
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
        if self.check_login_wall(page):
            return []
        raw_all, stable, last, rounds = [], 0, -1, 0
        while stable < 8 and not self.stop.is_set():
            raw_all += page.evaluate(VIDEOS_JS)      # cộng dồn, kể cả video đã bị Facebook gỡ khỏi trang
            items = dedupe_videos(raw_all)
            raw_all = [{"id": it["id"], "kind": it["kind"], "text": it["dur"],
                        "label": "" if it["title"].endswith(it["id"]) else it["title"]} for it in items]
            n = len(items)
            stable = stable + 1 if n == last else 0
            last = n
            rounds += 1
            self.status(f"Đã thấy {n} video (lượt cuộn {rounds})...")
            if n >= max_n:
                break
            if stable >= 2 and page.evaluate(LOGIN_DIALOG_JS):
                self.log("  ⚠ Facebook hiện hộp đăng nhập và chặn cuộn -> phiên đăng nhập đã hết hạn.")
                self.log("    Bấm 'Đăng nhập lại' rồi quét lại để lấy đủ video.")
                break
            self.scroll_more(page)
            page.wait_for_timeout(2200 if stable < 3 else 3500)
        return dedupe_videos(raw_all)[:max_n]

    def list_videos(self, page_url, tabs, max_n):
        self.status("Đang lấy danh sách video...")
        found = []
        with sync_playwright() as p:
            self.start_browser(p)
            try:
                if not self.has_login():
                    self.log("⚠ Tool chưa có phiên đăng nhập Facebook -> Facebook chỉ cho xem khoảng 9 video.")
                    self.log("  Bấm 'Đăng nhập Facebook' trước để lấy đủ danh sách.")
                seen = set()
                for tab in tabs:
                    if self.stop.is_set():
                        break
                    url = page_tab_url(page_url, tab)
                    self.log(f"\nĐang quét {'Reels' if tab == 'reels' else 'Video'}: {url}")
                    try:
                        items = self.scan_video_tab(url, max_n)
                    except Exception as e:
                        self.log(f"  lỗi quét: {str(e).splitlines()[0][:150]}")
                        items = []
                    if tab == "reels":
                        for it in items:
                            it["kind"] = "reel"
                    new = [it for it in items if it["id"] not in seen]
                    seen.update(it["id"] for it in new)
                    self.log(f"  -> {len(new)} {'reel' if tab == 'reels' else 'video'}")
                    if not new:
                        self.save_debug(self.page, f"khong_thay_{tab}")
                    found += new
            finally:
                self.close_browser()
        self.log(f"Tổng cộng {len(found)} video/reel.")
        self.q.put(("videos", {"page": page_url, "items": found}))

    # ---- tải video
    def ytdlp_download(self, url, folder, label):
        os.makedirs(folder, exist_ok=True)
        ff = find_ffmpeg()
        state = {"t": 0, "file": None}

        def hook(d):
            if self.stop.is_set():
                raise yt_dlp.utils.DownloadCancelled("Đã dừng")
            if d.get("status") == "downloading" and time.time() - state["t"] > 0.5:
                state["t"] = time.time()
                tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                got = d.get("downloaded_bytes") or 0
                pct = f"{got * 100 / tot:.0f}%" if tot else f"{got / 1048576:.1f} MB"
                self.status(f"{label}: {pct}")
            elif d.get("status") == "finished":
                state["file"] = d.get("filename")

        class Quiet:
            def debug(_, m): pass
            def info(_, m): pass
            def warning(_, m): pass
            def error(_, m): self.log("  yt-dlp: " + str(m).replace("ERROR: ", "")[:200])

        opts = {
            "outtmpl": os.path.join(folder, "%(upload_date>%Y-%m-%d|0000-00-00)s_%(id)s_%(title).60B.%(ext)s"),
            "format": "bv*+ba/b" if ff else "b",
            "merge_output_format": "mp4",
            "cookiefile": write_cookie_file(self.ctx.cookies(), COOKIE_TMP),
            "quiet": True, "no_warnings": True, "noprogress": True,
            "logger": Quiet(), "progress_hooks": [hook],
            "retries": 5, "fragment_retries": 5, "windowsfilenames": True,
            "noplaylist": True, "overwrites": False,
        }
        if ff:
            opts["ffmpeg_location"] = ff
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info and info.get("_type") == "playlist":
                info = (info.get("entries") or [None])[0] or info
            path = info.get("filepath") or (info.get("requested_downloads") or [{}])[0].get("filepath") \
                if info else None
            return path or state["file"]

    def fallback_download(self, url, folder, vid, label):
        """Dự phòng: mở trang video bằng trình duyệt, gom HTML + dữ liệu Facebook tải thêm (GraphQL),
        lấy link mp4 đúng id video. Facebook tách hình / tiếng (DASH) -> tải 2 phần rồi ghép bằng ffmpeg."""
        self.ensure_page()
        page = self.page
        bodies = []

        def on_resp(r):
            try:
                u = r.url
                if ("graphql" in u or "/ajax/" in u or r.request.resource_type in ("document", "xhr", "fetch")) \
                        and "fbcdn" not in u and len(bodies) < 400:
                    t = r.text()
                    if "base_url" in t or "playable_url" in t or "browser_native" in t or "hd_src" in t:
                        bodies.append(t)
            except Exception:
                pass
        page.on("response", on_resp)
        try:
            page.goto(url, wait_until="domcontentloaded")
            src = {}
            for _ in range(6):                      # chờ tối đa ~15 giây cho Facebook nạp dữ liệu video
                page.wait_for_timeout(2500)
                if self.check_login_wall(page):
                    return None
                vid = vid or video_id(page.url)
                src = find_video_sources([page.content()] + bodies, vid)
                if src.get("single") or src.get("video"):
                    break
                try:                                # bấm phát để Facebook tải luồng video
                    page.evaluate("() => { const v = document.querySelector('video'); if (v) { v.muted = true; v.play(); } }")
                except Exception:
                    pass
        finally:
            try:
                page.remove_listener("response", on_resp)
            except Exception:
                pass
        if not (src.get("single") or src.get("video")):
            self.save_debug(page, "khong_thay_video")
            return None
        vid = vid or video_id(page.url) or time.strftime("%H%M%S")
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, f"0000-00-00_{vid}_video.mp4")
        hdr = {"User-Agent": REAL_UA, "Referer": "https://www.facebook.com/"}

        def prog_for(tag):
            def prog(done, total):
                self.status(f"{label}{tag}: {done * 100 // total}%" if total else f"{label}{tag}: {done / 1048576:.1f} MB")
            return prog
        if src.get("single"):
            stream_download(src["single"], dest, hdr, prog_for(""), self.stop)
            return dest
        ff = find_ffmpeg()
        if not src.get("audio") or not ff:
            if src.get("audio") and not ff:
                self.log("  (chưa có ffmpeg -> chỉ tải được phần hình, không có tiếng)")
            stream_download(src["video"], dest, hdr, prog_for(" (hình)"), self.stop)
            return dest
        vtmp, atmp = dest + ".v.mp4", dest + ".a.m4a"
        try:
            stream_download(src["video"], vtmp, hdr, prog_for(" (hình)"), self.stop)
            stream_download(src["audio"], atmp, hdr, prog_for(" (tiếng)"), self.stop)
            self.status(f"{label}: đang ghép hình + tiếng...")
            flags = 0x08000000 if os.name == "nt" else 0
            r = subprocess.run([ff, "-y", "-loglevel", "error", "-i", vtmp, "-i", atmp, "-c", "copy",
                                "-map", "0:v:0", "-map", "1:a:0", dest], capture_output=True, creationflags=flags)
            if r.returncode != 0 or not os.path.isfile(dest):
                os.replace(vtmp, dest)              # ghép lỗi -> giữ phần hình
                self.log("  (ghép tiếng lỗi -> lưu phần hình)")
        finally:
            for t in (vtmp, atmp):
                try:
                    os.remove(t)
                except Exception:
                    pass
        return dest

    def download_video(self, url, folder, label="Video"):
        vid = video_id(url)
        old = find_existing_video(folder, vid)
        if old:
            self.log(f"  {label}: đã có -> bỏ qua ({os.path.basename(old)})")
            return True
        err = None
        if yt_dlp is not None:
            for try_url in video_url_variants(url)[:3]:
                if self.stop.is_set():
                    return False
                try:
                    path = self.ytdlp_download(try_url, folder, label)
                    if path:
                        self.log(f"  {label}: ✓ {os.path.basename(path)}")
                        self.q.put(("saved", 1))
                        return True
                except Exception as e:
                    if self.stop.is_set():
                        return False
                    err = str(e).splitlines()[0][:150]
        else:
            err = "chưa cài yt-dlp"
        self.log(f"  {label}: yt-dlp không tải được ({err}) -> thử cách dự phòng...")
        try:
            path = self.fallback_download(url, folder, vid, label)
            if path:
                self.log(f"  {label}: ✓ {os.path.basename(path)} (bản dự phòng, có thể không phải chất lượng cao nhất)")
                self.q.put(("saved", 1))
                return True
        except Exception as e:
            if is_closed_error(e):
                raise
            self.log(f"  lỗi dự phòng: {str(e).splitlines()[0][:150]}")
        self.log(f"  {label}: ✗ không tải được {url}")
        return False

    def download_video_list(self, items):
        total = len(items)
        self.q.put(("total", total))
        ok = 0
        for i, it in enumerate(items, 1):
            if self.stop.is_set():
                break
            label = f"Video {i}/{total}"
            if it.get("title"):
                self.log(f"  [{i}/{total}] {it['title'][:80]}")
            try:
                if self.download_video(it["url"], it["folder"], label):
                    ok += 1
            except Exception as e:
                self.log(f"  lỗi {label}: {e.__class__.__name__}")
            self.q.put(("progress", i))
        return total, ok

    # ---- duyệt ảnh
    def find_first_photo(self, page, url):
        if is_photo_url(url):
            return url
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        if self.check_login_wall(page):
            return None
        if page.url != url:
            self.log(f"  -> chuyển tới: {page.url.split('?')[0]}")
        set_id = get_set(url)
        links, best = [], None
        for i in range(8):  # chờ tối đa ~20s cho bài viết tải xong
            links = page.evaluate(PHOTO_LINKS_JS)
            best = rank_post_photos(links, page.url, set_id)
            pid = post_id_from(page.url)
            if best and (not pid or pid in best or i >= 3):
                break
            if i % 2:
                page.mouse.wheel(0, 700)
            page.wait_for_timeout(2500)
        if not best:
            self.save_debug(page, "khong_thay_anh")
        return best

    def save_debug(self, page, tag):
        """Lưu ảnh chụp + HTML trang để tìm lỗi khi không thấy ảnh."""
        try:
            d = os.path.join(DATA_DIR, "debug")
            os.makedirs(d, exist_ok=True)
            base = os.path.join(d, time.strftime(f"%Y%m%d_%H%M%S_{tag}"))
            page.screenshot(path=base + ".png", full_page=False)
            with open(base + ".html", "w", encoding="utf-8") as f:
                f.write(page.content())
            self.log(f"  Đã lưu ảnh chụp trang để kiểm tra: {base}.png")
        except Exception:
            pass

    def wait_img(self, page, prev_src, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end and not self.stop.is_set():
            try:
                src = page.evaluate(LARGEST_IMG_JS)
            except Exception as e:
                if is_closed_error(e):
                    raise
                src = None
            if src and src != prev_src:
                return src
            page.wait_for_timeout(400)
        return None

    def wait_url_change(self, page, old, timeout=6.0):
        end = time.time() + timeout
        while time.time() < end and not self.stop.is_set():
            if page.url != old:
                return True
            page.wait_for_timeout(300)
        return False

    def go_next(self, page):
        old = page.url
        try:
            page.mouse.move(640, 450)
            page.keyboard.press("ArrowRight")
        except Exception as e:
            if is_closed_error(e):
                raise
        if self.wait_url_change(page, old):
            return True
        for label in NEXT_LABELS:
            try:
                loc = page.locator(f'[aria-label="{label}"]')
                if loc.count():
                    loc.first.click(timeout=2000)
                    if self.wait_url_change(page, old):
                        return True
            except Exception as e:
                if is_closed_error(e):
                    raise
        return False

    def save(self, src, fbid, index, folder):
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{index:04d}_{fbid}{ext_from(src)}")
        if os.path.exists(path):
            return True
        try:
            r = self.ctx.request.get(src, headers={"Referer": "https://www.facebook.com/"}, timeout=60000)
            if r.ok:
                with open(path, "wb") as f:
                    f.write(r.body())
                return True
            self.log(f"  lỗi HTTP {r.status} ảnh {fbid}")
        except Exception as e:
            if is_closed_error(e):
                raise
            self.log(f"  lỗi tải ảnh {fbid}: {str(e).splitlines()[0][:150]}")
        return False

    # Cách 1: bài viết -> bấm "ảnh tiếp theo" tới khi vòng lại
    def crawl(self, start_url, max_n, folder):
        seen, prev_src = set(), None
        count = ok = recover = 0
        last_url, need_goto, resume = start_url, True, False
        while not self.stop.is_set():
            try:
                if need_goto:
                    self.ensure_page()
                    self.page.goto(last_url, wait_until="domcontentloaded")
                    self.page.wait_for_timeout(2500)
                    need_goto = False
                    if resume:
                        resume = False
                        if not self.go_next(self.page):
                            self.log("Không còn ảnh tiếp theo.")
                            break
                page = self.page
                fbid = get_fbid(page.url) or page.url
                if fbid in seen:
                    self.log("Đã quay lại ảnh đầu tiên -> hết ảnh.")
                    break
                src = self.wait_img(page, prev_src)
                if src:
                    if self.save(src, fbid, count + 1, folder):
                        ok += 1
                        self.q.put(("saved", 1))
                    count += 1
                    prev_src = src
                    self.log(f"  [{count}] đã tải ảnh {fbid}")
                else:
                    self.log(f"  bỏ qua {fbid} (không thấy ảnh, có thể là video)")
                seen.add(fbid)
                last_url = page.url
                if count >= max_n:
                    self.log("Đạt giới hạn số ảnh.")
                    break
                if not self.go_next(page):
                    self.log("Không còn ảnh tiếp theo.")
                    break
            except Exception as e:
                if self.stop.is_set():
                    break
                recover += 1
                if recover > MAX_RECOVER:
                    self.log(f"Dừng vì lỗi lặp lại nhiều lần: {e}")
                    break
                self.log(f"  Trình duyệt bị đóng/lỗi -> mở lại và chạy tiếp ({recover}/{MAX_RECOVER})")
                need_goto = True
                resume = len(seen) > 0
        return count, ok

    # Cách 2: album / lưới ảnh -> cuộn lấy hết link, rồi mở từng ảnh
    def collect_grid(self, url, max_n):
        self.ensure_page()
        page = self.page
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(4000)
        if self.check_login_wall(page):
            return []
        set_id = get_set(url)
        links, stable, last = [], 0, -1
        while stable < 4 and not self.stop.is_set():
            links = dedupe_photos(page.evaluate(GRID_LINKS_JS), set_id)
            n = len(links)
            stable = stable + 1 if n == last else 0
            last = n
            self.status(f"Đang quét album: {n} ảnh")
            if n >= max_n:
                break
            page.mouse.wheel(0, 3000)
            page.wait_for_timeout(1500)
        return links[:max_n]

    def download_grid(self, url, max_n, folder):
        links = []
        for attempt in range(3):
            try:
                links = self.collect_grid(url, max_n)
                break
            except Exception as e:
                self.log(f"  lỗi quét album, thử lại ({attempt + 1}/3): {e.__class__.__name__}")
        if not links:
            self.log("Không tìm thấy ảnh nào trong album.")
            return 0, 0
        total = len(links)
        self.log(f"Album có {total} ảnh. Bắt đầu tải...")
        self.q.put(("total", total))
        self.status("Đang tải ảnh...")
        ok = 0
        for i, link in enumerate(links, 1):
            if self.stop.is_set():
                break
            fbid = get_fbid(link)
            for attempt in range(3):
                try:
                    self.ensure_page()
                    self.page.goto(link, wait_until="domcontentloaded")
                    src = self.wait_img(self.page, None, timeout=12)
                    if src and self.save(src, fbid, i, folder):
                        ok += 1
                        self.q.put(("saved", 1))
                        self.log(f"  [{i}/{total}] đã tải ảnh {fbid}")
                    else:
                        self.log(f"  [{i}/{total}] bỏ qua {fbid} (không thấy ảnh)")
                    break
                except Exception as e:
                    if self.stop.is_set():
                        break
                    self.log(f"  lỗi ảnh {fbid}, thử lại ({attempt + 1}/3): {e.__class__.__name__}")
            self.q.put(("progress", i))
        return total, ok

    # ---- chạy danh sách công việc
    def run(self, jobs, out_dir, max_n):
        self.status("Đang khởi động" + (" (chạy ẩn)..." if self.headless else "..."))
        with sync_playwright() as p:
            self.start_browser(p)
            try:
                for n, job in enumerate(jobs, 1):
                    if self.stop.is_set():
                        break
                    url = job["url"]
                    self.q.put(("link", (n, len(jobs))))
                    self.q.put(("total", 0))
                    title = job.get("name") or url
                    self.log(f"\n=== {n}/{len(jobs)}: {title}")
                    if job.get("folder"):
                        folder = os.path.join(out_dir, job["folder"])
                    else:
                        folder = os.path.join(out_dir, safe_name(folder_key(url, url)))
                    self.q.put(("folder", folder))

                    if job.get("kind") == "videos" or is_video_url(url):
                        items = job.get("items") or [{"url": url, "folder": os.path.join(out_dir, "Video_le")}]
                        for it in items:
                            it["folder"] = os.path.join(out_dir, it["folder"]) if not os.path.isabs(it["folder"]) \
                                else it["folder"]
                        self.q.put(("folder", items[0]["folder"]))
                        self.log(f"Lưu vào: {items[0]['folder']}")
                        self.status("Đang tải video...")
                        total, ok = self.download_video_list(items)
                        self.log(f"Xong: {ok}/{total} video đã lưu.")
                        continue

                    if is_grid_url(url):
                        self.log(f"Lưu vào: {folder}")
                        total, ok = self.download_grid(url, max_n, folder)
                        self.log(f"Xong: {ok}/{total} ảnh đã lưu.")
                        continue

                    self.status("Đang tìm ảnh...")
                    first = None
                    for attempt in range(3):
                        try:
                            self.ensure_page()
                            first = self.find_first_photo(self.page, url)
                            break
                        except Exception as e:
                            self.log(f"  lỗi mở link, thử lại ({attempt + 1}/3): {e.__class__.__name__}")
                    if not first:
                        self.log("Không thấy ảnh -> thử tải video trong bài viết...")
                        vfolder = os.path.join(out_dir, "Video_le")
                        if self.download_video(url, vfolder, "Video"):
                            self.q.put(("folder", vfolder))
                        else:
                            self.log("Không tìm thấy ảnh/video nào. Kiểm tra đã đăng nhập chưa.")
                        continue
                    if not job.get("folder"):
                        folder = os.path.join(out_dir, safe_name(folder_key(first, url)))
                        self.q.put(("folder", folder))
                    self.log(f"Lưu vào: {folder}")
                    self.status("Đang tải ảnh...")
                    count, ok = self.crawl(first, max_n, folder)
                    self.log(f"Xong: {ok}/{count} ảnh đã lưu.")
            finally:
                self.close_browser()
                try:
                    os.remove(COOKIE_TMP)
                except Exception:
                    pass


# ---------------------------------------------------------------- GUI
COL = {
    "bg": "#0f1117",
    "card": "#181b24",
    "card2": "#1f2330",
    "border": "#2a2f3d",
    "text": "#e8eaf0",
    "muted": "#8b91a3",
    "accent": "#4f7dff",
    "accent_h": "#3d68e6",
    "green": "#18c47c",
    "green_h": "#12a668",
    "red": "#ef4f5f",
    "red_h": "#d33d4c",
}


class App(ctk.CTk if ctk else tk.Tk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title(APP_NAME)
        self.geometry("1020x900")
        self.minsize(800, 680)
        self.configure(fg_color=COL["bg"])
        self.set_icon()

        self.q = queue.Queue()
        self.stop = threading.Event()
        self.thread = None
        self.saved_total = 0
        self.last_folder = None
        self.album_vars = []      # [(BooleanVar, job)]
        self.album_page = ""
        self.video_vars = []      # [(BooleanVar, item)]
        self.cfg = load_config()
        self.latest = None
        self.updating = False
        self.is_busy = False

        self.font_title = ctk.CTkFont(size=22, weight="bold")
        self.font_h = ctk.CTkFont(size=14, weight="bold")
        self.font_b = ctk.CTkFont(size=13)
        self.font_s = ctk.CTkFont(size=12)
        self.font_stat = ctk.CTkFont(size=24, weight="bold")
        self.font_mono = ctk.CTkFont(family="Consolas" if os.name == "nt" else "Menlo", size=12)

        self.build_header()
        self.build_tabs()
        self.build_options()
        self.build_actions()
        self.build_stats()
        self.build_log()

        self.refresh_login_badge()
        if sync_playwright is None:
            self.write("⚠ Chưa cài Playwright: pip install playwright")
        if yt_dlp is None:
            self.write("⚠ Chưa cài yt-dlp: pip install yt-dlp imageio-ffmpeg")
        self.write(f"{APP_NAME} v{APP_VERSION} sẵn sàng.")
        self.after(100, self.poll)
        self.after(1500, lambda: self.check_update(silent=True))

    # ---------- dựng giao diện
    def set_icon(self):
        try:
            if os.name == "nt" and os.path.exists(ICON_ICO):
                self.iconbitmap(ICON_ICO)
            elif os.path.exists(ICON_PNG):
                self._icon_img = tk.PhotoImage(file=ICON_PNG)
                self.iconphoto(True, self._icon_img)
        except Exception:
            pass

    def card(self, parent, **kw):
        return ctk.CTkFrame(parent, fg_color=COL["card"], corner_radius=14,
                            border_width=1, border_color=COL["border"], **kw)

    def small_btn(self, parent, text, cmd, width=70):
        return ctk.CTkButton(parent, text=text, width=width, height=28, corner_radius=8, font=self.font_s,
                             fg_color=COL["card2"], hover_color=COL["border"], command=cmd)

    def build_header(self):
        h = ctk.CTkFrame(self, fg_color="transparent")
        h.pack(fill="x", padx=20, pady=(18, 6))
        if Image and os.path.exists(ICON_PNG):
            logo = ctk.CTkImage(Image.open(ICON_PNG), size=(48, 48))
            ctk.CTkLabel(h, image=logo, text="").pack(side="left", padx=(0, 12))
        tbox = ctk.CTkFrame(h, fg_color="transparent")
        tbox.pack(side="left")
        ctk.CTkLabel(tbox, text=APP_NAME, font=self.font_title, text_color=COL["text"]).pack(anchor="w")
        ctk.CTkLabel(tbox, text="Tải toàn bộ ảnh & video từ bài viết, album, trang Facebook",
                     font=self.font_s, text_color=COL["muted"]).pack(anchor="w")

        right = ctk.CTkFrame(h, fg_color="transparent")
        right.pack(side="right")
        self.badge = ctk.CTkLabel(right, text="", font=self.font_s, corner_radius=12,
                                  fg_color=COL["card2"], padx=12, pady=4)
        self.badge.pack(side="left", padx=(0, 10))
        self.b_login = ctk.CTkButton(right, text="Đăng nhập Facebook", width=160, height=36,
                                     corner_radius=10, font=self.font_b,
                                     fg_color=COL["accent"], hover_color=COL["accent_h"],
                                     command=self.do_login)
        self.b_login.pack(side="left")
        self.b_update = ctk.CTkButton(right, text="⟳  Cập nhật", width=120, height=36, corner_radius=10,
                                      font=self.font_b, fg_color=COL["card2"], hover_color=COL["border"],
                                      command=self.do_update)
        self.b_update.pack(side="left", padx=(8, 0))

    def build_tabs(self):
        self.tabs = ctk.CTkTabview(self, height=270, corner_radius=14, fg_color=COL["card"],
                                   border_width=1, border_color=COL["border"],
                                   segmented_button_selected_color=COL["accent"],
                                   segmented_button_selected_hover_color=COL["accent_h"],
                                   segmented_button_unselected_color=COL["card2"])
        self.tabs.pack(fill="x", padx=20, pady=6)
        self.TAB_LINK = "  🔗  Link bài viết / album  "
        self.TAB_ALBUM = "  🗂  Album của trang  "
        self.TAB_VIDEO = "  🎬  Video & Reels của trang  "
        t1 = self.tabs.add(self.TAB_LINK)
        t2 = self.tabs.add(self.TAB_ALBUM)
        t3 = self.tabs.add(self.TAB_VIDEO)

        # --- tab 1: danh sách link
        top = ctk.CTkFrame(t1, fg_color="transparent")
        top.pack(fill="x", padx=6, pady=(2, 4))
        ctk.CTkLabel(top, text="Mỗi dòng 1 link: bài viết, album, tab Ảnh của trang, link ảnh, link video hoặc reel.",
                     font=self.font_s, text_color=COL["muted"]).pack(side="left")
        self.small_btn(top, "Xóa", lambda: self.links.delete("1.0", "end"), 60).pack(side="right")
        self.small_btn(top, "Dán", self.paste, 60).pack(side="right", padx=6)
        self.links = ctk.CTkTextbox(t1, corner_radius=10, font=self.font_b,
                                    fg_color=COL["bg"], border_width=1, border_color=COL["border"])
        self.links.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        # --- tab 2: album của trang
        row = ctk.CTkFrame(t2, fg_color="transparent")
        row.pack(fill="x", padx=6, pady=(2, 6))
        self.page_url = tk.StringVar()
        ctk.CTkEntry(row, textvariable=self.page_url, height=34, corner_radius=8, font=self.font_b,
                     fg_color=COL["bg"], border_color=COL["border"],
                     placeholder_text="Link trang / hồ sơ, vd: https://www.facebook.com/TheLuckyArtAi"
                     ).pack(side="left", fill="x", expand=True)
        self.b_albums = ctk.CTkButton(row, text="🔍  Lấy danh sách album", width=190, height=34, corner_radius=8,
                                      font=self.font_b, fg_color=COL["accent"], hover_color=COL["accent_h"],
                                      command=self.do_list_albums)
        self.b_albums.pack(side="left", padx=(8, 0))

        bar = ctk.CTkFrame(t2, fg_color="transparent")
        bar.pack(fill="x", padx=6)
        self.album_info = ctk.CTkLabel(bar, text="Chưa có danh sách album.", font=self.font_s,
                                       text_color=COL["muted"])
        self.album_info.pack(side="left")
        self.small_btn(bar, "Bỏ chọn", lambda: self.set_all_albums(False), 80).pack(side="right")
        self.small_btn(bar, "Chọn tất cả", lambda: self.set_all_albums(True), 90).pack(side="right", padx=6)

        self.album_list = ctk.CTkScrollableFrame(t2, corner_radius=10, fg_color=COL["bg"],
                                                 border_width=1, border_color=COL["border"])
        self.album_list.pack(fill="both", expand=True, padx=6, pady=6)

        # --- tab 3: video & reels của trang
        row = ctk.CTkFrame(t3, fg_color="transparent")
        row.pack(fill="x", padx=6, pady=(2, 6))
        self.video_page = tk.StringVar(value=self.cfg.get("video_page", ""))
        ctk.CTkEntry(row, textvariable=self.video_page, height=34, corner_radius=8, font=self.font_b,
                     fg_color=COL["bg"], border_color=COL["border"],
                     placeholder_text="Link trang / hồ sơ, vd: https://www.facebook.com/profile.php?id=61593271552404"
                     ).pack(side="left", fill="x", expand=True)
        self.want_video = tk.BooleanVar(value=True)
        self.want_reels = tk.BooleanVar(value=True)
        for txt, var in (("Video", self.want_video), ("Reels", self.want_reels)):
            ctk.CTkCheckBox(row, text=txt, variable=var, font=self.font_b, width=70, checkbox_width=20,
                            checkbox_height=20, fg_color=COL["accent"], hover_color=COL["accent_h"]
                            ).pack(side="left", padx=(10, 0))
        self.b_videos = ctk.CTkButton(row, text="🔍  Lấy danh sách video", width=190, height=34, corner_radius=8,
                                      font=self.font_b, fg_color=COL["accent"], hover_color=COL["accent_h"],
                                      command=self.do_list_videos)
        self.b_videos.pack(side="left", padx=(8, 0))

        bar = ctk.CTkFrame(t3, fg_color="transparent")
        bar.pack(fill="x", padx=6)
        self.video_info = ctk.CTkLabel(bar, text="Chưa có danh sách video.", font=self.font_s,
                                       text_color=COL["muted"])
        self.video_info.pack(side="left")
        self.small_btn(bar, "Bỏ chọn", lambda: self.set_all_videos(False), 80).pack(side="right")
        self.small_btn(bar, "Chọn tất cả", lambda: self.set_all_videos(True), 90).pack(side="right", padx=6)

        self.video_list = ctk.CTkScrollableFrame(t3, corner_radius=10, fg_color=COL["bg"],
                                                 border_width=1, border_color=COL["border"])
        self.video_list.pack(fill="both", expand=True, padx=6, pady=6)

    def build_options(self):
        c = self.card(self)
        c.pack(fill="x", padx=20, pady=6)
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(12, 6))
        ctk.CTkLabel(row, text="Lưu vào", font=self.font_b, text_color=COL["muted"]).pack(side="left")
        self.out = tk.StringVar(value=self.cfg.get("out_dir") or DEFAULT_OUT)
        ctk.CTkEntry(row, textvariable=self.out, height=34, corner_radius=8, font=self.font_b,
                     fg_color=COL["bg"], border_color=COL["border"]).pack(side="left", fill="x", expand=True, padx=10)
        ctk.CTkButton(row, text="Chọn…", width=70, height=34, corner_radius=8, font=self.font_b,
                      fg_color=COL["card2"], hover_color=COL["border"], command=self.pick).pack(side="left")

        row2 = ctk.CTkFrame(c, fg_color="transparent")
        row2.pack(fill="x", padx=16, pady=(0, 12))
        self.headless = tk.BooleanVar(value=True)
        ctk.CTkSwitch(row2, text="Chạy ẩn (không hiện trình duyệt khi tải)", variable=self.headless,
                      font=self.font_b, progress_color=COL["green"]).pack(side="left")
        self.maxn = tk.StringVar(value="5000")
        ctk.CTkEntry(row2, textvariable=self.maxn, width=70, height=30, corner_radius=8, font=self.font_b,
                     fg_color=COL["bg"], border_color=COL["border"], justify="center").pack(side="right")
        ctk.CTkLabel(row2, text="Tối đa ảnh / video mỗi mục", font=self.font_b,
                     text_color=COL["muted"]).pack(side="right", padx=6)

    def build_actions(self):
        a = ctk.CTkFrame(self, fg_color="transparent")
        a.pack(fill="x", padx=20, pady=6)
        self.b_start = ctk.CTkButton(a, text="▶  Bắt đầu tải", height=44, corner_radius=12,
                                     font=ctk.CTkFont(size=15, weight="bold"),
                                     fg_color=COL["green"], hover_color=COL["green_h"], command=self.do_start)
        self.b_start.pack(side="left", fill="x", expand=True)
        self.b_stop = ctk.CTkButton(a, text="■  Dừng", width=120, height=44, corner_radius=12, font=self.font_h,
                                    fg_color=COL["red"], hover_color=COL["red_h"], state="disabled",
                                    command=self.do_stop)
        self.b_stop.pack(side="left", padx=10)
        ctk.CTkButton(a, text="📁  Mở thư mục", width=150, height=44, corner_radius=12, font=self.font_h,
                      fg_color=COL["card2"], hover_color=COL["border"],
                      command=self.open_out).pack(side="left")

    def stat_tile(self, parent, title, value):
        t = self.card(parent)
        ctk.CTkLabel(t, text=title, font=self.font_s, text_color=COL["muted"]).pack(anchor="w", padx=14, pady=(8, 0))
        v = ctk.CTkLabel(t, text=value, font=self.font_stat, text_color=COL["text"])
        v.pack(anchor="w", padx=14, pady=(0, 8))
        return t, v

    def build_stats(self):
        s = ctk.CTkFrame(self, fg_color="transparent")
        s.pack(fill="x", padx=20, pady=4)
        s.grid_columnconfigure((0, 1, 2), weight=1, uniform="s")
        t1, self.v_link = self.stat_tile(s, "Mục", "0 / 0")
        t2, self.v_saved = self.stat_tile(s, "Ảnh / video đã tải", "0")
        t3, self.v_status = self.stat_tile(s, "Trạng thái", "Sẵn sàng")
        self.v_status.configure(font=ctk.CTkFont(size=16, weight="bold"))
        for i, t in enumerate((t1, t2, t3)):
            t.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0 if i == 2 else 6))
        self.pbar = ctk.CTkProgressBar(self, mode="determinate", height=6, corner_radius=3,
                                       progress_color=COL["accent"], fg_color=COL["card2"])
        self.pbar.pack(fill="x", padx=20, pady=(8, 4))
        self.pbar.set(0)
        self.grid_total = 0

    def build_log(self):
        c = self.card(self)
        c.pack(fill="both", expand=True, padx=20, pady=(6, 8))
        ctk.CTkLabel(c, text="Nhật ký", font=self.font_h, text_color=COL["text"]).pack(anchor="w", padx=16, pady=(10, 4))
        self.logbox = ctk.CTkTextbox(c, font=self.font_mono, corner_radius=10, fg_color=COL["bg"],
                                     text_color="#b9c0d4", border_width=0, wrap="word")
        self.logbox.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self.logbox.configure(state="disabled")
        ctk.CTkLabel(self, text=f"v{APP_VERSION}  •  Dữ liệu & phiên đăng nhập: {DATA_DIR}",
                     font=ctk.CTkFont(size=11), text_color=COL["muted"]).pack(anchor="w", padx=22, pady=(0, 10))

    # ---------- album list
    def fill_albums(self, page_url, items):
        for w in self.album_list.winfo_children():
            w.destroy()
        self.album_vars = []
        self.album_page = page_url
        pname = safe_name(page_name(page_url))

        def add_row(text, sub, job, checked):
            var = tk.BooleanVar(value=checked)
            r = ctk.CTkFrame(self.album_list, fg_color="transparent")
            r.pack(fill="x", padx=4, pady=2)
            ctk.CTkCheckBox(r, text=text, variable=var, font=self.font_b, checkbox_width=20, checkbox_height=20,
                            fg_color=COL["accent"], hover_color=COL["accent_h"]).pack(side="left")
            if sub:
                ctk.CTkLabel(r, text=sub, font=self.font_s, text_color=COL["muted"]).pack(side="right", padx=6)
            self.album_vars.append((var, job))

        add_row("⭐ Tất cả ảnh của trang (tab Ảnh)", "",
                {"url": all_photos_url(page_url), "name": f"{pname} - Tất cả ảnh",
                 "folder": os.path.join(pname, "_Tat_ca_anh")}, False)
        for it in items:
            add_row(it["name"], it.get("count", ""),
                    {"url": it["url"], "name": it["name"],
                     "folder": os.path.join(pname, safe_name(it["name"]))}, False)
        self.album_info.configure(text=f"{pname}: {len(items)} album — tick những album muốn tải.")

    def set_all_albums(self, v):
        for var, _ in self.album_vars:
            var.set(v)

    # ---------- video list
    def fill_videos(self, page_url, items):
        for w in self.video_list.winfo_children():
            w.destroy()
        self.video_vars = []
        pname = safe_name(page_name(page_url))
        nv = sum(1 for it in items if it["kind"] != "reel")
        nr = len(items) - nv
        for it in items:
            var = tk.BooleanVar(value=True)
            r = ctk.CTkFrame(self.video_list, fg_color="transparent")
            r.pack(fill="x", padx=4, pady=1)
            icon = "🎞" if it["kind"] == "reel" else "🎬"
            ctk.CTkCheckBox(r, text=f"{icon}  {it['title'][:90]}", variable=var, font=self.font_b,
                            checkbox_width=20, checkbox_height=20,
                            fg_color=COL["accent"], hover_color=COL["accent_h"]).pack(side="left")
            if it.get("dur"):
                ctk.CTkLabel(r, text=it["dur"], font=self.font_s, text_color=COL["muted"]).pack(side="right", padx=6)
            sub = "Reels" if it["kind"] == "reel" else "Videos"
            self.video_vars.append((var, {"url": video_watch_url(it["id"], it["kind"]), "title": it["title"],
                                          "folder": os.path.join(pname, sub)}))
        self.video_info.configure(text=f"{pname}: {nv} video, {nr} reel — tick những video muốn tải.")

    def set_all_videos(self, v):
        for var, _ in self.video_vars:
            var.set(v)

    # ---------- tiện ích
    def refresh_login_badge(self):
        if os.path.exists(LOGIN_MARK):
            self.badge.configure(text="● Đã đăng nhập", text_color=COL["green"])
            self.b_login.configure(text="Đăng nhập lại")
        else:
            self.badge.configure(text="● Chưa đăng nhập", text_color="#f5a524")

    def paste(self):
        try:
            txt = self.clipboard_get()
        except Exception:
            return
        cur = self.links.get("1.0", "end").strip()
        self.links.insert("end", ("\n" if cur else "") + txt.strip())

    def pick(self):
        d = filedialog.askdirectory(initialdir=self.out.get())
        if d:
            self.out.set(d)

    def open_out(self):
        open_folder(self.last_folder or self.out.get())

    def write(self, msg):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", msg + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def busy(self, on):
        self.is_busy = on
        st = "disabled" if on else "normal"
        for b in (self.b_login, self.b_start, self.b_albums, self.b_videos):
            b.configure(state=st)
        self.b_stop.configure(state="normal" if on else "disabled")
        if on:
            self.set_indeterminate()
        else:
            self.pbar.stop()
            self.pbar.configure(mode="determinate")
            self.pbar.set(0)

    def set_indeterminate(self):
        self.pbar.configure(mode="indeterminate")
        self.pbar.start()

    def launch(self, fn, *args, headless=True):
        if sync_playwright is None:
            messagebox.showerror("Thiếu thư viện", "Chưa cài Playwright.")
            return
        self.stop.clear()
        self.busy(True)
        w = Worker(self.q, self.stop, headless=headless)

        def job():
            try:
                getattr(w, fn)(*args)
            except Exception as e:
                self.q.put(("log", f"LỖI: {e}"))
            finally:
                self.q.put(("done", None))

        self.thread = threading.Thread(target=job, daemon=True)
        self.thread.start()

    def need_login_ok(self):
        if os.path.exists(LOGIN_MARK):
            return True
        return messagebox.askyesno("Chưa đăng nhập",
                                   "Bạn chưa đăng nhập Facebook trong tool.\nNhiều ảnh sẽ không xem được. Vẫn tiếp tục?")

    # ---------- hành động
    def do_login(self):
        self.launch("login", headless=False)

    def do_stop(self):
        self.stop.set()
        self.v_status.configure(text="Đang dừng...")

    def do_list_albums(self):
        url = self.page_url.get().strip()
        if not url.startswith("http"):
            messagebox.showwarning("Thiếu link", "Hãy nhập link trang hoặc hồ sơ Facebook.")
            return
        if not self.need_login_ok():
            return
        self.launch("list_albums", url, headless=self.headless.get())

    def do_list_videos(self):
        url = self.video_page.get().strip()
        if not url.startswith("http"):
            messagebox.showwarning("Thiếu link", "Hãy nhập link trang hoặc hồ sơ Facebook.")
            return
        tabs = [t for t, v in (("videos", self.want_video), ("reels", self.want_reels)) if v.get()]
        if not tabs:
            messagebox.showwarning("Chưa chọn", "Hãy tick Video và/hoặc Reels.")
            return
        if not self.need_login_ok():
            return
        save_config(video_page=url)
        try:
            max_n = max(1, int(self.maxn.get()))
        except ValueError:
            max_n = 5000
        self.launch("list_videos", url, tabs, max_n, headless=self.headless.get())

    def collect_jobs(self):
        if self.tabs.get() == self.TAB_VIDEO:
            items = [dict(it) for var, it in self.video_vars if var.get()]
            if not items:
                messagebox.showwarning("Chưa chọn video", "Hãy lấy danh sách video và tick ít nhất 1 video.")
                return []
            if yt_dlp is None:
                self.write("⚠ Chưa cài yt-dlp (pip install yt-dlp) -> chỉ dùng được cách tải dự phòng.")
            name = safe_name(page_name(self.video_page.get()))
            return [{"url": self.video_page.get().strip(), "kind": "videos", "items": items,
                     "name": f"{name} - {len(items)} video"}]
        if self.tabs.get() == self.TAB_ALBUM:
            jobs = [job for var, job in self.album_vars if var.get()]
            if not jobs:
                messagebox.showwarning("Chưa chọn album", "Hãy lấy danh sách album và tick ít nhất 1 album.")
            return jobs
        links = [l.strip() for l in self.links.get("1.0", "end").splitlines() if l.strip().startswith("http")]
        if not links:
            messagebox.showwarning("Thiếu link", "Hãy dán ít nhất 1 link Facebook.")
        return [{"url": u} for u in links]

    def do_start(self):
        jobs = self.collect_jobs()
        if not jobs or not self.need_login_ok():
            return
        try:
            max_n = max(1, int(self.maxn.get()))
        except ValueError:
            max_n = 5000
        save_config(out_dir=self.out.get())
        self.saved_total = 0
        self.v_saved.configure(text="0")
        self.launch("run", jobs, self.out.get(), max_n, headless=self.headless.get())

    # ---------- cập nhật
    def check_update(self, silent=False):
        def job():
            try:
                rel = fetch_latest()
                self.q.put(("update_info", (rel, silent)))
            except Exception as e:
                if not silent:
                    self.q.put(("update_err", f"Không kiểm tra được cập nhật: {e}"))
        threading.Thread(target=job, daemon=True).start()

    def on_update_info(self, rel, silent):
        tag = rel.get("tag_name", "")
        if is_newer(tag):
            self.latest = rel
            self.b_update.configure(text=f"⬆  Có bản {tag}", fg_color="#f5a524", hover_color="#d98f12",
                                    text_color="#111")
            self.write(f"🔔 Đã có bản mới {tag}. Bấm nút 'Có bản {tag}' để cập nhật.")
            if not silent:
                self.ask_update()
        else:
            self.latest = None
            if not silent:
                messagebox.showinfo(APP_NAME, f"Bạn đang dùng bản mới nhất (v{APP_VERSION}).")

    def do_update(self):
        if self.updating:
            return
        if self.latest:
            self.ask_update()
        else:
            self.b_update.configure(text="Đang kiểm tra…")
            self.after(3000, lambda: self.latest or self.b_update.configure(text="⟳  Cập nhật"))
            self.check_update(silent=False)

    def ask_update(self):
        rel = self.latest
        tag = rel.get("tag_name", "")
        notes = (rel.get("body") or "").strip()
        if len(notes) > 700:
            notes = notes[:700] + "…"
        if self.is_busy:
            messagebox.showwarning(APP_NAME, "Tool đang chạy. Hãy dừng hoặc chờ xong rồi cập nhật.")
            return
        mode = update_mode()
        if mode == "exe" and not pick_exe_asset(rel):
            mode = "manual"
        msg = f"Có bản mới {tag} (đang dùng v{APP_VERSION}).\n\n{notes}\n\n"
        msg += "Mở trang tải bản mới?" if mode == "manual" else "Tải và cập nhật ngay? Tool sẽ tự khởi động lại."
        if not messagebox.askyesno("Cập nhật", msg):
            return
        if mode == "manual":
            import webbrowser
            webbrowser.open(rel.get("html_url") or RELEASES_URL)
            return
        self.start_update(rel, mode)

    def start_update(self, rel, mode):
        self.updating = True
        self.b_update.configure(state="disabled", text="Đang tải 0%")
        self.write(f"Đang tải bản cập nhật {rel.get('tag_name')}...")

        def prog(done, total):
            self.q.put(("update_progress", int(done * 100 / total) if total else -1))

        def job():
            try:
                if mode == "exe":
                    a = pick_exe_asset(rel)
                    dest = sys.executable + ".new"
                    download_file(a["browser_download_url"], dest, prog)
                    if a.get("size") and os.path.getsize(dest) != a["size"]:
                        raise RuntimeError("File tải về bị thiếu, thử lại sau.")
                    self.q.put(("update_ready", ("exe", dest)))
                else:
                    z = os.path.join(tempfile.gettempdir(), "adfb_update.zip")
                    download_file(rel["zipball_url"], z, prog)
                    install_source_zip(z, APP_DIR)
                    os.remove(z)
                    self.q.put(("update_ready", ("source", None)))
            except Exception as e:
                self.q.put(("update_err", f"Cập nhật thất bại: {e}"))
        threading.Thread(target=job, daemon=True).start()

    def finish_update(self, mode, path):
        self.write("Cập nhật xong, đang khởi động lại...")
        try:
            if mode == "exe":
                launch_exe_swap(path)
            else:
                restart_source()
        except Exception as e:
            self.updating = False
            self.b_update.configure(state="normal", text="⟳  Cập nhật")
            messagebox.showerror(APP_NAME, f"Không khởi động lại được: {e}\nHãy tự mở lại tool.")
            return
        self.after(300, lambda: os._exit(0))

    def poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self.write(val)
                elif kind == "status":
                    self.v_status.configure(text=val)
                elif kind == "saved":
                    self.saved_total += val
                    self.v_saved.configure(text=str(self.saved_total))
                elif kind == "link":
                    self.v_link.configure(text=f"{val[0]} / {val[1]}")
                elif kind == "total":
                    self.grid_total = val
                    if val:
                        self.pbar.stop()
                        self.pbar.configure(mode="determinate")
                        self.pbar.set(0)
                    else:
                        self.set_indeterminate()
                elif kind == "progress":
                    if self.grid_total:
                        self.pbar.set(val / self.grid_total)
                elif kind == "folder":
                    self.last_folder = val
                elif kind == "albums":
                    self.fill_albums(val["page"], val["items"])
                elif kind == "videos":
                    self.fill_videos(val["page"], val["items"])
                elif kind == "update_info":
                    self.on_update_info(*val)
                elif kind == "update_progress":
                    self.b_update.configure(text="Đang tải…" if val < 0 else f"Đang tải {val}%")
                elif kind == "update_ready":
                    self.finish_update(*val)
                elif kind == "update_err":
                    self.updating = False
                    self.b_update.configure(state="normal", text="⟳  Cập nhật")
                    self.write(val)
                    messagebox.showerror(APP_NAME, val)
                elif kind == "login":
                    self.refresh_login_badge()
                elif kind == "done":
                    self.busy(False)
                    self.v_status.configure(text="Hoàn tất")
                    self.write("─── Hoàn tất ───")
        except queue.Empty:
            pass
        self.after(100, self.poll)


if __name__ == "__main__":
    if ctk is None:
        r = tk.Tk(); r.withdraw()
        messagebox.showerror(APP_NAME, "Thiếu thư viện customtkinter.\nChạy: pip install -r requirements.txt")
        sys.exit(1)
    App().mainloop()
