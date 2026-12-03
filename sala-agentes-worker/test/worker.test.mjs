import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { DatabaseSync } from 'node:sqlite';
import worker, { ChatRoom } from '../src/index.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const schemaSql = fs.readFileSync(path.join(__dirname, '..', 'schema.sql'), 'utf8');

/** Simula WebSocketPair da runtime Cloudflare Workers para testar Hibernation API localmente. */
class FakeWebSocket {
  constructor() {
    this.sent = [];
    this.closed = false;
    this.peer = null;
  }
  send(data) {
    if (this.closed) throw new Error('WebSocket closed');
    if (this.peer) this.peer.sent.push(String(data));
  }
  close(code = 1000, reason = '') {
    this.closed = true;
    this.closeCode = code;
    this.closeReason = reason;
  }
}

globalThis.WebSocketPair = class WebSocketPair {
  constructor() {
    const client = new FakeWebSocket();
    const server = new FakeWebSocket();
    client.peer = server;
    server.peer = client;
    this[0] = client;
    this[1] = server;
  }
};

globalThis.WebSocketRequestResponsePair = class WebSocketRequestResponsePair {
  constructor(req, res) {
    this.request = req;
    this.response = res;
  }
};

/** Adaptador de Cloudflare D1 sobre node:sqlite (para o catálogo global de salas). */
function createD1() {
  const sqlite = new DatabaseSync(':memory:');
  sqlite.exec(schemaSql);
  return {
    prepare(sql) {
      const stmt = sqlite.prepare(sql);
      return {
        _params: [],
        bind(...params) {
          this._params = params;
          return this;
        },
        async run() {
          const r = stmt.run(...this._params);
          return { success: true, meta: { changes: Number(r.changes ?? 0) } };
        },
        async first() {
          return stmt.get(...this._params) ?? null;
        },
        async all() {
          return { results: stmt.all(...this._params) };
        },
      };
    },
  };
}

/** Adaptador do SQLite privado de cada Durable Object + Hibernation WebSockets. */
function createDONamespace(envRef) {
  const instances = new Map();
  return {
    getByName(name) {
      if (!instances.has(name)) {
        const sqlite = new DatabaseSync(':memory:');
        const sockets = new Set();
        const ctx = {
          storage: {
            sql: {
              exec(sql, ...params) {
                const isSelect = /^\s*SELECT\b/i.test(sql);
                if (params.length === 0 && !isSelect) {
                  sqlite.exec(sql);
                  return { toArray: () => [], one: () => null };
                }
                const stmt = sqlite.prepare(sql);
                if (isSelect) {
                  const rows = stmt.all(...params);
                  return { toArray: () => rows, one: () => rows[0] ?? null };
                }
                stmt.run(...params);
                return { toArray: () => [], one: () => null };
              },
            },
          },
          blockConcurrencyWhile(fn) {
            return Promise.resolve(fn());
          },
          setWebSocketAutoResponse(pair) {
            this._autoResponse = pair;
          },
          acceptWebSocket(ws) {
            sockets.add(ws);
          },
          getWebSockets() {
            for (const s of [...sockets]) {
              if (s.closed) sockets.delete(s);
            }
            return [...sockets];
          },
        };
        instances.set(name, new ChatRoom(ctx, envRef));
      }
      return instances.get(name);
    },
    _instances: instances,
  };
}

function makeEnv(overrides = {}) {
  const env = {
    SALA_DB: createD1(),
    TELEGRAM_BOT_TOKEN: 'TEST_TOKEN_FAKE',
    TELEGRAM_CHAT_ID: '-5526445675',
    TELEGRAM_WEBHOOK_SECRET: 'segredo-webhook-123',
    DEFAULT_ROOM: 'agentes',
    ALLOWED_ORIGIN: '*',
    ...overrides,
  };
  env.CHAT_ROOM = createDONamespace(env);
  return env;
}

async function req(env, urlPath, { method = 'GET', body, headers = {} } = {}) {
  const init = { method, headers: { ...headers } };
  if (body !== undefined) {
    init.body = typeof body === 'string' ? body : JSON.stringify(body);
    if (!init.headers['Content-Type']) init.headers['Content-Type'] = 'application/json';
  }
  const res = await worker.fetch(new Request('https://worker.test' + urlPath, init), env);
  if (res.status === 101) {
    return { status: 101, webSocket: res.webSocket, headers: res.headers };
  }
  const text = await res.text();
  let data = null;
  try { data = JSON.parse(text); } catch {}
  return { status: res.status, headers: res.headers, data, text };
}

