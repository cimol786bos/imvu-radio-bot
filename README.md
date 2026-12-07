# 🎵 DJ Bro — IMVU Radio Bot (buatan sendiri)

Bot radio buat room IMVU lo, **tanpa langganan layanan bot**.
Server ini yang muterin lagu, ngatur antrean, dan jawab perintah chat.

## Yang sudah jadi

| Fitur | Keterangan |
|---|---|
| Stream 24/7 | `GET /stream` — MP3 128 kbps terus-menerus, Auto DJ kalau antrean kosong |
| Perintah chat | `!play`, `!add`, `!skip`, `!stop`, `!queue`, `!np`, `!library`, `!radio <genre>`, `!radio off`, `!like`, `!help` |
| Dashboard | `http://localhost:8000/` — Now Playing, player, request lagu, antrean, library |
| Simulator Chat IMVU | Di dashboard — coba semua perintah kayak lagi di room IMVU |
| API | `GET /api/status`, `GET /api/library`, `POST /api/chat`, `POST /api/request`, `POST /api/skip` |
| Tanpa install | Python 3 + ffmpeg saja, tidak ada `pip install` |

File:
```
imvu-radio-bot/
  server.py        # server + otak bot + streaming (semua di sini)
  config.json      # nama bot, nama room, prefix, port
  library.json     # daftar lagu (judul, artis, genre, file)
  music/           # 3 lagu demo bebas pakai (SoundHelix, buat ngetes)
  static/index.html# dashboard web
  start.sh         # ./start.sh buat jalanin
```

## Cara jalanin di laptop (buat ngetes)

```bash
cd imvu-radio-bot
./start.sh
# atau: python3 server.py
```

Buka http://localhost:8000/ — tekan play di player buat dengerin stream-nya,
coba ketik `!play SoundHelix Song 2` di Simulator Chat.

Test cepat dari terminal:
```bash
curl http://localhost:8000/api/status
curl -X POST http://localhost:8000/api/chat -H 'Content-Type: application/json' \
  -d '{"user":"Bimo","message":"!play SoundHelix Song 1"}'
curl http://localhost:8000/stream -o test.mp3 --max-time 5  # harus dapat file MP3
```

## Cara pasang ke IMVU (biar semua orang di room denger)

**Penting: IMVU cuma mau URL stream yang `https://`.**
`http://localhost:8000/stream` cuma buat ngetes di laptop lo, tidak bisa
dipaste ke IMVU. Jadi server ini harus di-deploy dulu:

### Opsi A — Railway / Render (paling gampang, gratis buat coba)
1. Upload folder ini ke GitHub (repo privat juga boleh).
2. Di Railway / Render, buat service baru dari repo itu. Start command sudah
   disiapkan di `railway.json` / `Procfile` (`python3 server.py`), jadi tidak
   perlu diisi manual. Server otomatis memakai port dari env `PORT` yang
   dikasih platform; di laptop tetap pakai `config.json` (8000).
3. Dapat domain `https://xxx.up.railway.app` → URL stream lo:
   `https://xxx.up.railway.app/stream`
4. Di IMVU: buka room lo → ikon **Media** → nyalain **Radio Streaming** →
   paste URL itu → Save. Semua orang di room nyalain radio di IMVU
   mereka, musik jalan 24/7 selama server nyala.

### Opsi B — VPS (paling stabil buat 24/7)
Sewa VPS murah, install python3 + ffmpeg, upload folder ini, jalankan
dengan `systemd` / `tmux`, pasang domain + HTTPS pakai Caddy/Nginx.
URL stream tetap `https://domain-lo/stream`.

## Avatar bot (akun avatar yang masuk room)

Bot radio di atas itu server + dashboard. Kalau lo mau ada **avatar
DJ yang kelihatan di room**, nyapa orang masuk, dan jawab `!play` di
chat room — itu ada di folder `avatar-bot/` (pakai library open source
`@imvu/bot` + `@imvu/client`, bukan resmi IMVU). Baca
`avatar-bot/AVATAR_SETUP.md` untuk langkah lengkapnya.

