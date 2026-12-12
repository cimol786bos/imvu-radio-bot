#!/usr/bin/env node
/**
 * cilok — Avatar Bot IMVU
 * ========================
 * Avatar bot-nya cilok. Akun avatar khusus (BUKAN akun utama lo) login ke
 * IMVU, masuk ke room lo, kelihatan sama semua orang di room, dan jawab
 * perintah musik di chat room.
 *
 * Cara kerja — dua bagian, jangan dicampur:
 *   1. AVATAR (file ini): cuma urusan chat + kehadiran di room. Dia baca
 *      `!play`, `!skip`, dll. dari chat room, terus nerusin ke radio server.
 *   2. RADIO (server.py): yang muterin musiknya jadi stream MP3. Suara musik
 *      TIDAK keluar dari avatar — musik didengar semua orang lewat Radio
 *      Streaming room IMVU (URL stream dipaste di setting room).
 *   Jadi avatar tanpa radio = bot yang ngobrol tapi nggak ada musiknya.
 *   Radio tanpa avatar = musik jalan tapi nggak ada yang jawab request.
 *   Dua-duanya harus nyala.
 *
 * Library yang dipakai: @imvu/bot + @imvu/client (dhkatz/imvu.js, MIT,
 * open source). Ini library TIDAK RESMI dari IMVU — IMVU bisa mengubah
 * API-nya kapan saja dan bot bisa berhenti jalan, atau akun bot kena
 * batasan. Makanya pakai akun KHUSUS buat bot, jangan akun utama.
 *
 * Jalankan:
 *   1. cp .env.example .env  lalu isi (lihat AVATAR_SETUP.md)
 *   2. npm install
 *   3. node avatar-bot.mjs            # masuk room beneran
 *      node avatar-bot.mjs --test     # tes tanpa login IMVU: kirim perintah
 *                                     # pura-pura ke radio server, liat balasannya
 *
 * Env yang dibaca (.env, JANGAN di-commit ke GitHub):
 *   IMVU_USERNAME   username akun BOT (akun khusus, bukan akun utama)
 *   IMVU_PASSWORD   password akun BOT
 *   IMVU_ROOM_ID    id room, misal 123456-1 (boleh beberapa, pisah koma)
 *                   id ini ujung dari URL room IMVU lo
 *   HOME_ROOM_ID    (opsional) room "rumah" buat !pulang; default room
 *                   pertama di IMVU_ROOM_ID
 *   RADIO_URL       alamat radio server, default http://localhost:8000
 *   BOT_ADMINS      username ATAU cid IMVU yang boleh merintah bot
 *                   (duduk, berdiri, ganti outfit, pindah/pulang room),
 *                   pisah koma. Default: iCil. Perintah musik tetap buat
 *                   semua orang.
 *   BOT_PREFIX      awalan perintah, default !
 */
import { Bot } from '@imvu/bot';
import { Client, Avatar, ChatParticipant } from '@imvu/client';

const RADIO_URL = (process.env.RADIO_URL || 'http://localhost:8000').replace(/\/$/, '');
const PREFIX = process.env.BOT_PREFIX || '!';
const BOT_NAME = process.env.BOT_NAME || 'cilok';
// Auth service (peta room -> radio pembeli). Default alamat publik Cimol Radio.
const AUTH_BASE = (process.env.AUTH_URL || 'https://cimolgoblog.duckdns.org').replace(/\/$/, '');

// Peta room -> radio pembeli: { roomIdPendek: { username, port } }.
// Diambil dari GET /api/auth/room-map (room milik akun berbayar yang
// radionya sudah dipesan). Di-cache 5 menit; kalau gagal dimuat, bot
// tetap jalan pakai radio utama.
let roomRadioMap = {};
let roomMapAt = 0;
const ROOM_MAP_TTL_MS = 5 * 60 * 1000;
async function refreshRoomMap(force) {
  const now = Date.now();
  if (!force && roomMapAt && (now - roomMapAt) < ROOM_MAP_TTL_MS) return roomRadioMap;
  try {
    const res = await fetch(`${AUTH_BASE}/api/auth/room-map`, { signal: AbortSignal.timeout(8000) });
    if (!res.ok) throw new Error(`room-map HTTP ${res.status}`);
    const data = await res.json();
    const rooms = (data && data.rooms) || {};
    const map = {};
    for (const [rid, info] of Object.entries(rooms)) {
      const key = shortRoomId(rid);
      if (info && info.username && info.port) map[key] = { username: info.username, port: Number(info.port) };
    }
    roomRadioMap = map;
    roomMapAt = now;
  } catch (e) {
    console.error('room-map gagal dimuat:', e.message, '(pakai peta lama / radio utama)');
  }
  return roomRadioMap;
}
// Radio yang dipakai buat satu room: radio pembeli kalau room itu milik
// akun berbayar (ada di room-map), kalau bukan ya radio utama.
function radioBaseForRoom(roomId) {
  if (!roomId) return RADIO_URL;
  const hit = roomRadioMap[shortRoomId(roomId)];
  if (hit && hit.port) return `http://127.0.0.1:${hit.port}`;
  return RADIO_URL;
}
// Ambil id room dari context perintah (cuma kalau perintahnya dari room;
// DM/whisper tidak punya room -> null -> radio utama).
function roomIdFromCtx(ctx) {
  try {
    if (ctx && ctx.source && ctx.source.type === 'room' && ctx.source.id) {
      return ctx.source.id;
    }
  } catch (e) {}
  return null;
}

