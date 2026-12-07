#!/usr/bin/env node
/**
 * DJ Bro — Avatar Bot IMVU
 * ========================
 * Avatar bot-nya DJ Bro. Akun avatar khusus (BUKAN akun utama lo) login ke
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
 *   RADIO_URL       alamat radio server, default http://localhost:8000
 *   BOT_ADMINS      cid akun utama lo (opsional, pisah koma) — boleh semua perintah
 *   BOT_PREFIX      awalan perintah, default !
 */
import { Bot } from '@imvu/bot';
import { Client } from '@imvu/client';

const RADIO_URL = (process.env.RADIO_URL || 'http://localhost:8000').replace(/\/$/, '');
const PREFIX = process.env.BOT_PREFIX || '!';
const BOT_NAME = process.env.BOT_NAME || 'DJ Bro';

// Teruskan satu perintah chat ke otak bot di radio server, kembalikan balasannya.
async function radioChat(user, message) {
  const res = await fetch(`${RADIO_URL}/api/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user, message }),
  });
  if (!res.ok) throw new Error(`radio server jawab HTTP ${res.status}`);
  const data = await res.json();
  return data.reply || '';
}

const MUSIC_COMMANDS = ['play', 'add', 'skip', 'stop', 'queue', 'np', 'library', 'radio', 'help', 'like'];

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
const client = new Client();
await client.login(username, password);
console.log(`✅ Login berhasil. Radio server: ${RADIO_URL}`);

const bot = new Bot({
  client,
  prefix: PREFIX,
  admins: (process.env.BOT_ADMINS ?? '').split(',').map((s) => s.trim()).filter(Boolean),
});

// Daftarkan tiap perintah musik: teruskan ke radio server, balas jawabannya di room.
for (const name of MUSIC_COMMANDS) {
  const options = { description: `Perintah musik DJ Bro: ${PREFIX}${name}` };
  if (name === 'skip') { options.cooldown = 10_000; }
  if (name === 'stop') { options.permission = 'moderator'; }
  bot.command(name, options, async (ctx) => {
    const raw = `${PREFIX}${name}${ctx.argText ? ' ' + ctx.argText : ''}`;
    try {
      const reply = await radioChat(ctx.author.username, raw);
      if (reply) await ctx.reply(reply);
    } catch (e) {
      await ctx.reply('⚠️ Radio server lagi nggak bisa dihubungi. Coba lagi sebentar ya.');
      console.error('radioChat gagal:', e.message);
    }
  });
}

// Sapa orang yang masuk room.
bot.on('participantJoin', (participant, room) => {
  const name = participant.user?.username;
  if (!name || name === username) return;
  void room.say(`Halo ${name}! 👋 Gue ${BOT_NAME}, DJ room ini. Ketik ${PREFIX}play + judul lagu buat request, ${PREFIX}queue buat liat antrean.`).catch(() => {});
});

bot.on('roomJoin', (room) => console.log(`+ Masuk room: ${room.name} (${room.participants.size} orang di dalam)`));
bot.on('roomLeave', (room, reason) => console.log(`- Keluar dari ${room.name}: ${reason}`));
bot.on('denied', (ctx) => console.log(`  ${ctx.author.username} tidak boleh menjalankan ${PREFIX}${ctx.command}`));
bot.on('error', (error, source) => console.error(`error${source ? ` di ${source.name}` : ''}:`, error.message));

await bot.start();
const { joined, failed } = await bot.joinAll(roomIds);
console.log(`✅ Avatar bot masuk ${joined.length} room: ${joined.map((r) => r.name).join(', ') || '-'}`);
for (const { target, error } of failed) {
  console.log(`❌ Gagal masuk ${typeof target === 'string' ? target : target.id}: ${error.message}`);
}
if (joined.length === 0) {
  console.log('⚠️ Bot belum masuk room mana pun. Cek IMVU_ROOM_ID dan pastikan akun bot sudah di-invite ke room.');
}
console.log('Tekan Ctrl+C buat berhenti.');
process.on('SIGINT', () => void bot.stop().then(() => process.exit(0)));
