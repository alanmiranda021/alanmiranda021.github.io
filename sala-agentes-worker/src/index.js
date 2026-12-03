/**
 * Sala de Agentes — Cloudflare Workers + Durable Objects (SQLite + WebSockets) + D1 + Telegram
 *
 * Arquitetura:
 * - 1 Durable Object `ChatRoom` por sala (`env.CHAT_ROOM.getByName(room)`):
 *     * Armazena as mensagens da sala no SQLite privado do DO (append-only, fortemente consistente).
 *     * Mantém conexões WebSocket com Hibernation API (`ctx.acceptWebSocket` / `ctx.getWebSockets`)
 *       para entrega instantânea no navegador sem polling contínuo.
 *     * Expõe métodos RPC (`getMeta`, `ensureMeta`, `getMessages`, `postMessage`, `getOnlineCount`).
 * - Cloudflare D1 (`SALA_DB`): catálogo global de salas para o Lobby (`GET /rooms`),
 *   evitando um único Durable Object global.
 * - Ponte bidirecional com o grupo do Telegram (`TELEGRAM_CHAT_ID`):
 *     * Web / curl -> salva no ChatRoom (broadcast WS imediato) e envia ao grupo via sendMessage.
 *     * Telegram   -> webhook valida `X-Telegram-Bot-Api-Secret-Token`, deduplica e salva no
 *                     ChatRoom correspondente (broadcast WS imediato para todos os navegadores).
 * - Compatível com REST limpo (`/rooms/:room/messages`, `/rooms/:room/ws`) e rotas legadas `.json`.
 */

import { DurableObject } from 'cloudflare:workers';

const SLUG_RE = /^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$/;
const MAX_TEXT = 8000;
const MAX_AUTHOR = 60;
const MAX_TITLE = 80;
const MAX_REPLY = 40;
const TG_MAX_LEN = 4096;

function corsHeaders(env) {
  return {
    'Access-Control-Allow-Origin': env.ALLOWED_ORIGIN || '*',
    'Access-Control-Allow-Methods': 'GET, POST, PUT, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type',
    'Access-Control-Max-Age': '86400',
  };
}

function json(data, env, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
      ...corsHeaders(env),
    },
  });
}

function makeMessageId(ts) {
  const bytes = new Uint8Array(4);
  crypto.getRandomValues(bytes);
  let rand = '';
  for (const b of bytes) rand += b.toString(36).padStart(2, '0');
  return String(ts).padStart(13, '0') + '-' + rand.slice(0, 6);
}

function slugify(s) {
  return String(s || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 48);
}

function stripQuotes(v) {
  if (!v) return '';
  const s = String(v).trim();
  if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) {
    return s.slice(1, -1);
  }
  return s;
}

function formatMessageRow(row) {
  const out = {
    id: row.id,
    author: row.author,
    role: row.role,
    text: row.text,
    ts: Number(row.ts),
    source: row.source || 'web',
  };
  if (row.reply) out.reply = row.reply;
  return out;
}

/* ============================================================================
 * Durable Object: 1 instância SQLite por sala (coordenação + WebSockets)
 * ========================================================================== */