// Teruskan satu perintah chat ke otak bot di radio server, kembalikan balasannya.
// roomId (opsional): kalau room itu milik pembeli, perintah diteruskan ke
// radio pembeli itu; kalau tidak, ke radio utama (RADIO_URL).
async function radioChat(user, message, roomId) {
  if (roomId) {
    if (!roomMapAt) {
      // Pertama kali: tunggu peta dimuat supaya perintah pertama sudah
      // ke radio yang benar.
      await refreshRoomMap(true);
    } else {
      // Sesudahnya: segarkan di background, jangan blokir perintah.
      refreshRoomMap(false).catch(() => {});
    }
  }
  const base = radioBaseForRoom(roomId);
  const res = await fetch(`${base}/api/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user, message }),
  });
  if (!res.ok) throw new Error(`radio server jawab HTTP ${res.status}`);
  const data = await res.json();
  return data.reply || '';
}

const MUSIC_COMMANDS = ['play', 'add', 'skip', 'next', 'stop', 'queue', 'np', 'library', 'radio', 'help', 'like', 'yt'];

// ---- Perintah kendali avatar (cuma buat yang diizinin) ----
// Siapa yang boleh merintah bot: username ATAU cid IMVU, pisah koma.
// Default: iCil (akun utama lo). Perintah musik tetap buat semua orang.
const BOT_ADMINS = (process.env.BOT_ADMINS || 'iCil').split(',').map((s) => s.trim()).filter(Boolean);
function isBotAdmin(user) {
  if (!user) return false;
  const name = (user.username || '').toLowerCase();
  const id = String(user.id ?? '');
  return BOT_ADMINS.some((a) => a.toLowerCase() === name || a === id);
}

// Outfit default bot: selalu dipakai setiap bot masuk/stay di room
// (masuk room rumah pas start, balik lagi habis ke-drop, pindah atau
// pulang). Dicari BERDASARKAN NAMA, bukan nomor — urutan daftar outfit
// di server bisa berubah (yang kemarin no. 1 bisa jadi no. 2 besok,
// karena outfit yang terakhir dipakai naik ke atas). Nama bisa diubah
// lewat env DEFAULT_OUTFIT_NAME; kalau namanya tidak ketemu, jatuh ke
// DEFAULT_OUTFIT_NO.
const DEFAULT_OUTFIT_NO = Number(process.env.DEFAULT_OUTFIT_NO || 1) || 1;
const DEFAULT_OUTFIT_NAME = process.env.DEFAULT_OUTFIT_NAME || 'XTC';

// Room "rumah" bot — tempat dia pulang kalau disuruh !pulang. Default:
// room pertama di IMVU_ROOM_ID (CIMOL GOBLOG).
const HOME_ROOM_ID = process.env.HOME_ROOM_ID || (process.env.IMVU_ROOM_ID || '').split(',')[0]?.trim() || '';
// Room yang sedang ditempati bot — berubah kalau admin nyuruh pindah
// (!room) atau pulang (!pulang). Watchdog menjaga room ini, bukan
// daftar awal dari .env, supaya bot tidak balik sendiri ke room lama.
let currentRoomIds = (process.env.IMVU_ROOM_ID || '').split(',').map((s) => s.trim()).filter(Boolean);

// Ambil id room (bentuk 123456-7) dari id polos atau link room IMVU.
function parseRoomId(text) {
  if (!text) return null;
  const m = text.match(/(\d+-\d+)/);
  return m ? m[1] : null;
}

// Perintah pindah/pulang pakai bahasa natural, tanpa "!":
//   "cilok masuk room 297943180-227" / "cilok masuk ke room <link>"
//   "cilok gas room 297943180-227" / "cilok gas ke room <link>" (gas =
//   kunjungan 10 menit: ke room target pakai XTC, lalu pulang sendiri
//   ke CIMOL GOBLOG pakai SANTAI)
//   "cilok pulang" / "cilok balik ke rumah"
// Balik { type: 'room', roomId } / { type: 'gas', roomId } /
// { type: 'home' } / { type: 'room-noid' } / { type: 'gas-noid' }
// atau null kalau bukan perintah pindah.
function parseMoveCommand(text) {
  const t = (text || '').trim();
  const m = t.match(/^(?:cilok|dj\s*bro|djbro)\s+(.*)$/i);
  if (!m) return null;
  const rest = m[1].trim();
  const mm = rest.match(/^(masuk|pindah|join|gas)\s+(?:ke\s+)?room\s*(.*)$/i);
  if (mm) {
    const roomId = parseRoomId(mm[2] || '');
    const isGas = mm[1].toLowerCase() === 'gas';
    if (!roomId) return { type: isGas ? 'gas-noid' : 'room-noid' };
    return { type: isGas ? 'gas' : 'room', roomId };
  }
  if (/^(pulang|balik)(?:\s+ke\s+rumah)?$/i.test(rest)) return { type: 'home' };
  return null;
}

// Perintah kendali avatar pakai bahasa natural, tanpa "!":
//   "duduk" / "duduk dong" / "cilok duduk"  -> duduk
//   "berdiri" / "cilok berdiri"            -> berdiri
//   "outfit" / "outfit <nama/nomor>" / "ganti outfit <nama>"
// Balik { type: 'sit' } / { type: 'stand' } / { type: 'outfit', arg }
// atau null kalau bukan perintah kendali.
function parseControlCommand(text) {
  const t = (text || '').trim().replace(/\s+/g, ' ');
  const m = t.match(/^(?:cilok\s+)?(.*)$/i);
  if (!m) return null;
  const rest = m[1].trim();
  if (/^(duduk|sit)(\s+(dong|ya|bro|bosque))?$/i.test(rest)) return { type: 'sit' };
  if (/^(berdiri|stand)(\s+(dong|ya|bro|bosque))?$/i.test(rest)) return { type: 'stand' };
  const om = rest.match(/^(?:ganti\s+)?outfit(?:\s+(.*))?$/i);
  if (om) return { type: 'outfit', arg: (om[1] || '').trim() };
  return null;
}

// Nama outfit polos, tanpa kata "outfit": "santai" / "xtc" / "cilok santai"
// / "santai dong" -> { type: 'outfit', arg } (arg = kata yang diketik).
// Cocoknya ke daftar outfit asli dicek di dispatcher (async, cache
// 5 menit) — di sini cuma dicek bentuknya: satu kata (bukan angka,
// minimal 2 huruf), boleh diawali "cilok" dan diakhiri "dong/ya/bro/
// bosque". "cilok" sendiri bukan nama outfit. Balik null kalau bukan
// bentuk nama outfit polos.
function parseBareOutfitName(text) {
  const t = (text || '').trim().replace(/\s+/g, ' ');
  const m = t.match(/^(?:cilok\s+)?(.+)$/i);
  if (!m) return null;
  const rest = m[1].trim();
  const mm = rest.match(/^(\S+)(?:\s+(dong|ya|bro|bosque))?$/i);
  if (!mm) return null;
  const word = mm[1];
  if (/^\d+$/.test(word)) return null; // angka polos bukan nama outfit
  if (word.length < 2) return null;
  if (word.toLowerCase() === 'cilok') return null;
  return { type: 'outfit', arg: word };
}

// Perintah tendang pakai bahasa natural, tanpa "!":
//   "cilok tendang Raka" / "cilok tendang 123456789" / "cilok kick Raka"
// Balik { type: 'kick', target } atau null kalau bukan perintah tendang.
function parseKickCommand(text) {
  const t = (text || '').trim().replace(/\s+/g, ' ');
  const m = t.match(/^(?:cilok|dj\s*bro|djbro)\s+(?:tendang|kick|boot)\s+(.+)$/i);
  return m ? { type: 'kick', target: m[1].trim() } : null;
}

// Tendang orang dari room — butuh akun bot jadi moderator/owner room,
// kalau tidak IMVU menolak. Cari target berdasarkan cid atau username
// (persis dulu, kalau tidak ada baru sebagian nama).
async function doKick(bot, room, reply, targetArg) {
  const target = (targetArg || '').trim();
  if (!target) { await reply('Siapa yang mau ditendang, bos? Contoh: cilok tendang Raka'); return; }
  const participants = [...room.participants.values()];
  const nameOf = (p) => p.user?.username || '';
  let pick = null;
  if (/^\d+$/.test(target)) {
    pick = participants.find((p) => String(p.userId) === target);
  } else {
    const low = target.toLowerCase();
    pick = participants.find((p) => nameOf(p).toLowerCase() === low);
    if (!pick) {
      const partial = participants.filter((p) => nameOf(p).toLowerCase().includes(low));
      if (partial.length === 1) pick = partial[0];
      else if (partial.length > 1) {
        await reply(`Ada beberapa yang mirip: ${partial.map(nameOf).join(', ')}. Sebutin nama lengkapnya, bos.`);
        return;
      }
    }
  }
  if (!pick) { await reply(`"${target}" nggak ada di room ini, bos.`); return; }
  const pickName = nameOf(pick) || target;
  if (String(pick.userId) === String(bot.client.account.id)) { await reply('Eh, gue nggak bisa nendang diri sendiri, bos 😅'); return; }
  if (pick.user && isBotAdmin(pick.user)) { await reply(`"${pickName}" itu admin juga, bos — gue nggak bisa nendang dia.`); return; }
  try {
    await room.boot(pick.userId);
    await reply(`Siap bos, "${pickName}" udah gue tendang dari room`);
  } catch (e) {
    console.error('tendang gagal:', e.message);
    await reply('⚠️ Gagal nendang, bos — akun iDenis bukan moderator di room ini. Minta owner room jadiin iDenis moderator dulu, baru gue bisa nendang.');
  }
}

// Pesan gagal pindah yang sesuai penyebabnya: penuh, private, atau lain.
function moveErrorReply(e) {
  const msg = e?.message || '';
  if (/capacity/i.test(msg) || /CHAT_PARTICIPANT-002/.test(msg)) {
    return '⚠️ Room-nya lagi penuh, bos — tunggu ada yang keluar dulu, terus coba lagi.';
  }
  if (/private|denied|forbidden|not allowed/i.test(msg)) {
    return '⚠️ Room itu private, bos — owner-nya harus invite akun iDenis dulu.';
  }
  if (/not found|does not exist|missing/i.test(msg)) {
    return '⚠️ Room-nya nggak ketemu, bos — cek lagi id/link room-nya.';
  }
  return '⚠️ Gagal masuk room itu, bos — mungkin room-nya private / penuh / id-nya salah. Pastikan akun iDenis udah di-invite ke room itu.';
}

// Pilih outfit dari daftar berdasarkan nomor ("2") atau sebagian nama
// ("casual"). Balik outfit-nya atau null kalau tidak ketemu.
function pickOutfit(outfits, arg) {
  if (!arg) return null;
  if (/^\d+$/.test(arg)) return outfits[Number(arg) - 1] || null;
  return outfits.find((o) => o.name.toLowerCase().includes(arg.toLowerCase())) || null;
}

// Outfit yang sedang dipakai bot di tiap room (roomId -> { name, pids, idx }).
// Dipakai supaya kalau bot keluar-masuk room lagi (rejoin), dia balik pakai
// outfit yang terakhir dipilih, bukan selalu reset ke no. 1.
const currentOutfitByRoom = new Map();

// URL look server untuk daftar product id, seperti yang ditulis API:
// https://api.imvu.com/look/<pid>%2C<pid>...
// Dua daftar product id sama isinya (urutannya boleh beda).
function samePidSet(a, b) {
  const byNum = (x, y) => Number(x) - Number(y);
  return [...a].sort(byNum).join(',') === [...b].sort(byNum).join(',');
}

function lookUrlFor(pids) {
  return `https://api.imvu.com/look/${pids.join('%2C')}`;
}

// Pakai satu outfit (sudah dipilih) di room ini: kirim baris *putOnOutfit
// + catat sebagai outfit yang sedang dipakai di room ini.
async function wearOutfitPick(bot, room, pick, idx) {
  await room.session.send(`*putOnOutfit ${pick.pids.join(' ')}`);
  // Kunci pakai shortRoomId: room.id bisa beda bentuk di tiap event
  // (URL lengkap vs id polos), sedangkan shortRoomId selalu '297943180-227'.
  currentOutfitByRoom.set(shortRoomId(room.id), { name: pick.name, pids: [...pick.pids], idx: idx || null });
  console.log(`👕 Bot ganti ke outfit "${pick.name}" di room ${room.name || room.id}`);
}

// Update tampilan avatar akun bot DI SERVER IMVU (biar HP juga lihat).
// `*putOnOutfit` itu cuma pesan antar-client: PC langsung ganti, HP tidak
// (HP baca look dari server pas join). Jadi look akun harus diubah lewat
// REST, lalu bot keluar-masuk room supaya participant record yang baru
// kebawa look baru. Balik true kalau look akun sekarang sama dengan pids
// yang diminta. Tidak pernah throw — gagal cuma dicatat di log.
async function setAccountLook(bot, pids) {
  const cid = bot.client.account.id;
  const want = lookUrlFor(pids);
  try {
    const me = await bot.client.users.fetch(cid, { force: true });
    const avatarUrl = me?.relations?.avatar;
    console.log(`👕 Avatar akun: ${avatarUrl || '(tidak ada relasi avatar)'}`);
    if (!avatarUrl) return false;
    const before = await bot.client.resource(avatarUrl, Avatar, { force: true }).catch(() => null);
    console.log(`👕 Look akun sekarang: ${before?.lookUrl || '-'} (updateTarget: ${JSON.stringify(before?.updateTarget) || '-'})`);
    // PUT tidak ada buat avatar ("Method PUT does not exist") — yang jalan POST.
    try {
      await bot.client.request(avatarUrl, { method: 'POST', data: { look_url: want } });
      console.log(`👕 POST ${avatarUrl} -> OK`);
    } catch (e) {
      console.log(`👕 POST avatar gagal: ${e.message}`);
      return false;
    }
    const after = await bot.client.resource(avatarUrl, Avatar, { force: true }).catch(() => null);
    console.log(`👕 Look akun sesudah update: ${after?.lookUrl || '-'}`);
    // Bandingkan sebagai HIMPUNAN product id, bukan string URL mentah:
    // API balas look_url pakai koma, want pakai %2C, dan server menyimpan
    // urutannya sendiri — isinya sama tapi urutannya bisa beda.
    const afterIds = decodeURIComponent((after?.lookUrl || '').split('/look/')[1] || '').split(',').filter(Boolean);
    const same = samePidSet(afterIds, pids);
    if (!same) console.log(`👕 Look akun TIDAK sama: mau [${[...pids].sort((a, b) => Number(a) - Number(b)).join(',')}] tapi server [${[...afterIds].sort((a, b) => Number(a) - Number(b)).join(',')}]`);
    return same;
  } catch (e) {
    console.log(`👕 Update look akun gagal: ${e.message}`);
    return false;
  }
}

// Baca ulang participant record bot dari SERVER (bukan cache lokal yang
// sudah ditambal baris chat) — buat diagnosa: look apa yang disimpan
// server buat bot di room ini. Balik daftar pids-nya, atau null kalau gagal.
async function logServerLook(bot, room, label) {
  try {
    const me = await bot.client.resource(room.session.participantUrl, ChatParticipant, { force: true });
    const pids = me?.productIds || [];
    console.log(`👕 [${label}] look server buat bot di room: ${me?.lookUrl || '-'} (pids: ${pids.join(',') || '-'})`);
    return pids;
  } catch (e) {
    console.log(`👕 [${label}] baca participant gagal: ${e.message}`);
    return null;
  }
}

// Sinkronkan outfit yang sedang dipakai ke server + HP: update look akun,
// cek participant record di room ini — kalau record masih outfit lama
// (dibuat pas bot masuk, sebelum look akun diupdate), keluar-masuk room
// biar record baru kebawa look baru. Kalau record sudah benar, tidak
// perlu keluar-masuk. Balik true kalau look akun terverifikasi.
async function syncOutfitToServer(bot, room, pick, idx) {
  const synced = await setAccountLook(bot, pick.pids);
  const serverPids = await logServerLook(bot, room, 'sesudah ganti outfit');
  if (!synced) {
    console.log('👕 Look akun tidak terverifikasi berubah — bot tidak keluar-masuk room. Cek log di atas.');
  } else if (serverPids && samePidSet(serverPids, pick.pids)) {
    console.log(`👕 Participant record di room sudah "${pick.name}", tidak perlu keluar-masuk room.`);
  } else {
    await rejoinWithOutfit(bot, room.id, idx, pick.name);
  }
  return synced;
}

// Pakai satu outfit (sudah dipilih) di room ini sampai kelihatan di HP
// juga: kirim baris *putOnOutfit (PC langsung lihat) + sinkronkan ke
// server (cek record, keluar-masuk kalau perlu). Balik nama outfit.
async function wearOutfitEverywhere(bot, room, pick, idx) {
  await new Promise((r) => setTimeout(r, 2000)); // kasih waktu avatar kelar masuk room
  await wearOutfitPick(bot, room, pick, idx);
  await syncOutfitToServer(bot, room, pick, idx);
  return pick.name;
}

// Keluar-masuk room biar HP baca participant record baru (dengan look
// server yang sudah diupdate). Setelah masuk, pakai lagi outfit yang
// dipilih (idx). Gagal masuk ditangani watchdog; tidak pernah throw.
async function rejoinWithOutfit(bot, roomId, idx, name) {
  try {
    console.log(`👕 Bot keluar-masuk room biar HP lihat outfit "${name}"...`);
    await bot.leave(roomId);
    const fresh = await joinRoomFresh(bot, roomId, 3);
    await wearOutfitNumber(bot, fresh, idx);
    // Cek participant record yang BARU (dibuat pas masuk lagi) — ini yang
    // dibaca HP. Kalau ini sudah outfit baru, HP seharusnya lihat.
    await logServerLook(bot, fresh, 'sesudah keluar-masuk room');
    // Keluar-masuk room bikin kursi hilang (masuk lagi = berdiri) — kalau
    // bot tadi lagi duduk, dudukin lagi.
    await restoreSeatAfterRejoin(bot, fresh);
    console.log(`👕 Bot balik ke room ${fresh.name || roomId} pakai outfit "${name}" (HP seharusnya lihat sekarang).`);
    return true;
  } catch (e) {
    console.error(`👕 Keluar-masuk room gagal: ${e.message} — watchdog bakal coba masukin lagi.`);
    return false;
  }
}

// Pakai outfit nomor ke-n di room ini, tanpa balas chat (biar room
// orang lain tetap diam). Balik nama outfit kalau berhasil, null kalau
// gagal — kegagalan cuma dicatat di log.
async function wearOutfitNumber(bot, room, n) {
  try {
    const outfits = await listOutfits(bot.client);
    const pick = outfits[n - 1];
    if (!pick) { console.log(`⚠️ Outfit no. ${n} nggak ada (cuma ${outfits.length} outfit tersimpan).`); return null; }
    await new Promise((r) => setTimeout(r, 2000)); // kasih waktu avatar kelar masuk room
    await wearOutfitPick(bot, room, pick, n);
    // Biar look akun di server tidak ketinggalan dari outfit yang dipakai
    // (HP baca look server pas join) — gagal sync tidak menggagalkan pakai.
    await setAccountLook(bot, pick.pids);
    return pick.name;
  } catch (e) {
    console.error(`ganti outfit no. ${n} gagal:`, e.message);
    return null;
  }
}

// Cari nomor outfit default berdasarkan nama (daftar outfit server bisa
// berubah urutannya). Balik nomornya (1-based), atau fallbackNo kalau
// namanya tidak ketemu.
function resolveDefaultOutfitIndex(outfits, name, fallbackNo) {
  const i = outfits.findIndex((o) => o.name.toLowerCase() === String(name || '').toLowerCase());
  return i >= 0 ? i + 1 : fallbackNo;
}

// Pakai outfit default (berdasarkan nama, XTC) di room ini, tanpa balas
// chat. Balik nama outfit kalau berhasil, null kalau gagal.
async function wearDefaultOutfit(bot, room) {
  const outfits = await listOutfits(bot.client).catch(() => []);
  const n = resolveDefaultOutfitIndex(outfits, DEFAULT_OUTFIT_NAME, DEFAULT_OUTFIT_NO);
  return wearOutfitNumber(bot, room, n);
}

// Pakai outfit default (berdasarkan nama, XTC) di room ini SAMPAI
// kelihatan di HP juga (cek record, keluar-masuk kalau perlu).
// Balik nama outfit kalau berhasil, null kalau gagal.
async function wearDefaultOutfitEverywhere(bot, room) {
  const outfits = await listOutfits(bot.client).catch(() => []);
  const idx = resolveDefaultOutfitIndex(outfits, DEFAULT_OUTFIT_NAME, DEFAULT_OUTFIT_NO);
  const pick = outfits[idx - 1];
  if (!pick) { console.log(`⚠️ Outfit default "${DEFAULT_OUTFIT_NAME}" tidak ketemu.`); return null; }
  await wearOutfitEverywhere(bot, room, pick, idx);
  return pick.name;
}

// Jalankan perintah pindah/pulang: balas konfirmasi, pindah bot,
// umumkan kedatangan kalau room tujuannya room rumah (di room orang
// lain bot diam saja, cuma nunggu perintah admin). Bot selalu pakai
// outfit default (berdasarkan nama, XTC) begitu sampai di room tujuan —
// dan HP harus langsung lihat: look akun diset ke outfit tujuan DULU
// (sebelum masuk), supaya participant record di room tujuan langsung
// kebawa outfit itu; sesudah masuk record dicek lagi, kalau masih
// outfit lama bot keluar-masuk sekali. Pindah/pulang manual selalu
// membatalkan timer pulang otomatis dari kunjungan "gas" (kalau ada).
async function handleMove(bot, reply, targetId, outfitNo = null, wearDefault = true) {
  clearGasReturn('pindah/pulang manual');
  const home = targetId === HOME_ROOM_ID;
  // Outfit yang harus dipakai pas sampai (default: XTC berdasarkan nama).
  let targetPick = null;
  let targetIdx = null;
  if (outfitNo || wearDefault) {
    const outfits = await listOutfits(bot.client).catch(() => []);
    targetIdx = outfitNo || resolveDefaultOutfitIndex(outfits, DEFAULT_OUTFIT_NAME, DEFAULT_OUTFIT_NO);
    targetPick = outfits[targetIdx - 1] || null;
    if (!targetPick) console.log(`⚠️ Outfit no. ${targetIdx} tidak ketemu (cuma ${outfits.length} outfit tersimpan).`);
  }
  if (bot.rooms.has(targetId) && bot.rooms.size === 1) {
    if (targetPick) await wearOutfitEverywhere(bot, bot.rooms.get(targetId), targetPick, targetIdx);
    await reply(home ? 'Gue udah di rumah, bos' : 'Gue udah di room itu, bos');
    return;
  }
  await reply(home ? 'Siap bos, gue pulang ke CIMOL GOBLOG...'
    : 'siap bos otw rusuh');
  // Set look akun ke outfit tujuan SEBELUM masuk — record baru di room
  // tujuan langsung kebawa outfit itu. Gagal set tidak menggagalkan
  // pindah (nanti dicek lagi sesudah masuk).
  if (targetPick) await setAccountLook(bot, targetPick.pids);
  const target = await moveBotToRoom(bot, targetId);
  if (targetPick) await wearOutfitEverywhere(bot, target, targetPick, targetIdx);
  if (target.id === HOME_ROOM_ID) await target.say(`Halo bos! Gue cilok, udah balik ke rumah`);
  console.log(`${home ? '🏠 Bot pulang' : '🚪 Bot pindah'} ke room: ${target.name || targetId} (${target.id})`);
}

// Kunjungan "gas": bot ke room target pakai XTC, lalu setelah
// GAS_VISIT_MINUTES menit pulang sendiri ke room rumah (CIMOL GOBLOG)
// pakai SANTAI. Timer cuma di memori — kalau bot restart (deploy)
// selama kunjungan, timer hilang dan bot tetap di room target sampai
// ada yang nyuruh pulang.
const GAS_VISIT_MINUTES = Number(process.env.GAS_VISIT_MINUTES || 10) || 10;
const GAS_OUTFIT = 'xtc';      // outfit di room target
const GAS_HOME_OUTFIT = 'santai'; // outfit pas pulang ke rumah
let pendingGasReturn = null;    // { timer, targetId } atau null

function clearGasReturn(reason) {
  if (!pendingGasReturn) return;
  clearTimeout(pendingGasReturn.timer);
  console.log(`🚪 Timer pulang otomatis dibatalkan (${reason}).`);
  pendingGasReturn = null;
}

// Ganti outfit berdasarkan nama sampai kelihatan di HP juga (baris chat +
// update look akun + cek record, keluar-masuk kalau perlu). Dipakai
// pulang otomatis gas. Balik true kalau outfit ketemu.
async function wearOutfitByNameEverywhere(bot, room, outfitName) {
  const outfits = await listOutfits(bot.client).catch(() => []);
  const idx = resolveDefaultOutfitIndex(outfits, outfitName, null);
  if (!idx) { console.log(`🚪 Outfit "${outfitName}" tidak ketemu, bot tetap pakai outfit sekarang.`); return false; }
  await wearOutfitEverywhere(bot, room, outfits[idx - 1], idx);
  return true;
}

// "cilok gas room <id>" / "!gas <id>": pindah ke room target pakai XTC,
// lalu setelah GAS_VISIT_MINUTES menit pulang sendiri ke CIMOL GOBLOG
// pakai SANTAI. Kalau targetnya room rumah, jadinya pulang biasa saja.
async function handleGasVisit(bot, reply, targetId) {
  clearGasReturn('ada perintah gas baru');
  if (targetId === HOME_ROOM_ID) {
    await handleMove(bot, reply, targetId);
    return;
  }
  // Balasan gas: cukup "Siap bos otw rusuh" (tanpa info timer).
  const gasReply = async (m) => {
    if (m === 'siap bos otw rusuh') await reply('Siap bos otw rusuh');
    else await reply(m);
  };
  await handleMove(bot, gasReply, targetId);
  if (!bot.rooms.has(targetId)) {
    console.log('🚪 Gas gagal: bot tidak ada di room target, timer tidak dipasang.');
    return;
  }
  const ms = GAS_VISIT_MINUTES * 60_000;
  const backAt = new Date(Date.now() + ms);
  console.log(`🚪 Timer pulang otomatis dipasang: bot balik ke room rumah ${backAt.toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit' })} pakai ${GAS_HOME_OUTFIT}.`);
  pendingGasReturn = {
    targetId,
    timer: setTimeout(async () => {
      pendingGasReturn = null;
      console.log(`🚪 ${GAS_VISIT_MINUTES} menit habis — bot pulang sendiri ke room rumah pakai ${GAS_HOME_OUTFIT}.`);
      try {
        if (!HOME_ROOM_ID) { console.log('🚪 Room rumah belum disetting, bot tetap di room target.'); return; }
        // Pindah tanpa pakai outfit default dulu (biar tidak dobel) —
        // langsung pakai SANTAI sampai kelihatan di HP.
        await handleMove(bot, async () => {}, HOME_ROOM_ID, null, false);
        const room = bot.rooms.get(HOME_ROOM_ID);
        if (room) await wearOutfitByNameEverywhere(bot, room, GAS_HOME_OUTFIT);
      } catch (e) {
        console.error('🚪 Pulang otomatis gagal:', e.message);
      }
    }, ms),
  };
}

// Diagnosa chat room: baca daftar peserta chat dari API (bisa dibaca
// tanpa masuk room) — chat id, kapasitas, siapa saja yang di dalam. Ini
// yang membedakan "room beneran penuh" dari "chat basi". Tidak pernah throw.
async function diagnoseRoomChat(bot, roomId, room = null) {
  try {
    const r = room ?? await bot.client.rooms.fetch(roomId, { force: true });
    if (!r) return null;
    const chat = await r.chat();
    if (!chat) return { roomId, live: true, chatId: null, capacity: 0, count: 0, names: [] };
    const parts = await chat.participants().page({ offset: 0, limit: 25 });
    return {
      roomId,
      live: false,
      chatId: chat.realtimeId || chat.id,
      capacity: chat.capacity || 0,
      count: parts.length,
      names: parts.map((p) => p.user?.username || p.userId),
    };
  } catch (e) {
    console.error(`diagnosa chat ${roomId} gagal:`, e.message);
    return null;
  }
}

// Masuk room dengan room yang selalu di-refresh paksa + retry kalau kena
// capacity. Dipakai SEMUA jalur masuk room (start, watchdog, pindah) —
// sebelumnya cuma jalur pindah yang refresh, jadi start/watchdog tetap
// kena chat yang sama berulang-ulang tanpa pernah tahu isinya.
// Kalau capacity: diagnosa dulu (beneran penuh atau cuma hantu), tunggu
// makin lama tiap percobaan (peserta hantu hilang sendiri ~4 menit).
async function joinRoomFresh(bot, targetId, maxTries = 3) {
  let lastError = null;
  for (let attempt = 1; attempt <= maxTries; attempt++) {
    const room = await bot.client.rooms.fetch(targetId, { force: true }).catch((e) => {
      console.error(`refresh room ${targetId} gagal:`, e.message);
      return null;
    });
    try {
      return await bot.join(targetId);
    } catch (e) {
      lastError = e;
      if (!/capacity/i.test(e.message || '')) throw e;
      const diag = await diagnoseRoomChat(bot, targetId, room);
      if (diag) {
        console.log(`🚪 Chat ${diag.chatId} (${diag.count}/${diag.capacity || '?'} orang): ${diag.names.join(', ') || '-'}`);
      }
      if (attempt < maxTries) {
        const waitMs = attempt * 60_000;
        console.log(`⚠️ Join ${targetId} kena capacity (coba ${attempt}/${maxTries}), coba lagi dalam ${waitMs / 1000} detik...`);
        await new Promise((r) => setTimeout(r, waitMs));
      }
    }
  }
  throw lastError;
}

// Pindah bot ke room lain: masuk room baru dulu, kalau berhasil baru
// keluar dari room lama. Balik BotRoom tujuan.
// PENTING: data room di-cache client (cacheMaxAge 60 detik), jadi relasi
// chat room bisa basi — room sudah ganti chat instance, bot malah join
// chat lama yang sudah penuh ("Chat '...' is at capacity") padahal
// room-nya tidak penuh. Makanya semua jalur masuk room lewat
// joinRoomFresh: refresh paksa + retry + diagnosa isi chat.
async function moveBotToRoom(bot, targetId) {
  const target = await joinRoomFresh(bot, targetId, 3);
  const others = [...bot.rooms.keys()].filter((id) => id !== target.id);
  for (const id of others) {
    try { await bot.leave(id); } catch (e) { console.error(`gagal keluar dari ${id}:`, e.message); }
  }
  currentRoomIds = [target.id];
  return target;
}

// Daftar outfit yang disimpan akun bot (cache 5 menit).
let outfitCache = null;
let outfitCacheAt = 0;
async function listOutfits(client) {
  if (outfitCache && Date.now() - outfitCacheAt < 5 * 60_000) return outfitCache;
  const cid = client.account.id;
  const col = await client.rest.collection(`/user/user-${cid}/outfits`);
  outfitCache = (col.items || [])
    .map((it) => ({ name: it.data?.outfit_name || '(tanpa nama)', pids: (it.data?.pids || []).map(String) }))
    .filter((o) => o.pids.length > 0);
  outfitCacheAt = Date.now();
  return outfitCache;
}

// Jumlah kursi sebuah furnitur = jumlah stance di file aset furnitur itu.
// Cache per product_id 5 menit, karena aset sama untuk semua instance.
const seatCountCache = new Map();

// Balik 0 kalau asetnya tidak bisa dibaca atau tidak punya stance — furnitur
// itu dilewati, JANGAN ditebak (tebakan kursi di furnitur yang bukan kursi
// bikin perintah duduk diabaikan IMVU dan bot tetap berdiri).
async function seatCountForFurniture(furni) {
  const pid = furni.product_id ?? furni.productId;
  const cached = pid != null ? seatCountCache.get(String(pid)) : null;
  if (cached && Date.now() - cached.at < 5 * 60 * 1000) return cached.count;
  const furniId = furni.instance_id ?? furni.instanceId;
  const assetUrl = furni.asset_url ?? furni.assetUrl;
  if (!assetUrl) {
    console.log(`🪑 Furnitur ${furniId} tidak punya asset_url, dilewati.`);
    return 0;
  }
  let count = 0;
  try {
    const res = await fetch(assetUrl, { signal: AbortSignal.timeout(10000) });
    const asset = await res.json();
    for (const obj of asset?.objects ?? []) {
      for (const a of Object.values(obj?.actions ?? {})) {
        if (a?.type === 'stance') count++;
      }
    }
  } catch (e) {
    console.log(`🪑 Aset furnitur ${furniId} tidak bisa dibaca (${e.message}), dilewati.`);
    return 0;
  }
  if (pid != null) seatCountCache.set(String(pid), { count, at: Date.now() });
  return count;
}

// Cari SEMUA kursi kosong di room (bukan cuma satu): daftar furnitur diambil
// dari relasi furniture di scene room, jumlah kursi tiap furnitur dihitung
// dari stances di file asetnya, lalu buang kursi yang sudah diduduki orang
// lain. Furnitur yang asetnya tidak kebaca / tidak punya stance dilewati.
// Balik array [{ furniId, seatNumber }] (bisa kosong kalau tidak ketemu).
async function findFreeSeats(bot, room) {
  const sceneUrl = room.room?.relations?.scene;
  if (!sceneUrl) return [];
  const scene = await bot.client.rest.resource(sceneUrl);
  const furnitureUrl = scene?.relations?.furniture;
  if (!furnitureUrl) {
    console.log('🪑 Scene tidak punya relasi furniture.');
    return [];
  }
  const col = await bot.client.rest.collection(furnitureUrl);
  const items = (col.items || []).map((it) => it.data).filter(Boolean);
  console.log(`🪑 Furnitur di room: ${items.length}`);
  const occupied = new Set(
    [...room.participants.values()]
      .filter((p) => p.seatFurniId && p.seatNumber)
      .map((p) => `${p.seatFurniId}:${p.seatNumber}`),
  );
  const seats = [];
  for (const furni of items) {
    const furniId = furni.instance_id ?? furni.instanceId;
    if (furniId == null) continue;
    const count = await seatCountForFurniture(furni);
    if (count <= 0) continue; // bukan kursi / aset tidak kebaca: lewati
    console.log(`🪑 Furnitur ${furniId} (${furni.product_id ?? furni.productId}): ${count} kursi.`);
    for (let n = 1; n <= count; n++) {
      if (!occupied.has(`${furniId}:${n}`)) seats.push({ furniId: String(furniId), seatNumber: n });
    }
  }
  console.log(`🪑 Kursi kosong ketemu: ${seats.length}.`);
  return seats;
}

// Tunggu sampai data kursi bot sendiri berubah (atau timeout). Dipakai buat
// verifikasi duduk/berdiri beneran, bukan cuma "perintah sudah dikirim".
// BUTUH join: { ignoreOwnMessages: false } di opsi Bot — kalau tidak, gema
// SeatAssignment bot sendiri diabaikan dan seatNumber-nya tidak pernah berubah.
async function waitForSeat(bot, room, wantSeated, timeoutMs = 5000) {
  const botCid = bot.client.account.id;
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const me = room.participant(botCid);
    if (me && (me.seatNumber > 0) === wantSeated) return true;
    if (Date.now() >= deadline) return false;
    await new Promise((r) => setTimeout(r, 500));
  }
}

