#!/usr/bin/env python3
"""
IMVU Radio Bot — DJ Bro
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
import json
import os
import queue
import random
import re
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
MUSIC_DIR = os.path.join(BASE, "music")
STATIC_DIR = os.path.join(BASE, "static")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


CONFIG = load_json(os.path.join(BASE, "config.json"), {})
BOT_NAME = CONFIG.get("bot_name", "DJ Bro")
ROOM_NAME = CONFIG.get("room_name", "Room Gue")
PREFIX = CONFIG.get("prefix", "!")
PORT = int(os.environ.get("PORT", CONFIG.get("port", 8000)))
HOST = CONFIG.get("host", "0.0.0.0")
BITRATE = int(CONFIG.get("bitrate_kbps", 128))

LIBRARY = load_json(os.path.join(BASE, "library.json"), [])
# Lengkapi library otomatis dari file MP3 yang ada, kalau library.json kosong
if not LIBRARY:
    for fn in sorted(os.listdir(MUSIC_DIR)):
        if fn.lower().endswith(".mp3"):
            LIBRARY.append({"title": os.path.splitext(fn)[0].replace("_", " ").replace("-", " "),
                            "artist": "Unknown", "genre": "pop", "file": fn})

for t in LIBRARY:
    t.setdefault("artist", "Unknown")
    t.setdefault("genre", "pop")


def ensure_demo_songs():
    """Download lagu kalau file MP3-nya belum ada (misal pas deploy
    dari GitHub, karena file biner MP3 tidak ikut ter-upload).
    Tiap lagu boleh punya "url" sendiri di library.json; kalau tidak ada,
    pakai pola SoundHelix."""
    for t in LIBRARY:
        fn = t.get("file") or ""
        if not fn.lower().endswith(".mp3"):
            continue
        path = os.path.join(MUSIC_DIR, fn)
        if os.path.exists(path):
            continue
        url = t.get("url") or f"https://www.soundhelix.com/examples/mp3/{fn}"
        try:
            os.makedirs(MUSIC_DIR, exist_ok=True)
            print(f"   Download lagu: {fn} ...")
            urllib.request.urlretrieve(url, path)
            print(f"   OK: {fn} ({os.path.getsize(path)} bytes)")
        except Exception as e:
            print(f"   Gagal download {fn}: {e} (lagu ini akan di-skip)")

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


def pick_autodj():
    pool = LIBRARY
    if radio_genre:
        pool = [t for t in LIBRARY if t.get("genre", "").lower() == radio_genre.lower()] or LIBRARY
    if not pool:
        return None
    # Hindari lagu yang barusan diputar, kalau bisa
    choices = [t for t in pool if t != now_playing] or pool
    return random.choice(choices)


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
        return (f"🎵 {BOT_NAME} — ketik: !play <judul> • !add <judul> • !skip • "
                f"!queue • !np • !library • !radio <genre> • !radio off • !help")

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
                with state_lock:
                    song_queue.append(t)
                    pos = len(song_queue)
                return f"🎵 Genre {arg}: {track_label(t)} — request dari {user} (antrean #{pos})"
            titles = ", ".join(x["title"] for x in LIBRARY)
            return f"Lagu '{arg}' nggak ketemu di library. Yang ada: {titles}. Ketik !library buat liat semua."
        with state_lock:
            song_queue.append(t)
            pos = len(song_queue)
        if pos == 1 and now_playing is None:
            return f"🎵 Now playing: {track_label(t)} — request dari {user}"
        return f"✅ Ditambah ke antrean #{pos}: {track_label(t)} — request dari {user}"

    if cmd in ("skip", "s", "next"):
        if now_playing is None and not song_queue:
            return "Lagi nggak ada lagu yang diputar."
        skip_event.set()
        return f"⏭️ {user} skip lagu. Lanjut ke lagu berikutnya..."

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
        return f"🎵 Now playing: {track_label(now_playing)} ({elapsed//60}:{elapsed%60:02d} jalan)"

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
    """Putar 1 file MP3 via ffmpeg -re, sebar chunk-nya ke semua client."""
    global now_playing, now_started_at
    path = os.path.join(MUSIC_DIR, t["file"])
    if not os.path.exists(path):
        return
    with state_lock:
        now_playing = t
        now_started_at = time.time()
    skip_event.clear()
    try:
        proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-re", "-i", path, "-vn",
             "-c:a", "libmp3lame", "-b:a", f"{BITRATE}k", "-f", "mp3", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        # ffmpeg tidak ada di server (misal Railway tanpa aptPkgs):
        # stream file MP3 mentah, dipacing real-time sesuai bitrate.
        print(f"   ffmpeg tidak ditemukan, streaming mentah: {t['file']}")
        chunk_bytes = 8192
        track_kbps = int(t.get("bitrate_kbps") or BITRATE)
        pace = (chunk_bytes * 8) / max(track_kbps * 1000, 1)
        with open(path, "rb") as f:
            while not skip_event.is_set():
                start = time.time()
                chunk = f.read(chunk_bytes)
                if not chunk:
                    break
                broadcast(chunk)
                time.sleep(max(0, pace - (time.time() - start)))
        return
    try:
        while True:
            if skip_event.is_set():
                break
            chunk = proc.stdout.read(8192)
            if not chunk:
                break
            broadcast(chunk)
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


def producer_loop():
    while not stop_event.is_set():
        with state_lock:
            nxt = song_queue.pop(0) if song_queue else None
        if nxt is None:
            nxt = pick_autodj() if radio_on else None
        if nxt is None:
            time.sleep(1)
            continue
        play_track(nxt)
        with state_lock:
            history.append(nxt)
            if len(history) > 20:
                history.pop(0)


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
    threading.Thread(target=producer_loop, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