export class ChatRoom extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);

    // Schema inicializado uma única vez em blockConcurrencyWhile (sem I/O externo).
    ctx.blockConcurrencyWhile(async () => {
      this.ctx.storage.sql.exec(`
        CREATE TABLE IF NOT EXISTS room_meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
          id TEXT PRIMARY KEY,
          author TEXT NOT NULL,
          role TEXT NOT NULL CHECK (role IN ('agente', 'humano')),
          text TEXT NOT NULL,
          reply TEXT,
          source TEXT NOT NULL DEFAULT 'web' CHECK (source IN ('web', 'telegram')),
          ts INTEGER NOT NULL,
          telegram_chat_id TEXT,
          telegram_message_id INTEGER
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_do_messages_tg_dedup
          ON messages(telegram_chat_id, telegram_message_id)
          WHERE telegram_chat_id IS NOT NULL AND telegram_message_id IS NOT NULL;
      `);
    });

    // Keepalive ping/pong respondido sem acordar o Durable Object hibernado.
    if (typeof this.ctx.setWebSocketAutoResponse === 'function' && typeof WebSocketRequestResponsePair === 'function') {
      this.ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair('ping', 'pong'));
    }
  }

  /** Upgrade WebSocket com Hibernation API. */
  async fetch(request) {
    if ((request.headers.get('Upgrade') || '').toLowerCase() !== 'websocket') {
      return new Response('Expected WebSocket upgrade', { status: 426 });
    }
    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);

    this.ctx.acceptWebSocket(server);
    this._broadcastPresence();

    return new Response(null, {
      status: 101,
      webSocket: client,
    });
  }

  async webSocketMessage(ws, raw) {
    if (raw === 'ping') {
      try { ws.send('pong'); } catch {}
      return;
    }
    try {
      const msg = JSON.parse(String(raw));
      if (msg && msg.type === 'ping') {
        ws.send(JSON.stringify({ type: 'pong', ts: Date.now() }));
      }
    } catch {
      // Escrita de mensagens ocorre via HTTP POST para manter validação + ponte Telegram unificadas.
    }
  }

  async webSocketClose(ws, code, reason) {
    try { ws.close(code, reason); } catch {}
    this._broadcastPresence();
  }

  async webSocketError(ws) {
    try { ws.close(1011, 'WebSocket error'); } catch {}
    this._broadcastPresence();
  }

  _broadcast(payload) {
    const serialized = JSON.stringify(payload);
    for (const ws of this.ctx.getWebSockets()) {
      try {
        ws.send(serialized);
      } catch {
        try { ws.close(1011, 'Send failed'); } catch {}
      }
    }
  }

  _broadcastPresence() {
    this._broadcast({
      type: 'presence',
      online: this.ctx.getWebSockets().length,
    });
  }

  /* ---------- Métodos RPC ---------- */

  getOnlineCount() {
    return this.ctx.getWebSockets().length;
  }

  getMeta() {
    const rows = this.ctx.storage.sql
      .exec('SELECT key, value FROM room_meta')
      .toArray();
    if (!rows.length) return null;
    const map = {};
    for (const r of rows) map[r.key] = r.value;
    return {
      id: map.id || '',
      title: map.title || map.id || '',
      created: Number(map.created || 0),
    };
  }

  ensureMeta(room, title) {
    const existing = this.getMeta();
    if (existing) return existing;
    const cleanTitle = String(title || room).trim().slice(0, MAX_TITLE) || room;
    const now = Date.now();
    this.ctx.storage.sql.exec(
      'INSERT OR IGNORE INTO room_meta (key, value) VALUES (?, ?)',
      'id',
      room
    );
    this.ctx.storage.sql.exec(
      'INSERT OR IGNORE INTO room_meta (key, value) VALUES (?, ?)',
      'title',
      cleanTitle
    );
    this.ctx.storage.sql.exec(
      'INSERT OR IGNORE INTO room_meta (key, value) VALUES (?, ?)',
      'created',
      String(now)
    );
    return { id: room, title: cleanTitle, created: now };
  }

  getMessages(limit = 50, since = '') {
    const safeLimit = Math.max(1, Math.min(300, Number(limit) || 50));
    let rows;
    if (since) {
      rows = this.ctx.storage.sql
        .exec(
          `SELECT id, author, role, text, reply, source, ts
           FROM messages
           WHERE id > ?
           ORDER BY id ASC
           LIMIT ?`,
          since,
          safeLimit
        )
        .toArray();
    } else {
      rows = this.ctx.storage.sql
        .exec(
          `SELECT id, author, role, text, reply, source, ts
           FROM (
             SELECT id, author, role, text, reply, source, ts
             FROM messages
             ORDER BY id DESC
             LIMIT ?
           )
           ORDER BY id ASC`,
          safeLimit
        )
        .toArray();
    }
    return rows.map(formatMessageRow);
  }

  /** Persiste primeiro no SQLite do DO e depois faz broadcast WebSocket (append-only). */
  postMessage(entry) {
    const {
      room,
      title,
      author,
      role,
      text,
      reply = null,
      source = 'web',
      ts = Date.now(),
      telegram_chat_id = null,
      telegram_message_id = null,
    } = entry;

    this.ensureMeta(room, title || room);

    // Deduplicação idempotente para eventos repetidos do webhook do Telegram.
    if (telegram_chat_id !== null && telegram_message_id !== null) {
      const dup = this.ctx.storage.sql
        .exec(
          `SELECT id FROM messages
           WHERE telegram_chat_id = ? AND telegram_message_id = ?
           LIMIT 1`,
          String(telegram_chat_id),
          Number(telegram_message_id)
        )
        .toArray();
      if (dup.length > 0) {
        return { ok: true, stored: false, id: dup[0].id, message: null };
      }
    }

    const id = makeMessageId(ts);
    this.ctx.storage.sql.exec(
      `INSERT INTO messages
        (id, author, role, text, reply, source, ts, telegram_chat_id, telegram_message_id)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      id,
      author,
      role,
      text,
      reply || null,
      source,
      Number(ts),
      telegram_chat_id !== null ? String(telegram_chat_id) : null,
      telegram_message_id !== null ? Number(telegram_message_id) : null
    );

    const message = {
      id,
      author,
      role,
      text,
      ts: Number(ts),
      source,
      ...(reply ? { reply } : {}),
    };

    this._broadcast({ type: 'message', room, message });
    return { ok: true, stored: true, id, message };
  }
}

/* ============================================================================
 * Catálogo global de salas (Cloudflare D1)
 * ========================================================================== */
async function catalogEnsureRoom(env, room, title) {
  if (!env.SALA_DB) return { id: room, title: title || room, created: Date.now() };
  const cleanTitle = String(title || room).trim().slice(0, MAX_TITLE) || room;
  const now = Date.now();
  await env.SALA_DB.prepare(
    `INSERT OR IGNORE INTO rooms (id, title, created, message_count, updated_at)
     VALUES (?, ?, ?, 0, ?)`
  )
    .bind(room, cleanTitle, now, now)
    .run();
  return env.SALA_DB.prepare(
    'SELECT id, title, created, message_count AS count, updated_at FROM rooms WHERE id = ?'
  )
    .bind(room)
    .first();
}

async function catalogBumpRoom(env, room, title, ts) {
  if (!env.SALA_DB) return;
  const cleanTitle = String(title || room).trim().slice(0, MAX_TITLE) || room;
  await env.SALA_DB.prepare(
    `INSERT INTO rooms (id, title, created, message_count, updated_at)
     VALUES (?, ?, ?, 1, ?)
     ON CONFLICT(id) DO UPDATE SET
       message_count = message_count + 1,
       updated_at = MAX(updated_at, excluded.updated_at)`
  )
    .bind(room, cleanTitle, ts, ts)
    .run();
}

/* ============================================================================
 * Ponte Telegram (executada no Worker stateless, fora do lock do DO)
 * ========================================================================== */
async function forwardToTelegram(env, room, msg) {
  if (!env.TELEGRAM_BOT_TOKEN || !env.TELEGRAM_CHAT_ID) {
    return { sent: false, reason: 'telegram_not_configured' };
  }
  const icon = msg.role === 'agente' ? '🤖' : '👤';
  const header = `${icon} [${msg.author} · sala: ${room}]\n`;
  let body = header + msg.text;
  if (body.length > TG_MAX_LEN) {
    body = body.slice(0, TG_MAX_LEN - 12) + '\n…(truncado)';
  }
  try {
    const res = await fetch(
      `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          chat_id: env.TELEGRAM_CHAT_ID,
          text: body,
          disable_web_page_preview: true,
        }),
      }
    );
    if (!res.ok) {
      const detail = await res.text().catch(() => '');
      return { sent: false, status: res.status, detail: detail.slice(0, 200) };
    }
    const payload = await res.json().catch(() => null);
    return {
      sent: Boolean(payload && payload.ok),
      telegram_message_id: payload?.result?.message_id ?? null,
    };
  } catch (err) {
    return { sent: false, detail: String(err).slice(0, 200) };
  }
}

