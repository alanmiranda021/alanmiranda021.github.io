const start = document.querySelector('#start');
const stop = document.querySelector('#stop');
const status = document.querySelector('#status');
const ranking = document.querySelector('#ranking');
let worker;
let selected, requested, latest;
function select(id) {
  if (!id || requested) return;
  selected = requested = id;
  document.querySelector('#mesh-status').textContent = 'Gerando malha de ' + id + '…';
  worker.postMessage({mesh:id});
}
function end(message) {
  worker?.terminate();
  start.disabled = false;
  stop.disabled = true;
  status.textContent = message;
}
function begin() {
  selected = requested = latest = null;
  ranking.replaceChildren();
  start.disabled = true;
  stop.disabled = false;
  status.textContent = 'Carregando Python e o modelo de busca…';
  worker = new Worker('aeon-esd/worker.js');
  worker.onerror = () => end('Não foi possível carregar a busca. Verifique a conexão e tente novamente.');
  worker.onmessage = ({data}) => {
    if (data.meshId) {
      requested = null;
      document.querySelector('#mesh-status').textContent = data.mesh ? data.meshId : (data.meshError || 'Candidato saiu do ranking. Selecione outro.');
      if (data.mesh) window.dispatchEvent(new CustomEvent('esd-mesh', {detail:data.mesh}));
      else selected = null;
      return;
    }
    if (data.error) {
      end('Falha ao iniciar ou executar a busca: ' + data.error);
      return;
    }
    status.textContent = `${data.total.toLocaleString('pt-BR')} candidatos gerados · ${data.scored.toLocaleString('pt-BR')} pontuados · semente ${data.seed}`;
    latest = data.best[0]?.id;
    if (!selected) select(latest);
    ranking.replaceChildren(...data.best.map(candidate => {
      const item = document.createElement('li');
      item.textContent = `${candidate.form} · ${candidate.id} · score ${candidate.score.toFixed(3)} · economia prevista ${candidate.saving.toFixed(3)}% · ${candidate.power.toFixed(3)} W`;
      const button = document.createElement('button');
      button.textContent = 'Ver em 3D';
      button.onclick = () => select(candidate.id);
      item.append(' ', button);
      return item;
    }));
  };
}
start.onclick = begin;
stop.onclick = () => end('Busca parada. O último ranking permanece disponível.');
begin();
