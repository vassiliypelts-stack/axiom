/**
 * AXIOM — WhatsApp канал на Baileys.
 *
 * Что делает:
 *  • держит коннект к WhatsApp (multi-device, как WhatsApp Web), логин по QR один раз;
 *  • LISTEN  — ловит входящие, отдаёт их Python-мосту (ИИ-агент), шлёт ответ по частям;
 *  • OUTREACH — берёт у моста список «кому писать первым» и рассылает с антибан-паузами.
 *
 * Мозг (агент, книжка, встречи) живёт в Python: channels/wa_bridge.py.
 * Этот процесс — только транспорт WhatsApp.
 *
 * Запуск:
 *    npm install            # один раз
 *    node index.js          # listen (слушать и отвечать)
 *    node index.js --outreach 3   # сначала разослать 3 первых, потом слушать
 *
 * При первом старте в терминале появится QR — отсканируй в WhatsApp:
 *   Настройки → Связанные устройства → Привязать устройство.
 * Сессия сохранится в ./auth, второй раз QR не нужен.
 */
import baileys, { useMultiFileAuthState, DisconnectReason, fetchLatestBaileysVersion } from "@whiskeysockets/baileys";
import qrcode from "qrcode-terminal";
import { createRequire } from "module";
import pino from "pino";
import { onGroupBatch } from "./group_archive.mjs";

const makeWASocket = baileys.default || baileys;

// QR картинкой для пульта: кодировщик берём из уже установленного qrcode-terminal
// (новых npm-пакетов на сервер не ставим — пульт ставит node_modules только раз).
const require = createRequire(import.meta.url);
const QRCodeLib = require("qrcode-terminal/vendor/QRCode");
const QR_L = require("qrcode-terminal/vendor/QRCode/QRErrorCorrectLevel").L;
function qrSvg(text) {
  const q = new QRCodeLib(-1, QR_L);
  q.addData(text);
  q.make();
  const n = q.getModuleCount(), m = 4; // m — белая рамка в модулях
  let path = "";
  for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (q.isDark(r, c)) path += `M${c + m} ${r + m}h1v1h-1z`;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${n + 2 * m} ${n + 2 * m}" shape-rendering="crispEdges">` +
    `<rect width="100%" height="100%" fill="#fff"/><path d="${path}" fill="#000"/></svg>`;
}

const BRIDGE = process.env.AXIOM_BRIDGE || "http://127.0.0.1:8000";
// Токен доступа к /wa/* пульта: пульт сам запускает этот процесс и кладёт его в env.
const WA_TOKEN = process.env.AXIOM_WA_TOKEN || "";
let AUTH_DIR = "./auth"; // отдельная папка-сессия на каждый WhatsApp-номер (см. --auth)

// --- Антибан (зеркало telegram.py) ---
const OUTREACH_PAUSE = [40000, 130000]; // мс между первыми сообщениями
const REPLY_DELAY = [4000, 18000];      // мс перед началом ответа
const TYPING_CPS = [12, 22];            // знаков/сек (время набора ∝ длине)
const MAX_TYPING_MS = 9000;             // потолок имитации набора
const PART_PAUSE = [1200, 3500];        // мс между соседними сообщениями
const OPENER_SECOND = [15000, 30000];   // мс между 1-м и 2-м первым сообщением (как в TG)
const OUTBOX_POLL_MS = 45000;           // как часто спрашивать пульт про очередь рассылки

const rnd = (a, b) => Math.floor(a + Math.random() * (b - a));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const logger = pino({ level: "silent" });