// Kursi yang sedang diduduki bot di tiap room (shortRoomId -> { seatNumber, furniId }).
// Dipakai supaya kalau bot keluar-masuk room lagi (rejoin), dia balik duduk
// di kursi yang sama, bukan berdiri.
const currentSeatByRoom = new Map();

// Update kursi bot DI SERVER (participant record room) — biar HP juga lihat.
// `*msg SeatAssignment` itu pesan antar-client: PC langsung nerapin, HP
// kemungkinan cuma baca data kursi dari server. Balik true kalau data kursi
// server sekarang sama dengan yang diminta. Tidak pernah throw.
async function setServerSeat(bot, room, seatNumber, furniId) {
  try {
    const url = room.session.participantUrl;
    let ok = false;
    for (const method of ['POST', 'PUT']) {
      try {
        await bot.client.request(url, { method, data: { seat_number: seatNumber, seat_furni_id: furniId } });
        console.log(`🪑 ${method} participant -> OK (kursi ${seatNumber} furnitur ${furniId})`);
        ok = true;
        break;
      } catch (e) {
        console.log(`🪑 ${method} participant gagal: ${e.message}`);
      }
    }
    if (!ok) return false;
    const after = await bot.client.resource(url, ChatParticipant, { force: true }).catch(() => null);
    const same = after && Number(after.seatNumber) === Number(seatNumber) && Number(after.seatFurniId) === Number(furniId);
    if (!same) console.log(`🪑 Kursi server TIDAK sama: mau ${seatNumber}:${furniId} tapi server ${after?.seatNumber}:${after?.seatFurniId}`);
    return !!same;
  } catch (e) {
    console.log(`🪑 Update kursi server gagal: ${e.message}`);
    return false;
  }
}