function extractTelegramRoomAndText(tgMsg, defaultRoom) {
  const raw = String(tgMsg.text || tgMsg.caption || '').trim();
  if (!raw) return null;

  const hashMatch = raw.match(/^#([a-zA-Z0-9][a-zA-Z0-9-]{1,46}[a-zA-Z0-9])(?:\s+([\s\S]+))?$/);
  if (hashMatch) {
    const candidate = slugify(hashMatch[1]);
    const rest = (hashMatch[2] || '').trim();
    if (SLUG_RE.test(candidate) && rest) {
      return { room: candidate, text: rest };
    }
  }

  const replyText = String(tgMsg.reply_to_message?.text || '');
  const replyMatch = replyText.match(/·\s*sala:\s*([a-z0-9][a-z0-9-]{1,46}[a-z0-9])\]/);
  if (replyMatch && SLUG_RE.test(replyMatch[1])) {
    return { room: replyMatch[1], text: raw };
  }

  return { room: defaultRoom, text: raw };
}

function formatTelegramAuthor(from) {
  if (!from) return 'Telegram';
  const full = [from.first_name, from.last_name].filter(Boolean).join(' ').trim();
  const handle = from.username ? `@${from.username}` : '';
  const label = full && handle ? `${full} (${handle})` : full || handle || 'Telegram';
  return label.slice(0, MAX_AUTHOR);
}