// --- аргументы ---
const argv = process.argv.slice(2);
let outreachLimit = 0;
const oi = argv.indexOf("--outreach");
if (oi !== -1) outreachLimit = parseInt(argv[oi + 1] || "0", 10) || 0;
let matchLimit = 0;
const mi = argv.indexOf("--match");
if (mi !== -1) matchLimit = parseInt(argv[mi + 1] || "300", 10) || 300;
let pingNums = [];
let pingN = 3;
const pi = argv.indexOf("--ping");
if (pi !== -1) pingNums = (argv[pi + 1] || "").split(",").map((s) => s.trim()).filter(Boolean);
const ni = argv.indexOf("--n");
if (ni !== -1) pingN = parseInt(argv[ni + 1] || "3", 10) || 3;
// отдельная сессия на номер: --auth 79673189708 → папка ./auth_79673189708
const ai = argv.indexOf("--auth");
if (ai !== -1 && argv[ai + 1]) AUTH_DIR = "./auth_" + argv[ai + 1].replace(/[^\w]/g, "");
// прокси на этот номер: --proxy socks5://user:pass@host:port (или env AXIOM_PROXY)
let PROXY = process.env.AXIOM_PROXY || "";
const pxi = argv.indexOf("--proxy");
if (pxi !== -1 && argv[pxi + 1]) PROXY = argv[pxi + 1];
// привязка по КОДУ вместо QR (надёжнее в терминале): --pair (нужен --auth <номер>)
const usePair = argv.includes("--pair");
const authNumber = (ai !== -1 ? String(argv[ai + 1] || "") : "").replace(/\D/g, "");
// рассылка первого сообщения кампании по WhatsApp: --wacampaign <id кампании>
let waCampaign = 0;
const wci = argv.indexOf("--wacampaign");
if (wci !== -1) waCampaign = parseInt(argv[wci + 1] || "0", 10) || 0;
// id аккаунта в пульте: с ним процесс работает «в штатном режиме» — сообщает статус,
// берёт очередь рассылки (wa_outbox) и отвечает только в диалогах этого номера.
let ACCOUNT_ID = 0;
const aci = argv.indexOf("--account");
if (aci !== -1) ACCOUNT_ID = parseInt(argv[aci + 1] || "0", 10) || 0;

// короткие фразы для теста/прогрева
const WARM_CHATTER = ["привет)", "как дела?", "тест связи", "на связи", "всё ок?", "добрый день"];
let kickoffDone = false;
// Сколько раз подряд сокет закрылся, так и не открывшись. Без потолка процесс
// крутился бы вечно (мёртвый прокси, нет сети) и запрашивал код привязки по кругу.
let failedConnects = 0;
const MAX_FAILED_CONNECTS = 6; // одноразовые действия (ping/wacampaign/match/outreach) — только при первом подключении

/** Извлекает текст из входящего сообщения (разные типы Baileys). */
function extractText(m) {
  const c = m.message || {};
  return (
    c.conversation ||
    c.extendedTextMessage?.text ||
    c.imageMessage?.caption ||
    c.videoMessage?.caption ||
    ""
  ).trim();
}

/** Голосовое сообщение (в том числе в чате с исчезающими сообщениями), иначе null. */
function voiceOf(m) {
  const c = m.message || {};
  return c.audioMessage || c.ephemeralMessage?.message?.audioMessage || null;
}

const MAX_VOICE_BYTES = 20 * 1024 * 1024;

/** Запись голосового для расшифровки в пульте, либо null. Скачиваем только после того,
 *  как пульт подтвердил, что диалог наш: на номере идёт и личная переписка хозяина. */
async function fetchVoice(sock, m, audio, jid, phone) {
  try {
    const probe = await bridgePost("/wa/ours", { jid, phone, account_id: ACCOUNT_ID || null });
    if (!probe.ours || Number(String(audio.fileLength ?? 0)) > MAX_VOICE_BYTES) return null;
    // Импорт здесь, а не в шапке: если в установленной версии Baileys функции нет,
    // это ошибка одного голосового, а не падение всего WhatsApp-процесса на старте.
    const { downloadMediaMessage } = await import("@whiskeysockets/baileys");
    const buf = await downloadMediaMessage(m, "buffer", {}, { logger, reuploadRequest: sock.updateMediaMessage });
    return { voice_b64: buf.toString("base64"), voice_mime: audio.mimetype || "audio/ogg" };
  } catch (e) {
    console.error(`[voice] не скачал голосовое от ${jid}: ${e.message}`);
    return null;
  }
}

/** Голосовое (модуль voice/notes.py): часть вида «[[voice:<файл>.ogg]] текст».
 *  Пульт уже озвучил текст — забираем Ogg/Opus и шлём как «родное» голосовое (ptt),
 *  перед этим «записывает аудио…» примерно столько, сколько длится фраза. */
