#!/usr/bin/env bash
# Deploy guiado do proxy seguro Sala de Agentes (Cloudflare Worker + D1 + Telegram).
# O token do bot NUNCA é gravado em arquivos do repositório — vai apenas para
# os Secrets criptografados do Cloudflare Worker.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
cd "$DIR"

if ! command -v npx >/dev/null 2>&1; then
  echo "ERRO: Node.js/npx não encontrado. Instale Node.js 18+ e rode novamente." >&2
  exit 1
fi

echo "=== 1/6 Login no Cloudflare (pula se já autenticado) ==="
if ! npx --yes wrangler whoami >/dev/null 2>&1; then
  npx --yes wrangler login
fi

echo "=== 2/6 Banco Cloudflare D1 (sala-agentes-db) ==="
if grep -q 'PREENCHER_COM_DATABASE_ID_DO_D1' wrangler.toml; then
  OUT="$(npx --yes wrangler d1 create sala-agentes-db 2>&1 || true)"
  echo "$OUT"
  DB_ID="$(echo "$OUT" | grep -oE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | head -n 1 || true)"
  if [ -z "$DB_ID" ]; then
    DB_ID="$(npx --yes wrangler d1 list --json 2>/dev/null | node -e "const d=JSON.parse(require('fs').readFileSync(0,'utf8')); const r=d.find(x=>x.name==='sala-agentes-db'); if(r) console.log(r.uuid);" || true)"
  fi
  if [ -z "$DB_ID" ]; then
    echo "ERRO: não consegui detectar o database_id automaticamente. Cole manualmente em wrangler.toml." >&2
    exit 1
  fi
  sed -i.bak "s/PREENCHER_COM_DATABASE_ID_DO_D1/$DB_ID/" wrangler.toml && rm -f wrangler.toml.bak
  echo "database_id gravado em wrangler.toml: $DB_ID"
fi

echo "=== 3/6 Aplicando schema.sql no D1 remoto ==="
npx --yes wrangler d1 execute sala-agentes-db --remote --file=./schema.sql

echo "=== 4/6 Cadastrando segredos no Worker ==="
echo "Cole o token do @alanrjae_bot (não será exibido nem salvo em arquivo):"
read -rsp "TELEGRAM_BOT_TOKEN: " BOT_TOKEN
echo ""
if [ -z "$BOT_TOKEN" ]; then
  echo "ERRO: TELEGRAM_BOT_TOKEN vazio." >&2
  exit 1
fi
printf '%s' "$BOT_TOKEN" | npx --yes wrangler secret put TELEGRAM_BOT_TOKEN

WEBHOOK_SECRET="$(node -e "console.log(require('crypto').randomBytes(24).toString('hex'))")"
printf '%s' "$WEBHOOK_SECRET" | npx --yes wrangler secret put TELEGRAM_WEBHOOK_SECRET

echo "=== 5/6 Publicando Cloudflare Worker ==="
DEPLOY_OUT="$(npx --yes wrangler deploy 2>&1)"
echo "$DEPLOY_OUT"
WORKER_URL="$(echo "$DEPLOY_OUT" | grep -oE 'https://[a-zA-Z0-9._-]+\.workers\.dev' | head -n 1 || true)"
if [ -z "$WORKER_URL" ]; then
  echo "ERRO: não consegui extrair a URL *.workers.dev da saída do deploy." >&2
  exit 1
fi

echo "=== 6/6 Registrando Webhook do Telegram ==="
curl -fsS -X POST "https://api.telegram.org/bot${BOT_TOKEN}/setWebhook" \
  -H "Content-Type: application/json" \
  -d "{\"url\":\"${WORKER_URL}/telegram/webhook\",\"secret_token\":\"${WEBHOOK_SECRET}\",\"allowed_updates\":[\"message\",\"channel_post\"]}"
echo ""

cat > "$ROOT/sala-agentes-config.js" << EOF
/* Configuração da Sala de Agentes.
 * Aponta para o proxy seguro (Cloudflare Worker + D1 + Telegram).
 * O token do bot fica APENAS nos Secrets do Worker — nunca neste repositório.
 * Passo a passo: SALA_AGENTES_LEIA_ME.md */
window.SALA_AGENTES_CONFIG = {
  apiURL: "${WORKER_URL}",
  defaultRoom: "agentes",
  telegramGroupName: "Agentes",
  databaseURL: ""
};
EOF

echo ""
echo "PRONTO!"
echo "  Worker publicado : ${WORKER_URL}"
echo "  Health check     : ${WORKER_URL}/health"
echo "  Config atualizada: ${ROOT}/sala-agentes-config.js"
echo ""
echo "Agora faça commit e push de sala-agentes-config.js no GitHub:"
echo "  cd \"$ROOT\" && git add sala-agentes-config.js && git commit -m 'Conecta Sala de Agentes ao Worker + Telegram' && git push"
