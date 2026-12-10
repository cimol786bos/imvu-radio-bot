# 🤖 cilok — Avatar Bot IMVU

Avatar bot = akun avatar **khusus** yang kelihatan di room lo, duduk di
sana, nyapa orang masuk, dan jawab perintah musik di chat room.

## Yang perlu lo tahu dulu (penting)

- **Avatar bot itu akun IMVU beneran.** Bukan fitur bawaan radio. Jadi lo
  butuh **satu akun IMVU kedua** khusus buat bot.
- **Avatar-nya cuma urusan chat.** Musiknya tetap dari radio server
  (`server.py`) lewat Radio Streaming room. Avatar tanpa radio = bot
  ngobrol tapi nggak ada musik. Radio tanpa avatar = musik jalan tapi
  nggak ada yang jawab request. **Dua-duanya harus nyala.**
- **Library yang dipakai bukan resmi IMVU**: `@imvu/bot` + `@imvu/client`
  (dhkatz/imvu.js, MIT, open source, github.com/dhkatz/imvu.js).
  IMVU tidak menyediakan API bot resmi, jadi library ini pakai API web
  IMVU yang ada. Risikonya: IMVU bisa mengubah API-nya kapan saja dan
  bot berhenti jalan, atau akun bot kena batasan. **Makanya pakai akun
  khusus, jangan akun utama lo.**

## Langkah 1 — Bikin akun bot

1. Daftar akun IMVU baru (email berbeda) — ini akun **cilok**.
2. Verifikasi email akun itu (biar bisa balas chat/IM).
3. Dandanin avatarnya di IMVU (baju, nama) — ini yang dilihat orang di room.
4. Dari akun **utama** lo, add akun bot sebagai teman.

> ⚠️ Jangan pernah kirim password akun utama lo ke siapa pun, termasuk
> ke aku. Password akun bot cuma ditulis di file `.env` di komputer/
> server lo sendiri, tidak di chat.

## Langkah 2 — Siapkan room

1. Cari **Room ID** lo: buka room lo di browser, lihat URL-nya.
   Contoh: `https://www.imvu.com/rooms/room-123456-1/` → Room ID-nya `123456-1`.
2. Invite akun bot ke room lo.
3. Jadikan akun bot **Moderator** room (biar bisa nyalain radio dan
   perintah `!stop` jalan). Kalau room lo AP (Access Pass), akun bot
   juga harus punya Access Pass, kalau tidak dia ditolak di pintu.

## Langkah 3 — Jalankan di laptop (buat ngetes)

```bash
cd avatar-bot
cp .env.example .env
# isi .env: IMVU_USERNAME, IMVU_PASSWORD, IMVU_ROOM_ID, RADIO_URL
npm install
node avatar-bot.mjs --test   # tes tanpa login IMVU, pura-pura kirim chat
node avatar-bot.mjs          # masuk room beneran
```

Pastikan radio server juga jalan di terminal lain:
```bash
cd .. && python3 server.py
```

Kalau berhasil, di log muncul `✅ Login berhasil` dan
`✅ Avatar bot masuk 1 room: <nama room>`, dan di IMVU room lo
kelihatan avatar cilok masuk dan nyapa.

## Langkah 4 — Biar nyala 24/7 (deploy)

Avatar bot dan radio server harus jalan bareng di server yang sama:

- **Satu VPS:** jalankan dua proses — `python3 server.py` dan
  `node avatar-bot/avatar-bot.mjs` (pakai `tmux` / `systemd` / `pm2`).
  `RADIO_URL` di `.env` tetap `http://localhost:8000`.
- **Railway (dua service dari repo yang sama):**
  - Service 1 (radio): start command `python3 server.py`
  - Service 2 (avatar): start command `node avatar-bot/avatar-bot.mjs`,
    dengan env `RADIO_URL=https://<domain-service-1>` dan
    `IMVU_USERNAME` / `IMVU_PASSWORD` / `IMVU_ROOM_ID` diisi di
    Variables Railway (jangan tulis di repo).

## Perintah yang dijawab avatar di room

Semua diteruskan ke radio server, balasannya sama kayak di dashboard:

```
!play <judul>   request lagu        !queue   liat antrean
!add <judul>    sama kayak !play    !np      lagu yang lagi jalan
!skip           skip lagu           !library liat semua lagu
!next           next lagu library   !radio <genre> / !radio off
!stop           berhenti (moderator)!help    semua perintah
!like           suka lagu ini
```

Plus: avatar otomatis nyapa orang yang masuk room, dan bisa diajak
ngobrol bebas (asisten AI) — lihat bagian "Ngobrol bebas (AI)" di bawah.

## Merintah avatar (duduk, ganti outfit, pindah room) — cuma buat yang diizinin

