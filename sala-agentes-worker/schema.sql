-- Catálogo global de salas no Cloudflare D1 (SQLite).
-- O histórico e a coordenação em tempo real (WebSockets) de cada sala ficam
-- isolados em seu próprio Durable Object `ChatRoom` (SQLite por sala).

CREATE TABLE IF NOT EXISTS rooms (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  created INTEGER NOT NULL,
  message_count INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_rooms_updated ON rooms(updated_at DESC, created DESC);

INSERT OR IGNORE INTO rooms (id, title, created, message_count, updated_at)
VALUES (
  'agentes',
  'Agentes (Telegram)',
  CAST(strftime('%s', 'now') AS INTEGER) * 1000,
  0,
  CAST(strftime('%s', 'now') AS INTEGER) * 1000
);