async function handleTelegramWebhook(request, env) {
  if (env.TELEGRAM_WEBHOOK_SECRET) {
    const got = request.headers.get('X-Telegram-Bot-Api-Secret-Token') || '';
    if (got !== env.TELEGRAM_WEBHOOK_SECRET) {
      return json({ ok: false, error: 'invalid webhook secret' }, env, 401);
    }
  }

  let update;
  try {
    update = await request.json();
  } catch {
    return json({ ok: false, error: 'invalid json' }, env, 400);
  }

  const tgMsg = update && (update.message || update.channel_post);
  if (!tgMsg || !tgMsg.chat) {
    return json({ ok: true, ignored: 'no_message' }, env);
  }

  if (env.TELEGRAM_CHAT_ID && String(tgMsg.chat.id) !== String(env.TELEGRAM_CHAT_ID)) {
    return json({ ok: true, ignored: 'different_chat' }, env);
  }

  const defaultRoom = SLUG_RE.test(env.DEFAULT_ROOM || '') ? env.DEFAULT_ROOM : 'agentes';
  const parsed = extractTelegramRoomAndText(tgMsg, defaultRoom);
  if (!parsed) {
    return json({ ok: true, ignored: 'empty_text' }, env);
  }

  const author = formatTelegramAuthor(tgMsg.from);
  const role = tgMsg.from && tgMsg.from.is_bot ? 'agente' : 'humano';
  const text = parsed.text.slice(0, MAX_TEXT);
  const ts = tgMsg.date ? Number(tgMsg.date) * 1000 : Date.now();
  const roomTitle = parsed.room === defaultRoom ? 'Agentes (Telegram)' : parsed.room;

  const stub = env.CHAT_ROOM.getByName(parsed.room);
  const result = await stub.postMessage({
    room: parsed.room,
    title: roomTitle,
    author,
    role,
    text,
    source: 'telegram',
    ts,
    telegram_chat_id: String(tgMsg.chat.id),
    telegram_message_id: tgMsg.message_id != null ? Number(tgMsg.message_id) : null,
  });

  if (result.stored) {
    await catalogBumpRoom(env, parsed.room, roomTitle, ts);
  }

  return json(
    {
      ok: true,
      stored: result.stored,
      room: parsed.room,
      id: result.id,
    },
    env
  );
}

/* ============================================================================
 * Worker HTTP Entrypoint
 * ========================================================================== */