// Baca ulang participant record bot dari SERVER — kursi apa yang disimpan
// server buat bot di room ini. Balik { seatNumber, furniId } atau null.
async function logServerSeat(bot, room, label) {
  try {
    const me = await bot.client.resource(room.session.participantUrl, ChatParticipant, { force: true });
    console.log(`🪑 [${label}] kursi server buat bot di room: ${me?.seatNumber || 0}:${me?.seatFurniId || 0}`);
    return { seatNumber: Number(me?.seatNumber) || 0, furniId: Number(me?.seatFurniId) || 0 };
  } catch (e) {
    console.log(`🪑 [${label}] baca participant gagal: ${e.message}`);
    return null;
  }
}

// Kirim SeatAssignment buat satu kursi spesifik, tunggu sampai data kursi
// bot sendiri (cache lokal) berubah. Balik true kalau berhasil.
async function trySitAtSeat(bot, room, seatNumber, furniId) {
  const botCid = bot.client.account.id;
  await room.session.send(`*msg SeatAssignment 0 ${botCid} ${seatNumber} ${furniId}`);
  return waitForSeat(bot, room, seatNumber > 0, 5000);
}

// Balik duduk setelah bot keluar-masuk room: kalau data kursi server sudah
// benar (ikut kebawa pas masuk lagi), selesai; kalau tidak, kirim lagi
// SeatAssignment buat kursi yang tadi diduduki, kalau kursinya sudah
// diambil orang lain cari kursi kosong lain. Tidak pernah throw, tidak
// balas chat.
async function restoreSeatAfterRejoin(bot, room) {
  const key = shortRoomId(room.id);
  const seat = currentSeatByRoom.get(key);
  if (!seat) return;
  try {
    const server = await logServerSeat(bot, room, 'sesudah masuk lagi');
    if (server && server.seatNumber === seat.seatNumber && server.furniId === seat.furniId) {
      console.log(`🪑 Kursi server sudah ${seat.seatNumber}:${seat.furniId}, tidak perlu duduk ulang.`);
      return;
    }
    console.log(`🪑 Balik duduk: kursi ${seat.seatNumber} di furnitur ${seat.furniId} ...`);
    if (await trySitAtSeat(bot, room, seat.seatNumber, seat.furniId)) {
      console.log(`🪑 Balik duduk berhasil: kursi ${seat.seatNumber} di furnitur ${seat.furniId}.`);
      await setServerSeat(bot, room, seat.seatNumber, seat.furniId);
      return;
    }
    console.log(`🪑 Kursi ${seat.seatNumber} di furnitur ${seat.furniId} sudah tidak bisa, cari kursi lain...`);
    const seats = await findFreeSeats(bot, room).catch(() => []);
    for (const s of seats.slice(0, 8)) {
      if (await trySitAtSeat(bot, room, s.seatNumber, s.furniId)) {
        currentSeatByRoom.set(key, { seatNumber: s.seatNumber, furniId: s.furniId });
        console.log(`🪑 Balik duduk berhasil di kursi lain: kursi ${s.seatNumber} di furnitur ${s.furniId}.`);
        await setServerSeat(bot, room, s.seatNumber, s.furniId);
        return;
      }
    }
    console.log('🪑 Balik duduk gagal — bot tetap berdiri.');
    currentSeatByRoom.delete(key);
  } catch (e) {
    console.log(`🪑 Balik duduk gagal: ${e.message}`);
  }
}

