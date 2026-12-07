# Folder music/

Taruh file MP3 di sini. Nama file harus cocok dengan `library.json`.

**Catatan deploy:** file MP3 (biner) tidak ikut ter-upload ke GitHub lewat
konektor, jadi pas server jalan pertama kali di Railway, `server.py`
otomatis men-download 3 lagu demo SoundHelix dari soundhelix.com kalau
file-nya belum ada. Kalau mau ganti lagu, upload MP3 sendiri ke folder
ini (lokal) atau ganti `library.json`.