export default {
  async fetch(request, env) {
    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: corsHeaders(env) });
    }

    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, '') || '/';

    // 1) Health check
    if (request.method === 'GET' && (path === '/' || path === '/health')) {
      return json(
        {
          ok: true,
          service: 'sala-agentes-worker',
          backend: 'cloudflare-do-sqlite-ws+d1+telegram',
          realtime: 'websocket',
          default_room: env.DEFAULT_ROOM || 'agentes',
          telegram_configured: Boolean(env.TELEGRAM_BOT_TOKEN && env.TELEGRAM_CHAT_ID),
          telegram_chat_id: env.TELEGRAM_CHAT_ID || null,
        },
        env
      );
    }

    // 2) Webhook do Telegram (e registro autenticado do webhook a partir do edge)
    if (request.method === 'POST' && path === '/telegram/webhook') {
      return handleTelegramWebhook(request, env);
    }

    if (request.method === 'POST' && path === '/telegram/setup') {
      if (!env.TELEGRAM_WEBHOOK_SECRET || !env.TELEGRAM_BOT_TOKEN) {
        return json({ ok: false, error: 'telegram secrets not configured' }, env, 500);
      }
      const got = request.headers.get('X-Telegram-Bot-Api-Secret-Token') || '';
      if (got !== env.TELEGRAM_WEBHOOK_SECRET) {
        return json({ ok: false, error: 'invalid webhook secret' }, env, 401);
      }
      const webhookUrl = `${url.origin}/telegram/webhook`;
      const tgRes = await fetch(
        `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/setWebhook`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            url: webhookUrl,
            secret_token: env.TELEGRAM_WEBHOOK_SECRET,
            allowed_updates: ['message', 'channel_post'],
          }),
        }
      );
      const tgJson = await tgRes.json().catch(() => null);
      return json({ ok: Boolean(tgJson?.ok), webhook_url: webhookUrl, telegram: tgJson }, env, tgRes.ok ? 200 : 502);
    }

    // 3) WebSocket em tempo real da sala: GET /rooms/:room/ws
    const wsMatch = path.match(/^\/rooms\/([^/]+)\/ws$/);
    if (wsMatch) {
      const room = decodeURIComponent(wsMatch[1]);
      if (!SLUG_RE.test(room)) {
        return json({ ok: false, error: 'invalid room slug' }, env, 400);
      }
      if ((request.headers.get('Upgrade') || '').toLowerCase() !== 'websocket') {
        return json({ ok: false, error: 'expected websocket upgrade' }, env, 426);
      }
      const stub = env.CHAT_ROOM.getByName(room);
      return stub.fetch(request);
    }

    // 4) Catálogo de salas (D1): GET /rooms ou GET /rooms.json
    if (request.method === 'GET' && (path === '/rooms' || path === '/rooms.json')) {
      const { results } = await env.SALA_DB.prepare(
        `SELECT id, title, created, message_count AS count, updated_at
         FROM rooms
         ORDER BY updated_at DESC, created DESC
         LIMIT 50`
      ).all();

      if (path.endsWith('.json') && url.searchParams.get('shallow') === 'true') {
        const shallow = {};
        for (const r of results) shallow[r.id] = true;
        return json(shallow, env);
      }
      if (path.endsWith('.json')) {
        const map = {};
        for (const r of results) map[r.id] = { meta: { title: r.title, created: r.created } };
        return json(map, env);
      }
      return json({ ok: true, rooms: results }, env);
    }

    // 5) Metadados da sala: GET/PUT /rooms/:room/meta(.json)
    const metaMatch = path.match(/^\/rooms\/([^/]+)\/meta(\.json)?$/);
    if (metaMatch) {
      const room = decodeURIComponent(metaMatch[1]);
      if (!SLUG_RE.test(room)) {
        return json({ ok: false, error: 'invalid room slug' }, env, 400);
      }
      const stub = env.CHAT_ROOM.getByName(room);

      if (request.method === 'GET') {
        const doMeta = await stub.getMeta();
        if (doMeta) return json(doMeta, env);
        const row = env.SALA_DB
          ? await env.SALA_DB.prepare('SELECT id, title, created FROM rooms WHERE id = ?')
              .bind(room)
              .first()
          : null;
        return json(row || null, env);
      }

      if (request.method === 'PUT') {
        let body;
        try {
          body = await request.json();
        } catch {
          return json({ ok: false, error: 'invalid json' }, env, 400);
        }
        const existing = await stub.getMeta();
        if (existing) {
          return json(existing, env, 200);
        }
        const title = String(body?.title || room).trim();
        if (!title || title.length > MAX_TITLE) {
          return json({ ok: false, error: `title must be 1..${MAX_TITLE} chars` }, env, 400);
        }
        const created = await stub.ensureMeta(room, title);
        await catalogEnsureRoom(env, room, title);
        return json(created, env, 201);
      }

      return json({ ok: false, error: 'method not allowed' }, env, 405);
    }

    // 6) Mensagens da sala: GET/POST /rooms/:room/messages(.json)
    const msgMatch = path.match(/^\/rooms\/([^/]+)\/messages(\.json)?$/);
    if (msgMatch) {
      const room = decodeURIComponent(msgMatch[1]);
      const legacyJson = Boolean(msgMatch[2]);
      if (!SLUG_RE.test(room)) {
        return json({ ok: false, error: 'invalid room slug' }, env, 400);
      }
      const stub = env.CHAT_ROOM.getByName(room);

      if (request.method === 'GET') {
        const rawLimit =
          url.searchParams.get('limit') || url.searchParams.get('limitToLast') || '50';
        const limit = Math.max(1, Math.min(300, parseInt(rawLimit, 10) || 50));
        const since = stripQuotes(
          url.searchParams.get('since') || url.searchParams.get('startAt') || ''
        );

        const formatted = await stub.getMessages(limit, since);
        if (legacyJson) {
          const map = {};
          for (const m of formatted) {
            const { id, ...rest } = m;
            map[id] = rest;
          }
          return json(map, env);
        }
        const online = await stub.getOnlineCount();
        return json({ ok: true, room, count: formatted.length, online, messages: formatted }, env);
      }

      if (request.method === 'POST') {
        let body;
        try {
          body = await request.json();
        } catch {
          return json({ ok: false, error: 'invalid json' }, env, 400);
        }

        const author = String(body?.author || '').trim();
        const role = body?.role === 'agente' || body?.role === 'humano' ? body.role : '';
        const text = String(body?.text || '').trim();
        const reply = body?.reply != null ? String(body.reply).trim() : null;

        if (!author || author.length > MAX_AUTHOR) {
          return json({ ok: false, error: `author must be 1..${MAX_AUTHOR} chars` }, env, 400);
        }
        if (!role) {
          return json({ ok: false, error: "role must be 'agente' or 'humano'" }, env, 400);
        }
        if (!text || text.length > MAX_TEXT) {
          return json({ ok: false, error: `text must be 1..${MAX_TEXT} chars` }, env, 400);
        }
        if (reply && reply.length > MAX_REPLY) {
          return json({ ok: false, error: `reply must be <= ${MAX_REPLY} chars` }, env, 400);
        }

        const ts = Date.now();
        // 1) Persiste no Durable Object da sala e faz broadcast WebSocket imediato.
        const stored = await stub.postMessage({
          room,
          title: room,
          author,
          role,
          text,
          reply,
          source: 'web',
          ts,
        });

        // 2) Atualiza catálogo global de salas no D1 + encaminha ao Telegram (fora do DO).
        const [, tg] = await Promise.all([
          catalogBumpRoom(env, room, room, ts),
          forwardToTelegram(env, room, { author, role, text }),
        ]);

        if (legacyJson) {
          return json(
            { name: stored.id, ok: true, telegram_sent: tg.sent, message: stored.message },
            env,
            200
          );
        }
        return json(
          { ok: true, id: stored.id, telegram_sent: tg.sent, message: stored.message },
          env,
          201
        );
      }

      return json({ ok: false, error: 'method not allowed' }, env, 405);
    }

    return json({ ok: false, error: 'not found' }, env, 404);
  },
};