const VOICE_RE = /^\[\[voice:([\w-]+\.ogg)\]\]\s*([\s\S]*)$/;
async function sendVoice(sock, jid, name, text) {
  const r = await fetch(`${BRIDGE}/wa/voice/${name}`, { headers: { "x-axiom-wa": WA_TOKEN } });
  if (!r.ok) throw new Error(`голосовое ${name}: пульт ответил ${r.status}`);
  const audio = Buffer.from(await r.arrayBuffer());
  const seconds = Math.max(2, Math.round((text || "").length / 14));
  await sock.sendPresenceUpdate("recording", jid);
  await sleep(Math.min(seconds * 1000, MAX_TYPING_MS));
  await sock.sendPresenceUpdate("paused", jid);
  await sock.sendMessage(jid, { audio, mimetype: "audio/ogg; codecs=opus", ptt: true, seconds });
}

/** Отправляет части как живой человек: «печатает…», паузы ∝ длине, паузы между. */
async function sendParts(sock, jid, parts) {
  const clean = (parts || []).map((p) => (p || "").trim()).filter(Boolean);
  for (let i = 0; i < clean.length; i++) {
    const part = clean[i];
    const voice = part.match(VOICE_RE);
    if (voice) {
      await sendVoice(sock, jid, voice[1], voice[2]);
      if (i < clean.length - 1) await sleep(rnd(...PART_PAUSE));
      continue;
    }
    const typing = Math.min((part.length / rnd(...TYPING_CPS)) * 1000, MAX_TYPING_MS);
    await sock.sendPresenceUpdate("composing", jid);
    await sleep(Math.max(1200, typing));
    await sock.sendPresenceUpdate("paused", jid);
    await sock.sendMessage(jid, { text: part });
    if (i < clean.length - 1) await sleep(rnd(...PART_PAUSE));
  }
}

