#!/usr/bin/env python3
"""
IMVU Radio Bot — cilok
=======================
Bot radio buat room IMVU, dibuat dari nol, tanpa layanan berbayar.

Cara kerja (jujur, bukan sulap):
  1. Server ini muterin lagu MP3 dari folder music/ jadi SATU stream
     MP3 terus-menerus di http://localhost:8000/stream
  2. Lo deploy server ini ke tempat yang punya HTTPS (VPS / Railway /
     Render / Fly.io — lihat README.md), dapat URL https://.../stream
  3. URL itu lo paste di IMVU > Room > Media > Radio Streaming.
     Semua orang di room dengerin stream yang sama.
  4. Perintah chat (!play, !skip, !queue, !np) dijalanin sama "otak bot"
     di server ini (fungsi handle_command). Di IMVU asli, perintah itu
     dibaca dari chat room oleh akun bot — di sini lo bisa ngetes logika
     yang sama lewat Dashboard > Simulator Chat IMVU, atau lewat
     POST /api/chat. Buat nyambungin beneran ke chat IMVU butuh akun
     bot + automasi client IMVU (tidak ada API resmi), jadi bagian itu
     sengaja dipisah: server radio + otaknya sudah jadi, konektor chat
     IMVU-nya tinggal colok kalau lo punya akun bot-nya.

Jalankan:
    python3 server.py
Lalu buka: http://localhost:8000/

Kebutuhan: python3 + ffmpeg saja. Tidak ada pip install.
"""
import html
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
# Library MP3 lokal permanen (Railway Volume): kalau env MUSIC_DIR diset
# (misal /data/music), semua MP3 tinggal di volume dan selamat dari
# redeploy — radio tidak perlu YouTube lagi untuk muter lagu library,
# jadi blokir YouTube tidak bisa bikin radio diam.
MUSIC_DIR = os.environ.get("MUSIC_DIR") or os.path.join(BASE, "music")
# library.json juga boleh tinggal di volume (env LIBRARY_FILE), supaya
# lagu hasil arsip otomatis ikut selamat dari redeploy. Kalau file-nya
# belum ada di volume, disalin dulu dari library.json repo sebagai bibit.
LIBRARY_FILE = os.environ.get("LIBRARY_FILE") or os.path.join(BASE, "library.json")
_REPO_LIBRARY_FILE = os.path.join(BASE, "library.json")
if LIBRARY_FILE != _REPO_LIBRARY_FILE and not os.path.exists(LIBRARY_FILE):
    try:
        os.makedirs(os.path.dirname(LIBRARY_FILE) or ".", exist_ok=True)
        shutil.copyfile(_REPO_LIBRARY_FILE, LIBRARY_FILE)
        print(f"   📀 library.json disalin ke volume: {LIBRARY_FILE}")
    except Exception as e:
        print(f"   ⚠️ Gagal salin library.json ke volume ({e}), pakai repo.")
        LIBRARY_FILE = _REPO_LIBRARY_FILE
STATIC_DIR = os.path.join(BASE, "static")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


CONFIG = load_json(os.path.join(BASE, "config.json"), {})
BOT_NAME = CONFIG.get("bot_name", "cilok")
ROOM_NAME = CONFIG.get("room_name", "Room Gue")
PREFIX = CONFIG.get("prefix", "!")
PORT = int(os.environ.get("PORT", CONFIG.get("port", 8000)))
HOST = CONFIG.get("host", "0.0.0.0")
BITRATE = int(CONFIG.get("bitrate_kbps", 128))

LIBRARY = load_json(LIBRARY_FILE, [])


def save_library():
    """Simpan LIBRARY ke library.json (dipakai kalau ada lagu baru dari
    URL, supaya tetap ada setelah restart/redeploy)."""
    try:
        with open(LIBRARY_FILE, "w", encoding="utf-8") as f:
            json.dump(LIBRARY, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"   ⚠️ Gagal simpan library.json: {e}")
# Lengkapi library otomatis dari file MP3 yang ada, kalau library.json kosong
# (misal volume baru: MP3 sudah ada tapi daftarnya hilang — bangun lagi
# dari file yang ada di disk). MUSIC_DIR mungkin belum ada, jadi dijaga.
if not LIBRARY and os.path.isdir(MUSIC_DIR):
    for fn in sorted(os.listdir(MUSIC_DIR)):
        if fn.lower().endswith(".mp3"):
            LIBRARY.append({"title": os.path.splitext(fn)[0].replace("_", " ").replace("-", " "),
                            "artist": "Unknown", "genre": "pop", "file": fn})

for t in LIBRARY:
    t.setdefault("artist", "Unknown")
    t.setdefault("genre", "pop")


def _find_ffmpeg():
    """Cari ffmpeg: yang ter-install di sistem, kalau tidak ada pakai
    binary statis dari imageio-ffmpeg (pip). Kalau dua-duanya tidak ada,
    server tetap jalan dengan streaming MP3 mentah."""
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


FFMPEG_EXE = _find_ffmpeg()


# ---- PO Token provider: bikin YouTube menganggap request dari server itu
# "bukan bot" (bukti lolos bot-check). Tanpa ini, IP server cloud ditolak
# YouTube dengan LOGIN_REQUIRED dan tidak ada link audio yang bisa diambil.
# Cara kerja: binary Rust bgutil-pot jalan sebagai server di
# localhost:4416, plugin yt-dlp-nya (di bgutil-plugin.zip) otomatis
# meminta token ke server itu setiap yt-dlp dipanggil.
# CATATAN: binary sengaja bernama bgutil-pot-bin (BUKAN bgutil-pot).
# Plugin yt-dlp punya provider CLI yang mencari file bernama 'bgutil-pot'
# di folder kerja: kalau file itu ada tapi tidak di PATH, yt-dlp CRASH
# (FileNotFoundError) sebelum provider HTTP sempat dipakai. Dengan nama
# lain, provider CLI itu dilewati dengan bersih dan provider HTTP yang
# jalan.
POT_BIN = os.path.join(BASE, "bgutil-pot-bin")
POT_BIN_URL = ("https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs"
               "/releases/latest/download/bgutil-pot-linux-x86_64")
POT_PLUGIN_ZIP = os.path.join(BASE, "bgutil-plugin.zip")
POT_PLUGIN_URL = ("https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs"
                  "/releases/latest/download/bgutil-ytdlp-pot-provider-rs.zip")
POT_PORT = 4416