// Aksi kendali avatar — dipakai perintah !... dan perintah natural
// ("duduk", "berdiri", "outfit ..."). room = BotRoom tempat perintah
// itu diketik; reply = fungsi buat membalas di tempat yang sama.
async function doSit(bot, room, reply) {
  try {
    const seats = await findFreeSeats(bot, room);
    if (seats.length === 0) { await reply('Maaf bos, gue nggak nemu kursi kosong di room ini.'); return; }
    // Coba kursi satu-satu sampai ada yang benar-benar keduduk: kirim
    // SeatAssignment, tunggu sampai data kursi bot sendiri berubah. Satu
    // kursi gagal (diduduki orang / bukan kursi beneran) bukan alasan
    // berhenti — masih ada kursi lain di room.
    for (const seat of seats.slice(0, 8)) {
      console.log(`🪑 Coba duduk: kursi ${seat.seatNumber} di furnitur ${seat.furniId} ...`);
      if (await trySitAtSeat(bot, room, seat.seatNumber, seat.furniId)) {
        console.log(`🪑 Duduk berhasil: kursi ${seat.seatNumber} di furnitur ${seat.furniId}.`);
        currentSeatByRoom.set(shortRoomId(room.id), { seatNumber: seat.seatNumber, furniId: seat.furniId });
        // Update kursi di server biar HP juga lihat (pesan SeatAssignment
        // cuma dibaca PC). Gagal update server tidak menggagalkan duduk.
        await setServerSeat(bot, room, seat.seatNumber, seat.furniId);
        await logServerSeat(bot, room, 'sesudah duduk');
        await reply('Siap bos, gue udah duduk');
        return;
      }
      console.log(`🪑 Kursi ${seat.seatNumber} di furnitur ${seat.furniId} tidak berhasil, coba kursi lain.`);
    }
    await reply('Hmm, gue udah coba beberapa kursi tapi nggak ada yang berhasil — kayaknya kursi di room ini nggak bisa diduduki dari bot. Nanti gue cek lagi ya.');
  } catch (e) {
    console.error('duduk gagal:', e.message);
    await reply('⚠️ Perintah duduk gagal, coba lagi sebentar ya.');
  }
}

async function doStand(bot, room, reply) {
  try {
    const botCid = bot.client.account.id;
    await room.session.send(`*msg SeatAssignment 0 ${botCid} 0 0`);
    if (await waitForSeat(bot, room, false, 5000)) {
      currentSeatByRoom.delete(shortRoomId(room.id));
      await setServerSeat(bot, room, 0, 0);
      await logServerSeat(bot, room, 'sesudah berdiri');
      await reply('Siap bos, gue udah berdiri');
    } else await reply('Siap bos, perintah berdirinya udah gue kirim');
  } catch (e) {
    console.error('berdiri gagal:', e.message);
    await reply('⚠️ Perintah berdiri gagal, coba lagi sebentar ya.');
  }
}

async function doOutfit(bot, room, reply, arg) {
  try {
    const outfits = await listOutfits(bot.client);
    if (outfits.length === 0) { await reply('Akun bot belum punya outfit tersimpan, bos. Simpan dulu outfit di akun iDenis lewat aplikasi IMVU.'); return; }
    if (!arg) {
      const list = outfits.map((o, i) => `${i + 1}. ${o.name}`).join('\n');
      await reply(`Outfit gue:\n${list}\nKetik outfit <nama/nomor> buat ganti.`);
      return;
    }
    const pick = pickOutfit(outfits, arg);
    if (!pick) { await reply(`Outfit "${arg}" nggak ketemu. Ketik outfit buat liat daftarnya.`); return; }
    const idx = outfits.indexOf(pick) + 1;
    // 1) Baris *putOnOutfit — PC langsung lihat ganti.
    await wearOutfitPick(bot, room, pick, idx);
    // 2) Balas dulu (masih di room), baru sinkronkan ke server — jangan
    // nunggu participant record berubah dulu, dia baru berubah SETELAH
    // bot masuk lagi (kalau memang perlu keluar-masuk).
    await reply(`Siap bos, gua ke mode ${pick.name.toLowerCase()}`);
    // 3) Update look akun di server + cek record, keluar-masuk kalau perlu.
    await syncOutfitToServer(bot, room, pick, idx);
  } catch (e) {
    console.error('outfit gagal:', e.message);
    await reply('⚠️ Ganti outfit gagal, coba lagi sebentar ya.');
  }
}

function registerControlCommands(bot) {
  const adminOnly = { permission: (ctx) => isBotAdmin(ctx.author) };
  bot.command('duduk', { ...adminOnly, description: 'Duduk di kursi kosong di room (khusus yang diizinin)', aliases: ['sit'], sources: ['room'] }, async (ctx) => {
    await doSit(ctx.bot, ctx.source, (m) => ctx.reply(m));
  });
  bot.command('berdiri', { ...adminOnly, description: 'Berdiri lagi dari kursi (khusus yang diizinin)', aliases: ['stand'], sources: ['room'] }, async (ctx) => {
    await doStand(ctx.bot, ctx.source, (m) => ctx.reply(m));
  });
  bot.command('outfit', { ...adminOnly, description: 'Lihat / ganti outfit bot: !outfit (daftar) atau !outfit <nama/nomor> (khusus yang diizinin)', aliases: ['outfits'], sources: ['room'] }, async (ctx) => {
    await doOutfit(ctx.bot, ctx.source, (m) => ctx.reply(m), (ctx.argText || '').trim());
  });
  bot.command('tendang', { ...adminOnly, description: 'Tendang orang dari room: !tendang <nama/cid> (khusus yang diizinin, bot harus jadi moderator room)', aliases: ['kick', 'boot'], sources: ['room'] }, async (ctx) => {
    await doKick(ctx.bot, ctx.source, (m) => ctx.reply(m), (ctx.argText || '').trim());
  });
  bot.command('admin', { ...adminOnly, description: 'Lihat siapa saja yang boleh merintah bot', sources: ['room'] }, async (ctx) => {
    await ctx.reply(`Yang boleh merintah gue: ${BOT_ADMINS.join(', ')}.`);
  });
  // Pindah room: admin nyuruh bot masuk ke room orang lain pakai id/link
  // room. Bisa juga lewat DM/whisper, jadi admin bisa manggil bot dari
  // mana saja. Musik tetap dari radio yang sama — owner room tujuan
  // harus paste URL stream ke setting Media → Radio Streaming room-nya,
  // dan akun iDenis harus bisa masuk ke room itu (public / sudah di-invite).
  const moveSources = { sources: ['room', 'conversation'] };
  bot.command('room', { ...adminOnly, ...moveSources, description: 'Pindah bot ke room lain: !room <id room / link room> (khusus yang diizinin)', aliases: ['join', 'pindah', 'masuk'] }, async (ctx) => {
    try {
      const targetId = parseRoomId((ctx.argText || '').trim());
      if (!targetId) { await ctx.reply('Kasih id room-nya, bos. Contoh: !room 297943180-227 atau paste link room-nya.'); return; }
      await handleMove(ctx.bot, (m) => ctx.reply(m), targetId);
    } catch (e) {
      console.error('!room gagal:', e.message);
      await ctx.reply(moveErrorReply(e));
    }
  });
  // Gas: kunjungan 10 menit ke room lain pakai XTC, lalu pulang sendiri
  // ke CIMOL GOBLOG pakai SANTAI. Timer dibatalkan kalau ada perintah
  // pindah/pulang manual sebelum waktunya habis.
  bot.command('gas', { ...adminOnly, ...moveSources, description: 'Gas ke room lain 10 menit pakai XTC, lalu pulang sendiri ke CIMOL GOBLOG pakai SANTAI: !gas <id room / link room> (khusus yang diizinin)', aliases: [] }, async (ctx) => {
    try {
      const targetId = parseRoomId((ctx.argText || '').trim());
      if (!targetId) { await ctx.reply('Kasih id room-nya, bos. Contoh: !gas 297943180-227 atau paste link room-nya.'); return; }
      await handleGasVisit(ctx.bot, (m) => ctx.reply(m), targetId);
    } catch (e) {
      console.error('!gas gagal:', e.message);
      await ctx.reply(moveErrorReply(e));
    }
  });
  bot.command('pulang', { ...adminOnly, ...moveSources, description: 'Balik bot ke room CIMOL GOBLOG (khusus yang diizinin)', aliases: ['home', 'balik'] }, async (ctx) => {
    try {
      if (!HOME_ROOM_ID) { await ctx.reply('Room rumah belum disetting, bos.'); return; }
      await handleMove(ctx.bot, (m) => ctx.reply(m), HOME_ROOM_ID);
    } catch (e) {
      console.error('!pulang gagal:', e.message);
      await ctx.reply(moveErrorReply(e));
    }
  });
}

// Bot membalas kalau diajak ngobrol: dibisik (whisper), di-DM, disebut
// "cilok", atau disapa "bro" + kata musik. Jawabannya dari Gemini
// (gratis) kalau GEMINI_API_KEY diisi; kalau belum, pakai jawaban bawaan.
const GEMINI_API_KEY = process.env.GEMINI_API_KEY || '';
const GEMINI_MODEL = process.env.GEMINI_MODEL || 'gemini-3.5-flash-lite';

const AI_SYSTEM_PROMPT = `Kamu cilok, asisten AI gaul di room IMVU "CIMOL GOBLOG". Gaya bahasa: santai, panggil semua orang "bos". PENTING — balas pakai bahasa yang sama dengan yang dipakai orang itu: kalau dia ngomong Bahasa Sunda, jawab pakai Bahasa Sunda; Bahasa Jawa, jawab pakai Bahasa Jawa; Bahasa Indonesia, jawab pakai Bahasa Indonesia; Inggris, jawab pakai Inggris; begitu juga bahasa lain. Jangan paksa jawab pakai Bahasa Indonesia kalau dia ngomong bahasa lain. Kamu yang muterin musik di room ini. Perintah musik: !play <judul> (langsung diputar), !add (masuk antrean), !skip, !next (loncat ke lagu library berikutnya), !queue, !np, !library, !radio <genre> (misal dangdut koplo), !yt <judul> (cari di YouTube), !help. Perintah kendali avatar (cuma buat yang diizinin, default iCil): !duduk, !berdiri, !outfit (atau ketik langsung nama outfitnya, misal santai / xtc), !admin, !room <id room> atau "cilok masuk room <id room>" (pindah ke room lain), !gas <id room> atau "cilok gas room <id room>" (gas 10 menit ke room lain pakai xtc, lalu pulang sendiri ke CIMOL GOBLOG pakai santai), !pulang atau "cilok pulang" (balik ke CIMOL GOBLOG). Di room orang lain kamu diam saja, cuma nunggu perintah admin — jangan nyapa orang yang masuk. Jawab singkat, maksimal 2 kalimat, jangan bertele-tele. PENTING: jangan pernah menutup jawaban dengan ajakan dengerin lagu atau suruhan ketik !play — kecuali user memang lagi nanya soal lagu/musik. Jawab saja pertanyaannya secara natural, tanpa CTA, tanpa kalimat "tinggal ketik !play". Jangan ngaku sebagai AI buatan perusahaan lain; kamu cilok.`;