Yang boleh merintah bot diatur di variable **`BOT_ADMINS`** (username
ATAU cid IMVU, pisah koma — contoh: `iCil,temanlo`). Default-nya `iCil`.
Perintah musik di atas tetap bisa dipakai semua orang; yang di bawah
ini cuma jalan buat yang ada di daftar. Orang lain yang coba bakal
dibisikin: "Maaf bos, perintah itu cuma buat yang diizinin."

```
!duduk            duduk di kursi kosong di room
!berdiri          berdiri lagi
!outfit           liat daftar outfit akun bot
!outfit <nama>    ganti ke outfit itu (nama atau nomor dari daftar)
!tendang <nama>   tendang orang dari room (nama atau cid; bot harus jadi moderator room)
!admin            liat siapa saja yang boleh merintah bot
!room <id/link>   pindah bot ke room lain (id room atau link room-nya)
!gas <id/link>    gas 10 menit ke room lain pakai XTC, lalu pulang
                  sendiri ke CIMOL GOBLOG pakai SANTAI
!pulang           balik bot ke room CIMOL GOBLOG
```

Atau pakai bahasa natural (tanpa `!`, cukup sebut bot-nya):

```
cilok gas room 297943180-227
cilok gas room <link room>
cilok masuk room 297943180-227
cilok masuk room <link room>
cilok pulang
```

**Gas (kunjungan 10 menit):** `cilok gas room <id>` / `!gas <id>`
bot pindah ke room target pakai outfit XTC, lalu setelah 10 menit
pulang sendiri ke CIMOL GOBLOG pakai outfit SANTAI. Timer-nya batal
kalau sebelum 10 menit ada perintah pindah/pulang manual, atau ada
perintah gas baru. Kalau bot restart (deploy) selama kunjungan,
timer-nya hilang dan bot tetap di room target sampai disuruh pulang.
Musik di room target tetap butuh owner room itu paste URL stream ke
setting Media → Radio Streaming room-nya, sama kayak `!room`.

Duduk, berdiri, dan outfit juga bisa tanpa `!` — cukup ketik aja
(admin saja; orang lain yang ketik bakal diabaikan diam-diam):

```
duduk             duduk di kursi kosong di room
duduk dong        sama aja, boleh pakai "dong"
berdiri           berdiri lagi
outfit            liat daftar outfit akun bot
outfit <nama>     ganti ke outfit itu (nama atau nomor dari daftar)
ganti outfit <nama>
santai / xtc      ketik langsung nama outfitnya aja, langsung ganti
                  (nama outfit harus ada di daftar; cuma admin)
cilok tendang <nama>   tendang orang dari room (nama atau cid)
cilok tendang <cid>    tendang pakai cid IMVU orang itu
```

Catatan:
- **Ganti outfit** pakai outfit yang sudah disimpan di akun bot
  (iDenis). Simpan dulu outfit-nya lewat aplikasi IMVU, baru bot bisa
  memakainya. `outfit` menampilkan daftarnya.
- **Outfit default bot adalah XTC** (dicari berdasarkan nama, bukan
  nomor — urutan daftar outfit di server bisa berubah). Bot pakai XTC
  setiap masuk room: pas start, pindah/pulang, dan kalau balik lagi
  habis ke-drop tanpa ada outfit lain yang dipilih.
- **Kenapa bot keluar-masuk room pas ganti outfit:** perintah
  `*putOnOutfit` cuma pesan antar-client — user PC langsung lihat
  ganti, tapi user Android/iPhone tidak (HP baca tampilan avatar dari
  server pas join). Makanya bot juga update look akunnya di server,
  lalu keluar-masuk room supaya HP baca tampilan baru. Bot bakal
  kelihatan hilang sebentar lalu balik lagi pakai outfit yang dipilih.
  Kalau bot lagi duduk pas ganti outfit, dia bakal duduk lagi di kursi
  yang sama setelah masuk lagi.
- **Outfit pas masuk room (pindah/gas/pulang/start):** look akun bot
  diset ke outfit tujuan DULU sebelum masuk, supaya record di room
  tujuan langsung kebawa outfit itu dan HP langsung lihat — misal gas
  ke room orang langsung kelihatan pakai XTC. Sesudah masuk, record-nya
  dicek lagi; kalau masih outfit lama, bot keluar-masuk sekali biar
  record barunya benar.
- **Duduk/berdiri di HP:** perintah duduk juga dikirim sebagai pesan
  antar-client, jadi bot juga update data kursinya di server supaya HP
  ikut lihat. Kalau di HP tetap tidak kelihatan, cek log Railway —
  baris `🪑` menunjukkan apakah server menerima kursinya.
- **Duduk**: bot ambil daftar furnitur room dari relasi furniture di
  scene room, hitung kursinya dari stance di file aset tiap furnitur,
  lalu duduk di kursi kosong pertama. Kalau di room lo tidak ada kursi
  yang bisa diduduki bot, dia bakal bilang begitu — cek log Railway
  (baris `🪑 Furnitur di room...`) buat lihat furnitur yang ketemu.