Singkatnya: bikin **akun IMVU kedua khusus buat bot** (jangan akun
utama), verifikasi email-nya, dandanin, invite ke room lo, jadiin
moderator, catat Room ID dari ujung URL room (misal `123456-1`), lalu:

```bash
cd avatar-bot
cp .env.example .env   # isi IMVU_USERNAME, IMVU_PASSWORD, IMVU_ROOM_ID
npm install
node avatar-bot.mjs --test   # tes tanpa login IMVU
node avatar-bot.mjs          # masuk room beneran
```

Ingat: avatar cuma urusan chat — musiknya tetap dari radio server
lewat Radio Streaming room. Dua-duanya harus nyala. Dan jangan
pernah kirim password ke chat; password akun bot cuma di file `.env`.

## Tambah lagu lo sendiri

1. Taruh file MP3 ke folder `music/`
2. Tambahin ke `library.json`:
   ```json
   {"title": "Judul Lagu", "artist": "Nama Artis", "genre": "pop", "file": "NamaFile.mp3"}
   ```
3. Restart server (`Ctrl+C`, lalu `./start.sh` lagi)

Genre dipakai buat `!radio pop`, `!radio dangdut`, dll. — Auto DJ cuma
muter genre itu sampai lo ketik `!radio off`.

> ⚠️ Pakai lagu yang lo punya haknya / bebas lisensi. Jangan upload lagu
> bajakan ke server publik.

## Perintah bot (di chat room IMVU / simulator)

```
!play <judul>     request lagu, masuk antrean
!add <judul>      sama kayak !play
!play 2           request lagu nomor 2 di library
!skip             skip lagu yang lagi jalan (vote/owner di IMVU asli)
!stop             berhenti + kosongkan antrean
!queue            liat antrean
!np               lagu yang lagi diputar
!library          liat semua lagu
!radio pop        Auto DJ cuma muter genre pop
!radio off        matiin mode radio genre
!like             suka lagu ini
!help             semua perintah
```

## Yang belum bisa (jujur)

- **IMVU tidak punya API resmi buat bot.** Jadi bot ini tidak bisa
  "login ke IMVU" sendiri. Yang sudah jadi: server radio + otak perintah.
  Buat perintah `!play` beneran dibaca dari chat room IMVU, butuh akun
  bot IMVU + automasi yang baca chat room itu dan nerusin ke
  `POST /api/chat` di server ini. Itu konektor terpisah — kalau lo punya
  akun bot-nya, bilang ke gue, gue bantu sambungin.
- **Tanpa server yang nyala 24/7, musik mati.** Itu berlaku buat semua
  bot radio, termasuk yang berbayar — bedanya mereka yang nyediain
  servernya.
- Kalau lo mau yang tinggal invite tanpa urus server sama sekali,
  pakai layanan jadi: Roombot (musik gratis), VuRadio, Catvu, atau
  DS6Music — tinggal add bot, jadiin moderator, ketik `!play`.

## Ubah setting

Edit `config.json`:
- `bot_name` — nama bot di chat (default: DJ Bro)
- `room_name` — nama room lo
- `prefix` — awalan perintah (default: `!`)
- `port` — port server (default: 8000)
- `bitrate_kbps` — kualitas stream (default: 128)

## Troubleshooting

- `ffmpeg: command not found` → install ffmpeg dulu
  (`sudo apt install ffmpeg` di Ubuntu/Debian).
- Stream putus di IMVU → cek URL-nya dibuka di browser bunyi atau tidak,
  dan pastikan `https://`, bukan `http://`.
- Lagu nggak ketemu pas `!play` → judul di `library.json` harus cocok,
  atau ketik `!library` buat liat judul persisnya.
