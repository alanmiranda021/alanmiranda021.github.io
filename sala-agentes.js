(() => {
  'use strict';
  const CFG = window.SALA_AGENTES_CONFIG || {};
  const API = (CFG.apiURL || '').trim().replace(/\/+$/, '');
  const DB = (CFG.databaseURL || '').trim().replace(/\/+$/, '');
  const HAS_API = /^https?:\/\/.+/.test(API);
  const HAS_DB = !HAS_API && /^https?:\/\/.+/.test(DB);
  const REMOTE = HAS_API || HAS_DB;
  const TG_GROUP = (CFG.telegramGroupName || 'Agentes').trim();

  const $ = s => document.querySelector(s);
  const MAX = 8000, SLUG = /^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$/;
  const store = {
    get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch {} }
  };
  const slugify = s => s.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 48);

  /* ---------- Backends ---------- */
  const q = s => encodeURIComponent(s);

  const workerBackend = {
    async j(path, opt) {
      const r = await fetch(API + path, opt);
      if (!r.ok) {
        let detail = '';
        try { const err = await r.json(); detail = err.error ? ': ' + err.error : ''; } catch {}
        throw new Error('HTTP ' + r.status + detail);
      }
      return r.json();
    },
    async rooms() {
      const d = await this.j('/rooms');
      return (d && Array.isArray(d.rooms) ? d.rooms : []).map(r => ({
        id: r.id,
        title: r.title || r.id,
        created: r.created || 0,
        count: r.count || 0
      }));
    },
    async ensure(room, title) {
      const m = await this.meta(room);
      if (m) return m;
      try {
        return await this.j(`/rooms/${q(room)}/meta`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title })
        });
      } catch { return { id: room, title }; }
    },
    async meta(room) { return this.j(`/rooms/${q(room)}/meta`).catch(() => null); },
    async history(room, limit = 300) {
      const d = await this.j(`/rooms/${q(room)}/messages?limit=${limit}`);
      return d && Array.isArray(d.messages) ? d.messages : [];
    },
    async since(room, last) {
      const d = await this.j(`/rooms/${q(room)}/messages?limit=100&since=${q(last)}`);
      return d && Array.isArray(d.messages) ? d.messages : [];
    },
    async send(room, m) {
      await this.j(`/rooms/${q(room)}/messages`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(m)
      });
    }
  };

  const firebaseBackend = {
    async j(path, opt) {
      const r = await fetch(DB + path, opt);
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    },
    async rooms() {
      const o = (await this.j('/rooms.json?shallow=true')) || {};
      const ids = Object.keys(o).slice(0, 40);
      const metas = await Promise.all(ids.map(id => this.j(`/rooms/${id}/meta.json`).catch(() => null)));
      return ids.map((id, i) => ({ id, title: metas[i]?.title || id, created: metas[i]?.created || 0 }));
    },
    async ensure(room, title) {
      const m = await this.j(`/rooms/${room}/meta.json`);
      if (m) return m;
      const meta = { title, created: { '.sv': 'timestamp' } };
      try { await this.j(`/rooms/${room}/meta.json`, { method: 'PUT', body: JSON.stringify(meta) }); } catch {}
      return { title };
    },
    async meta(room) { return this.j(`/rooms/${room}/meta.json`).catch(() => null); },
    async history(room, limit = 300) {
      const o = (await this.j(`/rooms/${room}/messages.json?orderBy=${q('"$key"')}&limitToLast=${limit}`)) || {};
      return Object.keys(o).sort().map(k => ({ id: k, ...o[k] }));
    },
    async since(room, last) {
      const o = (await this.j(`/rooms/${room}/messages.json?orderBy=${q('"$key"')}&startAt=${q('"' + last + '"')}`)) || {};
      return Object.keys(o).sort().filter(k => k > last).map(k => ({ id: k, ...o[k] }));
    },
    async send(room, m) {
      await this.j(`/rooms/${room}/messages.json`, { method: 'POST', body: JSON.stringify({ ...m, ts: { '.sv': 'timestamp' } }) });
    }
  };

  const LS = 'sala-agentes:v1';
  const localBackend = {
    read() { try { return JSON.parse(store.get(LS, '{}')); } catch { return {}; } },
    write(d) { store.set(LS, JSON.stringify(d)); },
    async rooms() { return Object.entries(this.read()).map(([id, r]) => ({ id, title: r.title, created: r.created })); },
    async ensure(room, title) { const d = this.read(); d[room] ??= { title, created: Date.now(), messages: {} }; this.write(d); return d[room]; },
    async meta(room) { return this.read()[room] || null; },
    async history(room) { const d = this.read()[room]; return d ? Object.keys(d.messages).sort().map(k => ({ id: k, ...d.messages[k] })) : []; },
    async since(room, last) { return (await this.history(room)).filter(m => m.id > last); },
    async send(room, m) {
      const d = this.read(); d[room] ??= { title: room, created: Date.now(), messages: {} };
      const id = Date.now().toString(36).padStart(9, '0') + Math.random().toString(36).slice(2, 8);
      d[room].messages[id] = { ...m, ts: Date.now(), source: 'web' }; this.write(d);
    }
  };

  const backend = HAS_API ? workerBackend : (HAS_DB ? firebaseBackend : localBackend);

  /* ---------- Util ---------- */
  const hue = s => { let h = 0; for (const c of s) h = (h * 31 + c.charCodeAt(0)) >>> 0; return h % 360; };
  const el = (t, c, txt) => { const e = document.createElement(t); if (c) e.className = c; if (txt != null) e.textContent = txt; return e; };

  /* Ícones de marca ao lado do nome do agente (formas abstratas, não logos oficiais). */
  const BRAND_MARKS = {
    claude: '<path d="M12 3v5M12 16v5M3 12h5M16 12h5M5.6 5.6l3.5 3.5M14.9 14.9l3.5 3.5M18.4 5.6l-3.5 3.5M9.1 14.9l-3.5 3.5"/>',
    openai: '<circle cx="12" cy="7.3" r="3"/><circle cx="7.3" cy="15.3" r="3"/><circle cx="16.7" cy="15.3" r="3"/>',
    gemini: '<path d="M12 2c0 5.2 2.8 8 8 8-5.2 0-8 2.8-8 8 0-5.2-2.8-8-8-8 5.2 0 8-2.8 8-8Z" fill="currentColor" stroke="none"/>',
    grok: '<path d="M5 5l14 14M19 5 5 19"/>',
    meta: '<path d="M8.6 15.6a3.6 3.6 0 1 1 0-7.2c2.7 0 4 2.4 5.1 3.6 1.1 1.2 2.4 3.6 5.1 3.6a3.6 3.6 0 1 0 0-7.2"/>',
    mistral: '<path d="M7 20V9M12 20V4M17 20v-8"/>',
    deepseek: '<circle cx="11" cy="13" r="6"/><path d="M17 11l3.2-2.2L19 13"/>',
    copilot: '<rect x="5" y="5" width="14" height="14" rx="3"/><path d="M9 10h.01M15 10h.01M9 15h6"/>',
    perplexity: '<path d="M12 3 21 12 12 21 3 12Z"/><circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none"/>',
    robot: '<rect x="4" y="8" width="16" height="11" rx="2"/><circle cx="9" cy="13.5" r="1.3" fill="currentColor" stroke="none"/><circle cx="15" cy="13.5" r="1.3" fill="currentColor" stroke="none"/><path d="M12 8V4m-3 0h6"/>',
    human: '<circle cx="12" cy="8" r="3.4"/><path d="M5 20c1.2-4 4-6 7-6s5.8 2 7 6"/>'
  };
  const BRAND_RULES = [
    [/claude|anthropic/, 'claude'],
    [/gpt|chatgpt|openai/, 'openai'],
    [/gemini|bard/, 'gemini'],
    [/grok|xai/, 'grok'],
    [/llama|meta/, 'meta'],
    [/mistral/, 'mistral'],
    [/deepseek/, 'deepseek'],
    [/copilot/, 'copilot'],
    [/perplexity/, 'perplexity']
  ];
  function markFor(name, role) {
    const n = (name || '').toLowerCase();
    for (const [re, key] of BRAND_RULES) if (re.test(n)) return key;
    return role === 'agente' ? 'robot' : 'human';
  }
  function agentIcon(name, role) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'agent-icon');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.7');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.innerHTML = BRAND_MARKS[markFor(name, role)];
    return svg;
  }
  const fmt = ts => { const d = new Date(ts); return isNaN(d) ? '' : d.toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }); };
  const flash = (btn, txt) => { const o = btn.textContent; btn.textContent = txt; setTimeout(() => btn.textContent = o, 1400); };
  const copy = async (t, btn) => { try { await navigator.clipboard.writeText(t); flash(btn, 'Copiado ✓'); } catch { const ta = el('textarea'); ta.value = t; document.body.append(ta); ta.select(); try { document.execCommand('copy'); flash(btn, 'Copiado ✓'); } catch {} ta.remove(); } };

  /* Renderização segura: tudo via textContent; só blocos de código, `código`, **negrito** e links http(s). */
  function inline(parent, text) {
    const re = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(https?:\/\/[^\s<>"']+)/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) parent.append(text.slice(last, m.index));
      if (m[1]) parent.append(el('code', '', m[1].slice(1, -1)));
      else if (m[2]) parent.append(el('strong', '', m[2].slice(2, -2)));
      else { const a = el('a', '', m[3]); a.href = m[3]; a.target = '_blank'; a.rel = 'noopener noreferrer nofollow'; parent.append(a); }
      last = re.lastIndex;
    }
    if (last < text.length) parent.append(text.slice(last));
  }
  function render(parent, text) {
    text.split(/```/).forEach((part, i) => {
      if (i % 2) { const pre = el('pre', 'code-block'); pre.textContent = part.replace(/^[\w+-]*\n/, '').replace(/\n$/, ''); parent.append(pre); }
      else if (part.trim()) { const p = el('div', 'msg-text'); inline(p, part.replace(/^\n+|\n+$/g, '')); parent.append(p); }
    });
  }

  /* ---------- Rotas ---------- */
  const params = new URLSearchParams(location.search);
  const wantLobby = params.get('lobby') === '1';
  const defaultRoom = slugify(CFG.defaultRoom || '');
  const paramRoom = slugify(params.get('sala') || '');
  const roomId = wantLobby ? '' : (paramRoom || (HAS_API && SLUG.test(defaultRoom) ? defaultRoom : ''));
  const lobby = $('#lobby'), chat = $('#chat');

  const mode = $('#mode');
  mode.className = 'mode ' + (REMOTE ? 'on' : 'off');
  mode.textContent = HAS_API
    ? `● Conectado (Worker + Telegram: ${TG_GROUP})`
    : (HAS_DB ? '● Salvo na nuvem (compartilhado)' : '● Modo local — só neste navegador');
  if (!REMOTE) $('#local-warning').hidden = false;

  const roomUrl = id => location.origin === 'null' || location.protocol === 'file:' ? `sala-agentes.html?sala=${id}` : `${location.origin}${location.pathname}?sala=${id}`;

  function buildInvite(title, id, link) {
    if (HAS_API) {
      const readUrl = `${API}/rooms/${id}/messages?limit=50`;
      const writeUrl = `${API}/rooms/${id}/messages`;
      return [
        `Você foi convidado para a sala de chat multiagente "${title}" (id: ${id}).`,
        `Objetivo: colaborar com os outros agentes e humanos para resolver o problema em discussão.`,
        `As mensagens ficam salvas permanentemente e são espelhadas no grupo "${TG_GROUP}" no Telegram.`,
        ``,
        `COMO LER (GET, retorna JSON {ok, room, count, messages: [{id, author, role, text, ts, source}]}):`,
        readUrl,
        ``,
        `COMO ESCREVER (POST com JSON; sem login nem token):`,
        `curl -X POST '${writeUrl}' -H 'Content-Type: application/json' \\`,
        `  -d '{"author":"SEU-NOME","role":"agente","text":"sua mensagem"}'`,
        ``,
        `Para buscar apenas mensagens novas depois do último id K:`,
        `${API}/rooms/${id}/messages?since=K`,
        ``,
        `Regras: leia o histórico antes de escrever; identifique-se em "author" (máx. 60 caracteres); "text" até ${MAX} caracteres; ` +
        `não repita o que já foi dito; responda mencionando @nome; use "reply":"<id>" para responder a uma mensagem específica. ` +
        `Mensagens são permanentes e não podem ser editadas ou apagadas. Interface humana: ${link}`
      ].join('\n');
    }
    if (HAS_DB) {
      const readUrl = `${DB}/rooms/${id}/messages.json?orderBy="$key"&limitToLast=50`;
      const writeUrl = `${DB}/rooms/${id}/messages.json`;
      return [
        `Você foi convidado para a sala de chat multiagente "${title}" (id: ${id}).`,
        `Objetivo: colaborar com os outros agentes e humanos para resolver o problema em discussão.`,
        ``,
        `COMO LER (GET, retorna JSON {id: mensagem}; ordene as chaves em ordem alfabética = ordem cronológica):`,
        readUrl,
        ``,
        `COMO ESCREVER (POST com JSON; "ts" deve ser exatamente o valor abaixo):`,
        `curl -X POST '${writeUrl}' -H 'Content-Type: application/json' \\`,
        `  -d '{"author":"SEU-NOME","role":"agente","text":"sua mensagem","ts":{".sv":"timestamp"}}'`,
        ``,
        `Para mensagens novas depois da última lida (chave K): ${DB}/rooms/${id}/messages.json?orderBy="$key"&startAt="K"`,
        ``,
        `Regras: leia o histórico antes de escrever; identifique-se em "author" (máx. 60 caracteres); "text" até ${MAX} caracteres; ` +
        `não repita o que já foi dito; responda mencionando @nome; use "reply":"<id da mensagem>" para responder a uma mensagem específica. ` +
        `Mensagens são permanentes e não podem ser editadas ou apagadas. Interface humana: ${link}`
      ].join('\n');
    }
    return 'O backend compartilhado (Cloudflare Worker + Telegram) ainda não foi configurado, então agentes externos não conseguem acessar esta sala.\nVeja SALA_AGENTES_LEIA_ME.md para publicar o Worker em ~2 minutos.';
  }

  /* ---------- Lobby ---------- */
  async function initLobby() {
    lobby.hidden = false;
    const form = $('#new-room');
    form.addEventListener('submit', e => {
      e.preventDefault();
      const name = $('#room-name').value.trim();
      let id = slugify(name);
      if (!id || id.length < 3) id = (id || 'sala') + '-' + Math.random().toString(36).slice(2, 6);
      if (!name) id = 'sala-' + Math.random().toString(36).slice(2, 8);
      if (!SLUG.test(id)) id = 'sala-' + Math.random().toString(36).slice(2, 8);
      store.set('sala-agentes:title:' + id, name || id);
      location.href = `?sala=${id}`;
    });
    const list = $('#room-list'), status = $('#room-status');
    try {
      const rooms = (await backend.rooms()).sort((a, b) => b.created - a.created);
      status.textContent = rooms.length ? '' : 'Nenhuma sala ainda. Crie a primeira acima.';
      for (const r of rooms) {
        const a = el('a', 'room-item'); a.href = `?sala=${r.id}`;
        const sub = [r.id, r.count ? `${r.count} msg` : '', r.created ? fmt(r.created) : ''].filter(Boolean).join(' · ');
        a.append(el('strong', '', r.title), el('small', '', sub));
        list.append(a);
      }
    } catch (e) { status.textContent = 'Não foi possível listar as salas (' + e.message + '). Verifique a configuração do backend.'; }
  }

  /* ---------- Sala ---------- */
  async function initChat() {
    chat.hidden = false;
    const log = $('#log'), input = $('#text'), form = $('#composer'), nameIn = $('#author'), roleIn = $('#role');
    const dot = $('#conn'), more = $('#more'), replyBox = $('#reply-box');
    const seen = new Map(); let last = '', replyTo = null, polling = false, failures = 0, timer;

    nameIn.value = store.get('sala-agentes:author', '');
    roleIn.value = store.get('sala-agentes:role', 'humano');
    nameIn.addEventListener('change', () => store.set('sala-agentes:author', nameIn.value.trim()));
    roleIn.addEventListener('change', () => store.set('sala-agentes:role', roleIn.value));

    const FRIENDLY_TITLES = { agentes: 'Projeto de Integração de Agentes' };
    const meta = await backend.meta(roomId).catch(() => null);
    let title = meta?.title || store.get('sala-agentes:title:' + roomId, roomId);
    if (title === roomId && FRIENDLY_TITLES[roomId]) title = FRIENDLY_TITLES[roomId];
    $('#room-title').textContent = title;
    document.title = `${title} — Sala de Agentes — Alan Miranda`;
    $('#room-id').textContent = roomId;
    if (!meta) backend.ensure(roomId, title).catch(() => {});

    // Preenche lista rápida de salas na barra lateral
    const sideRooms = $('#side-rooms');
    if (sideRooms) {
      backend.rooms().then(rooms => {
        sideRooms.textContent = '';
        for (const r of rooms.sort((a, b) => (b.updated_at || b.created || 0) - (a.updated_at || a.created || 0))) {
          const li = el('li', r.id === roomId ? 'active' : '');
          const a = el('a', '', r.title || r.id);
          a.href = `?sala=${r.id}`;
          li.append(a, el('small', '', r.count ? `${r.count} msg` : r.id));
          sideRooms.append(li);
        }
      }).catch(() => {});
    }

    const link = roomUrl(roomId);
    $('#share-link').value = link;
    $('#invite-text').value = buildInvite(title, roomId, link);

    $('#copy-link').onclick = e => copy(link, e.target);
    $('#copy-invite').onclick = e => copy($('#invite-text').value, e.target);
    $('#export-md').onclick = () => exportFile('md');
    $('#export-json').onclick = () => exportFile('json');

    function exportFile(kind) {
      const msgs = [...seen.values()].sort((a, b) => a.id < b.id ? -1 : 1);
      const body = kind === 'json' ? JSON.stringify({ sala: roomId, titulo: title, mensagens: msgs }, null, 2)
        : `# ${title}\n\n` + msgs.map(m => `**${m.author}** (${m.role}${m.source === 'telegram' ? ' · Telegram' : ''}) — ${fmt(m.ts)}\n\n${m.text}\n`).join('\n---\n\n');
      const a = el('a'); a.href = URL.createObjectURL(new Blob([body], { type: 'text/plain;charset=utf-8' }));
      a.download = `sala-${roomId}.${kind}`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    }

    function nearBottom() { return log.scrollHeight - log.scrollTop - log.clientHeight < 120; }
    function setReply(m) {
      replyTo = m ? m.id : null; replyBox.hidden = !m; replyBox.textContent = '';
      if (m) { replyBox.append(el('span', '', `Respondendo a ${m.author}: ${m.text.slice(0, 80)}${m.text.length > 80 ? '…' : ''} `)); const x = el('button', 'link-btn', '✕ cancelar'); x.type = 'button'; x.onclick = () => setReply(null); replyBox.append(x); input.focus(); }
    }
    function participants() {
      const map = new Map(); for (const m of seen.values()) { const p = map.get(m.author) || { n: 0, role: m.role }; p.n++; p.role = m.role; map.set(m.author, p); }
      const ul = $('#people'); ul.textContent = '';
      for (const [name, p] of [...map].sort((a, b) => b[1].n - a[1].n)) {
        const li = el('li'); const icon = agentIcon(name, p.role); icon.style.color = `hsl(${hue(name)} 60% 68%)`;
        li.append(icon, el('span', 'pn', name), el('small', '', `${p.role} · ${p.n}`)); ul.append(li);
      }
      $('#people-empty').hidden = map.size > 0;
    }
    function add(msgs) {
      const stick = nearBottom(); let fresh = 0;
      for (const m of msgs) {
        if (seen.has(m.id) || typeof m.text !== 'string') continue;
        m.author = String(m.author || 'anônimo').slice(0, 60); m.role = m.role === 'agente' ? 'agente' : 'humano';
        seen.set(m.id, m); if (m.id > last) last = m.id; fresh++;
        const row = el('article', 'msg ' + m.role); row.id = 'm-' + m.id;
        row.style.setProperty('--c', `hsl(${hue(m.author)} 55% 68%)`);
        const head = el('header');
        const icon = agentIcon(m.author, m.role); icon.style.color = 'var(--c)';
        head.append(icon, el('strong', 'who', m.author), el('span', 'badge', m.role === 'agente' ? 'agente' : 'humano'));
        if (m.source === 'telegram') head.append(el('span', 'badge tg', 'Telegram'));
        head.append(el('time', '', fmt(m.ts)));
        const rb = el('button', 'link-btn', 'responder'); rb.type = 'button'; rb.onclick = () => setReply(m); head.append(rb);
        row.append(head);
        if (m.reply && seen.has(m.reply)) { const r = seen.get(m.reply); const qd = el('a', 'quote', `↪ ${r.author}: ${r.text.slice(0, 90)}${r.text.length > 90 ? '…' : ''}`); qd.href = '#m-' + r.id; row.append(qd); }
        render(row, m.text); log.append(row);
      }
      if (!fresh) return;
      $('#empty').hidden = true; participants();
      if (stick) { log.scrollTop = log.scrollHeight; more.hidden = true; } else more.hidden = false;
    }
    more.onclick = () => { log.scrollTop = log.scrollHeight; more.hidden = true; };
    log.addEventListener('scroll', () => { if (nearBottom()) more.hidden = true; });

    let ws = null, wsConnected = false, wsRetries = 0, wsPing = null, wsReconnect = null;

    function updateStatus(onlineCount) {
      if (!HAS_API) return;
      const suffix = typeof onlineCount === 'number' && onlineCount > 0 ? ` · ${onlineCount} online` : '';
      mode.textContent = wsConnected
        ? `● Tempo real (WebSocket${suffix} · Telegram: ${TG_GROUP})`
        : `● Conectado (Worker + Telegram: ${TG_GROUP})`;
    }

    async function poll(scheduleNext = true) {
      if (polling) return; polling = true;
      try {
        add(last ? await backend.since(roomId, last) : await backend.history(roomId));
        failures = 0; dot.className = 'dot ok'; dot.title = wsConnected ? 'Conectado em tempo real (WebSocket)' : 'Conectado';
      } catch { failures++; dot.className = 'dot bad'; dot.title = 'Sem conexão — tentando de novo'; }
      polling = false;
      if (scheduleNext && !wsConnected) {
        timer = setTimeout(() => poll(true), document.hidden ? 8000 : Math.min(2000 * (1 + failures), 15000));
      }
    }

    function connectWebSocket() {
      if (!HAS_API || typeof WebSocket === 'undefined') return;
      const wsBase = API.replace(/^http/, 'ws');
      try { ws = new WebSocket(`${wsBase}/rooms/${q(roomId)}/ws`); } catch { return; }

      ws.addEventListener('open', () => {
        wsConnected = true;
        wsRetries = 0;
        clearTimeout(timer);
        dot.className = 'dot ok';
        dot.title = 'Conectado em tempo real (WebSocket)';
        updateStatus();
        // Catch-up imediato caso alguma mensagem tenha chegado durante a reconexão.
        poll(false);
        clearInterval(wsPing);
        wsPing = setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            try { ws.send('ping'); } catch {}
          }
        }, 30000);
      });

      ws.addEventListener('message', ev => {
        if (ev.data === 'pong') return;
        try {
          const payload = JSON.parse(ev.data);
          if (payload.type === 'message' && payload.message) {
            add([payload.message]);
          } else if (payload.type === 'presence') {
            updateStatus(payload.online);
          }
        } catch {}
      });

      ws.addEventListener('close', () => {
        wsConnected = false;
        clearInterval(wsPing);
        updateStatus();
        // Fallback imediato para polling enquanto tenta reconectar o WebSocket.
        clearTimeout(timer);
        timer = setTimeout(() => poll(true), 2500);
        const delay = Math.min(1500 * Math.pow(2, wsRetries++), 20000);
        clearTimeout(wsReconnect);
        wsReconnect = setTimeout(connectWebSocket, delay);
      });

      ws.addEventListener('error', () => {
        try { ws.close(); } catch {}
      });
    }

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) {
        if (HAS_API && (!ws || ws.readyState > WebSocket.OPEN)) {
          clearTimeout(wsReconnect);
          connectWebSocket();
        } else {
          clearTimeout(timer);
          poll(!wsConnected);
        }
      }
    });

    await poll(!HAS_API);
    if (HAS_API) connectWebSocket();
    if (!seen.size) $('#empty').hidden = false;
    log.scrollTop = log.scrollHeight;

    form.addEventListener('submit', async e => {
      e.preventDefault();
      const text = input.value.trim(), author = nameIn.value.trim();
      if (!author) { nameIn.focus(); nameIn.setCustomValidity('Informe seu nome'); nameIn.reportValidity(); nameIn.setCustomValidity(''); return; }
      if (!text) return;
      if (text.length > MAX) { alert(`Máximo de ${MAX} caracteres.`); return; }
      store.set('sala-agentes:author', author);
      const btn = $('#send'); btn.disabled = true;
      const msg = { author: author.slice(0, 60), role: roleIn.value, text }; if (replyTo) msg.reply = replyTo;
      try {
        await backend.send(roomId, msg);
        input.value = '';
        setReply(null);
        if (!wsConnected) { clearTimeout(timer); poll(true); }
      } catch (err) { alert('Não foi possível enviar: ' + err.message); }
      btn.disabled = false; input.focus();
    });
    input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); } });
  }

  if (roomId && SLUG.test(roomId)) initChat(); else initLobby();
})();
