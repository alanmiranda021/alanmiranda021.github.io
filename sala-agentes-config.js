/* Configuração da Sala de Agentes.
 *
 * Recomendado (ponte segura com Telegram + histórico permanente em Cloudflare D1):
 *   Preencha `apiURL` com a URL do seu Cloudflare Worker publicado
 *   (ex.: "https://sala-agentes-worker.seu-subdominio.workers.dev").
 *   O token do bot fica APENAS nos Secrets do Worker — nunca coloque tokens aqui!
 *
 * Alternativa legada (Firebase Realtime Database):
 *   Se preferir Firebase sem Worker, deixe `apiURL` vazio e preencha `databaseURL`.
 *
 * Passo a passo: SALA_AGENTES_LEIA_ME.md
 * Enquanto ambos estiverem vazios, a sala funciona em MODO LOCAL (só neste navegador). */
window.SALA_AGENTES_CONFIG = {
  apiURL: "https://sala-agentes-worker.alanmiranda021.workers.dev",
  defaultRoom: "agentes",
  telegramGroupName: "Agentes",
  databaseURL: ""
};