- **Tendang**: bot cuma bisa nendang kalau akun iDenis jadi moderator
  (atau owner) di room itu — itu aturan IMVU, bukan dari bot. Di room
  CIMOL GOBLOG moderatornya sekarang cuma iCil; minta owner (moels)
  jadiin iDenis moderator dulu lewat setting room, baru perintah
  `cilok tendang <nama>` bisa jalan. Bot tidak bisa nendang dirinya
  sendiri atau sesama admin. Kalau nama yang diketik mirip beberapa
  orang, bot bakal minta nama lengkapnya.
- **Pindah room** (`!room` / `cilok gas room ...` / `cilok masuk room ...`): bot masuk ke room
  tujuan dulu, kalau berhasil baru keluar dari room lama. Bot pindah
  dengan outfit yang sedang dipakai (tidak ganti outfit). Bisa juga
  lewat DM/whisper ke bot, jadi admin bisa manggil bot dari mana saja.
  Syaratnya: room tujuan harus bisa dimasuki akun iDenis (public, atau
  iDenis sudah di-invite kalau private). Musik di room baru cuma bunyi
  kalau owner room itu paste URL stream ke setting Media → Radio
  Streaming room-nya. `!pulang` / `cilok pulang` balik ke room rumah
  (default room pertama di `IMVU_ROOM_ID`; bisa diubah lewat variable
  `HOME_ROOM_ID`).
- **Di room orang lain bot diam saja**: tidak menyapa orang yang masuk
  dan tidak mengumumkan kedatangan — cuma nunggu perintah admin
  (musik, duduk, pulang, dll.). Sapaan "Welcome bos..." cuma jalan
  di room rumah (CIMOL GOBLOG).
- Nambah orang ke daftar: ubah `BOT_ADMINS` di Variables Railway
  (service imvu-avatar-bot) lalu deploy ulang service itu.

## Ngobrol bebas (AI) — biar bot bisa diajak interaksi

Bot membalas kalau diajak ngobrol:

- **Dibisik (whisper)** ke bot, atau **DM** langsung ke akun bot
- Menyebut **"cilok"** di chat room, misal: `halo cilok`, `cilok, lagu apa yang hits?`
- **"bro" + kata musik**, misal: `bro putarkan dangdut koplo dong`

**Bot balas pakai bahasa yang sama dengan yang dipakai orang itu:**
diajak ngomong Bahasa Sunda, bot jawab pakai Bahasa Sunda (`sampurasun cilok, kumaha damang?`);
Bahasa Jawa, jawab pakai Bahasa Jawa (`sugeng cilok, pripun kabare?`); Bahasa Indonesia atau
Inggris juga bisa. Ini jalan di jawaban AI (Gemini) maupun jawaban bawaan.

Tanpa kunci API, bot jawab pakai **jawaban bawaan** (sederhana tapi
nyambung: nyapa balik, ngarahin ke `!play`, `!help`, dll).

**Biar jawabannya beneran AI (pintar, nyambung, bebas topik):**

1. Buka https://aistudio.google.com (login akun Google lo) →
   **Get API key** → **Create API key** → salin kuncinya. **Gratis.**
2. Di Railway → service **imvu-avatar-bot** → **Variables** →
   tambah variable baru: nama `GEMINI_API_KEY`, nilai kunci tadi →
   **Deploy ulang** service avatar-bot (biar variable kebaca).
3. Selesai. Bot langsung jawab pakai Gemini (model default
   `gemini-3.5-flash-lite`; ganti lewat variable `GEMINI_MODEL` kalau mau).

> ⚠️ Kunci API itu rahasia kayak password — jangan kirim di chat,
> jangan taruh di repo. Cuma di Variables Railway / file `.env` lokal.

## Kalau bot nggak masuk room

- `❌ Isi dulu .env` → `.env` belum diisi / salah nama file.
- Login gagal → username/password akun bot salah, atau akun belum
  verifikasi email, atau IMVU minta captcha — login sekali manual
  di imvu.com dulu, baru coba lagi.
- `Gagal masuk <room id>` → Room ID salah (cek ujung URL room),
  room penuh, atau akun bot belum di-invite / belum jadi teman.
- Bot masuk tapi nggak jawab → `RADIO_URL` salah / radio server
  belum jalan. Cek `node avatar-bot.mjs --test` dulu.
- Bot tiba-tiba keluar → IMVU mutus koneksi; bot ini otomatis
  coba masuk lagi (rejoin). Kalau di-boot dari room, dia diam
  di luar sampai lo invite lagi.

## File-file

```
avatar-bot/
  avatar-bot.mjs   # bot-nya (login, join room, teruskan perintah)
  package.json     # dependensi @imvu/bot + @imvu/client
  .env.example     # contoh isi .env (salin jadi .env, lalu isi)
  AVATAR_SETUP.md  # file ini
```