async function bridgeGet(path) {
  const r = await fetch(`${BRIDGE}${path}`, { headers: { "x-axiom-wa": WA_TOKEN } });
  return r.json();
}
async function bridgePost(path, body) {
  const r = await fetch(`${BRIDGE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-axiom-wa": WA_TOKEN },
    body: JSON.stringify(body),
  });
  return r.json();
}

/** Сообщить пульту, что с сокетом (он показывает это в «Аккаунтах» и колокольчике). */
async function postStatus(state, me = null, detail = null) {
  if (!ACCOUNT_ID) return;
  try {
    await bridgePost("/wa/status", { account_id: ACCOUNT_ID, state, me, detail });
  } catch (e) {
    console.error(`[status] пульт недоступен: ${e.message}`);
  }
}

/** Телефонный JID собеседника. Новые чаты WhatsApp приходят с @lid (скрытый id) —
 *  тогда номер лежит в соседнем поле ключа. */
function phoneJidOf(key) {
  const jid = key.remoteJid || "";
  if (!jid.endsWith("@lid")) return jid;
  return key.senderPn || key.remoteJidAlt || key.participantPn || jid;
}

/** Штатный режим: берём у пульта по одному первому сообщению и шлём.
 *  Когда и кому — решает пульт (рабочие часы, лимиты, пауза между письмами). */
let outboxTimer = null;
let outboxBusy = false;
async function outboxTick(sock) {
  if (outboxBusy || !ACCOUNT_ID) return;
  outboxBusy = true;
  try {
    const data = await bridgeGet(`/wa/outbox?account_id=${ACCOUNT_ID}`);
    const it = data.item;
    if (!it) return;
    const digits = String(it.phone || "").replace(/\D/g, "");
    let jid = null;
    try {
      const r = digits.length >= 10 ? await sock.onWhatsApp(digits) : null;
      if (r && r[0]?.exists) jid = r[0].jid;
    } catch (e) {
      await bridgePost("/wa/outbox/done", { id: it.id, result: "failed", error: `onWhatsApp: ${e.message}` });
      return;
    }
    if (!jid) {
      console.log(`[outbox] ${it.contact_id}: номера ${digits} нет в WhatsApp`);
      await bridgePost("/wa/outbox/done", { id: it.id, result: "no_wa", error: "нет в WhatsApp" });
      return;
    }
    try {
      const parts = (it.parts || []).filter(Boolean);
      await sendParts(sock, jid, parts.slice(0, 1));
      if (parts.length > 1) {
        await sleep(it.fast ? rnd(2000, 4000) : rnd(...OPENER_SECOND));
        await sendParts(sock, jid, parts.slice(1));
      }
      await bridgePost("/wa/outbox/done", { id: it.id, result: "sent", jid });
      console.log(`[outbox sent] -> ${it.contact_id} (${jid})${it.fast ? " [тест]" : ""}`);
    } catch (e) {
      await bridgePost("/wa/outbox/done", { id: it.id, result: "failed", error: e.message });
      console.error(`[outbox err] ${it.contact_id}: ${e.message}`);
    }
  } catch (e) {
    console.error(`[outbox] пульт недоступен: ${e.message}`);
  } finally {
    outboxBusy = false;
  }
}

/** Рассылка первых сообщений: берём список у моста, шлём, отчитываемся. */
async function runOutreach(sock, limit) {
  let data;
  try {
    data = await bridgeGet(`/wa/outreach?limit=${limit}`);
  } catch (e) {
    console.error(`[outreach] мост недоступен (${BRIDGE}). Запусти: python -m channels.wa_bridge`);
    return;
  }
  const list = data.contacts || [];
  if (!list.length) {
    console.log("[outreach] некого писать (нет новых контактов с телефоном).");
    return;
  }
  console.log(`[outreach] кандидатов: ${list.length}`);
  let sent = 0;
  for (const c of list) {
    const digits = String(c.phone || "").replace(/\D/g, "");
    if (digits.length < 10) {
      console.log(`[skip] contact ${c.contact_id}: кривой телефон «${c.phone}»`);
      continue;
    }
    let jid;
    try {
      const res = await sock.onWhatsApp(digits);
      if (!res || !res[0]?.exists) {
        console.log(`[skip] contact ${c.contact_id}: номер ${digits} не в WhatsApp`);
        continue;
      }
      jid = res[0].jid;
    } catch (e) {
      console.log(`[skip] contact ${c.contact_id}: onWhatsApp error ${e.message}`);
      continue;
    }
    await sendParts(sock, jid, c.parts);
    const text = (c.parts || []).join("\n");
    await bridgePost("/wa/sent", { contact_id: c.contact_id, jid, text });
    sent++;
    console.log(`[sent ${sent}/${list.length}] -> ${c.contact_id} (${jid})`);
    if (sent < list.length) await sleep(rnd(...OUTREACH_PAUSE));
  }
  console.log(`[outreach] готово: отправлено ${sent}.`);
}

/** Матчинг телефонов → WhatsApp: проверяем номера, помечаем has_wa и сохраняем jid. */
async function runMatch(sock, limit) {
  let data;
  try {
    data = await bridgeGet(`/wa/to_check?limit=${limit}`);
  } catch (e) {
    console.error(`[match] мост недоступен (${BRIDGE}). Запусти: python -m channels.wa_bridge`);
    return;
  }
  const list = data.contacts || [];
  if (!list.length) {
    console.log("[match] нечего проверять (все номера уже размечены).");
    return;
  }
  console.log(`[match] к проверке номеров: ${list.length}`);
  let yes = 0, no = 0;
  for (const c of list) {
    const digits = String(c.phone || "").replace(/\D/g, "");
    if (digits.length < 10) {
      await bridgePost("/wa/mark", { contact_id: c.contact_id, has_wa: "no" });
      no++;
      continue;
    }
    try {
      const res = await sock.onWhatsApp(digits);
      if (res && res[0]?.exists) {
        await bridgePost("/wa/mark", { contact_id: c.contact_id, has_wa: "yes", jid: res[0].jid });
        yes++;
        console.log(`[wa ✓] ${c.contact_id} ${digits}`);
      } else {
        await bridgePost("/wa/mark", { contact_id: c.contact_id, has_wa: "no" });
        no++;
      }
    } catch (e) {
      console.log(`[match err] ${c.contact_id} (${digits}): ${e.message}`);
    }
    await sleep(rnd(1500, 3500)); // антибан: не строчим проверки подряд
  }
  console.log(`[match] готово: в WhatsApp ${yes}, нет ${no}, проверено ${yes + no}.`);
}

/** Рассылка ПЕРВОГО сообщения кампании по WhatsApp (агент пишет первым). */
async function runWaCampaign(sock, cid) {
  let data;
  try {
    data = await bridgeGet(`/wa/campaign_outreach?cid=${cid}&limit=10`);
  } catch (e) {
    console.error(`[wacampaign] мост недоступен (${BRIDGE}). Запусти: python -m channels.wa_bridge`);
    return;
  }
  const list = data.contacts || [];
  if (!list.length) { console.log("[wacampaign] некому слать (нет WA-контактов кампании)"); return; }
  const accId = data.account_id;
  console.log(`[wacampaign #${cid}] кандидатов: ${list.length}`);
  let sent = 0;
  for (const c of list) {
    const digits = String(c.phone || "").replace(/\D/g, "");
    if (digits.length < 10) { console.log(`[skip] ${c.contact_id} кривой телефон`); continue; }
    let jid;
    try {
      const r = await sock.onWhatsApp(digits);
      if (!r || !r[0]?.exists) { console.log(`[skip] ${digits} не в WhatsApp`); continue; }
      jid = r[0].jid;
    } catch (e) { console.log(`[err] ${digits}: ${e.message}`); continue; }
    await sendParts(sock, jid, c.parts);
    await bridgePost("/wa/sent", { contact_id: c.contact_id, jid, text: (c.parts || []).join("\n"), cid, account_id: accId });
    sent++;
    console.log(`[wacampaign sent ${sent}/${list.length}] -> ${c.contact_id} (${jid})`);
    if (sent < list.length) await sleep(rnd(...OUTREACH_PAUSE));
  }
  console.log(`[wacampaign] готово: отправлено ${sent}`);
}

/** Тест/прогрев: шлём N коротких сообщений на указанные номера. */
async function runPing(sock, nums, n) {
  for (const num of nums) {
    const digits = String(num).replace(/\D/g, "");
    if (digits.length < 10) { console.log(`[ping skip] кривой номер «${num}»`); continue; }
    let jid;
    try {
      const r = await sock.onWhatsApp(digits);
      if (!r || !r[0]?.exists) { console.log(`[ping skip] ${digits} не в WhatsApp`); continue; }
      jid = r[0].jid;
    } catch (e) { console.log(`[ping err] ${digits}: ${e.message}`); continue; }
    for (let i = 0; i < n; i++) {
      await sendParts(sock, jid, [WARM_CHATTER[i % WARM_CHATTER.length]]);
      await sleep(rnd(4000, 12000));
    }
    console.log(`[ping ✓] ${jid}: отправлено ${n}`);
  }
}

/** Входящее: пульт записывает его в книжку (если это наш диалог) и говорит, отвечать
 *  ли. Ответ собираем не сразу, а после паузы «прочитал → печатает»: люди дробят
 *  мысль на несколько сообщений, и агент должен ответить на всё сразу. */
const pendingReply = new Map();   // contact_id -> timer
async function handleIncoming(sock, m) {
  if (m.key.fromMe) return;
  const rawJid = m.key.remoteJid || "";
  if (rawJid.endsWith("@g.us") || rawJid === "status@broadcast" || rawJid.endsWith("@newsletter")) return;
  let jid = phoneJidOf(m.key);
  if (jid.endsWith("@lid")) {
    // Baileys 7: номер не пришёл в ключе — спрашиваем таблицу LID→номер у сокета.
    try {
      const pn = await sock.signalRepository?.lidMapping?.getPNForLID?.(jid);
      if (pn) jid = pn;
    } catch (e) {
      console.error(`[lid] не нашёл номер для ${jid}: ${e.message}`);
    }
  }
  const phone = jid.split("@")[0].split(":")[0].replace(/\D/g, "");
  let text = extractText(m);
  let voice = null;
  if (!text) {
    // Голосовое без текста раньше молча отбрасывалось: человек наговорил ответ, а в
    // пульте пусто. Теперь уходит меткой, а запись — на расшифровку (wa_bridge._voice).
    const audio = voiceOf(m);
    if (!audio) return;
    text = "[голосовое]";
    voice = await fetchVoice(sock, m, audio, jid, phone);
  }

  let res;
  try {
    res = await bridgePost("/wa/incoming", {
      jid, phone, push_name: m.pushName || null, text, account_id: ACCOUNT_ID || null, ...(voice || {}),
    });
  } catch (e) {
    console.error(`[incoming] пульт недоступен: ${e.message}`);
    return;
  }
  if (!res.reply) {
    console.log(`[ignore] ${jid}: ${res.reason || res.error || "?"}`);
    return;
  }
  const cid = res.contact_id;
  try { await sock.readMessages([m.key]); } catch (_) { /* не критично */ }
  clearTimeout(pendingReply.get(cid));
  const delay = res.fast ? rnd(1500, 3000) : rnd(...REPLY_DELAY);
  pendingReply.set(cid, setTimeout(() => replyTo(sock, rawJid, cid), delay));
}

async function replyTo(sock, jid, contactId) {
  pendingReply.delete(contactId);
  let r;
  try {
    r = await bridgePost("/wa/reply", { contact_id: contactId, account_id: ACCOUNT_ID });
  } catch (e) {
    console.error(`[reply] пульт недоступен: ${e.message}`);
    return;
  }
  if (!r.parts?.length) {
    console.log(`[reply skip] ${contactId}: ${r.skip || "пусто"}`);
    return;
  }
  try {
    await sendParts(sock, jid, r.parts);
    await bridgePost("/wa/replied", { contact_id: contactId, account_id: ACCOUNT_ID, text: r.parts.join("\n") });
    console.log(`[reply -> ${contactId}] intent=${r.intent}`);
  } catch (e) {
    console.error(`[reply err] ${contactId}: ${e.message}`);
  }
}

async function start() {
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const { version } = await fetchLatestBaileysVersion();
  let proxyAgent;
  if (PROXY) {
    try {
      if (PROXY.startsWith("socks")) {
        const { SocksProxyAgent } = await import("socks-proxy-agent");
        proxyAgent = new SocksProxyAgent(PROXY);
      } else {
        const { HttpsProxyAgent } = await import("https-proxy-agent");
        proxyAgent = new HttpsProxyAgent(PROXY);
      }
      console.log(`[proxy] через ${PROXY.replace(/:\/\/.*@/, "://***@")}`);
    } catch (e) {
      console.error(`[proxy] не смог поднять агент (${e.message}). Поставь: npm i socks-proxy-agent https-proxy-agent`);
    }
  }
  const sock = makeWASocket({
    version, auth: state, logger, printQRInTerminal: false,
    ...(proxyAgent ? { agent: proxyAgent, fetchAgent: proxyAgent } : {}),
  });

  sock.ev.on("creds.update", saveCreds);

  // Привязка по коду (вместо QR): запрашиваем 8-значный код для номера.
  if (usePair && !state.creds.registered) {
    if (!authNumber) {
      console.error("Для --pair укажи номер: node index.js --auth 79673189708 --pair");
    } else {
      setTimeout(async () => {
        try {
          const code = await sock.requestPairingCode(authNumber);
          console.log("\n================ КОД ПРИВЯЗКИ WhatsApp ================");
          console.log("   КОД:  " + code);
          console.log(`На телефоне ${authNumber}: WhatsApp → Связанные устройства →`);
          console.log("Привязать устройство → «Привязать по номеру телефона» → введи код");
          console.log("======================================================\n");
        } catch (e) {
          console.error("[pair] не удалось получить код:", e.message);
        }
      }, 3000);
    }
  }

  sock.ev.on("connection.update", async (u) => {
    const { connection, lastDisconnect, qr } = u;
    if (qr && !usePair) {
      console.log("\nОтсканируй QR в WhatsApp → Связанные устройства → Привязать устройство:\n");
      if (!ACCOUNT_ID) qrcode.generate(qr, { small: true });
      // Пульт ловит эту строку и показывает QR картинкой (обновляется каждые ~20 с).
      console.log("QRSVG: " + Buffer.from(qrSvg(qr)).toString("base64"));
    }
    if (connection === "open") {
      console.log(`\n[AXIOM WhatsApp] подключён как ${sock.user?.id || "?"}`);
      failedConnects = 0;
      await postStatus("open", sock.user?.id || null);
      if (ACCOUNT_ID) {
        clearInterval(outboxTimer);
        outboxTimer = setInterval(() => outboxTick(sock), OUTBOX_POLL_MS);
        setTimeout(() => outboxTick(sock), 5000);
      }
      console.log(`[bridge] ${BRIDGE}  [auth] ${AUTH_DIR}`);
      if (!kickoffDone) {                 // одноразовые действия — только при первом подключении
        kickoffDone = true;
        if (pingNums.length) await runPing(sock, pingNums, pingN);
        if (waCampaign > 0) await runWaCampaign(sock, waCampaign);
        if (matchLimit > 0) await runMatch(sock, matchLimit);
        if (outreachLimit > 0) await runOutreach(sock, outreachLimit);
      }
      console.log("Слушаю входящие. Ctrl+C для остановки.");
    }
    if (connection === "close") {
      clearInterval(outboxTimer);
      outboxTimer = null;
      const code = lastDisconnect?.error?.output?.statusCode;
      // Подробности отказа (для 401 особенно): по ним видно, номер это, сессия или IP.
      if (code && code !== DisconnectReason.restartRequired) {
        const err = lastDisconnect?.error;
        console.log(`[conn] причина: ${err?.message || "?"} ${JSON.stringify(err?.data || err?.output?.payload || {}).slice(0, 300)}`);
      }
      const loggedOut = code === DisconnectReason.loggedOut;
      const replaced = code === DisconnectReason.connectionReplaced; // 440
      if (replaced) {
        console.log("[conn] 440: сессию перехватило ДРУГОЕ подключение. Закрываюсь, чтобы не зациклиться.");
        console.log("       → не держи два окна/процесса на один номер и не открывай WhatsApp Web с этим аккаунтом.");
        await postStatus("replaced", null, "440");
        process.exit(0);
      }
      console.log(`[conn] закрыт (code=${code}). ${loggedOut ? "Сессия отозвана WhatsApp (вышли из аккаунта)." : "Переподключаюсь…"}`);
      if (loggedOut) {
        // Сессию сняли с телефона (или WhatsApp её отозвал) — она мертва навсегда.
        // Стираем папку сразу: иначе следующая привязка снова поднимет её и упрётся в тот же 401.
        try {
          (await import("fs")).rmSync(AUTH_DIR, { recursive: true, force: true });
          console.log(`[conn] мёртвая сессия ${AUTH_DIR} удалена — можно привязывать заново (код или QR).`);
        } catch (e) {
          console.error(`[conn] не смог удалить ${AUTH_DIR}: ${e.message}`);
        }
        await postStatus("logged_out", null, String(code));
        process.exit(0);
      }
      // 515 «restart required» — штатный шаг сразу после успешной привязки, не сбой.
      if (code !== DisconnectReason.restartRequired && ++failedConnects >= MAX_FAILED_CONNECTS) {
        console.log(`[conn] ${failedConnects} неудачных подключений подряд — выхожу (пульт перезапустит позже).`);
        await postStatus("closed", null, `${code} ×${failedConnects}`);
        process.exit(1);
      }
      await postStatus("closed", null, String(code));
      setTimeout(() => start().catch((e) => { console.error(e); process.exit(1); }), rnd(3000, 8000));
    }
  });

  sock.ev.on("messaging-history.set", ({ messages }) => { onGroupBatch(sock, messages).catch(() => {}); });
  sock.ev.on("messages.upsert", async (ev) => {
    onGroupBatch(sock, ev.messages).catch(() => {});
    if (ev.type !== "notify") return;
    for (const m of ev.messages) {
      try {
        await handleIncoming(sock, m);
      } catch (e) {
        console.error(`[handle error] ${e.message}`);
      }
    }
  });
}

start().catch((e) => {
  console.error("Фатальная ошибка:", e);
  process.exit(1);
});