def _download_file(url, dest, timeout=240):
    req = urllib.request.Request(url, headers={"User-Agent": "cilok-radio/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)


def _pot_ping():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{POT_PORT}/ping", timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def _ytdlp_plugin_args():
    """Argumen yt-dlp supaya plugin PO-token ter-load (zip plugin harus
    sudah ter-download; --plugin-dirs menunjuk folder yang berisi zip)."""
    return ["--plugin-dirs", BASE] if os.path.exists(POT_PLUGIN_ZIP) else []


def _pot_self_test():
    """Tes sekali setelah provider nyala: minta token + ambil URL audio
    lagu tes pakai yt-dlp -v, lalu catat hasilnya di log. Ini yang
    membuktikan apakah PO-token benar-benar dipakai di server ini."""
    try:
        # 1. Minta token langsung ke provider.
        req = urllib.request.Request(
            f"http://127.0.0.1:{POT_PORT}/get_pot",
            data=json.dumps({"content_binding": "UtjFu8c_goE"}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        tok = data.get("poToken", "")
        print(f"   POT self-test: token dari provider panjang {len(tok)}.")
        if not tok:
            print("   POT self-test: provider tidak mengembalikan token.")
            return
        # 2. Ambil URL audio pakai yt-dlp -v (plugin aktif) dan lihat
        # apakah provider bgutil:http terdaftar + URL ketemu.
        cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist"] + YTDLP_COOKIES + YTDLP_EJS + _ytdlp_plugin_args() + [
            "-v", "-f", "bestaudio[ext=m4a]/bestaudio/best", "--get-url",
            "https://www.youtube.com/watch?v=UtjFu8c_goE"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        stderr = out.stderr or ""
        pot_line = [l for l in stderr.splitlines() if "[pot]" in l and "Providers:" in l]
        url = [l for l in (out.stdout or "").splitlines() if l.startswith("http")]
        print(f"   POT self-test: {pot_line[0].strip() if pot_line else 'baris [pot] tidak ketemu'}")
        print(f"   POT self-test: URL audio {'KETEMU' if url else 'KOSONG'} "
              f"(yt-dlp exit {out.returncode}).")
        if not url:
            tail = [l for l in stderr.splitlines() if "ERROR" in l or "Sign in" in l][:3]
            for l in tail:
                print(f"   POT self-test err: {l.strip()[:160]}")
    except Exception as e:
        print(f"   POT self-test gagal: {e}")


def ensure_pot_provider():
    """Jalan di background: download binary + plugin PO-token, jalankan
    server-nya di localhost:4416."""
    try:
        if not (os.path.exists(POT_BIN) and os.access(POT_BIN, os.X_OK)):
            print("   Download PO-token provider (bgutil-pot, ~50MB)...")
            _download_file(POT_BIN_URL, POT_BIN)
            os.chmod(POT_BIN, 0o755)
            print("   OK: bgutil-pot ter-download.")
        if not os.path.exists(POT_PLUGIN_ZIP):
            print("   Download plugin PO-token buat yt-dlp...")
            _download_file(POT_PLUGIN_URL, POT_PLUGIN_ZIP)
            print("   OK: plugin PO-token ter-download.")
        if _pot_ping():
            print(f"   PO-token provider sudah jalan di 127.0.0.1:{POT_PORT}.")
            return
        proc = subprocess.Popen(
            [POT_BIN, "server", "--port", str(POT_PORT)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(30):
            time.sleep(1)
            if _pot_ping():
                print(f"   ✅ PO-token provider siap di 127.0.0.1:{POT_PORT} (pid {proc.pid}).")
                threading.Thread(target=_pot_self_test, daemon=True).start()
                return
        print("   ⚠️ PO-token provider tidak menjawab /ping.")
    except Exception as e:
        print(f"   ⚠️ PO-token provider gagal disiapkan: {e}")


def _mp3_looks_complete(path, vid=None):
    """Cek MP3 hasil konversi yt-dlp tidak terpotong. Patokan utama adalah
    durasi video sumber (Innertube) dibanding ukuran file dengan bitrate
    aslinya — file hasil konversi yang gagal ukurannya jauh lebih kecil
    dari yang seharusnya. Kalau durasi video tidak bisa didapat, pakai
    durasi dari header file. Ditambah decode 5 detik terakhir (file
    terpotong gagal di ujung). Kalau tidak ada yang bisa dicek, anggap
    lengkap (jangan hapus)."""
    if not FFMPEG_EXE:
        return True
    try:
        r = subprocess.run([FFMPEG_EXE, "-i", path],
                           capture_output=True, text=True, timeout=15)
        err = r.stderr or ""
        bm = re.search(r"bitrate: (\d+) kb/s", err)
        if not bm:
            return False
        kbps = int(bm.group(1))
        if kbps <= 0:
            return False
        dur = None
        if vid:
            try:
                meta = innertube_meta(vid)
                if meta and meta.get("duration"):
                    dur = float(meta["duration"])
            except Exception:
                dur = None
        if dur is None:
            m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
            if not m:
                return False
            dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        if dur <= 0:
            return False
        expected = dur * kbps * 1000 / 8
        if os.path.getsize(path) < 0.80 * expected:
            return False
        r2 = subprocess.run([FFMPEG_EXE, "-v", "error", "-sseof", "-5",
                             "-i", path, "-f", "null", "-"],
                            capture_output=True, text=True, timeout=30)
        if r2.returncode != 0 or (r2.stderr or "").strip():
            return False
        return True
    except Exception:
        return True


def _scan_missing_songs(validate=False):
    """Cari lagu library yang file MP3-nya belum ada (atau rusak).
    Kalau validate=True (sekali saat boot), tiap MP3 yang ada dicek
    kelengkapannya: konversi yt-dlp yang gagal menyisakan MP3 sebagian
    (>1KB tapi isinya terpotong) — tanpa cek ini, file dianggap sudah
    ada dan retry 5 menit tidak pernah mengunduh ulang. File yang baru
    saja ditulis (<120 detik, download/arsip sedang jalan di thread
    lain) tidak diutak-atik."""
    missing = []
    for t in LIBRARY:
        fn = t.get("file") or ""
        if not fn.lower().endswith(".mp3"):
            continue
        path = os.path.join(MUSIC_DIR, fn)
        if os.path.exists(path):
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            ok = size > 1024
            if ok and validate:
                vid = None
                url = t.get("url") or ""
                vm = YT_URL_RE.search(url)
                if vm:
                    vid = vm.group(1)
                ok = _mp3_looks_complete(path, vid)
            if ok:
                continue
            # File 0 byte / rusak / tidak lengkap — hapus supaya diunduh
            # ulang, kecuali filenya baru saja ditulis.
            try:
                if time.time() - os.path.getmtime(path) < 120:
                    continue
                os.remove(path)
                print(f"   🗑️ Hapus MP3 rusak/tidak lengkap: {fn}")
            except OSError:
                pass
        missing.append((t, fn, path))
    return missing


def ensure_demo_songs():
    """Download lagu kalau file MP3-nya belum ada (misal pas deploy
    dari GitHub, karena file biner MP3 tidak ikut ter-upload).
    Tiap lagu boleh punya "url" sendiri di library.json; kalau tidak ada,
    pakai pola SoundHelix.
    PENTING: download diulang terus (tiap 5 menit) sampai semua file ada.
    Dulu cuma dicoba sekali saat boot — kalau pas boot YouTube lagi
    ngeblok IP server, semua lagu gagal dan radio diam selamanya sampai
    ada yang redeploy manual. Sekarang container yang boot di tengah
    blokir akan sembuh sendiri begitu blokirnya lepas, tanpa redeploy
    dan tanpa cookies baru."""
    validated = False
    while not stop_event.is_set():
        # Validasi kelengkapan MP3 sekali saat boot (lihat _scan_missing_songs).
        missing = _scan_missing_songs(validate=not validated)
        validated = True
        # Bersihkan sisa download gagal (file sumber yt-dlp yang tidak
        # jadi MP3, file .part, dsb.) — ini bukan lagu library, cuma
        # makan tempat di volume. Penting: volume cuma 500 MB, jadi
        # sisa gagal konversi sebesar satu album bisa bikin lagu lain
        # tidak muat ('No space left on device').
        try:
            keep = {t.get("file") for t in LIBRARY}
            for fn in os.listdir(MUSIC_DIR):
                if fn in keep:
                    continue
                if fn.lower().endswith((".webm", ".m4a", ".opus", ".part", ".ytdl", ".temp", ".tmp")):
                    try:
                        os.remove(os.path.join(MUSIC_DIR, fn))
                        print(f"   🧹 Bersihkan sisa download: {fn}")
                    except OSError:
                        pass
        except OSError:
            pass
        if not missing:
            # Semua lagu ada — cek lagi nanti (lagu baru bisa masuk library)
            stop_event.wait(300)
            continue
        for t, fn, path in missing:
            if stop_event.is_set():
                return
            url = t.get("url") or f"https://www.soundhelix.com/examples/mp3/{fn}"
            try:
                os.makedirs(MUSIC_DIR, exist_ok=True)
                if "youtube.com" in url or "youtu.be" in url:
                    # Lagu dari YouTube: download ulang pakai yt-dlp, karena
                    # link audio YouTube tidak bisa di-download langsung.
                    vid_m = YT_URL_RE.search(url)
                    if vid_m:
                        print(f"   Download lagu YouTube: {fn} ...")
                        download_youtube_mp3(vid_m.group(1))
                    else:
                        print(f"   Skip {fn}: link YouTube tidak bisa dibaca")
                    continue
                print(f"   Download lagu: {fn} ...")
                urllib.request.urlretrieve(url, path)
                print(f"   OK: {fn} ({os.path.getsize(path)} bytes)")
            except Exception as e:
                print(f"   Gagal download {fn}: {e} (coba lagi 5 menit lagi)")
        stop_event.wait(300)

# ---- State (dipakai bareng producer + HTTP handler) ----
state_lock = threading.Lock()
song_queue = []          # list[track dict] — antrean request
history = []             # list[track dict] — yang sudah diputar
now_playing = None       # track dict | None
now_started_at = 0.0
radio_genre = ""         # kalau !radio <genre>, Auto DJ cuma muter genre itu
radio_on = True
skip_event = threading.Event()
stop_event = threading.Event()
started_at = time.time()

# Client stream: tiap pendengar punya queue chunk MP3 sendiri
clients = set()
clients_lock = threading.Lock()


def track_label(t):
    return f"{t['title']} — {t['artist']}" if t.get("artist") else t["title"]


def find_track(query):
    """Cari lagu di library, substring case-insensitive di judul/artis/file."""
    q = (query or "").strip().lower()
    if not q:
        return None
    # 1) cocok persis nomor urut: !play 2
    if q.isdigit():
        i = int(q) - 1
        if 0 <= i < len(LIBRARY):
            return LIBRARY[i]
    # 2) judul persis
    for t in LIBRARY:
        if t["title"].lower() == q:
            return t
    # 3) substring judul / artis / file
    for t in LIBRARY:
        if q in t["title"].lower() or q in t.get("artist", "").lower() or q in t["file"].lower():
            return t
    return None


# Antrean Auto DJ yang adil: library dikocok sekali seperti setumpuk kartu,
# lalu dihabiskan satu-satu sampai habis baru dikocok lagi. Jadi semua lagu
# kebagian jatah sebelum ada yang boleh ulang — tidak ada lagi lagu yang
# nongol 4x sementara yang lain 0x dalam 10 lagu terakhir.
autodj_deck = []


def pick_autodj():
    global autodj_deck
    pool = LIBRARY
    if radio_genre:
        pool = [t for t in LIBRARY if t.get("genre", "").lower() == radio_genre.lower()] or LIBRARY
    if not pool:
        return None
    # Buang kartu yang sudah tidak ada di pool (lagu dihapus / ganti genre)
    autodj_deck = [t for t in autodj_deck if t in pool]
    if not autodj_deck:
        # Kocok ulang: semua lagu di pool masuk tepat sekali, urutan acak
        autodj_deck = list(pool)
        random.shuffle(autodj_deck)
        # Jangan mulai deck baru dengan lagu yang barusan diputar
        if len(autodj_deck) > 1 and now_playing is not None and autodj_deck[0] == now_playing:
            autodj_deck[0], autodj_deck[1] = autodj_deck[1], autodj_deck[0]
    return autodj_deck.pop(0)


# ---- YouTube: cari + stream langsung lagu yang tidak ada di library ----
YT_PENDING = {}  # query (lower) -> True, biar tidak dobel download
YT_CACHE_FILE = os.path.join(BASE, "yt_cache.json")
YT_CACHE = load_json(YT_CACHE_FILE, {})  # query -> {vid,title,duration,url,at}


def _save_yt_cache():
    try:
        with open(YT_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(YT_CACHE, f, ensure_ascii=False)
    except Exception:
        pass


# ---- Cookies YouTube (opsional, via Railway Variable YOUTUBE_COOKIES) ----
# Kalau diisi (isi file cookies.txt format Netscape dari browser yang
# sudah login YouTube), yt-dlp memakai sesi login itu — YouTube jadi
# menganggap request berasal dari akun beneran, bukan bot, sehingga
# link audio biasanya kembali dikasih. Tanpa ini, IP server cloud yang
# dicap bot akan ditolak dengan LOGIN_REQUIRED.
COOKIES_FILE = os.path.join(BASE, "cookies.txt")
YTDLP_COOKIES = []
if os.environ.get("YOUTUBE_COOKIES"):
    try:
        with open(COOKIES_FILE, "w", encoding="utf-8") as f:
            f.write(os.environ["YOUTUBE_COOKIES"])
        YTDLP_COOKIES = ["--cookies", COOKIES_FILE]
        print("   YouTube cookies terpasang (dari YOUTUBE_COOKIES).")
    except Exception as e:
        print(f"   Gagal menulis cookies: {e}")


# ---- Node.js buat yt-dlp (di-download sendiri saat startup) ----
# nixpacks.toml sudah minta nodejs, tapi di Railway node TETAP tidak ada
# di PATH saat runtime (sama nasibnya dengan ffmpeg) — jadi server
# download sendiri binary resmi Node.js (~30MB) dan extract ke folder
# node/, lalu masukkan bin-nya ke PATH sebelum yt-dlp dipanggil.
# Tanpa node, yt-dlp tidak bisa mecahin tantangan YouTube dan link audio
# tidak akan pernah ketemu walau cookies sudah terpasang.
NODE_VERSION = "22.12.0"
NODE_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/node-v{NODE_VERSION}-linux-x64.tar.xz"
NODE_DIR = os.path.join(BASE, "node")
NODE_BIN = os.path.join(NODE_DIR, f"node-v{NODE_VERSION}-linux-x64", "bin", "node")


def ensure_node():
    """Pastikan `node` bisa dipanggil yt-dlp. Kalau sudah ada di PATH,
    pakai itu; kalau tidak, download + extract binary resmi Node.js."""
    try:
        if shutil.which("node"):
            print(f"   Node.js buat yt-dlp: {shutil.which('node')}")
            return True
        if os.path.exists(NODE_BIN) and os.access(NODE_BIN, os.X_OK):
            os.environ["PATH"] = os.path.dirname(NODE_BIN) + os.pathsep + os.environ.get("PATH", "")
            print(f"   Node.js buat yt-dlp: {NODE_BIN} (dari download sebelumnya)")
            return True
        print("   Node.js belum ada — download binary Node.js (~30MB)...")
        os.makedirs(NODE_DIR, exist_ok=True)
        tar_path = os.path.join(BASE, "node.tar.xz")
        _download_file(NODE_URL, tar_path)
        import tarfile
        with tarfile.open(tar_path, "r:xz") as tf:
            tf.extractall(NODE_DIR)
        # Filesystem tertentu (mis. workspace) tidak mempertahankan bit
        # executable hasil extract — set manual supaya node bisa jalan.
        bin_dir = os.path.dirname(NODE_BIN)
        for name in os.listdir(bin_dir):
            try:
                os.chmod(os.path.join(bin_dir, name), 0o755)
            except OSError:
                pass
        os.environ["PATH"] = os.path.dirname(NODE_BIN) + os.pathsep + os.environ.get("PATH", "")
        out = subprocess.run([NODE_BIN, "--version"], capture_output=True, text=True, timeout=15)
        print(f"   Node.js buat yt-dlp: {NODE_BIN} ({(out.stdout or '').strip()})")
        return True
    except Exception as e:
        print(f"   ⚠️ Node.js gagal disiapkan ({e}) — YouTube tidak akan jalan.")
        return False


ensure_node()


# ---- EJS: JS runtime buat yt-dlp mecahin tantangan YouTube ----
# yt-dlp terbaru (2026.x) butuh JavaScript runtime + solver script buat
# mecahin "signature" dan "n challenge" YouTube — tanpa ini, player
# response datang tapi TIDAK ADA format audio sama sekali ("Requested
# format is not available"), walau cookies sudah terpasang. Node.js
# harus tersedia di container (lihat nixpacks.toml: nixPkgs nodejs),
# dan solver-nya di-download sekali dari GitHub lalu di-cache.
YTDLP_EJS = ["--js-runtimes", "node", "--remote-components", "ejs:github"]


def cobalt_audio_url(vid):
    """Minta link audio lewat API publik cobalt (server lain yang
    mengambilkan audionya) — IP server kita tidak ikut dinilai YouTube."""
    try:
        req = urllib.request.Request(
            "https://co.api.cobalt.tools/",
            data=json.dumps({"url": f"https://www.youtube.com/watch?v={vid}",
                             "vCodec": "none", "aFormat": "mp3"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8"))
        status = data.get("status")
        if status in ("redirect", "stream", "tunnel") and data.get("url"):
            return data["url"]
        if status == "picker":
            items = data.get("picker") or []
            if items and items[0].get("url"):
                return items[0]["url"]
        print(f"   cobalt: status={status} ({(data.get('text') or '')[:80]})")
        return ""
    except Exception as e:
        print(f"   cobalt gagal: {e}")
        return ""


def youtube_audio_url(vid, player_client=None):
    """Ambil link audio langsung sebuah video YouTube (tanpa download).
    player_client bisa diisi (ios/tv/android/web) buat nyoba client lain
    kalau client default diblokir."""
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist"] + YTDLP_COOKIES + YTDLP_EJS + _ytdlp_plugin_args() + [
           "-f", "bestaudio[ext=m4a]/bestaudio/best",
           "--get-url", f"https://www.youtube.com/watch?v={vid}"]
    if player_client:
        cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist"] + YTDLP_COOKIES + YTDLP_EJS + _ytdlp_plugin_args() + [
               "--extractor-args", f"youtube:player_client={player_client}",
               "-f", "bestaudio[ext=m4a]/bestaudio/best",
               "--get-url", f"https://www.youtube.com/watch?v={vid}"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    url = (out.stdout or "").strip().splitlines()
    if not url:
        err = [l.strip() for l in (out.stderr or "").splitlines()
               if "ERROR" in l or "Sign in" in l][:2]
        if err:
            print(f"   ytdlp get-url ({player_client or 'default'}) kosong: {' | '.join(err)[:200]}")
    return url[0].strip() if url else ""


# ---- Jalur cadangan: API aplikasi YouTube (Innertube) ----
# IP server cloud (Railway) kadang diblokir YouTube buat pencarian web,
# jadi kalau yt-dlp tidak menemukan apa-apa, coba jalur ini: panggil
# langsung API yang dipakai aplikasi YouTube Android (tanpa yt-dlp).
# Key di bawah adalah key publik aplikasi YouTube (bukan punya user).
YT_INNERTUBE_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"


def _innertube(endpoint, body, client="ANDROID", version="20.10.38"):
    body = dict(body)
    ctx_client = {"clientName": client, "clientVersion": version,
                  "hl": "id", "gl": "ID"}
    uas = {"ANDROID": "com.google.android.youtube/20.10.38 (Linux; U; Android 14) gzip",
           "IOS": "com.google.ios.youtube/19.09.3 (iPhone14,3; U; CPU iOS 17_0 like Mac OS X)",
           "WEB": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
           "TVHTML5": "Mozilla/5.0 (SMART-TV; Linux; Tizen 6.0) AppleWebKit/537.36 (KHTML, like Gecko) Version/6.0 TV Safari/537.36"}
    if client == "IOS":
        # Client iOS butuh konteks perangkat lengkap, kalau tidak YouTube
        # menolak dengan HTTP 400.
        ctx_client.update({"deviceMake": "Apple", "deviceModel": "iPhone14,3",
                           "osName": "iOS", "osVersion": "17.0",
                           "userAgent": uas["IOS"]})
    body["context"] = {"client": ctx_client}
    req = urllib.request.Request(
        f"https://www.youtube.com/youtubei/v1/{endpoint}?key={YT_INNERTUBE_KEY}&prettyPrint=false",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "User-Agent": uas.get(client, uas["ANDROID"])})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def _parse_dur(text):
    if not text:
        return 0
    try:
        total = 0
        for part in str(text).split(":"):
            total = total * 60 + int(part)
        return total
    except ValueError:
        return 0


def _innertube_first_video(node):
    """Cari video pertama (videoRenderer/compactVideoRenderer) di jawaban
    search Innertube. Kembalikan (video_id, judul, durasi_detik)."""
    if isinstance(node, dict):
        for key in ("videoRenderer", "compactVideoRenderer"):
            if key in node:
                vr = node[key]
                title = "".join(r.get("text", "") for r in vr.get("title", {}).get("runs", []))
                lt = vr.get("lengthText", {}) or {}
                dur_text = lt.get("simpleText") or "".join(
                    r.get("text", "") for r in lt.get("runs", []))
                return vr.get("videoId"), title, _parse_dur(dur_text)
        for v in node.values():
            r = _innertube_first_video(v)
            if r:
                return r
    elif isinstance(node, list):
        for v in node:
            r = _innertube_first_video(v)
            if r:
                return r
    return None


def innertube_search(query):
    try:
        data = _innertube("search", {"query": query})
        return _innertube_first_video(data)
    except Exception as e:
        print(f"   Innertube search gagal: {e}")
        return None


def innertube_audio_url(vid, client="ANDROID", version="20.10.38"):
    """Link audio langsung dari API player (pilih audio/mp4 128k kalau ada).
    Client bisa diganti (ANDROID/WEB/IOS/TVHTML5) — IP server cloud kadang
    cuma diblokir buat client tertentu."""
    try:
        data = _innertube("player", {"videoId": vid}, client, version)
        ps = data.get("playabilityStatus", {}) or {}
        fmts = data.get("streamingData", {}).get("adaptiveFormats", []) or []
        if not fmts:
            print(f"   Innertube player {client}: tanpa streamingData "
                  f"(status={ps.get('status')}, alasan={ps.get('reason', '')[:80]})")
            return ""
        aud = [f for f in fmts if (f.get("mimeType") or "").startswith("audio/") and f.get("url")]
        if not aud:
            print(f"   Innertube player {client}: ada {len(fmts)} format, tanpa audio ber-URL")
            return ""
        mp4 = [f for f in aud if (f.get("mimeType") or "").startswith("audio/mp4")]
        pool = mp4 or aud
        pool.sort(key=lambda f: f.get("bitrate", 0), reverse=True)
        return pool[0]["url"]
    except Exception as e:
        print(f"   Innertube player {client} gagal: {e}")
        return ""


def _url_ok(url):
    """Cek cepat apakah link audio YouTube benar-benar bisa dibuka dari
    server ini. Link googlevideo kadang sudah kedaluwarsa / ditolak
    (403) — dan itu baru ketahuan pas ffmpeg nyoba buka, padahal bot
    sudah terlanjur bilang 'langsung di-stream'. Balik True kalau
    server jawab 200/206 buat 1 KB pertama."""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0", "Range": "bytes=0-1023"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status in (200, 206)
    except Exception:
        return False


_KEEP_SEARCH_PUNCT = set("-'\"&.,()/ :;!?+_#")


def _clean_search_query(query):
    """Bersihkan judul pencarian dari emoji/simbol hiasan — pencarian
    YouTube sering ngaco (balik video yang tidak nyambung, misal
    SpongeBob buat query breakbeat) kalau query penuh emoji, misal
    '...🎵...🔥'. Huruf/angka/spasi dan tanda baca biasa dipertahankan;
    kalau hasil bersihnya kosong, pakai query asli."""
    cleaned = "".join(ch for ch in (query or "")
                      if ch.isalnum() or ch.isspace() or ch in _KEEP_SEARCH_PUNCT)
    cleaned = " ".join(cleaned.split())
    return cleaned or (query or "")


def youtube_search(query, need_url=True):
    """Cari di YouTube, kembalikan (video_id, judul, durasi_detik,
    url_audio_langsung) hasil pertama, atau None kalau tidak ketemu /
    gagal. Dua jalur pencarian jalan BARENGAN (paralel) dan yang pertama
    ketemu yang dipakai — soalnya IP server cloud kadang diblokir
    YouTube buat jalur web (yt-dlp), sementara jalur API aplikasi
    (Innertube) masih tembus, atau sebaliknya. Hasilnya di-cache 4 jam
    biar lagu yang sama langsung jalan tanpa cari ulang.
    need_url=False kalau pemanggil cuma butuh vid/judul/durasi (misal
    download MP3) — supaya pencarian tidak gagal cuma gara-gara semua
    link audio lagi tidak bisa diverifikasi."""
    query = _clean_search_query(query)
    key = query.lower()
    hit = YT_CACHE.get(key)
    if hit and time.time() - hit.get("at", 0) < 4 * 3600 and hit.get("url"):
        # Link audio googlevideo bisa kedaluwarsa — cek dulu apakah link
        # cache masih bisa dibuka. Kalau sudah mati, jangan dipakai:
        # jatuh ke pencarian baru di bawah supaya dapat link segar.
        # (Kalau pemanggil tidak butuh link audio, pakai cache apa adanya.)
        if not need_url or _url_ok(hit["url"]):
            print(f"   YouTube cache: '{query}' -> '{hit['title']}'")
            return hit["vid"], hit["title"], hit["duration"], hit["url"]
        print(f"   YouTube cache: link '{hit['title']}' sudah kedaluwarsa, cari link baru...")
    t0 = time.time()

    def _ytdlp_search():
        try:
            cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--flat-playlist"] + YTDLP_COOKIES + YTDLP_EJS + _ytdlp_plugin_args() + [
                   "--print", "%(id)s|%(title)s|%(duration)s", f"ytsearch1:{query}"]
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
            line = (out.stdout or "").strip().splitlines()
            if not line:
                return None
            parts = line[-1].split("|")
            if len(parts) < 3:
                return None
            try:
                duration = int(float(parts[2])) if parts[2] not in ("NA", "") else 0
            except ValueError:
                duration = 0
            return parts[0].strip(), parts[1].strip(), duration
        except Exception as e:
            print(f"   yt-dlp cari gagal: {e}")
            return None

    def _url_for(vid):
        """Link audio langsung: coba BANYAK client barengan (paralel), yang
        pertama berhasil dipakai. IP server cloud kadang diblokir YouTube
        buat client tertentu doang, jadi nyoba satu-satu itu buang waktu.
        Setiap kandidat DIVERIFIKASI dulu (bisa dibuka atau tidak) —
        soalnya ada link yang 'ketemu' tapi ternyata mati pas dibuka
        ffmpeg, dan itu bikin lagu diam-diam tidak terputar.
        Link dari yt-dlp HARUS diutamakan: cuma yt-dlp yang memecahkan
        parameter `n` (throttling) di URL googlevideo. Link mentah dari
        Innertube lolos cek 1KB (_url_ok) tapi sering ditolak ffmpeg
        dengan 403 pas streaming penuh — itu yang bikin lagu 'GEN Z
        STADIUM BREAKBEAT' loncat padahal link yt-dlp-nya ketemu 2 detik
        kemudian. Jadi link non-yt-dlp cuma dipakai kalau semua jalur
        yt-dlp sudah selesai tanpa hasil, atau setelah nunggu 6 detik."""
        attempts = [
            ("ytdlp", lambda: youtube_audio_url(vid)),
            ("ytdlp-ios", lambda: youtube_audio_url(vid, "ios")),
            ("ytdlp-tv", lambda: youtube_audio_url(vid, "tv")),
            ("ytdlp-android", lambda: youtube_audio_url(vid, "android")),
            ("innertube-android", lambda: innertube_audio_url(vid, "ANDROID", "20.10.38")),
            ("cobalt", lambda: cobalt_audio_url(vid)),
        ]
        ytdlp_names = {"ytdlp", "ytdlp-ios", "ytdlp-tv", "ytdlp-android"}
        found_url = {}
        done = set()

        def _try(name, fn):
            try:
                u = fn()
                if u:
                    found_url[name] = u
                    print(f"   URL audio ketemu lewat {name}")
            except Exception as e:
                print(f"   URL audio {name} gagal: {e}")
            finally:
                done.add(name)

        threads = [threading.Thread(target=_try, args=(n, f), daemon=True)
                   for n, f in attempts]
        for th in threads:
            th.start()
        tried = set()
        fallback_url = ""
        fallback_since = None
        deadline = time.time() + 40
        while time.time() < deadline:
            for name, u in list(found_url.items()):
                if name in tried:
                    continue
                tried.add(name)
                if _url_ok(u):
                    if name in ytdlp_names:
                        return u
                    if not fallback_url:
                        fallback_url = u
                        fallback_since = time.time()
                    print(f"   URL audio {name} lolos cek, tunggu jalur yt-dlp dulu")
                else:
                    print(f"   URL audio {name} ditolak server (nggak bisa dibuka), coba jalur lain")
            # Semua jalur yt-dlp selesai dan ada link cadangan: pakai itu.
            if ytdlp_names <= done and fallback_url:
                return fallback_url
            # Link cadangan sudah nunggu 6 detik tanpa link yt-dlp: pakai itu.
            if fallback_url and fallback_since and time.time() - fallback_since > 6:
                return fallback_url
            time.sleep(0.2)
        if fallback_url:
            return fallback_url
        print(f"   URL audio: semua {len(attempts)} jalur kosong buat {vid} "
              f"(YouTube minta login dari IP server ini)")
        return ""

    results = {}

    def _run(name, fn):
        try:
            r = fn()
            if r:
                results[name] = r
        except Exception:
            pass

    threads = [threading.Thread(target=_run, args=("ytdlp", _ytdlp_search), daemon=True),
               threading.Thread(target=_run, args=("innertube", lambda: innertube_search(query)), daemon=True)]
    for th in threads:
        th.start()
    deadline = time.time() + 45
    found = None
    while time.time() < deadline:
        if "ytdlp" in results:
            found = results["ytdlp"]
            break
        if "innertube" in results:
            found = results["innertube"]
            break
        time.sleep(0.2)
    if not found:
        print(f"   YouTube cari '{query}': kedua jalur kosong ({time.time()-t0:.1f}s)")
        return None
    vid, title, duration = found
    print(f"   YouTube cari '{query}' ketemu '{title}' ({time.time()-t0:.1f}s)")
    url = _url_for(vid)
    if not url and need_url:
        return None
    if not url:
        url = ""
    YT_CACHE[key] = {"vid": vid, "title": title, "duration": duration,
                     "url": url, "at": time.time()}
    _save_yt_cache()
    print(f"   YouTube siap stream '{title}' (total {time.time()-t0:.1f}s)")
    return vid, title, duration, url


def youtube_stream_and_queue(query, user):
    """Jalan di background thread: cari di YouTube, langsung STREAM audionya
    tanpa download — lagu muter dalam hitungan detik, bukan ±1 menit.
    Kalau streaming langsung tidak bisa (misal YouTube ngeblok IP server),
    jatuh ke download MP3 seperti dulu."""
    try:
        found = youtube_search(query)
        if not found:
            # Link audio tidak ketemu (semua jalur URL gagal, misal
            # YouTube minta login dari IP server ini) — jangan langsung
            # nyerah: coba download MP3-nya, jalur itu sering tembus
            # walau link stream gagal.
            print(f"⚠️ YouTube: link audio '{query}' tidak ketemu, coba download MP3-nya dulu...")
            youtube_download_and_queue(query, user)
            return
        vid, title, duration, stream_url = found
        if duration and duration > 5400:
            print(f"❌ YouTube: '{title}' kepanjangan ({duration//60} mnt, maks 90 mnt).")
            return
        if stream_url and FFMPEG_EXE:
            # User sengaja play lagi lagu yang pernah dihapus: boleh
            # diarsipkan lagi (hapus tanda "removed").
            REMOVED_FILES.discard(f"yt-{vid}.mp3")
            track = {"title": title, "artist": "YouTube", "genre": "youtube",
                     "stream_url": stream_url, "bitrate_kbps": 128,
                     "vid": vid, "query": query, "user": user}
            with state_lock:
                song_queue.insert(0, track)
            skip_event.set()
            print(f"▶️ YouTube: '{title}' langsung di-stream (request {user})")
            # Simpan ke library (download di background): biar Auto DJ
            # ikut muterin lagu ini kalau lagi tidak ada yang request.
            threading.Thread(target=youtube_archive_to_library,
                             args=(vid, title, duration), daemon=True).start()
            return
        print(f"⚠️ YouTube: streaming langsung tidak bisa, download dulu: '{title}'")
        youtube_download_and_queue(query, user)
    except Exception as e:
        print(f"❌ YouTube gagal '{query}': {e}")
    finally:
        YT_PENDING.pop(query.lower(), None)


# ---- Tambah lagu ke library dari URL (dipakai dashboard) ----
YT_URL_RE = re.compile(r"(?:youtube\.com/(?:watch\?[^#]*v=|embed/|shorts/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})")
# Link lagu Spotify (open.spotify.com/track/... atau spotify:track:...).
# Spotify TIDAK ngasih audio langsung, jadi link ini cuma dipakai buat
# tahu judul + penyanyinya, terus lagunya diambil dari YouTube.
SPOTIFY_TRACK_RE = re.compile(r"(?:open\.spotify\.com/track/([A-Za-z0-9]{22})|spotify:track:([A-Za-z0-9]{22}))")
# Status download lagu dari URL: {file: {"status": "downloading"|"done"|"failed", "track": {...}, "error": str|None}}
URL_ADD_JOBS = {}


# Kunci per video supaya dua thread tidak download MP3 yang sama
# barengan (misal arsip background + fallback download habis stream
# gagal) — file yang ditulis dua proses bisa rusak.
_DL_LOCKS = {}
_DL_LOCKS_GUARD = threading.Lock()


def _dl_lock(vid):
    with _DL_LOCKS_GUARD:
        return _DL_LOCKS.setdefault(vid, threading.Lock())


def download_youtube_mp3(vid, allow_temp=False):
    """Download audio YouTube jadi music/yt-<vid>.mp3 (pakai yt-dlp +
    ffmpeg, sama seperti !play dari YouTube). Balik path-nya kalau
    berhasil, None kalau gagal. Kalau file sudah ada, langsung dipakai.
    allow_temp=True: kalau volume penuh (No space left), download ke
    disk sementara (ephemeral, di luar volume) supaya lagu yang diminta
    tetap bisa bunyi — file sementara TIDAK masuk library dan harus
    dihapus pemanggil setelah diputar."""
    with _dl_lock(vid):
        return _download_youtube_mp3_inner(vid, allow_temp)


def _download_youtube_mp3_temp(vid):
    """Download MP3 ke disk sementara (tempfile, di luar volume) kalau
    volume penuh. Balik path absolut, atau None kalau gagal. File
    sementara tidak masuk library."""
    tmpdir = tempfile.mkdtemp(prefix="cilok-dl-")
    print(f"   💾 Volume penuh, download sementara ke disk ephemeral ...")
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist"] + YTDLP_COOKIES + YTDLP_EJS + _ytdlp_plugin_args() + [
           "-f", "bestaudio", "--extract-audio",
           "--audio-format", "mp3", "--audio-quality", "128K",
           "-o", os.path.join(tmpdir, f"yt-{vid}.%(ext)s"),
           f"https://www.youtube.com/watch?v={vid}"]
    if FFMPEG_EXE:
        cmd += ["--ffmpeg-location", FFMPEG_EXE]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=300)
    except subprocess.CalledProcessError as e:
        lines = [l.strip() for l in (e.stderr or "").splitlines() if l.strip()]
        err = [l for l in lines if "ERROR" in l or "Sign in" in l][:2]
        print(f"   ❌ Download sementara '{vid}' gagal: {' | '.join(err)[:200]}")
        shutil.rmtree(tmpdir, ignore_errors=True)
        return None
    path = os.path.join(tmpdir, f"yt-{vid}.mp3")
    if os.path.exists(path) and os.path.getsize(path) > 1024:
        return path
    shutil.rmtree(tmpdir, ignore_errors=True)
    return None


def _download_youtube_mp3_inner(vid, allow_temp=False):
    fname = f"yt-{vid}.mp3"
    path = os.path.join(MUSIC_DIR, fname)
    if os.path.exists(path):
        return path
    os.makedirs(MUSIC_DIR, exist_ok=True)
    print(f"🔍 YouTube: download '{vid}' ...")
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist"] + YTDLP_COOKIES + YTDLP_EJS + _ytdlp_plugin_args() + [
           "-f", "bestaudio", "--extract-audio",
           "--audio-format", "mp3", "--audio-quality", "128K",
           "-o", os.path.join(MUSIC_DIR, f"yt-{vid}.%(ext)s"),
           f"https://www.youtube.com/watch?v={vid}"]
    if FFMPEG_EXE:
        cmd += ["--ffmpeg-location", FFMPEG_EXE]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=300)
    except subprocess.CalledProcessError as e:
        # Hapus MP3 sebagian supaya retry 5 menit tidak mengira file sudah
        # ada (dulu file sebagian ini bikin lagu tidak pernah diunduh ulang).
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
        lines = [l.strip() for l in (e.stderr or "").splitlines() if l.strip()]
        err = [l for l in lines if "ERROR" in l or "Sign in" in l][:2]
        # Sertakan 2 baris terakhir stderr ffmpeg — di situlah alasan
        # sebenarnya (misal "No space left on device") berada.
        for l in lines[-2:]:
            if l not in err:
                err.append(l)
        err_text = "yt-dlp gagal: " + (" | ".join(err)[:300] if err else f"exit {e.returncode}")
        if allow_temp and ("No space left on device" in err_text or "Errno 28" in err_text):
            return _download_youtube_mp3_temp(vid)
        raise RuntimeError(err_text)
    return path if os.path.exists(path) else None


def download_direct_mp3(url, fname, max_mb=25):
    """Download file MP3 langsung dari URL, maksimal 25MB. Balik path-nya
    kalau berhasil, None kalau gagal. Kalau file sudah ada, langsung dipakai."""
    path = os.path.join(MUSIC_DIR, fname)
    if os.path.exists(path):
        return path
    os.makedirs(MUSIC_DIR, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        total = 0
        with open(path, "wb") as f:
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_mb * 1024 * 1024:
                    raise ValueError(f"file lebih dari {max_mb}MB")
                f.write(chunk)
    if os.path.getsize(path) < 1024:
        raise ValueError("file terlalu kecil / bukan MP3")
    return path


def innertube_meta(vid):
    """Metadata video dari API player YouTube Android (tanpa yt-dlp dan
    tanpa cookies) — jalur ini sering lolos saat client web diblokir
    YouTube. Balik dict atau None."""
    try:
        data = _innertube("player", {"videoId": vid})
        vd = data.get("videoDetails", {}) or {}
        if not vd.get("title"):
            return None
        dur = vd.get("lengthSeconds")
        return {"vid": vid, "title": vd.get("title"),
                "artist": vd.get("author") or "YouTube",
                "duration": int(dur) if dur and str(dur).isdigit() else None}
    except Exception as e:
        print(f"   Innertube meta gagal ({vid}): {e}")
        return None


def youtube_meta_from_url(url):
    """Ambil metadata (vid, judul, uploader, durasi) dari link YouTube.
    Coba Innertube Android dulu (sering lolos saat web diblokir), baru
    yt-dlp --dump-json. Balik dict atau None kalau tidak bisa dibaca."""
    yt = YT_URL_RE.search(url or "")
    if yt:
        meta = innertube_meta(yt.group(1))
        if meta:
            return meta
    try:
        cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist"] + YTDLP_COOKIES + YTDLP_EJS + _ytdlp_plugin_args() + [
               "--dump-json", "--no-download", url]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if out.returncode != 0:
            return None
        d = json.loads(out.stdout.strip().splitlines()[0])
        return {"vid": d.get("id"), "title": d.get("title") or url,
                "artist": d.get("uploader") or d.get("channel") or "YouTube",
                "duration": d.get("duration")}
    except Exception as e:
        print(f"   ⚠️ Gagal baca metadata YouTube {url}: {e}")
        return None


def spotify_track_query(url):
    """Judul lagu dari link Spotify. Baca halaman embed Spotify (tanpa
    login dan tanpa API key) — judul halamannya 'Judul - Artis | Spotify'.
    Cadangan: oEmbed (cuma judul, tanpa artis). Balik 'Artis - Judul'
    buat dicari di YouTube, atau None kalau tidak bisa dibaca."""
    m = SPOTIFY_TRACK_RE.search(url or "")
    if not m:
        return None
    tid = m.group(1) or m.group(2)
    try:
        req = urllib.request.Request(
            f"https://open.spotify.com/embed/track/{tid}",
            headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            page = r.read().decode("utf-8", "ignore")
        tm = re.search(r"<title[^>]*>(.+?) - (.+?) \| Spotify</title>", page)
        if tm:
            # Judul halaman Spotify bisa mengandung entity HTML (misal &#x27;)
            return html.unescape(f"{tm.group(2).strip()} - {tm.group(1).strip()}")
    except Exception as e:
        print(f"   Spotify embed gagal: {e}")
    try:
        api = "https://open.spotify.com/oembed?url=" + urllib.parse.quote(url, safe="")
        req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        return html.unescape((data.get("title") or "").strip()) or None
    except Exception as e:
        print(f"   Spotify oEmbed gagal: {e}")
        return None


def start_url_add(url, genre=None, title_override=None, artist_override=None):
    """Validasi cepat + ambil metadata, lalu download di background thread
    (supaya HTTP tidak nunggu ±1 menit). Balik (ok, payload) buat jawaban
    HTTP langsung. Status download bisa dicek di URL_ADD_JOBS."""
    url = (url or "").strip()
    if not url.lower().startswith(("http://", "https://")) and not url.lower().startswith("spotify:track:"):
        return False, {"error": "URL harus diawali http:// atau https://"}
    # Link lagu Spotify: baca judulnya dari Spotify, lagunya diambil dari YouTube.
    if SPOTIFY_TRACK_RE.search(url):
        query = spotify_track_query(url)
        if not query:
            return False, {"error": "Link Spotify tidak bisa dibaca. Coba link lain."}
        found = youtube_search(query, need_url=False)
        if not found:
            return False, {"error": f"'{query}' tidak ketemu di YouTube."}
        vid, yt_title, duration, _u = found
        if duration and duration > 5400:
            return False, {"error": f"Lagunya kepanjangan ({duration // 60} mnt, maks 90 mnt)."}
        fname = f"yt-{vid}.mp3"
        with state_lock:
            if any(t.get("file") == fname for t in LIBRARY):
                return False, {"error": "Lagu ini sudah ada di library."}
        artist = query.split(" - ")[0] if " - " in query else "YouTube"
        track = {"title": title_override or yt_title,
                 "artist": artist_override or artist,
                 "genre": genre or "spotify",
                 "file": fname, "url": url, "bitrate_kbps": 128}
        URL_ADD_JOBS[fname] = {"status": "downloading", "track": track, "error": None}
        threading.Thread(target=_url_add_worker, args=(fname, "youtube", vid, track), daemon=True).start()
        return True, {"status": "downloading", "track": track}
    yt = YT_URL_RE.search(url)
    if yt:
        vid = yt.group(1)
        fname = f"yt-{vid}.mp3"
        with state_lock:
            if any(t.get("file") == fname for t in LIBRARY):
                return False, {"error": "Lagu ini sudah ada di library."}
        meta = youtube_meta_from_url(url)
        if not meta:
            return False, {"error": "Link YouTube tidak bisa dibaca. Coba link lain."}
        if meta.get("duration") and meta["duration"] > 5400:
            return False, {"error": f"Lagunya kepanjangan ({meta['duration'] // 60} mnt, maks 90 mnt)."}
        track = {"title": title_override or meta["title"],
                 "artist": artist_override or meta["artist"],
                 "genre": genre or "youtube",
                 "file": fname, "url": url, "bitrate_kbps": 128}
        URL_ADD_JOBS[fname] = {"status": "downloading", "track": track, "error": None}
        threading.Thread(target=_url_add_worker, args=(fname, "youtube", vid, track), daemon=True).start()
        return True, {"status": "downloading", "track": track}
    # Link MP3 langsung (bukan YouTube/Spotify).
    if not url.lower().split("?")[0].endswith(".mp3"):
        return False, {"error": "Link harus YouTube, Spotify, atau file MP3 langsung (.mp3)."}
    base = re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.basename(urlparse(url).path) or "lagu.mp3")
    if not base.lower().endswith(".mp3"):
        base += ".mp3"
    fname = f"url-{base}"
    with state_lock:
        if any(t.get("file") == fname for t in LIBRARY):
            return False, {"error": "Lagu ini sudah ada di library."}
    track = {"title": title_override or os.path.splitext(base)[0].replace("_", " ").replace("-", " "),
             "artist": artist_override or "Unknown",
             "genre": genre or "pop",
             "file": fname, "url": url, "bitrate_kbps": 128}
    URL_ADD_JOBS[fname] = {"status": "downloading", "track": track, "error": None}
    threading.Thread(target=_url_add_worker, args=(fname, "direct", url, track), daemon=True).start()
    return True, {"status": "downloading", "track": track}


def _url_add_worker(key, kind, src, track):
    """Download di background; kalau berhasil, masukkan ke LIBRARY dan
    simpan library.json supaya tetap ada setelah restart/redeploy."""
    job = URL_ADD_JOBS.get(key)
    try:
        path = download_youtube_mp3(src) if kind == "youtube" else download_direct_mp3(src, track["file"])
        if not path:
            raise RuntimeError("download gagal")
        with state_lock:
            if not any(t.get("file") == track["file"] for t in LIBRARY):
                LIBRARY.append(track)
        save_library()
        job["status"] = "done"
        print(f"✅ Lagu baru dari URL masuk library: {track_label(track)}")
    except Exception as e:
        job["status"] = "failed"
        job["error"] = str(e)
        print(f"❌ Tambah lagu dari URL gagal ({track['title']}): {e}")


def youtube_download_and_queue(query, user):
    """Jalan di background thread: cari di YouTube, download MP3-nya,
    masukkan ke library + antrean. Dipanggil dari !play / !yt.
    (Dipakai sebagai fallback kalau streaming langsung tidak bisa.)"""
    try:
        found = youtube_search(query, need_url=False)
        if not found:
            print(f"❌ YouTube: '{query}' tidak ketemu.")
            return
        vid, title, duration, _stream_url = found
        if duration and duration > 5400:
            print(f"❌ YouTube: '{title}' kepanjangan ({duration//60} mnt, maks 90 mnt).")
            return
        fname = f"yt-{vid}.mp3"
        path = os.path.join(MUSIC_DIR, fname)
        if not os.path.exists(path):
            print(f"🔍 YouTube: download '{title}' ...")
            path = download_youtube_mp3(vid, allow_temp=True)
            if not path:
                print(f"❌ YouTube: '{title}' gagal download.")
                return
            print(f"✅ YouTube: '{title}' selesai download.")
        # File sementara (volume penuh) diputar sekali saja, tidak masuk
        # library — file-nya hilang saat redeploy.
        is_temp = os.path.isabs(path)
        track = {"title": title, "artist": "YouTube", "genre": "youtube",
                 "file": path if is_temp else fname, "bitrate_kbps": 128,
                 "url": f"https://www.youtube.com/watch?v={vid}"}
        with state_lock:
            added = False
            if not is_temp:
                added = not any(t.get("file") == fname for t in LIBRARY)
                if added:
                    LIBRARY.append(track)
            song_queue.insert(0, track)
        if added:
            save_library()
        skip_event.set()
        print(f"▶️ YouTube: '{title}' langsung diputar (request {user})")
    except Exception as e:
        print(f"❌ YouTube gagal '{query}': {e}")
    finally:
        YT_PENDING.pop(query.lower(), None)


def youtube_archive_to_library(vid, title, duration=0):
    """Simpan lagu YouTube yang baru diputar ke library (download MP3
    dulu kalau belum ada), supaya Auto DJ ikut muterin lagu itu saat
    tidak ada yang request — cara kerja radio playlist seperti
    moel.kidvu.web.id: semua yang pernah dicari/diputar jadi koleksi
    permanen. Jalan di background thread, tidak mengganggu lagu yang
    sedang diputar. Lagu di atas 90 menit tidak disimpan."""
    try:
        dur = duration or 0
        if not dur:
            meta = innertube_meta(vid)
            dur = (meta or {}).get("duration") or 0
        if not dur or dur > 5400:
            print(f"   💾 Skip arsip '{title}': durasi {dur or 'tidak diketahui'} (maks 90 mnt).")
            return
        fname = f"yt-{vid}.mp3"
        with state_lock:
            if any(t.get("file") == fname for t in LIBRARY):
                return  # sudah ada di library
            if fname in REMOVED_FILES:
                print(f"   💾 Skip arsip '{title}': lagu ini baru saja dihapus dari library.")
                return
        path = os.path.join(MUSIC_DIR, fname)
        if not os.path.exists(path):
            print(f"   💾 Arsip ke library: download '{title}' ...")
            download_youtube_mp3(vid)
        track = {"title": title, "artist": "YouTube", "genre": "youtube",
                 "file": fname, "bitrate_kbps": 128,
                 "url": f"https://www.youtube.com/watch?v={vid}"}
        with state_lock:
            if not any(t.get("file") == fname for t in LIBRARY):
                LIBRARY.append(track)
        save_library()
        print(f"   💾 '{title}' masuk library ({len(LIBRARY)} lagu) — Auto DJ ikut muterin.")
    except Exception as e:
        print(f"   💾 Arsip '{title}' gagal: {e}")


# File lagu yang sengaja dihapus dari library (tombol Hapus) — arsip
# otomatis tidak boleh menghidupkannya lagi kalau download-nya masih
# jalan saat lagu dihapus. Kalau user sengaja !play lagu itu lagi,
# entrinya dibuang dari sini (di youtube_stream_and_queue).
REMOVED_FILES = set()


def remove_from_library(file=None, title=None):
    """Hapus lagu dari library radio (dipakai tombol Hapus di dashboard).
    Hapus dari LIBRARY + antrean + library.json, hapus file MP3-nya,
    dan kalau lagu itu sedang diputar, loncat ke lagu berikut.
    Balik (ok, payload)."""
    target = None
    with state_lock:
        for t in LIBRARY:
            if file and t.get("file") == file:
                target = t
                break
            if not file and title:
                # Cocok dua arah: "Lagi Syantik" maupun label lengkap
                # "Lagi Syantik — Om Adella" (format now_playing).
                tl = title.lower()
                tt = t.get("title", "").lower()
                if tl == tt or tl in tt or tt in tl:
                    target = t
                    break
        if not target:
            return False, {"error": "Lagu tidak ada di library radio."}
        LIBRARY[:] = [t for t in LIBRARY if t is not target]
        song_queue[:] = [t for t in song_queue
                         if not (t.get("file") == target.get("file")
                                 or (t.get("stream_url")
                                     and t.get("title") == target.get("title")))]
        was_playing = (now_playing is not None
                       and (now_playing.get("file") == target.get("file")
                            or (not now_playing.get("file")
                                and now_playing.get("title") == target.get("title"))))
        if target.get("file"):
            REMOVED_FILES.add(target["file"])
    save_library()
    fn = target.get("file") or ""
    if fn:
        try:
            os.remove(os.path.join(MUSIC_DIR, fn))
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"   ⚠️ Gagal hapus file {fn}: {e}")
    if was_playing:
        skip_event.set()
    print(f"🗑️ Lagu dihapus dari library radio: {track_label(target)}")
    return True, {"removed": target, "library_size": len(LIBRARY)}


def play_now(track, user):
    """Masukkan lagu ke paling depan antrean dan potong lagu yang sedang
    jalan, supaya langsung diputar. Dipakai !play (bukan !add).
    Kalau file MP3 library-nya tidak ada di disk (misal terhapus karena
    rusak, atau belum ke-download karena volume penuh), jangan antrekan
    lagu mati yang cuma diam — cari di YouTube dan stream langsung."""
    if track.get("file"):
        path = os.path.join(MUSIC_DIR, track["file"])
        if not os.path.exists(path):
            print(f"   ⚠️ File library '{track['file']}' tidak ada, cari di YouTube: '{track['title']}'")
            return queue_from_youtube(track.get("title") or "", user)
    with state_lock:
        song_queue.insert(0, track)
    skip_event.set()
    return f"▶️ Langsung diputar: {track_label(track)} — request dari {user}"


def queue_from_youtube(query, user):
    """Mulai pencarian YouTube di background. Kembalikan balasan langsung
    buat si peminta. Kalau yang diketik link lagu Spotify, judulnya dibaca
    dulu dari Spotify, terus dicari di YouTube."""
    if SPOTIFY_TRACK_RE.search(query or ""):
        resolved = spotify_track_query(query.strip())
        if not resolved:
            return "❌ Link Spotify tidak bisa dibaca. Coba link lain."
        query = resolved
    key = query.lower()
    if key in YT_PENDING:
        return f"🔍 '{query}' lagi dicari di YouTube, tunggu sebentar ya..."
    YT_PENDING[key] = True
    threading.Thread(target=youtube_stream_and_queue,
                     args=(query, user), daemon=True).start()
    return f"OTW bos, '{query}'"


# ---- Otak bot: perintah chat ala IMVU ----
def handle_command(user, message):
    """Terima pesan chat, kembalikan balasan bot (string)."""
    global radio_genre, radio_on
    user = (user or "Guest").strip() or "Guest"
    msg = (message or "").strip()
    if not msg.startswith(PREFIX):
        return ""  # bukan perintah, bot diam

    parts = msg[len(PREFIX):].strip().split(None, 1)
    cmd = parts[0].lower() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("help", "bantuan", "commands", "menu"):
        return (f"{BOT_NAME} — ketik: !play <judul> • !add <judul> • !skip • !next • "
                f"!queue • !np • !library • !radio <genre> • !radio off • !help\n"
                f"!play langsung memutar lagu (motong lagu yang lagi jalan), "
                f"!add cuma nambah ke antrean. !skip lanjut ke lagu berikutnya "
                f"(antrean dulu kalau ada), !next loncat ke lagu library "
                f"berikutnya. Kalau lagu nggak ada di library, "
                f"!play cari otomatis di YouTube. "
                f"Contoh: !play Lagi Syantik, !play dangdut koplo, !yt Via Vallen Sayang")

    if cmd == "yt":
        if not arg:
            return "Ketik judulnya juga, contoh: !yt Via Vallen Sayang"
        t = find_track(arg)
        if t:
            return play_now(t, user)
        return queue_from_youtube(arg, user)

    if cmd in ("play", "p", "add"):
        if not arg:
            return "Ketik judulnya juga, contoh: !play SoundHelix Song 1"
        t = find_track(arg)
        if not t:
            # Kalau yang diketik nama genre (misal "!play dangdut koplo"),
            # putar satu lagu acak dari genre itu.
            pool = [x for x in LIBRARY if x.get("genre", "").lower() == arg.lower()]
            if pool:
                t = random.choice(pool)
            else:
                # Terakhir: cari di YouTube, stream langsung, langsung putar.
                return queue_from_youtube(arg, user)
        if cmd == "add":
            with state_lock:
                song_queue.append(t)
                pos = len(song_queue)
            return f"✅ Ditambah ke antrean #{pos}: {track_label(t)} — request dari {user}"
        return play_now(t, user)

    if cmd in ("skip", "s"):
        if now_playing is None and not song_queue:
            return "Lagi nggak ada lagu yang diputar."
        skip_event.set()
        return f"⏭️ {user} skip lagu. Lanjut ke lagu berikutnya..."

    if cmd == "next":
        # Loncat ke lagu library berikutnya (Auto DJ): antrean request
        # dikosongkan dulu supaya yang diputar benar-benar lagu library,
        # bukan request yang lagi ngantre. Beda sama !skip yang lanjut
        # ke antrean dulu kalau ada.
        if now_playing is None and not song_queue:
            return "Lagi nggak ada lagu yang diputar."
        with state_lock:
            song_queue.clear()
        skip_event.set()
        return f"⏭️ {user} next lagu. Lanjut ke lagu library berikutnya..."

    if cmd == "stop":
        with state_lock:
            song_queue.clear()
        skip_event.set()
        return "⏹️ Musik berhenti, antrean dikosongkan."

    if cmd in ("queue", "q", "antrean"):
        with state_lock:
            if not song_queue:
                return "Antrean kosong. Request lagu dengan !play <judul>."
            lines = [f"{i+1}. {track_label(t)}" for i, t in enumerate(song_queue[:10])]
            extra = f" ...dan {len(song_queue)-10} lagi" if len(song_queue) > 10 else ""
        return "🎶 Antrean:\n" + "\n".join(lines) + extra

    if cmd in ("np", "playing", "nowplaying", "lagu"):
        if not now_playing:
            return "Lagi nggak ada lagu yang diputar."
        elapsed = int(time.time() - now_started_at)
        return f"Now playing: {track_label(now_playing)} ({elapsed//60}:{elapsed%60:02d} jalan)"

    if cmd in ("library", "lagu", "list", "lagu2"):
        lines = [f"{i+1}. {track_label(t)} [{t.get('genre','')}]" for i, t in enumerate(LIBRARY)]
        return "📀 Library:\n" + "\n".join(lines)

    if cmd == "radio":
        if not arg or arg.lower() in ("off", "stop", "mati"):
            radio_genre = ""
            return "📻 Mode radio dimatikan. Auto DJ balik muter semua genre."
        radio_genre = arg.lower()
        known = sorted({t.get("genre", "") for t in LIBRARY})
        if radio_genre not in [g.lower() for g in known]:
            return f"Genre '{arg}' nggak ada. Genre yang ada: {', '.join(known)}."
        return f"📻 Radio mode ON: Auto DJ cuma muter genre {radio_genre}. Ketik !play buat request, atau !radio off buat matiin."

    if cmd == "like":
        return f"❤️ {user} suka lagu ini! Dicatat di Liked room."

    if cmd == "vol" or cmd == "volume":
        return "Volume diatur dari IMVU / device masing-masing ya, bot nggak bisa ngatur volume pendengar."

    return f"Perintah '!{cmd}' nggak dikenal. Ketik !help buat liat semua perintah."


# ---- Producer: muterin lagu terus-menerus ke semua pendengar ----
def broadcast(chunk):
    dead = []
    with clients_lock:
        targets = list(clients)
    for q in targets:
        try:
            q.put_nowait(chunk)
        except queue.Full:
            dead.append(q)
    if dead:
        with clients_lock:
            for q in dead:
                clients.discard(q)


def play_track(t):
    """Putar 1 lagu via ffmpeg -re, sebar chunk-nya ke semua client.
    Lagu bisa berupa file MP3 lokal (t['file']) atau stream YouTube
    langsung (t['stream_url']) — ffmpeg yang membaca URL-nya."""
    global now_playing, now_started_at
    is_stream = bool(t.get("stream_url"))
    if is_stream:
        src = t["stream_url"]
    elif t.get("file"):
        # File bisa berupa nama di MUSIC_DIR atau path absolut (download
        # sementara saat volume penuh).
        src = t["file"] if os.path.isabs(t["file"]) else os.path.join(MUSIC_DIR, t["file"])
        if not os.path.exists(src):
            return
    else:
        return
    with state_lock:
        now_playing = t
        now_started_at = time.time()
    skip_event.clear()
    if not FFMPEG_EXE:
        if is_stream:
            # Tanpa ffmpeg, stream YouTube tidak bisa diubah jadi MP3.
            print(f"   ⚠️ Tidak ada ffmpeg, stream YouTube '{t['title']}' tidak bisa diputar.")
            return 0
        # ffmpeg tidak ada di server (misal Railway tanpa aptPkgs):
        # stream file MP3 mentah, dipacing real-time sesuai bitrate.
        print(f"   ffmpeg tidak ditemukan, streaming mentah: {t['file']}")
        chunk_bytes = 8192
        track_kbps = int(t.get("bitrate_kbps") or BITRATE)
        pace = (chunk_bytes * 8) / max(track_kbps * 1000, 1)
        sent = 0
        with open(src, "rb") as f:
            while not skip_event.is_set():
                start = time.time()
                chunk = f.read(chunk_bytes)
                if not chunk:
                    break
                broadcast(chunk)
                sent += len(chunk)
                time.sleep(max(0, pace - (time.time() - start)))
        return sent
    sent = 0
    try:
        # Link googlevideo dari Innertube ditolak ffmpeg (403) kalau
        # request-nya pakai User-Agent bawaan ffmpeg (Lavf/...) — padahal
        # link yang sama bisa dibuka urllib dengan User-Agent browser
        # (itu yang dicek _url_ok). Jadi buat stream YouTube, samakan
        # User-Agent-nya dengan browser.
        cmd = [FFMPEG_EXE, "-v", "error", "-re"]
        if is_stream:
            cmd += ["-user_agent", "Mozilla/5.0"]
        cmd += ["-i", src, "-vn",
                "-c:a", "libmp3lame", "-b:a", f"{BITRATE}k", "-f", "mp3", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (FileNotFoundError, OSError):
        if is_stream:
            print(f"   ⚠️ ffmpeg gagal jalan, stream YouTube '{t['title']}' tidak bisa diputar.")
            return 0
        # ffmpeg tidak ada di server (misal Railway tanpa aptPkgs):
        # stream file MP3 mentah, dipacing real-time sesuai bitrate.
        print(f"   ffmpeg tidak ditemukan, streaming mentah: {t['file']}")
        chunk_bytes = 8192
        track_kbps = int(t.get("bitrate_kbps") or BITRATE)
        pace = (chunk_bytes * 8) / max(track_kbps * 1000, 1)
        with open(src, "rb") as f:
            while not skip_event.is_set():
                start = time.time()
                chunk = f.read(chunk_bytes)
                if not chunk:
                    break
                broadcast(chunk)
                sent += len(chunk)
                time.sleep(max(0, pace - (time.time() - start)))
        return sent
    try:
        while True:
            if skip_event.is_set():
                break
            chunk = proc.stdout.read(8192)
            if not chunk:
                break
            broadcast(chunk)
            sent += len(chunk)
    finally:
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        if is_stream and sent == 0:
            # ffmpeg tidak keluarin 1 byte pun: link audionya mati
            # (kedaluwarsa / 403). Dulu ini diam saja — radio langsung
            # loncat ke lagu berikut tanpa pesan apa-apa. Sekarang
            # dicatat jelas, dan producer_loop akan download MP3-nya.
            try:
                err = (proc.stderr.read() or b"").decode(errors="ignore").strip().splitlines()
            except Exception:
                err = []
            print(f"   ❌ Stream YouTube '{t['title']}' gagal dibuka ffmpeg (0 byte): "
                  + (" | ".join(err[-2:]) if err else "tanpa pesan error"))
    return sent


def _cleanup_temp_track(t):
    """Hapus file MP3 sementara (download saat volume penuh) setelah
    diputar. File library biasa tidak disentuh."""
    f = t.get("file") or ""
    if os.path.isabs(f) and f.startswith(tempfile.gettempdir() + os.sep):
        try:
            os.remove(f)
            os.rmdir(os.path.dirname(f))
        except OSError:
            pass


def _recover_stream_track(t):
    """Pulihkan lagu stream yang gagal bunyi (0 byte): coba link audio
    segar sekali, lalu download MP3-nya dan putar langsung. Balik jumlah
    byte yang berhasil dikirim (0 kalau semua jalur gagal)."""
    query = t.get("query") or ""
    vid = t.get("vid") or ""
    # 1) Link segar: buang cache lama (link-nya yang mati) lalu cari ulang.
    if query:
        try:
            YT_CACHE.pop(_clean_search_query(query).lower(), None)
        except Exception:
            pass
        try:
            found = youtube_search(query)
        except Exception as e:
            print(f"   ⚠️ Cari ulang '{query}' gagal: {e}")
            found = None
        if found:
            _vid, _title, _dur, url = found
            if url and url != t.get("stream_url"):
                print(f"   🔄 Stream mati, coba link segar: '{t['title']}'")
                t["stream_url"] = url
                sent = play_track(t) or 0
                if sent > 0:
                    return sent
    # 2) Download MP3-nya (ke disk sementara kalau volume penuh) lalu putar.
    if vid:
        print(f"   ⬇️ Stream tetap mati, download MP3-nya dulu: '{t['title']}'")
        try:
            path = download_youtube_mp3(vid, allow_temp=True)
        except Exception as e:
            print(f"   ❌ Download pemulihan '{t['title']}' gagal: {e}")
            path = None
        if path and os.path.exists(path):
            file_track = dict(t)
            file_track.pop("stream_url", None)
            file_track["file"] = path if os.path.isabs(path) else os.path.basename(path)
            sent = play_track(file_track) or 0
            _cleanup_temp_track(file_track)
            if sent > 0:
                return sent
    print(f"   ❌ '{t['title']}' tidak bisa diputar lewat jalur apa pun, lanjut ke lagu berikut.")
    return 0


def producer_loop():
    while not stop_event.is_set():
        try:
            with state_lock:
                nxt = song_queue.pop(0) if song_queue else None
            if nxt is None:
                nxt = pick_autodj() if radio_on else None
            if nxt is None:
                time.sleep(1)
                continue
            play_sent = play_track(nxt) or 0
            if play_sent == 0 and nxt.get("stream_url") and nxt.get("query"):
                # Stream mati (0 byte, misal 403) — JANGAN loncat ke lagu
                # berikut. Lagu yang diminta harus tetap bunyi: coba link
                # segar, lalu download MP3-nya dan putar langsung. Baru
                # pindah kalau semuanya beneran gagal.
                play_sent = _recover_stream_track(nxt) or 0
            _cleanup_temp_track(nxt)
            with state_lock:
                history.append(nxt)
                if len(history) > 20:
                    history.pop(0)
            if play_sent == 0:
                # Lagu tidak menghasilkan suara sama sekali dan semua
                # jalur pemulihan gagal — tunggu sebentar supaya tidak
                # putar-putar deck dengan kecepatan penuh.
                time.sleep(5)
        except Exception as e:
            # Satu lagu/track yang rusak tidak boleh membunuh producer:
            # dulu satu exception di sini mematikan thread producer
            # selamanya (radio diam, HTTP tetap jawab, cuma redeploy
            # manual yang bisa nyalain lagi). Sekarang catat, tunggu
            # sebentar, lanjut ke lagu berikut.
            print(f"   ⚠️ Producer kena error ({type(e).__name__}: {e}), lanjut ke lagu berikut...")
            time.sleep(2)


# Thread producer (dipegang di sini supaya supervisor bisa ngecek).
producer_thread = None


def supervise_producer():
    """Jaga-jaga lapis kedua: kalau thread producer mati (seharusnya
    tidak mungkin lagi setelah try/except di atas), hidupkan lagi dan
    catat keras-keras di log supaya ketahuan."""
    global producer_thread
    while not stop_event.is_set():
        time.sleep(30)
        if producer_thread is not None and not producer_thread.is_alive():
            if stop_event.is_set():
                return  # lagi shutdown, jangan nyalakan lagi
            print("   🚨 Thread producer MATI — nyalakan lagi!")
            producer_thread = threading.Thread(target=producer_loop, daemon=True)
            producer_thread.start()


# ---- HTTP server ----
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, path, ctype):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            self.send_error(404, "Not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    def do_GET(self):
        p = urlparse(self.path)
        path = unquote(p.path)
        if path == "/":
            return self._send_file(os.path.join(STATIC_DIR, "index.html"), "text/html; charset=utf-8")
        if path == "/stream":
            return self._handle_stream()
        if path == "/api/status":
            with state_lock:
                with clients_lock:
                    listeners = len(clients)
                return self._json({
                    "bot": BOT_NAME, "room": ROOM_NAME, "prefix": PREFIX,
                    "now_playing": track_label(now_playing) if now_playing else None,
                    "now_playing_track": now_playing,
                    "elapsed": int(time.time() - now_started_at) if now_playing else 0,
                    "queue": [track_label(t) for t in song_queue],
                    "queue_tracks": song_queue,
                    "history": [track_label(t) for t in history[-10:]],
                    "listeners": listeners,
                    "radio_genre": radio_genre or None,
                    "uptime_seconds": int(time.time() - started_at),
                    "stream_url_path": "/stream",
                })
        if path == "/api/library":
            return self._json({"library": LIBRARY})
        if path.startswith("/music/"):
            fn = os.path.basename(path)
            return self._send_file(os.path.join(MUSIC_DIR, fn), "audio/mpeg")
        self.send_error(404, "Not found")

    def _handle_stream(self):
        q = queue.Queue(maxsize=500)
        with clients_lock:
            clients.add(q)
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("icy-name", f"{BOT_NAME} - {ROOM_NAME}")
        self.send_header("icy-br", str(BITRATE))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            while True:
                try:
                    chunk = q.get(timeout=10)
                except queue.Empty:
                    # keep-alive: kalau lagi nggak ada lagu, kirim diam-diam
                    if stop_event.is_set():
                        break
                    continue
                try:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    break
        finally:
            with clients_lock:
                clients.discard(q)

    def do_POST(self):
        p = urlparse(self.path)
        path = unquote(p.path)
        body = self._read_body()
        if path == "/api/chat":
            reply = handle_command(body.get("user", "Guest"), body.get("message", ""))
            return self._json({"reply": reply, "bot": BOT_NAME})
        if path == "/api/request":
            reply = handle_command(body.get("user", "Guest"), f"{PREFIX}play {body.get('query','')}")
            return self._json({"reply": reply})
        if path == "/api/skip":
            reply = handle_command(body.get("user", "Guest"), f"{PREFIX}skip")
            return self._json({"reply": reply})
        if path == "/api/stop":
            reply = handle_command(body.get("user", "Guest"), f"{PREFIX}stop")
            return self._json({"reply": reply})
        if path == "/api/clear":
            with state_lock:
                song_queue.clear()
            return self._json({"reply": "Antrean dikosongkan."})
        if path == "/api/library/add":
            # Tambah lagu ke library dari URL (YouTube atau MP3 langsung).
            # Download jalan di background; cek statusnya di /api/library/add/status.
            ok, payload = start_url_add(body.get("url", ""), body.get("genre"),
                                        body.get("title"), body.get("artist"))
            return self._json({"ok": ok, **payload}, code=200 if ok else 400)
        if path == "/api/library/add/status":
            job = URL_ADD_JOBS.get((body.get("file") or ""))
            if not job:
                return self._json({"ok": False, "error": "tidak ada job itu"}, code=404)
            return self._json({"ok": True, "status": job["status"], "track": job["track"], "error": job.get("error")})
        if path == "/api/library/remove":
            # Hapus lagu dari library radio (tombol Hapus di dashboard).
            ok, payload = remove_from_library(body.get("file"), body.get("title"))
            return self._json({"ok": ok, **payload}, code=200 if ok else 404)
        self.send_error(404, "Not found")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()


if __name__ == "__main__":
    print(f"🎵 {BOT_NAME} — IMVU Radio Bot")
    print(f"   Room : {ROOM_NAME}")
    print(f"   Lagu : {len(LIBRARY)} di library, Auto DJ {'ON' if CONFIG.get('autodj', True) else 'OFF'}")
    print(f"   Buka : http://localhost:{PORT}/")
    print(f"   Stream IMVU (lokal, ganti https pas deploy): http://localhost:{PORT}/stream")
    print("   Berhenti: Ctrl+C")
    # Download lagu yang belum ada di background, supaya HTTP server
    # langsung jalan dan healthcheck Railway tidak timeout.
    threading.Thread(target=ensure_demo_songs, daemon=True).start()
    threading.Thread(target=ensure_pot_provider, daemon=True).start()
    producer_thread = threading.Thread(target=producer_loop, daemon=True)
    producer_thread.start()
    threading.Thread(target=supervise_producer, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
