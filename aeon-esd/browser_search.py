import json
from pathlib import Path

import numpy as np

from conhecimento_e_aprendizado import MECANISMOS_CIENTIFICOS, consolidar_calibracao_cfd
from geometria_e_fisica_universal import Baseline, avaliar_hidrodinamica_universal, gerar_ou_mutar_spec
from map_elites_fisico import hash_quantizado_spec, reparar_spec_pre_avaliacao
from geometria_e_fisica_universal import construir_esd_universal_3d

config = json.loads(Path('dados/search_config_base.json').read_text(encoding='utf-8'))
baseline = Baseline(config['baseline'])
scenarios = {scenario['name']: scenario for scenario in config['scenarios']}
weights = consolidar_calibracao_cfd()['pesos_3d']
seed = int(np.random.SeedSequence().generate_state(1)[0])
rng = np.random.default_rng(seed)
total = scored = 0
seen = set()
best = []


def batch():
    global total, scored
    for _ in range(24):
        total += 1
        mechanism = MECANISMOS_CIENTIFICOS[int(rng.integers(len(MECANISMOS_CIENTIFICOS)))]
        parent = best[int(rng.integers(len(best)))][1] if best and rng.random() < .6 else None
        spec = gerar_ou_mutar_spec(rng, mechanism, parent=parent)
        spec, _ = reparar_spec_pre_avaliacao(spec, config['baseline'])
        key = hash_quantizado_spec(spec)
        if key in seen:
            continue
        if len(seen) >= 50000:
            seen.clear()
        seen.add(key)
        metrics = avaliar_hidrodinamica_universal(
            spec, config, baseline, scenarios['nominal'], scenarios['sem_recuperacao'], weights
        )
        if metrics is None:
            continue
        scored += 1
        best.append((float(metrics['hydro_score']), spec, metrics))
        best.sort(key=lambda entry: entry[0], reverse=True)
        del best[8:]
    return json.dumps({
        'seed': seed, 'total': total, 'scored': scored,
        'best': [
            {'id': spec['case_id'], 'form': spec['descricao_forma'], 'score': score,
             'saving': float(metrics['dPD_AMI_3d_pct']), 'power': float(metrics['PD_SP_W'])}
            for score, spec, metrics in best
        ],
    }, allow_nan=False)


def mesh_for(candidate_id):
    spec = next((spec for _, spec, _ in best if spec['case_id'] == candidate_id), None)
    if spec is None:
        return 'null'
    mesh = construir_esd_universal_3d(spec, config['baseline'])
    faces = mesh.faces
    stride = max(1, (len(faces) + 4999) // 5000)
    return json.dumps({'vertices': mesh.vertices.round(6).tolist(), 'faces': faces[::stride].tolist()})