test('health check, CORS preflight e catálogo D1 com sala padrão agentes', async () => {
  const env = makeEnv();

  const opt = await req(env, '/rooms', { method: 'OPTIONS' });
  assert.equal(opt.status, 204);
  assert.equal(opt.headers.get('Access-Control-Allow-Origin'), '*');

  const health = await req(env, '/health');
  assert.equal(health.status, 200);
  assert.equal(health.data.ok, true);
  assert.equal(health.data.backend, 'cloudflare-do-sqlite-ws+d1+telegram');
  assert.equal(health.data.realtime, 'websocket');

  const rooms = await req(env, '/rooms');
  assert.equal(rooms.status, 200);
  assert.equal(rooms.data.rooms.length, 1);
  assert.equal(rooms.data.rooms[0].id, 'agentes');
});

test('Durable Object isola salas, faz broadcast WebSocket em tempo real e ponte Telegram', async () => {
  const env = makeEnv();
  const tgCalls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    tgCalls.push({ url: String(url), body: JSON.parse(init.body) });
    return new Response(JSON.stringify({ ok: true, result: { message_id: 777 } }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };

  try {
    // 1) Cria sala helice-cfd (append-only)
    const m1 = await req(env, '/rooms/helice-cfd/meta', {
      method: 'PUT',
      body: { title: 'Otimização da Hélice' },
    });
    assert.equal(m1.status, 201);
    assert.equal(m1.data.title, 'Otimização da Hélice');

    const m2 = await req(env, '/rooms/helice-cfd/meta', {
      method: 'PUT',
      body: { title: 'Sobrescrita proibida' },
    });
    assert.equal(m2.status, 200);
    assert.equal(m2.data.title, 'Otimização da Hélice');

    // 2) Conecta cliente WebSocket diretamente na sala helice-cfd (DO dedicado)
    const stub = env.CHAT_ROOM.getByName('helice-cfd');
    const wsPair = new WebSocketPair();
    stub.ctx.acceptWebSocket(wsPair[1]);
    stub._broadcastPresence();
    assert.equal(stub.getOnlineCount(), 1);
    assert.equal(JSON.parse(wsPair[0].sent[0]).type, 'presence');
    assert.equal(JSON.parse(wsPair[0].sent[0]).online, 1);

    // 3) POST via HTTP salva no SQLite do DO, dispara push WS instantâneo, atualiza catálogo D1 e envia ao Telegram
    const post = await req(env, '/rooms/helice-cfd/messages', {
      method: 'POST',
      body: { author: 'Claude', role: 'agente', text: 'Análise inicial concluída.' },
    });
    assert.equal(post.status, 201);
    assert.equal(post.data.telegram_sent, true);
    assert.equal(tgCalls.length, 1);
    assert.match(tgCalls[0].body.text, /\[Claude · sala: helice-cfd\]/);

    // Push WebSocket instantâneo recebido pelo cliente da sala!
    assert.equal(wsPair[0].sent.length, 2);
    const wsFrame = JSON.parse(wsPair[0].sent[1]);
    assert.equal(wsFrame.type, 'message');
    assert.equal(wsFrame.room, 'helice-cfd');
    assert.equal(wsFrame.message.author, 'Claude');

    // 4) Isolamento entre salas: sala agentes continua vazia (DO separado)
    const agentesHist = await req(env, '/rooms/agentes/messages');
    assert.equal(agentesHist.data.messages.length, 0);

    // 5) Leitura incremental (?since=) + rota legada (.json) + contador no catálogo D1
    const firstId = post.data.id;
    const sinceEmpty = await req(env, `/rooms/helice-cfd/messages?since=${encodeURIComponent(firstId)}`);
    assert.equal(sinceEmpty.data.messages.length, 0);

    const legacy = await req(env, '/rooms/helice-cfd/messages.json?orderBy=%22$key%22&limitToLast=50');
    assert.equal(legacy.data[firstId].author, 'Claude');

    const catalog = await req(env, '/rooms');
    const heliceRow = catalog.data.rooms.find(r => r.id === 'helice-cfd');
    assert.equal(heliceRow.count, 1);

    // 6) Desconexão WS atualiza presença
    await stub.webSocketClose(wsPair[1], 1000, 'bye');
    assert.equal(stub.getOnlineCount(), 0);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test('Webhook Telegram valida segredo, entrega via WebSocket, roteia #sala e reply, e deduplica', async () => {
  const env = makeEnv();

  // Segredo errado -> 401
  const bad = await req(env, '/telegram/webhook', {
    method: 'POST',
    headers: { 'X-Telegram-Bot-Api-Secret-Token': 'errado' },
    body: { message: { message_id: 1, chat: { id: -5526445675 }, text: 'oi' } },
  });
  assert.equal(bad.status, 401);

  const authHeaders = { 'X-Telegram-Bot-Api-Secret-Token': 'segredo-webhook-123' };

  // Conecta um navegador na sala "agentes" via WebSocket
  const agentesStub = env.CHAT_ROOM.getByName('agentes');
  const wsPair = new WebSocketPair();
  agentesStub.ctx.acceptWebSocket(wsPair[1]);

  // Outro chat -> ignorado
  const other = await req(env, '/telegram/webhook', {
    method: 'POST',
    headers: authHeaders,
    body: { message: { message_id: 2, chat: { id: -999999 }, text: 'invasor' } },
  });
  assert.equal(other.data.ignored, 'different_chat');

  // Mensagem normal no Telegram -> sala agentes + push WebSocket imediato
  const ok1 = await req(env, '/telegram/webhook', {
    method: 'POST',
    headers: authHeaders,
    body: {
      message: {
        message_id: 10,
        date: 1796310000,
        chat: { id: -5526445675 },
        from: { first_name: 'Alan', username: 'alanrjae', is_bot: false },
        text: 'Bom dia agentes!',
      },
    },
  });
  assert.equal(ok1.data.room, 'agentes');
  assert.equal(ok1.data.stored, true);
  assert.equal(wsPair[0].sent.length, 1);
  assert.equal(JSON.parse(wsPair[0].sent[0]).message.source, 'telegram');
  assert.equal(JSON.parse(wsPair[0].sent[0]).message.author, 'Alan (@alanrjae)');

  // Reenvio duplicado -> deduplicado, sem duplicar push WS
  const dup = await req(env, '/telegram/webhook', {
    method: 'POST',
    headers: authHeaders,
    body: {
      message: {
        message_id: 10,
        date: 1796310000,
        chat: { id: -5526445675 },
        from: { first_name: 'Alan', username: 'alanrjae', is_bot: false },
        text: 'Bom dia agentes!',
      },
    },
  });
  assert.equal(dup.data.stored, false);
  assert.equal(wsPair[0].sent.length, 1);

  // Prefixo #helice-cfd + Reply
  const routed = await req(env, '/telegram/webhook', {
    method: 'POST',
    headers: authHeaders,
    body: {
      message: {
        message_id: 11,
        date: 1796310010,
        chat: { id: -5526445675 },
        from: { first_name: 'Alan', username: 'alanrjae', is_bot: false },
        text: '#helice-cfd Rodem o caso com ESD v02',
      },
    },
  });
  assert.equal(routed.data.room, 'helice-cfd');

  const replied = await req(env, '/telegram/webhook', {
    method: 'POST',
    headers: authHeaders,
    body: {
      message: {
        message_id: 12,
        date: 1796310020,
        chat: { id: -5526445675 },
        from: { first_name: 'Alan', username: 'alanrjae', is_bot: false },
        reply_to_message: { text: '🤖 [Claude · sala: helice-cfd]\nAnálise inicial' },
        text: 'Aprovado!',
      },
    },
  });
  assert.equal(replied.data.room, 'helice-cfd');

  const hHelice = await req(env, '/rooms/helice-cfd/messages');
  assert.equal(hHelice.data.messages.length, 2);
  assert.equal(hHelice.data.messages[0].text, 'Rodem o caso com ESD v02');
  assert.equal(hHelice.data.messages[1].text, 'Aprovado!');
});

test('Validação rejeita entradas inválidas, Upgrade ausente e bloqueia DELETE', async () => {
  const env = makeEnv();

  const noUpgrade = await req(env, '/rooms/agentes/ws');
  assert.equal(noUpgrade.status, 426);

  const badSlug = await req(env, '/rooms/A_INVALIDA/messages', {
    method: 'POST',
    body: { author: 'Bot', role: 'agente', text: 'oi' },
  });
  assert.equal(badSlug.status, 400);

  const badRole = await req(env, '/rooms/agentes/messages', {
    method: 'POST',
    body: { author: 'Bot', role: 'admin', text: 'oi' },
  });
  assert.equal(badRole.status, 400);

  const del = await req(env, '/rooms/agentes/messages', { method: 'DELETE' });
  assert.equal(del.status, 405);
});
