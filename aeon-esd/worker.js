async function run() {
  const runtime = 'https://cdn.jsdelivr.net/pyodide/v0.29.2/full/';
  importScripts(runtime + 'pyodide.js');
  const py = await loadPyodide({indexURL: runtime});
  await py.loadPackage(['numpy', 'sqlite3', 'micropip']);
  let meshRuntime;
  self.onmessage = async ({data}) => {
    if (!data.mesh) return;
    try {
      meshRuntime ??= py.runPythonAsync('import micropip\nawait micropip.install("trimesh==4.6.13")');
      await meshRuntime;
      const mesh = JSON.parse(py.runPython('mesh_for(' + JSON.stringify(data.mesh) + ')'));
      postMessage({meshId: data.mesh, mesh});
    } catch (error) {
      postMessage({meshId: data.mesh, meshError: String(error).split('\n').filter(Boolean).at(-1)});
    }
  };
  const files = [
    'geometria_e_fisica_universal.py', 'candidate_geometry.py', 'screening_model.py',
    'conhecimento_e_aprendizado.py', 'map_elites_fisico.py', 'browser_search.py',
    'dados/search_config_base.json', 'dados/hull_stern_profile.json',
    'dados/cfd_calibracao_unificada.json'
  ];
  const directory = py.runPython('import os\nos.getcwd()');
  py.FS.mkdirTree(directory + '/dados');
  await Promise.all(files.map(async file => {
    const response = await fetch(file);
    if (!response.ok) throw new Error(file + ' (' + response.status + ')');
    py.FS.writeFile(directory + '/' + file, new Uint8Array(await response.arrayBuffer()));
  }));
  py.runPython('from browser_search import batch, mesh_for');
  const next = () => {
    try {
      postMessage(JSON.parse(py.runPython('batch()')));
      setTimeout(next, 40);
    } catch (error) {
      postMessage({error: String(error).split('\n').filter(Boolean).at(-1)});
    }
  };
  next();
}
run().catch(error => postMessage({error: String(error).split('\n').filter(Boolean).at(-1)}));
