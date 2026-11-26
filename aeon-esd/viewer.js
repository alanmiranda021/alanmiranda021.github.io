const canvas = document.querySelector('#mesh');
const ctx = canvas.getContext('2d');
const spinButton = document.querySelector('#spin');
let model, yaw = 0, pitch = .4, spin = true, dragging = false;
window.addEventListener('esd-mesh', ({detail}) => {
  const center = [0,1,2].map(axis => {
    let min = Infinity, max = -Infinity;
    for (const point of detail.vertices) {
      min = Math.min(min, point[axis]);
      max = Math.max(max, point[axis]);
    }
    return (min + max) / 2;
  });
  const points = detail.vertices.map(point => point.map((x,i) => x-center[i]));
  const radius = points.reduce((max,p) => Math.max(max,Math.hypot(...p)), 0);
  model = {points, faces:detail.faces, scale:canvas.height*.43/Math.max(radius, .00001)};
});
spinButton.onclick = () => {
  spin = !spin;
  spinButton.setAttribute('aria-pressed', spin);
};
canvas.onpointerdown = event => {
  dragging = true;
  canvas.setPointerCapture(event.pointerId);
};
canvas.onlostpointercapture = () => { dragging = false; };
canvas.onpointermove = event => {
  if (!dragging) return;
  yaw += event.movementX*.012;
  pitch += event.movementY*.012;
};
function draw() {
  ctx.clearRect(0,0,canvas.width,canvas.height);
  if (model) {
    if (spin && !dragging) yaw += .012;
    const c = Math.cos(yaw), s = Math.sin(yaw), p = Math.cos(pitch), q = Math.sin(pitch);
    const points = model.points.map(([x,y,z]) => {
      const front = x*s+y*c;
      return [x*c-y*s,z*p-front*q,z*q+front*p];
    });
    const triangles = model.faces.map(face => face.map(i => points[i]));
    triangles.sort((a,b) => (a[0][2]+a[1][2]+a[2][2])-(b[0][2]+b[1][2]+b[2][2]));
    for (const [a,b,c] of triangles) {
      const shade = (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);
      ctx.beginPath();
      [a,b,c].forEach(([x,y],i) => ctx[i ? 'lineTo' : 'moveTo'](canvas.width/2+x*model.scale, canvas.height/2-y*model.scale));
      ctx.closePath();
      ctx.fillStyle = shade > 0 ? '#5aa99f' : '#377178';
      ctx.fill();
      ctx.strokeStyle = '#8acca94d';
      ctx.stroke();
    }
  }
  requestAnimationFrame(draw);
}
draw();

const form = document.querySelector('#papers');
const paperStatus = document.querySelector('#papers-status');
const paperResults = document.querySelector('#paper-results');
let request;
async function search(event) {
  event?.preventDefault();
  request?.abort();
  const controller = new AbortController();
  request = controller;
  const query = new FormData(form).get('query').trim();
  if (!query) return;
  paperResults.replaceChildren();
  paperStatus.textContent = 'Consultando OpenAlex…';
  try {
    const params = new URLSearchParams({search:query, per_page:8, select:'id,title,doi,publication_year'});
    let works, source = 'OpenAlex';
    try {
      const response = await fetch('https://api.openalex.org/works?' + params, {signal:controller.signal});
      if (!response.ok) throw new Error('HTTP ' + response.status);
      works = (await response.json()).results;
    } catch (error) {
      if (controller.signal.aborted) return;
      source = 'Crossref';
      paperStatus.textContent = 'Consultando Crossref…';
      const fallback = new URLSearchParams({'query.bibliographic':query, rows:8, select:'DOI,title,published'});
      const response = await fetch('https://api.crossref.org/works?' + fallback, {signal:controller.signal});
      if (!response.ok) throw new Error('HTTP ' + response.status);
      works = (await response.json()).message.items.map(work => ({
        title:work.title?.[0] ?? work.DOI, doi:'https://doi.org/' + work.DOI,
        publication_year:work.published?.['date-parts']?.[0]?.[0]
      }));
    }
    if (request !== controller) return;
    for (const work of works) {
      const item = document.createElement('li');
      const link = document.createElement('a');
      link.href = work.doi?.startsWith('https://doi.org/') ? work.doi : work.id;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = work.title;
      item.append(link, work.publication_year ? ' · ' + work.publication_year : '');
      paperResults.append(item);
    }
    paperStatus.textContent = works.length + ' referências via ' + source + '. A pertinência de cada resultado precisa ser revisada.';
  } catch (error) {
    if (request === controller) paperStatus.textContent = 'Consulta indisponível (' + error.message + '). Tente novamente.';
  }
}
form.addEventListener('submit',search);
search();