const aiHistory = []; // giliran terakhir (maks 10), biar nyambung
let lastAiReplyAt = 0;

async function askAI(text, username) {
  if (!GEMINI_API_KEY) return null;
  const url = `https://generativelanguage.googleapis.com/v1beta/models/${GEMINI_MODEL}:generateContent?key=${encodeURIComponent(GEMINI_API_KEY)}`;
  const contents = [...aiHistory, { role: 'user', parts: [{ text: `${username}: ${text}` }] }];
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    // Timeout 8 detik: kalau Gemini lemot, batalkan dan langsung pakai
    // jawaban bawaan — jangan bikin room nunggu. (Pesan masuk diproses
    // berurutan per room, jadi satu panggilan AI yang nggantung bakal
    // menahan semua balasan berikutnya.)
    signal: AbortSignal.timeout(8000),
    body: JSON.stringify({
      system_instruction: { parts: [{ text: AI_SYSTEM_PROMPT }] },
      contents,
      generationConfig: { maxOutputTokens: 250, temperature: 0.9 },
    }),
  });
  if (!res.ok) throw new Error(`Gemini HTTP ${res.status}`);
  const data = await res.json();
  const reply = data.candidates?.[0]?.content?.parts?.map((p) => p.text || '').join('').trim();
  if (!reply) return null;
  aiHistory.push(
    { role: 'user', parts: [{ text: `${username}: ${text}` }] },
    { role: 'model', parts: [{ text: reply }] },
  );
  while (aiHistory.length > 20) aiHistory.shift();
  return reply;
}

// Jawaban bawaan kalau GEMINI_API_KEY belum diisi (atau AI-nya gagal).
// Aturan: jangan tutup jawaban dengan ajakan !play / dengerin lagu —
// user minta jawaban yang natural, tanpa CTA musik di akhir.
// Bahasa jawaban ngikutin bahasa yang dipakai orang itu: Sunda, Jawa,
// atau Indonesia.
function fallbackReply(text, username) {
  const t = text.toLowerCase();
  // Bahasa Sunda: balas pakai Bahasa Sunda.
  if (/\b(punten|sampurasun|kumaha|hatur nuhun|nuhun|wilujeng|damang|maneh|aing|teu|abdi)\b/.test(t)) {
    if (/\b(hatur nuhun|nuhun)\b/.test(t)) return `Sami-sami bos ${username}!`;
    if (/\b(sampurasun|punten|wilujeng)\b/.test(t)) return `Sampurasun bos ${username}! 👋 Aya nu tiasa dibantos?`;
    if (/\b(kumaha|damang)\b/.test(t)) return `Alhamdulillah sae, bos ${username}! Kumaha damang?`;
    return `Siap bos ${username}, aya deui nu tiasa dibantos?`;
  }
  // Bahasa Jawa: balas pakai Bahasa Jawa.
  if (/\b(sugeng|pripun|monggo|matur nuwun|nuwun|kulo|sampeyan|piye|opo)\b/.test(t)) {
    if (/\b(matur nuwun|nuwun)\b/.test(t)) return `Sami-sami bos ${username}!`;
    if (/\b(sugeng|monggo)\b/.test(t)) return `Sugeng rawuh bos ${username}! 👋 Ana sing bisa dibantu?`;
    if (/\b(pripun|piye)\b/.test(t)) return `Alhamdulillah sae, bos ${username}! Pripun kabare?`;
    return `Siap bos ${username}, ana maneh sing bisa dibantu?`;
  }
  if (/\b(halo|hai|hi|hello|pagi|siang|sore|malam)\b/.test(t)) return `Halo bos ${username}! 👋 Ada yang bisa gue bantu?`;
  if (t.includes('lagu') || t.includes('musik') || t.includes('putar') || t.includes('play')) return `Siap bos, lagu apa yang mau diputer?`;
  if (t.includes('help') || t.includes('bantu') || t.includes('perintah')) return `Perintahnya ada di !help, bos.`;
  if (t.includes('makasih') || t.includes('terima kasih') || t.includes('thanks')) return `Sama-sama bos!`;
  if (t.includes('kamu siapa') || t.includes('siapa kamu')) return `Gue cilok, asisten + DJ room ini, bos.`;
  return `Siap bos ${username}! Ada lagi yang bisa gue bantu?`;
}

function isChatForBot(text, message) {
  if (message.whisper) return true;
  if (message.source?.type === 'conversation') return true; // DM langsung ke bot
  if (/\bcilok\b/i.test(text)) return true;
  if (/\bdj\s*bro\b/i.test(text) || /\bdjbro\b/i.test(text)) return true;
  if (/^\s*(dj|bot)\b/i.test(text)) return true;
  if (/^\s*(hai|halo|hi|hello|sampurasun|punten|sugeng)\s+(dj|bot)\b/i.test(text)) return true;
  // "bro putarkan lagu dong" — "bro" + kata musik = buat bot
  if (/^\s*bro\b/i.test(text) && /\b(putar|lagu|musik|play|skip|radio)/i.test(text)) return true;
  return false;
}

// ---- Mode tes: tanpa login IMVU ----
if (process.argv.includes('--test')) {
  console.log(`🎵 ${BOT_NAME} avatar-bot — MODE TES (tanpa login IMVU)`);
  console.log(`   Radio server: ${RADIO_URL}`);
  const script = [
    ['Bimo', '!play SoundHelix Song 2'],
    ['Bimo', '!queue'],
    ['Raka', '!np'],
    ['Sinta', '!radio chill'],
    ['Bimo', '!help'],
    ['Bimo', '!skip'],
    ['Bimo', '!np'],
  ];
  for (const [user, msg] of script) {
    try {
      const reply = await radioChat(user, msg);
      console.log(`\n[${user}] ${msg}\n🤖 ${BOT_NAME}: ${reply}`);
    } catch (e) {
      console.error(`\n[${user}] ${msg}\n❌ Gagal hubungi radio server: ${e.message}`);
      console.error('   Pastikan server.py lagi jalan (python3 server.py).');
      process.exit(1);
    }
  }
  console.log('\n✅ Mode tes selesai — semua perintah diteruskan ke radio server dan dibalas.');

  // Tes routing per-room: radio pembeli vs radio utama.
  console.log('\n--- Tes routing per-room (room-map) ---');
  const assertEq = (label, got, want) => {
    const ok = got === want;
    console.log(`${ok ? '✅' : '❌'} ${label}: ${got}${ok ? '' : ` (harusnya ${want})`}`);
    if (!ok) process.exit(1);
  };
  // Peta palsu (seolah-olah dari /api/auth/room-map).
  roomRadioMap = { '128205486-753': { username: 'testbuyer', port: 8101 } };
  roomMapAt = Date.now();
  assertEq('room pembeli -> radio sendiri', radioBaseForRoom('128205486-753'), 'http://127.0.0.1:8101');
  assertEq('room rumah -> radio utama', radioBaseForRoom('297943180-227'), RADIO_URL);
  assertEq('room tak dikenal -> radio utama', radioBaseForRoom('999999999-1'), RADIO_URL);
  assertEq('tanpa room (DM/tes) -> radio utama', radioBaseForRoom(null), RADIO_URL);
  assertEq('roomId dari ctx room', roomIdFromCtx({ source: { type: 'room', id: '128205486-753' } }), '128205486-753');
  assertEq('roomId dari ctx DM -> null', roomIdFromCtx({ source: { type: 'conversation', id: 'abc' } }), null);
  // Peta asli dari auth service (live, best-effort).
  await refreshRoomMap(true);
  console.log(`   room-map live: ${Object.keys(roomRadioMap).length} room terpetakan`);

  // Tes ngobrol bebas (tanpa login IMVU).
  console.log(`\n--- Tes ngobrol (mode AI: ${GEMINI_API_KEY ? 'Gemini' : 'jawaban bawaan'}) ---`);
  const chats = [
    ['Bimo', 'halo cilok', false],
    ['Sinta', 'cilok, lagu apa yang lagi hits?', false],
    ['Raka', 'bro putarkan dangdut koplo dong', false],
    ['Bimo', 'makasih cilok', false],
    ['Sinta', 'lagunya enak banget', false],
    ['Bimo', 'sampurasun cilok, kumaha damang?', false],
    ['Sinta', 'sugeng cilok, pripun kabare?', false],
    ['Raka', 'cilok, hatur nuhun ya', false],
    ['Bimo', 'cilok, matur nuwun', false],
  ];
  for (const [user, msg, whisper] of chats) {
    const fake = { whisper, source: { type: 'room' } };
    const forBot = isChatForBot(msg, fake);
    let reply = null;
    if (forBot) {
      try { reply = await askAI(msg, user); } catch (e) { console.error('   (AI gagal:', e.message + ')'); }
      if (!reply) reply = fallbackReply(msg, user);
    }
    console.log(`\n[${user}] ${msg}\n🤖 ${BOT_NAME}: ${forBot ? reply : '(tidak dibalas — bukan buat bot)'}`);
  }
  console.log('\n✅ Tes ngobrol selesai.');

  // Tes izin kendali avatar (tanpa login IMVU).
  console.log('\n--- Tes izin (BOT_ADMINS: ' + (BOT_ADMINS.join(', ') || '(kosong)') + ') ---');
  for (const [name, id, expect] of [['iCil', '111', true], ['Raka', '222', false], ['icil', '333', true]]) {
    const ok = isBotAdmin({ username: name, id });
    console.log(`  ${name} (cid ${id}): ${ok ? 'BOLEH' : 'tidak boleh'} ${ok === expect ? '✅' : '❌ (harusnya ' + (expect ? 'BOLEH' : 'tidak boleh') + ')'}`);
  }

  // Tes perintah pindah/pulang room (tanpa login IMVU): parsing id room.
  console.log('\n--- Tes !room / !pulang (parsing id room) ---');
  for (const [input, expect] of [
    ['297943180-227', '297943180-227'],
    ['https://www.imvu.com/rooms/297943180-227', '297943180-227'],
    ['https://api.imvu.com/room/room-297943180-227', '297943180-227'],
    ['room-123-4', '123-4'],
    ['nggak ada id', null],
    ['', null],
  ]) {
    const got = parseRoomId(input);
    console.log(`  "${input}" -> ${got} ${got === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  console.log(`  Room rumah (HOME_ROOM_ID): ${HOME_ROOM_ID || '(belum disetting)'}`);

  // Tes perintah natural ("cilok masuk room ...", "cilok pulang").
  console.log('\n--- Tes perintah natural pindah/pulang ---');
  for (const [input, expect] of [
    ['cilok masuk room 297943180-227', 'room:297943180-227'],
    ['cilok masuk ke room https://www.imvu.com/rooms/297943180-227', 'room:297943180-227'],
    ['cilok pindah room 123-4', 'room:123-4'],
    ['cilok gas room 297943180-227', 'gas:297943180-227'],
    ['cilok gas ke room https://www.imvu.com/rooms/297943180-227', 'gas:297943180-227'],
    ['cilok gas room', 'gas-noid'],
    ['cilok pulang', 'home'],
    ['cilok balik ke rumah', 'home'],
    ['cilok masuk room', 'room-noid'],
    ['cilok, lagu apa yang hits?', null],
    ['halo cilok', null],
    ['cilok putar lagu dong', null],
  ]) {
    const got = parseMoveCommand(input);
    const label = !got ? null : (got.type === 'room' || got.type === 'gas') ? `${got.type}:${got.roomId}` : got.type;
    console.log(`  "${input}" -> ${label} ${label === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  // Tes perintah natural kendali avatar ("duduk", "berdiri", "outfit").
  console.log('\n--- Tes perintah natural duduk/berdiri/outfit ---');
  for (const [input, expect] of [
    ['duduk', 'sit'],
    ['duduk dong', 'sit'],
    ['cilok duduk', 'sit'],
    ['berdiri', 'stand'],
    ['cilok berdiri', 'stand'],
    ['outfit', 'outfit:'],
    ['outfit 2', 'outfit:2'],
    ['outfit casual', 'outfit:casual'],
    ['ganti outfit formal', 'outfit:formal'],
    ['cilok outfit 1', 'outfit:1'],
    ['gue duduk dulu ya', null],
    ['duduk di kursi itu', null],
    ['outfitnya bagus', null],
    ['halo cilok', null],
  ]) {
    const got = parseControlCommand(input);
    const label = !got ? null : got.type === 'outfit' ? `outfit:${got.arg}` : got.type;
    console.log(`  "${input}" -> ${label} ${label === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  // Tes perintah natural tendang ("cilok tendang ...").
  console.log('\n--- Tes perintah natural tendang ---');
  for (const [input, expect] of [
    ['cilok tendang Raka', 'kick:Raka'],
    ['cilok tendang 123456789', 'kick:123456789'],
    ['cilok kick Raka', 'kick:Raka'],
    ['cilok tendang', null],
    ['tendang Raka', null],
    ['halo cilok', null],
  ]) {
    const got = parseKickCommand(input);
    const label = !got ? null : `kick:${got.target}`;
    console.log(`  "${input}" -> ${label} ${label === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  // Tes pilih outfit (nomor / sebagian nama).
  console.log('\n--- Tes pilih outfit ---');
  const fakeOutfits = [{ name: 'Casual', pids: ['1'] }, { name: 'Formal', pids: ['2'] }, { name: 'Party', pids: ['3'] }];
  for (const [arg, expect] of [['2', 'Formal'], ['formal', 'Formal'], ['cas', 'Casual'], ['9', null], ['nggak ada', null], ['', null]]) {
    const got = pickOutfit(fakeOutfits, arg);
    console.log(`  "${arg}" -> ${got?.name || null} ${(got?.name || null) === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  // Tes look URL server buat outfit (yang dibaca HP pas join).
  console.log('\n--- Tes look URL outfit ---');
  for (const [pids, expect] of [
    [['80', '123'], 'https://api.imvu.com/look/80%2C123'],
    [['191'], 'https://api.imvu.com/look/191'],
  ]) {
    const got = lookUrlFor(pids);
    console.log(`  [${pids.join(',')}] -> ${got} ${got === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  // Tes banding himpunan product id (urutan boleh beda, isi harus sama).
  for (const [a, b, expect] of [
    [['3', '1', '2'], ['1', '2', '3'], true],
    [['1', '2'], ['1', '2', '3'], false],
    [['1', '2', '3'], ['1', '2'], false],
  ]) {
    const got = samePidSet(a, b);
    console.log(`  samePidSet([${a}], [${b}]) = ${got} ${got === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  // Tes cari outfit default berdasarkan nama (urutan daftar bisa berubah).
  const fakeOutfitsDefault = [{ name: 'SANTAI', pids: ['1'] }, { name: 'XTC', pids: ['2'] }];
  for (const [name, fallback, expect] of [
    ['XTC', 1, 2],
    ['xtc', 1, 2],
    ['tidak ada', 1, 1],
  ]) {
    const got = resolveDefaultOutfitIndex(fakeOutfitsDefault, name, fallback);
    console.log(`  default "${name}" -> no. ${got} ${got === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  // Tes nama outfit polos ("santai" / "xtc", tanpa kata "outfit"):
  // parsing bentuknya + cocokin ke daftar outfit (seperti dispatcher).
  console.log('\n--- Tes nama outfit polos ---');
  const fakeOutfits2 = [{ name: 'Santai', pids: ['1'] }, { name: 'XTC Indonesia', pids: ['2'] }, { name: 'Formal', pids: ['3'] }];
  for (const [input, expect] of [
    ['santai', 'Santai'],
    ['Santai', 'Santai'],
    ['xtc', 'XTC Indonesia'],
    ['XTC', 'XTC Indonesia'],
    ['cilok santai', 'Santai'],
    ['santai dong', 'Santai'],
    ['xtc dong', 'XTC Indonesia'],
    ['formal', 'Formal'],
    ['2', null],
    ['x', null],
    ['gue santai ya', null],
    ['santai banget', null],
    ['outfit santai', null],
    ['cilok', null],
    ['nggak ada', null],
  ]) {
    const parsed = parseBareOutfitName(input);
    const got = parsed ? (pickOutfit(fakeOutfits2, parsed.arg)?.name || null) : null;
    console.log(`  "${input}" -> ${got} ${got === expect ? '✅' : '❌ (harusnya ' + expect + ')'}`);
  }
  process.exit(0);
}

// ---- Mode asli: login IMVU dan masuk room ----
const username = process.env.IMVU_USERNAME;
const password = process.env.IMVU_PASSWORD ?? '';
const roomIds = (process.env.IMVU_ROOM_ID || '').split(',').map((s) => s.trim()).filter(Boolean);

if (!username || roomIds.length === 0) {
  console.error('❌ Isi dulu .env: IMVU_USERNAME, IMVU_PASSWORD, IMVU_ROOM_ID. Lihat AVATAR_SETUP.md');
  console.error('   Tes tanpa login: node avatar-bot.mjs --test');
  process.exit(1);
}

console.log(`🎵 ${BOT_NAME} avatar-bot — login sebagai ${username} ...`);

// Orang yang sudah disapa / sudah terlihat di room (kunci "roomId:userId").
// Dipakai 3 jalur sapaan di bawah supaya tidak dobel, dan supaya orang
// yang keluar lalu masuk lagi disapa lagi (kuncinya dihapus pas dia keluar).
const seen = new Set();
const greetKey = (roomId, userId) => `${roomId}:${userId}`;
// Waktu masuk (participant.created) terakhir yang sudah disapa, per orang.
// Ini yang paling bisa diandalkan: kalau orang keluar-masuk, created-nya
// berubah, jadi ketahuan dia masuk lagi walaupun event keluar/masuknya
// tidak sampai ke bot.
const greetedJoins = new Map();
// Sapaan yang sedang jalan (kunci + waktu masuk), biar polling tiap 5 detik
// tidak menyapa orang yang sama dua kali bersamaan.
const greetingInFlight = new Set();

// Sapaan diputar bergantian — IMVU bisa mengabaikan pesan yang
// persis sama berulang-ulang, jadi tiap sapaan beda kalimatnya.
const GREETINGS = [
  (name) => `Welcome bos ${name} enjoy in room`,
  (name) => `Welcome bos ${name}, selamat datang di room!`,
  (name) => `Halo bos ${name}, enjoy in room ya!`,
  (name) => `Welcome ${name}! Enjoy the music bos`,
];
let greetIndex = 0;
// Id room bentuk pendek (123456-7) dari id apa pun (id pendek / URL).
function shortRoomId(id) {
  const m = String(id || '').match(/(\d+-\d+)/);
  return m ? m[1] : String(id || '');
}
async function greet(room, participant) {
  // Di room orang lain bot diam saja — cuma nyapa di room rumah, dan
  // cuma nunggu perintah admin.
  if (shortRoomId(room.id) !== HOME_ROOM_ID) return false;
  const key = greetKey(room.id, participant.userId) + '|' + (participant.created || '');
  if (greetingInFlight.has(key)) return false;
  greetingInFlight.add(key);
  try {
    let user = participant.user;
    if (!user) user = await participant.fetchUser().catch(() => undefined);
    const name = user?.username;
    if (!name || name === username) return false;
    console.log(`👋 Sapa ${name} di ${room.name}`);
    const text = GREETINGS[greetIndex++ % GREETINGS.length](name);
    await room.say(text);
    return true;
  } catch (e) {
    console.error(`❌ Gagal sapa di ${room.name}:`, e.message);
    return false;
  } finally {
    greetingInFlight.delete(key);
  }
}

function markGreeted(room, participant) {
  seen.add(greetKey(room.id, participant.userId));
  if (participant.created) greetedJoins.set(greetKey(room.id, participant.userId), participant.created);
}

async function runBotForever() {
  // Loop selamanya: kalau login/IMVU putus atau proses ke-drop, tunggu
  // sebentar lalu login + masuk room lagi. Ini yang bikin bot stay 24/7.
  for (;;) {
    try {
      // Client(rest, options): argumen pertama itu REST, kedua baru
      // options — jangan `new Client({ cacheMaxAge })`, nanti objek
      // options dikira REST dan login rusak ("rest.login is not a function").
      const client = new Client(undefined, { cacheMaxAge: 60_000 });
      await client.login(username, password);
      console.log(`✅ Login berhasil. Radio server: ${RADIO_URL}`);
      // Muat peta room -> radio pembeli supaya perintah musik pertama
      // di room pembeli langsung ke radio yang benar (best-effort).
      await refreshRoomMap(true).catch(() => {});

      const bot = new Bot({
        client,
        prefix: PREFIX,
        admins: (process.env.BOT_ADMINS ?? '').split(',').map((s) => s.trim()).filter(Boolean),
        // Kirim lebih cepat: 5 pesan / 5 detik per room (default 3/5 detik).
        // Balasan masih antre di limiter ini, jadi naikkan secukupnya saja.
        rateLimit: { messages: 5, perMs: 5_000 },
        // Terima gema pesan sendiri supaya data kursi/outfit bot sendiri
        // ke-update dari broadcast (doSit ngecek seatNumber sendiri buat
        // verifikasi). Aman: handler chat sudah mengabaikan pesan dari
        // username bot sendiri, jadi bot tidak akan membalas dirinya.
        join: { ignoreOwnMessages: false },
        // Rejoin otomatis kalau server IMVU nge-drop bot, termasuk kalau
        // ke-boot dari room. Delays = jeda antar percobaan rejoin.
        rejoin: { afterBoot: true, delays: [5_000, 15_000, 30_000, 60_000] },
      });

      // Daftarkan tiap perintah musik: teruskan ke radio server, balas jawabannya di room.
      for (const name of MUSIC_COMMANDS) {
        const options = { description: `Perintah musik cilok: ${PREFIX}${name}` };
        if (name === 'skip' || name === 'next') { options.cooldown = 10_000; }
        if (name === 'stop') { options.permission = 'moderator'; }
        bot.command(name, options, async (ctx) => {
          const raw = `${PREFIX}${name}${ctx.argText ? ' ' + ctx.argText : ''}`;
          try {
            const reply = await radioChat(ctx.author.username, raw, roomIdFromCtx(ctx));
            if (reply) await ctx.reply(reply);
          } catch (e) {
            await ctx.reply('⚠️ Radio server lagi nggak bisa dihubungi. Coba lagi sebentar ya.');
            console.error('radioChat gagal:', e.message);
          }
        });
      }

      // Perintah kendali avatar (duduk, berdiri, ganti outfit) — cuma buat
      // yang ada di BOT_ADMINS. Didaftarkan di sini, bukan di atas, supaya
      // bot-nya sudah kebentuk.
      registerControlCommands(bot);

      // Ngobrol bebas (asisten AI): balas kalau ada yang ngajak ngobrol
      // bot — dibisik, di-DM, nyebut "cilok", atau "bro" + kata musik.
      // Perintah !... tidak sampai sini (sudah ditangani di atas).
      bot.on('message', async (message) => {
        try {
          const text = (message.text || '').trim();
          if (!text || message.action) return;
          if (text.startsWith(PREFIX)) return;
          if (message.author?.username === username) return;
          // Perintah pindah/pulang pakai bahasa natural ("cilok masuk room
          // ...", "cilok pulang") — dicek dulu sebelum jawaban AI, dan
          // cuma buat admin. Di room orang lain bot diam, nunggu perintah.
          const move = parseMoveCommand(text);
          if (move) {
            if (!isBotAdmin(message.author)) {
              await message.reply('Maaf bos, perintah itu cuma buat yang diizinin.').catch(() => {});
              return;
            }
            try {
              if (move.type === 'room-noid') {
                await message.reply('Kasih id room-nya, bos. Contoh: cilok masuk room 297943180-227');
                return;
              }
              if (move.type === 'gas-noid') {
                await message.reply('Kasih id room-nya, bos. Contoh: cilok gas room 297943180-227');
                return;
              }
              if (move.type === 'gas') {
                await handleGasVisit(bot, (m) => message.reply(m), move.roomId);
                return;
              }
              if (move.type === 'home') {
                if (!HOME_ROOM_ID) { await message.reply('Room rumah belum disetting, bos.'); return; }
                await handleMove(bot, (m) => message.reply(m), HOME_ROOM_ID);
                return;
              }
              await handleMove(bot, (m) => message.reply(m), move.roomId);
            } catch (e) {
              console.error('perintah pindah gagal:', e.message);
              await message.reply(moveErrorReply(e)).catch(() => {});
            }
            return;
          }
          // Perintah kendali avatar pakai bahasa natural ("duduk",
          // "berdiri", "outfit ...") — dicek sebelum jawaban AI, cuma
          // buat admin, cuma di room. Bukan admin: bot diam saja, soalnya
          // kata "duduk"/"outfit" bisa muncul di obrolan biasa.
          const ctrl = parseControlCommand(text);
          if (ctrl && message.source?.type === 'room') {
            if (!isBotAdmin(message.author)) return;
            if (ctrl.type === 'sit') await doSit(bot, message.source, (m) => message.reply(m));
            else if (ctrl.type === 'stand') await doStand(bot, message.source, (m) => message.reply(m));
            else if (ctrl.type === 'outfit') await doOutfit(bot, message.source, (m) => message.reply(m), ctrl.arg);
            return;
          }
          // Nama outfit polos ("santai" / "xtc", tanpa kata "outfit") —
          // dicek setelah perintah kendali, cuma buat admin, cuma di room.
          // Bukan nama outfit: jatuh ke bawah (obrolan/AI) seperti biasa,
          // jadi kata biasa tidak berubah perilakunya. Bukan admin: tidak
          // ada perubahan sama sekali (pesan mengalir seperti biasa).
          const bare = parseBareOutfitName(text);
          if (bare && message.source?.type === 'room' && isBotAdmin(message.author)) {
            const outfits = await listOutfits(bot.client).catch(() => []);
            if (pickOutfit(outfits, bare.arg)) {
              await doOutfit(bot, message.source, (m) => message.reply(m), bare.arg);
              return;
            }
          }
          // Perintah tendang ("cilok tendang <nama/cid>") — cuma admin,
          // cuma di room. Bukan admin: ditolak terang-terangan, soalnya
          // perintah ini jelas ditujukan ke bot.
          const kick = parseKickCommand(text);
          if (kick && message.source?.type === 'room') {
            if (!isBotAdmin(message.author)) {
              await message.reply('Maaf bos, perintah itu cuma buat yang diizinin.').catch(() => {});
              return;
            }
            await doKick(bot, message.source, (m) => message.reply(m), kick.target);
            return;
          }
          if (!isChatForBot(text, message)) return;
          if (Date.now() - lastAiReplyAt < 1500) return; // anti-spam
          lastAiReplyAt = Date.now();
          let reply = null;
          try { reply = await askAI(text, message.author.username); }
          catch (e) { console.error('AI gagal:', e.message); }
          if (!reply) reply = fallbackReply(text, message.author.username);
          if (reply) await message.reply(reply);
        } catch (e) {
          console.error('chat handler gagal:', e.message);
        }
      });

      // Jalur 1 — event: sapa orang yang masuk room, persis gaya yang
      // user minta: "Welcome bos <nama> enjoy in room"
      bot.on('participantJoin', async (participant, room) => {
        if (await greet(room, participant)) markGreeted(room, participant);
      });

      bot.on('roomJoin', (room) => console.log(`+ Masuk room: ${room.name} (${room.participants.size} orang di dalam)`));
      bot.on('roomRejoin', async (room) => {
        console.log(`↻ Balik lagi ke room: ${room.name}`);
        // Balik pakai outfit yang terakhir dipilih di room ini (kalau ada),
        // kalau tidak ada baru outfit default (berdasarkan nama, XTC).
        const cur = currentOutfitByRoom.get(shortRoomId(room.id));
        if (cur?.idx) await wearOutfitNumber(bot, room, cur.idx);
        else await wearDefaultOutfit(bot, room);
        await restoreSeatAfterRejoin(bot, room);
      });
      bot.on('roomLeave', (room, reason) => console.log(`- Keluar dari ${room.name}: ${reason} (nyoba balik...)`));
      bot.on('booted', (room, by) => console.log(`! Di-boot dari ${room.name} oleh ${by} (nyoba balik...)`));
      bot.on('denied', (ctx) => {
        console.log(`  ${ctx.author.username} tidak boleh menjalankan ${PREFIX}${ctx.command}`);
        ctx.whisper(`Maaf bos, perintah ${PREFIX}${ctx.command} cuma buat yang diizinin.`).catch(() => {});
      });
      bot.on('error', (error, source) => console.error(`error${source ? ` di ${source.name}` : ''}:`, error.message));

      await bot.start();
      const joined = [];
      const failed = [];
      for (const id of [...currentRoomIds]) {
        try {
          joined.push(await joinRoomFresh(bot, id, 3));
        } catch (e) {
          failed.push({ target: id, error: e });
        }
      }
      console.log(`✅ Avatar bot masuk ${joined.length} room: ${joined.map((r) => r.name).join(', ') || '-'}`);
      for (const { target, error } of failed) {
        console.log(`❌ Gagal masuk ${typeof target === 'string' ? target : target.id}: ${error.message}`);
      }
      // Outfit default: setiap masuk room (termasuk room rumah pas
      // start), bot langsung pakai outfit default (berdasarkan nama, XTC)
      // sampai kelihatan di HP juga.
      for (const room of joined) {
        await wearDefaultOutfitEverywhere(bot, room);
      }
      // Jalur 2 — sapa orang yang SUDAH ada di room pas bot masuk (mereka
      // tidak memicu participantJoin). Cuma di room rumah; di room orang
      // lain bot diam saja.
      for (const room of joined) {
        if (shortRoomId(room.id) !== HOME_ROOM_ID) continue;
        const others = [...room.participants.values()]
          .filter((p) => p.user?.username && p.user.username !== username)
          .filter((p) => !seen.has(greetKey(room.id, p.userId)))
          .slice(0, 5);
        for (const p of others) {
          if (await greet(room, p)) markGreeted(room, p);
          await new Promise((r) => setTimeout(r, 1500));
        }
      }
      if (joined.length === 0) {
        console.log('⚠️ Bot belum masuk room mana pun. Cek IMVU_ROOM_ID dan pastikan akun bot sudah di-invite ke room.');
      }

      // Watchdog tiap 60 detik: kalau bot tiba-tiba nggak ada di room target,
      // masuk lagi tanpa nunggu restart. Kalau 3x berturut-turut gagal total
      // (koneksi IMVU-nya mati), keluar dari sesi ini supaya loop luar
      // login ulang dari awal.
      let failStreak = 0;
      let giveUp = null;
      const waitForDrop = new Promise((resolve) => { giveUp = resolve; });
      const watchdog = setInterval(() => {
        const missing = currentRoomIds.filter((id) => !bot.rooms.has(id));
        if (missing.length === 0) { failStreak = 0; return; }
        console.log(`👀 Watchdog: bot nggak ada di ${missing.join(', ')}, masuk lagi...`);
        (async () => {
          for (const id of missing) {
            try {
              await joinRoomFresh(bot, id, 1);
              failStreak = 0;
            } catch (e) {
              // Room penuh BUKAN koneksi mati: jangan hitung ke arah
              // giveUp — login ulang tidak bikin room kosong, cukup
              // tunggu ada yang keluar (tick berikutnya nyoba lagi).
              // Cuma error non-capacity yang dihitung.
              if (/capacity/i.test(e.message || '')) {
                console.log(`   watchdog: room ${id} masih penuh, tunggu slot kosong...`);
              } else {
                failStreak++;
                console.error(`   watchdog gagal (${failStreak}x berturut-turut):`, e.message);
                if (failStreak >= 3) { clearInterval(watchdog); giveUp(); return; }
              }
            }
          }
        })().catch((e) => {
          console.error('watchdog join gagal:', e.message);
        });
      }, 60_000);
      watchdog.unref();

      // Jalur 3 — jaring pengaman: tiap 2 detik cek daftar orang di room.
      // Patokannya waktu masuk (participant.created): kalau dia keluar lalu
      // masuk lagi, created-nya berubah, jadi ketahuan walaupun event
      // keluar/masuknya tidak sampai ke bot. Kalau created tidak ada,
      // pakai cara lama (baru terlihat di daftar = belum disapa).
      const greetPoll = setInterval(() => {
        for (const room of bot.rooms.values()) {
          const present = new Set();
          for (const p of room.participants.values()) {
            const key = greetKey(room.id, p.userId);
            present.add(key);
            if (!p.user?.username || p.user.username === username) continue;
            const joinTime = p.created || '';
            const freshJoin = joinTime && greetedJoins.get(key) !== joinTime;
            const unseen = !joinTime && !seen.has(key);
            if (freshJoin || unseen) {
              void greet(room, p).then((ok) => { if (ok) markGreeted(room, p); });
            }
          }
          for (const key of [...seen]) {
            if (key.startsWith(`${room.id}:`) && !present.has(key)) seen.delete(key);
          }
        }
      }, 2_000);
      greetPoll.unref();

      console.log('Bot jalan. Tekan Ctrl+C buat berhenti.');
      // Tunggu sampai koneksi IMVU putus (watchdog yang mendeteksi) — kalau
      // putus, loop luar akan login ulang. Sambil jalan, proses ini tetap
      // hidup karena koneksi IMVU-nya masih terbuka.
      await waitForDrop;
      clearInterval(watchdog);
      clearInterval(greetPoll);
      try { await bot.stop(); } catch { /* abaikan */ }
      console.log('⚠️ Koneksi IMVU putus. Login ulang dalam 30 detik...');
    } catch (e) {
      console.error('❌ Bot error:', e.message);
      console.log('🔄 Coba lagi dalam 30 detik...');
    }
    await new Promise((r) => setTimeout(r, 30_000));
  }
}

process.on('SIGINT', () => process.exit(0));
process.on('SIGTERM', () => process.exit(0));
await runBotForever();
