"""Motor Unificado de Dados Existentes, Artigos Cientificos e Auto-Aprendizado (ML Online).

Responsabilidades:
1. Consolida todos os dados reais ja existentes do projeto (Referencia Oficial LEDAV/COPPE AMI 7,69 rps,
   curva de aguas abertas SP286, perfil real de popa hull_stern_profile.json, todos os CFDs 3D OpenFOAM
   ja rodados e logs de malha/convergencia, alem de warm-start com os melhores candidatos 3D previos).
2. Conecta artigos cientificos reais (base local de 420+ artigos + OpenAlex + Crossref + arXiv ao vivo)
   a 10 Mecanismos Hidrodinamicos e Biomimeticos via Thompson Sampling Bandit (incluindo dutos redondos,
   quadrados/poligonais, ondulados, com furos/fendas de sangria de camada limite, escamas/riblets, etc.).
3. Treina continuamente um Ensemble Surrogate (Ridge + Random Fourier Features / RBF com incerteza UCB)
   para prever ganho propulsivo, estimar importancia de cada parametro e guiar mutacoes inteligentes.
"""
from __future__ import annotations

import csv
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import numpy as np


BASE_DIR = Path(__file__).resolve().parent
ESD_ROOT = BASE_DIR.parent
DADOS_DIR = BASE_DIR / "dados"
RESULTADOS_DIR = BASE_DIR / "resultados"
DB_PATH = DADOS_DIR / "memoria_autoaprendizado.sqlite"
ARTIGOS_JSON = DADOS_DIR / "artigos_cientificos.json"
CFD_JSON = DADOS_DIR / "cfd_calibracao_unificada.json"


# ==============================================================================
# 1. CATALOGO DE MECANISMOS CIENTIFICOS (ARTIGOS -> ACAO DIRETA NA GEOMETRIA)
# ==============================================================================
MECANISMOS_CIENTIFICOS = [
    {
        "id": "mewis_endplate",
        "nome": "Duto Pré-Swirl Assimétrico (Efeito Endplate)",
        "tag_forma": "redondo",
        "autores": "Mewis (2009); Mewis & Guiard (2011); Furcas & Gaggero (2021)",
        "keywords": ["pre-swirl", "mewis", "stator", "endplate", "asymmetric", "wake fraction"],
        "explicacao": (
            "Aloja aletas assimétricas (mais fortes a Bombordo, onde a pá do SP286 sobe contra a esteira lenta) "
            "dentro de um bocal convergente enxuto que suprime o vórtice de ponta e acelera o núcleo axial."
        ),
        "bias": {" topology": "anel_360", "p_shape": (1.85, 2.25), "duct_arc_deg": (340.0, 360.0), "hole_count": (0, 0), "scale_amp": (0.0, 0.005)},
    },
    {
        "id": "bleed_furos_venturi",
        "nome": "Duto/Aletas Perfurados com Sangria Venturi (Com Furos)",
        "tag_forma": "furos",
        "autores": "Slotted Hydrofoil & Boundary-Layer Bleed Shroud Literature; Chang (1976); Celik (2007)",
        "keywords": ["slotted", "perforated", "bleed", "suction", "boundary layer control", "ventilation", "porous", "slot"],
        "explicacao": (
            "Introduz furos/fendas passivas hidrodinâmicas atravessando a parede do duto/raiz para aliviar a "
            "queda de pressão estática sob a abóbada de popa (reduzindo a sucção ΔRc no casco) e reenergizar a camada limite."
        ),
        "bias": {"hole_count": (6, 16), "hole_radius_ratio": (0.14, 0.26), "hole_elongation": (1.1, 2.0)},
    },
    {
        "id": "escamas_riblets_tubarao",
        "nome": "Micro-Escamas e Dentículos de Tubarão (Com Escamas / Riblets)",
        "tag_forma": "escamas",
        "autores": "Bechert et al. (1997, JFM); Walsh (1983, NASA); Wen, Weaver & Lauder (2014, J. Exp. Biol.)",
        "keywords": ["shark skin", "denticle", "riblet", "scale", "biomimetic drag reduction", "micro-groove", "skin friction"],
        "explicacao": (
            "Esculpe escamas imbricadas / riblets longitudinais inspirados em dentículos dérmicos de tubarão-mako "
            "para afastar vórtices turbulentos da parede, reduzindo o atrito viscoso Cf e atrasando separação."
        ),
        "bias": {"scale_amp": (0.008, 0.024), "scale_rows": (8, 18), "scale_cols": (16, 36)},
    },
    {
        "id": "tuberculos_ondulado_3d",
        "nome": "Ondulação 3D Total e Tubérculos de Baleia Jubarte",
        "tag_forma": "ondulado",
        "autores": "Fish & Battle (1995); Miklosovic et al. (2004, Phys. Fluids); Serrated TE Hydrofoils",
        "keywords": ["tubercle", "humpback", "wavy", "undulated", "serrated", "leading edge", "stall delay", "corrugated"],
        "explicacao": (
            "Combina tubérculos senoidais no bordo de ataque, aletas ondulares na envergadura, serrilhas no bordo "
            "de fuga e anel corrugado para gerar pares de vórtices contra-rotativos que adiam o estol hidrodinâmico."
        ),
        "bias": {"le_wave_amp": (0.05, 0.12), "span_wave_amp": (0.018, 0.045), "duct_wave_amp": (0.05, 0.14), "te_serration_amp": (0.02, 0.06)},
    },
    {
        "id": "quadrado_squircle_boxfish",
        "nome": "Bocal Quadrado/Poligonal Suave Bio-Inspirado (Peixe-Cofre / Squircle)",
        "tag_forma": "quadrado",
        "autores": "Bartol et al. (2003, Boxfish Vortex Stabilization); Non-Circular & Square Lobed Nozzles",
        "keywords": ["boxfish", "square", "rectangular", "non-circular", "polygonal", "superellipse", "corner vortex"],
        "explicacao": (
            "Explora seções superelípticas quadradas, retangulares arredondadas e poligonais (p = 2.8 a 6.5) que "
            "encaixam na esteira em 'V' sob a popa sem tocar o casco, gerando vórtices estabilizadores nos cantos suaves."
        ),
        "bias": {"p_shape": (2.9, 6.0), "n_poly": (4, 6), "poly_amp": (0.02, 0.09)},
    },
    {
        "id": "lobulado_oito_misturador",
        "nome": "Duto Bilobado em '8' / Multilobado Misturador de Esteira",
        "tag_forma": "lobulado",
        "autores": "Schneekluth (1986); Lobed Mixer Nozzle Hydrodynamics; Bilobed Wake Equalizer",
        "keywords": ["lobed", "mixer", "wake equalizing", "schneekluth", "elliptical", "bilobed"],
        "explicacao": (
            "Amassa o duto nas laterais rápidas (3h e 9h) e expande no topo lento (12h), injetando momento axial "
            "de alta energia diretamente no déficit de esteira sem bloquear o escoamento limpo lateral."
        ),
        "bias": {"pinch_a2": (0.10, 0.25), "lobe_a3": (0.02, 0.10), "top_a1": (0.04, 0.11)},
    },
    {
        "id": "crescent_nautilus_voluta",
        "nome": "Semi-Duto Crescent & Voluta Espiral de Náutilo",
        "tag_forma": "espiral",
        "autores": "Crescent Partial Pre-Swirl Ducts; Logarithmic Spiral Volute Hydrodynamics; CFD R2 Audit",
        "keywords": ["crescent", "partial duct", "half duct", "volute", "spiral", "semi-duct"],
        "explicacao": (
            "Cobre apenas o setor superior-bombordo (130° a 270°) com raio em espiral logarítmica, cortando em até "
            "70% a área projetada de bloqueio e a sucção no casco enquanto foca na sombra lenta da popa."
        ),
        "bias": {"duct_arc_deg": (145.0, 265.0), "spiral_b": (0.03, 0.12)},
    },
    {
        "id": "barbatana_aberta_split_tip",
        "nome": "Estator Aberto Biomimético com Barbatanas Falcadas e Pontas Fendidas",
        "tag_forma": "aberto",
        "autores": "Tuna/Cetacean Lunate Fin Propulsion; Split Wingtip Vortex Diffusion; EP1955944A1",
        "keywords": ["flipper", "winglet", "split tip", "open stator", "lunate", "falcate", "pre-swirl stator"],
        "explicacao": (
            "Elimina completamente o arrasto de anel usando barbatanas falcadas curvas com winglets ou pontas "
            "fendidas de águia (split-tips) para difundir o vórtice de ponta livre com bloqueio frontal mínimo."
        ),
        "bias": {"has_duct": 0, "fin_style": "barbatana", "split_tip": 1},
    },
    {
        "id": "bianel_coaxial_escalonado",
        "nome": "Bi-Anel Coaxial Escalonado (Multi-Elemento de Alta Eficiência)",
        "tag_forma": "bianel",
        "autores": "Multi-Element Slotted Annular Airfoils; Tandem Nozzle Acceleration Theory",
        "keywords": ["tandem", "multi-element", "coaxial", "slotted nozzle", "shroud", "high lift"],
        "explicacao": (
            "Adiciona um micro-anel secundário interno/escalonado (efeito slat/flap multi-elemento) que acelera o "
            "núcleo interno da esteira em dois estágios suaves sem descolamento viscoso."
        ),
        "bias": {"bi_ring_enabled": 1, "duct_convergence_deg": (4.2, 8.5)},
    },
    {
        "id": "hibrido_total_quimera",
        "nome": "Fusão Livre Multi-Morfologia (Quimera Hidrodinâmica)",
        "tag_forma": "hibrido_total",
        "autores": "Síntese Evolutiva Irrestrita + Calibração RANS Aframax SP286 (ITTC-78 / 2024)",
        "keywords": ["hybrid", "optimization", "machine learning", "evolutionary", "self-propulsion", "ittc"],
        "explicacao": (
            "Combina livremente qualquer seção transversal (redonda, quadrada, lobulada, espiral), ondulações 3D, "
            "furos de alívio e escamas biomiméticas guiada diretamente pelo gradiente do modelo de auto-aprendizado."
        ),
        "bias": {"free_chimera": 1},
    },
]

CONSULTAS_LITERATURA_WEB = [
    "energy saving device ship propeller pre-swirl duct CFD",
    "Mewis duct wake equalizing duct tanker self-propulsion",
    "slotted hydrofoil boundary layer bleed marine duct stall",
    "perforated nozzle shroud drag suction reduction hydrodynamics",
    "shark skin denticle riblet turbulent drag reduction marine",
    "biomimetic fish scale hydrofoil boundary layer separation",
    "humpback whale tubercles marine propeller stator hydrofoil",
    "non-circular square superellipse lobed nozzle wake mixing",
    "boxfish carapace vortex stabilization hydrodynamic drag",
    "serrated trailing edge hydrofoil vortex shedding marine",
    "split wingtip winglet marine hydrofoil induced drag",
    "asymmetric pre-swirl stator Aframax VLCC ITTC-78",
]


# ==============================================================================
# 2. DADOS EXISTENTES DO NAVIO, REFERENCIA LEDAV E CASOS CFD REAIS
# ==============================================================================
CASOS_CFD_BASE = [
    {
        "case_id": "Baseline_AMI_R1b_SemESD",
        "origem": "00_LEIA-ME.md / METODOLOGIA_COMPARACAO_ESD_v2.md (LEDAV/COPPE/UFRJ)",
        "tipo": "referencia_ami_sem_esd",
        "metodo": "oficial_AMI",
        "valid_for_training": False,
        "cfd_dPD_ami_pct": 0.0,
        "cfd_PD_W": 30.83,
        "cfd_n_SP_rps": 7.69,
        "cfd_dRc_N": 0.0,
        "cfd_Resd_N": 0.0,
        "cfd_dT_N": 0.0,
        "notas": "Referencia oficial unica do TCC (pacote alunos, 7,69 rps): malha deslizante AMI (pimpleFoam, R1b), T=23,10 N, R=39,13 N, Q=0,638 Nm, PD_ref=30,83 W, RT0=34,03 N, w_TM=0,380, t=0,221, eta_R=0,988, eta_0=0,528, eta_H=1,257, eta_D=0,656.",
    },
]

def auditar_logs_openfoam(esd_root: Path = ESD_ROOT) -> dict:
    """Varre automaticamente 03_casos_OpenFOAM e 04_resultados em busca de logs e series de forcas reais."""
    achados = []
    max_non_ortho = 0.0
    max_skew = 0.0
    erros_fatais = 0

    for pasta_nome in ("03_casos_OpenFOAM", "04_resultados"):
        pasta = esd_root / pasta_nome
        if not pasta.is_dir():
            continue
        for logp in sorted(pasta.rglob("log.*")):
            if not logp.is_file() or logp.stat().st_size > 25_000_000:
                continue
            try:
                txt = logp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = logp.relative_to(esd_root).as_posix()
            m_no = re.findall(r"Mesh non-orthogonality Max:\s*([0-9.]+)", txt)
            if m_no:
                val = float(m_no[-1])
                max_non_ortho = max(max_non_ortho, val)
                achados.append({"arquivo": rel, "metrica": "non_orthogonality", "valor": round(val, 2)})
            m_sk = re.findall(r"Max skewness\s*=\s*([0-9.]+)", txt)
            if m_sk:
                val_s = float(m_sk[-1])
                max_skew = max(max_skew, val_s)
                achados.append({"arquivo": rel, "metrica": "skewness", "valor": round(val_s, 3)})
            fatals = re.findall(r"(?:FOAM FATAL[^\n]*|Number of illegal faces:\s*[1-9][0-9]*)", txt)
            if fatals:
                erros_fatais += len(fatals)
                achados.append({"arquivo": rel, "metrica": "alerta_cfd", "detalhe": fatals[-1][:140]})

    return {
        "atualizado": datetime.now().isoformat(timespec="seconds"),
        "logs_lidos": len(achados),
        "max_non_orthogonality": round(max_non_ortho, 2),
        "max_skewness": round(max_skew, 3),
        "alertas_detectados": erros_fatais,
        "amostras": achados[:20],
    }


def consolidar_calibracao_cfd() -> dict:
    """Consolida APENAS casos oficiais AMI (exclui MRF da base oficial) + ajuste de nivel/forma AMI."""
    casos_map = {c["case_id"]: dict(c) for c in CASOS_CFD_BASE}

    # Incorpora apenas casos adicionais marcados como metodo == 'oficial_AMI' salvos pelo usuario
    if CFD_JSON.is_file():
        try:
            d = json.loads(CFD_JSON.read_text(encoding="utf-8"))
            for c in d.get("cases", []):
                cid = c.get("case_id")
                if cid and cid not in casos_map and c.get("metodo") == "oficial_AMI":
                    casos_map[cid] = c
        except Exception:
            pass

    validos_ami = [
        c for c in casos_map.values()
        if c.get("metodo") == "oficial_AMI"
        and c.get("tipo") != "referencia_ami_sem_esd"
        and c.get("valid_for_training", True)
        and "features_3d" in c
    ]
    n_ami_esd = len(validos_ami)

    # Priors fisicos conservadores na escala oficial AMI (sem contaminacao MRF)
    pesos = {
        "n_cfd_cases": n_ami_esd,
        "metodo_oficial": "oficial_AMI",
        "status_escala": (
            f"Calibrado em escala oficial AMI ({n_ami_esd} caso(s) AMI com ESD)"
            if n_ami_esd > 0
            else "Referencia oficial AMI (7,69 rps, 30,83 W) — aguardando 1o caso oficial AMI com ESD"
        ),
        "w_suction_hull": 0.85,
        "w_port_wake": 0.42,
        "w_skeg_pen": 1.45,
        "w_inner_conv": 0.14,
        "ami_level_offset_pct": 0.0,
    }

    if n_ami_esd >= 1:
        # Com 1..2 casos AMI: ajusta o nivel medio oficial AMI
        diffs = [float(c.get("cfd_dPD_ami_pct", 0.0)) - float(c.get("pred_dPD_ami_pct", c.get("cfd_dPD_ami_pct", 0.0))) for c in validos_ami]
        pesos["ami_level_offset_pct"] = round(float(np.clip(np.mean(diffs), -2.0, 2.0)), 4)

    if n_ami_esd >= 3:
        # Com 3+ casos AMI de geometrias diferentes: treina tambem a forma 3D direto no AMI
        X, y = [], []
        for c in validos_ami:
            f = c["features_3d"]
            prox = (
                max(0.0, (f.get("duct_in_m", 5.10) - 5.05) / 0.70)
                + max(0.0, f.get("dz_m", 0.0) / 0.12)
                + 0.5 * max(0.0, (f.get("duct_len_m", 0.70) - 0.65) / 0.30)
            )
            X.append([
                prox,
                float(f.get("port_fin_frac", 0.5)),
                float(f.get("skeg_fin_frac", 0.0)),
                min(2.0, max(0.0, float(f.get("dr_inner_mm", 0.5)))),
            ])
            y.append(float(c.get("cfd_dPD_ami_pct", 0.0)))
        Xn = np.asarray(X, dtype=float)
        yn = np.asarray(y, dtype=float)
        beta = np.linalg.solve(Xn.T @ Xn + 2.0 * np.eye(4), Xn.T @ yn)
        pesos["w_suction_hull"] = round(float(np.clip(0.5 * 0.85 + 0.5 * max(0.20, -beta[0]), 0.30, 1.30)), 4)
        pesos["w_port_wake"] = round(float(np.clip(0.5 * 0.42 + 0.5 * max(0.12, beta[1]), 0.20, 0.85)), 4)
        pesos["w_skeg_pen"] = round(float(np.clip(0.5 * 1.45 + 0.5 * max(0.50, -beta[2]), 0.80, 2.50)), 4)
        pesos["w_inner_conv"] = round(float(np.clip(0.5 * 0.14 + 0.5 * max(0.02, beta[3]), 0.04, 0.28)), 4)

    diag_logs = auditar_logs_openfoam()
    payload = {
        "updated": datetime.now().isoformat(timespec="seconds"),
        "metodo_oficial": "oficial_AMI",
        "pesos_3d": pesos,
        "diagnostico_openfoam": diag_logs,
        "cases": list(casos_map.values()),
    }
    DADOS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CFD_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CFD_JSON)
    return payload

# ==============================================================================
# 3. EXTRACAO DE FEATURES NUMERICAS (30 DIMENSOES GEOMETRICAS COMPLETAS)
# ==============================================================================
FEATURE_NAMES = [
    "has_duct", "p_shape", "n_poly", "poly_amp", "aspect_yz",
    "pinch_a2", "lobe_a3", "top_a1", "asym_b1", "spiral_b",
    "duct_arc_deg", "phi_crown_deg", "x_over_D", "duct_length_ship_m", "duct_in_ship_m",
    "duct_convergence_deg", "azim_conv_var", "dy_ship_m", "dz_ship_m", "duct_tilt_deg",
    "duct_camber", "duct_thickness", "duct_wave_amp", "corrugation_amp",
    "hole_count", "hole_radius_ratio", "scale_amp", "scale_rows",
    "n_fins", "fin_camber", "fin_thickness", "fin_sweep_deg",
    "le_wave_amp", "te_serration_amp", "span_wave_amp", "mean_chord_m", "mean_pitch_deg", "port_fin_frac",
]

FEATURE_SCALES = np.array([
    (0.0, 1.0), (1.2, 6.5), (0.0, 8.0), (0.0, 0.12), (0.72, 1.28),
    (0.0, 0.28), (0.0, 0.15), (-0.05, 0.15), (-0.08, 0.08), (0.0, 0.15),
    (90.0, 360.0), (-90.0, 180.0), (-0.28, -0.15), (0.38, 0.92), (4.20, 5.55),
    (2.0, 11.5), (0.0, 0.45), (-0.12, 0.12), (-0.04, 0.10), (-1.0, 4.5),
    (0.008, 0.048), (0.070, 0.140), (0.0, 0.16), (0.0, 0.06),
    (0.0, 20.0), (0.0, 0.30), (0.0, 0.030), (0.0, 24.0),
    (0.0, 7.0), (0.012, 0.050), (0.060, 0.135), (-5.0, 26.0),
    (0.0, 0.14), (0.0, 0.08), (0.0, 0.05), (0.10, 0.55), (-11.0, -2.0), (0.0, 1.0),
], dtype=float)


def spec_to_vector(spec: dict) -> np.ndarray:
    """Converte qualquer especificacao geometrica universal em vetor normalizado [0, 1]^38."""
    fins = spec.get("fins", [])
    n_f = len(fins)
    if n_f > 0:
        mean_c = float(np.mean([f.get("chord_root_ship_m", 0.25) for f in fins]))
        mean_p = float(np.mean([f.get("pitch_deg", -6.0) for f in fins]))
        port_cnt = sum(1 for f in fins if 10.0 <= (f.get("az_deg", 0.0) % 360.0) <= 145.0)
        port_frac = port_cnt / n_f
    else:
        mean_c, mean_p, port_frac = 0.0, 0.0, 0.0

    raw = np.array([
        float(spec.get("has_duct", 1)),
        float(spec.get("p_shape", 2.0)),
        float(spec.get("n_poly", 0)),
        float(spec.get("poly_amp", 0.0)),
        float(spec.get("aspect_yz", 1.0)),
        float(spec.get("pinch_a2", 0.0)),
        float(spec.get("lobe_a3", 0.0)),
        float(spec.get("top_a1", 0.0)),
        float(spec.get("asym_b1", 0.0)),
        float(spec.get("spiral_b", 0.0)),
        float(spec.get("duct_arc_deg", 360.0)),
        float(spec.get("phi_crown_deg", 30.0)),
        float(spec.get("x_over_D", -0.18)),
        float(spec.get("duct_length_ship_m", 0.70)),
        float(spec.get("duct_in_ship_m", 5.05)),
        float(spec.get("duct_convergence_deg", 5.5)),
        float(spec.get("azim_conv_var", 0.20)),
        float(spec.get("dy_ship_m", 0.0)),
        float(spec.get("dz_ship_m", 0.03)),
        float(spec.get("duct_tilt_deg", 2.0)),
        float(spec.get("duct_camber", 0.022)),
        float(spec.get("duct_thickness", 0.095)),
        float(spec.get("duct_wave_amp", 0.04)),
        float(spec.get("corrugation_amp", 0.0)),
        float(spec.get("hole_count", 0)),
        float(spec.get("hole_radius_ratio", 0.0)),
        float(spec.get("scale_amp", 0.0)),
        float(spec.get("scale_rows", 0)),
        float(n_f),
        float(spec.get("fin_camber", 0.030)),
        float(spec.get("fin_thickness", 0.085)),
        float(spec.get("fin_sweep_deg", 12.0)),
        float(spec.get("le_wave_amp", 0.05)),
        float(spec.get("te_serration_amp", 0.0)),
        float(spec.get("span_wave_amp", 0.02)),
        mean_c,
        mean_p,
        port_frac,
    ], dtype=float)

    lo = FEATURE_SCALES[:, 0]
    hi = FEATURE_SCALES[:, 1]
    return np.clip((raw - lo) / np.maximum(hi - lo, 1e-9), 0.0, 1.0)


# ==============================================================================
# 4. MOTOR DE ARTIGOS CIENTIFICOS + BANDIT CONTEXTUAL + SURROGATE ML ONLINE
# ==============================================================================
class CerebroCientificoML:
    """Reune Biblioteca de Artigos + Bandit de Mecanismos + Surrogate Ridge/RFF Online."""

    def __init__(self):
        DADOS_DIR.mkdir(parents=True, exist_ok=True)
        RESULTADOS_DIR.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.cfd_data = consolidar_calibracao_cfd()
        self.artigos = self._carregar_artigos_iniciais()
        self.mecanismos_stats = self._inicializar_bandits()
        self._vincular_artigos_aos_mecanismos()

        # Surrogate Ensemble (Ridge + 4 cabecas RFF para media e incerteza UCB)
        self.X_mem: list[np.ndarray] = []
        self.y_mem: list[float] = []
        self.ancestrais_seed: list[dict] = []
        self.r2_score: float = 0.0
        self.feature_importance: list[dict] = []
        self._ridge_w: np.ndarray | None = None
        self._ridge_b: float = 0.0
        self._rff_heads: list[tuple[np.ndarray, np.ndarray, np.ndarray, float]] = []
        self._rng = np.random.default_rng(20261124)
        self._init_sqlite()
        self._warm_start_dados_existentes()
        self.retreinar_surrogate()

    def _init_sqlite(self):
        con = sqlite3.connect(str(DB_PATH))
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute("PRAGMA synchronous=NORMAL;")
        con.execute("PRAGMA temp_store=MEMORY;")
        con.execute("PRAGMA cache_size=-1048576;")   # 1 GiB de cache SQLite direto em RAM
        con.execute("PRAGMA mmap_size=2147483648;")  # 2 GiB memory-mapped I/O
        con.execute(
            """CREATE TABLE IF NOT EXISTS candidatos_3d (
                case_id TEXT PRIMARY KEY,
                timestamp TEXT,
                round INTEGER,
                mecanismo_id TEXT,
                tag_forma TEXT,
                score REAL,
                dpd_ami_pct REAL,
                d_etad_mrf_pct REAL,
                pd_sp_w REAL,
                spec_json TEXT,
                metrics_json TEXT
            )"""
        )
        con.commit()
        con.close()

    def _carregar_artigos_iniciais(self) -> dict[str, dict]:
        papers = {}
        # 1) Bibliografia base curada
        bib_p = DADOS_DIR / "bibliografia_base.json"
        if bib_p.is_file():
            try:
                b = json.loads(bib_p.read_text(encoding="utf-8"))
                for r in b.get("references", []):
                    pid = r.get("id") or r.get("title", "")[:40]
                    papers[pid] = {
                        "id": pid,
                        "title": r.get("title", ""),
                        "year": r.get("year", 2020),
                        "cited_by_count": 150,
                        "doi": r.get("url") or r.get("path", ""),
                        "source": "Bibliografia Base do Projeto",
                        "application": r.get("application", ""),
                    }
            except Exception:
                pass

        # 2) 420+ artigos coletados na web anteriormente
        if ARTIGOS_JSON.is_file():
            try:
                w = json.loads(ARTIGOS_JSON.read_text(encoding="utf-8"))
                for p in w.get("papers", []):
                    pid = p.get("id")
                    if pid and pid not in papers:
                        papers[pid] = p
            except Exception:
                pass
        return papers

    def _inicializar_bandits(self) -> dict[str, dict]:
        stats = {}
        for m in MECANISMOS_CIENTIFICOS:
            stats[m["id"]] = {
                "id": m["id"],
                "nome": m["nome"],
                "tag_forma": m["tag_forma"],
                "autores": m["autores"],
                "explicacao": m["explicacao"],
                "alpha": 2.0,          # Prior otimista Beta(2, 2) para explorar tudo
                "beta": 2.0,
                "usos": 0,
                "melhor_dpd_pct": -99.0,
                "media_score": 0.0,
                "artigos_vinculados": [],
            }
        return stats

    def _vincular_artigos_aos_mecanismos(self):
        for st in self.mecanismos_stats.values():
            st["artigos_vinculados"] = []
        for p in sorted(self.artigos.values(), key=lambda x: x.get("cited_by_count") or 0, reverse=True):
            texto = f"{p.get('title', '')} {p.get('query', '')} {p.get('application', '')}".lower()
            for m in MECANISMOS_CIENTIFICOS:
                if any(kw in texto for kw in m["keywords"]):
                    lst = self.mecanismos_stats[m["id"]]["artigos_vinculados"]
                    if len(lst) < 8:
                        lst.append({
                            "title": p.get("title", ""),
                            "year": p.get("year"),
                            "citations": p.get("cited_by_count", 0),
                            "url": p.get("doi") or p.get("id", ""),
                        })

    def _warm_start_dados_existentes(self):
        """Carrega os melhores candidatos ja validados anteriormente (SQLite + CSV seed + campeoes)."""
        # 1) Do proprio SQLite se ja rodou antes (ate 25.000 amostras em RAM!)
        con = sqlite3.connect(str(DB_PATH))
        rows = con.execute("SELECT spec_json, score FROM candidatos_3d ORDER BY score DESC LIMIT 25000").fetchall()
        con.close()
        for sj, sc in rows:
            try:
                sp = json.loads(sj)
                self.X_mem.append(spec_to_vector(sp))
                self.y_mem.append(float(sc))
            except Exception:
                pass

        # 2) Do CSV historico (calibracao_candidatos_seed.csv) se a memoria ainda estiver pequena
        seed_csv = DADOS_DIR / "calibracao_candidatos_seed.csv"
        if len(self.X_mem) < 300 and seed_csv.is_file():
            try:
                with seed_csv.open(encoding="utf-8", errors="ignore") as f:
                    reader = csv.DictReader(f)
                    loaded = []
                    for r in reader:
                        try:
                            sc = float(r.get("score", -9.0))
                            sp = {}
                            for k, v in r.items():
                                if k and k.startswith("spec_") and v not in (None, ""):
                                    key_clean = k[5:]
                                    if key_clean == "fins":
                                        sp["fins"] = json.loads(v)
                                    elif v in ("True", "False"):
                                        sp[key_clean] = (v == "True")
                                    else:
                                        try:
                                            sp[key_clean] = float(v) if ("." in v or "e" in v.lower()) else int(v)
                                        except ValueError:
                                            sp[key_clean] = v
                            if sp.get("fins"):
                                loaded.append((sc, sp))
                        except Exception:
                            continue
                # Pega top 500 + 250 da cauda para o ML saber distinguir regioes boas e ruins!
                loaded.sort(key=lambda x: x[0], reverse=True)
                for _, sp_top in loaded[:18]:
                    sp_norm = dict(sp_top)
                    sp_norm.setdefault("has_duct", 1)
                    sp_norm.setdefault("n_poly", 0)
                    sp_norm.setdefault("poly_amp", 0.0)
                    sp_norm.setdefault("lobe_a3", 0.0)
                    sp_norm.setdefault("corrugation_amp", 0.0)
                    sp_norm.setdefault("corrugation_n", 8)
                    sp_norm.setdefault("te_serration_amp", 0.0)
                    sp_norm.setdefault("hole_count", 0)
                    sp_norm.setdefault("hole_radius_ratio", 0.0)
                    sp_norm.setdefault("hole_elongation", 1.2)
                    sp_norm.setdefault("fin_holes", 0)
                    sp_norm.setdefault("scale_amp", 0.0)
                    sp_norm.setdefault("scale_rows", 0)
                    sp_norm.setdefault("scale_cols", 0)
                    sp_norm.setdefault("bi_ring_enabled", 0)
                    self.ancestrais_seed.append(sp_norm)
                amostra = loaded  # Carrega TODAS as amostras existentes em RAM!
                for sc, sp in amostra:
                    self.X_mem.append(spec_to_vector(sp))
                    self.y_mem.append(float(sc))
            except Exception:
                pass

        # 3) Tambem carrega o campeao universal previo se existir em campeaoes/
        champ_lider = ESD_ROOT / "campeaoes" / "esd_universal_campeao" / "lider.json"
        if champ_lider.is_file():
            try:
                d_ch = json.loads(champ_lider.read_text(encoding="utf-8"))
                sp_u = d_ch.get("parameters_universal")
                if isinstance(sp_u, dict) and sp_u.get("fins"):
                    sp_u.setdefault("has_duct", 1)
                    sp_u.setdefault("n_poly", 0)
                    sp_u.setdefault("poly_amp", 0.0)
                    sp_u.setdefault("lobe_a3", 0.0)
                    sp_u.setdefault("corrugation_amp", 0.0)
                    sp_u.setdefault("corrugation_n", 8)
                    sp_u.setdefault("te_serration_amp", 0.0)
                    sp_u.setdefault("hole_count", 0)
                    sp_u.setdefault("hole_radius_ratio", 0.0)
                    sp_u.setdefault("hole_elongation", 1.2)
                    sp_u.setdefault("fin_holes", 0)
                    sp_u.setdefault("scale_amp", 0.0)
                    sp_u.setdefault("scale_rows", 0)
                    sp_u.setdefault("scale_cols", 0)
                    sp_u.setdefault("bi_ring_enabled", 0)
                    self.ancestrais_seed.insert(0, sp_u)
            except Exception:
                pass

    def escolher_mecanismo(self, rng: np.random.Generator, filtro_forma: str = "livre") -> dict:
        """Seleciona um mecanismo cientifico via Thompson Sampling (ou respeita filtro escolhido na UI)."""
        with self.lock:
            candidatos = MECANISMOS_CIENTIFICOS
            if filtro_forma and filtro_forma != "livre":
                filtrados = [m for m in MECANISMOS_CIENTIFICOS if m["tag_forma"] == filtro_forma]
                if filtrados:
                    candidatos = filtrados

            melhor_m = candidatos[0]
            melhor_theta = -1.0
            for m in candidatos:
                st = self.mecanismos_stats[m["id"]]
                # Bonus sutil para mecanismos com muitos artigos cientificos ainda pouco testados
                lit_boost = 0.25 if (len(st["artigos_vinculados"]) >= 3 and st["usos"] < 25) else 0.0
                theta = float(rng.beta(st["alpha"] + lit_boost, st["beta"]))
                if theta > melhor_theta:
                    melhor_theta = theta
                    melhor_m = m
            return melhor_m

    def registrar_resultado(self, case_id: str, rd: int, mecanismo_id: str, tag_forma: str,
                            spec: dict, met: dict, salvar_db: bool = True):
        """Atualiza Bandit cientifico e memoria do Surrogate ML com novo candidato avaliado."""
        sc = float(met["hydro_score"])
        dpd = float(met["dPD_AMI_3d_pct"])
        vec = spec_to_vector(spec)

        with self.lock:
            self.X_mem.append(vec)
            self.y_mem.append(sc)
            if len(self.X_mem) > 65000:
                # Memoria expandida de alta capacidade em RAM (60.000 vetores ativos)
                self.X_mem = self.X_mem[-60000:]
                self.y_mem = self.y_mem[-60000:]

            st = self.mecanismos_stats.get(mecanismo_id)
            if st is not None:
                st["usos"] += 1
                st["media_score"] = round(((st["usos"] - 1) * st["media_score"] + sc) / st["usos"], 4)
                if dpd > st["melhor_dpd_pct"]:
                    st["melhor_dpd_pct"] = round(dpd, 4)
                # Recompensa sigmoide centrada em dPD > +0.10% (economia liquida positiva!)
                reward = 1.0 / (1.0 + math.exp(-4.0 * (dpd - 0.10)))
                st["alpha"] = min(60.0, 0.992 * st["alpha"] + reward)
                st["beta"] = min(60.0, 0.992 * st["beta"] + (1.0 - reward))

        if salvar_db:
            try:
                con = sqlite3.connect(str(DB_PATH), timeout=8.0)
                con.execute("PRAGMA temp_store=MEMORY;")
                con.execute("PRAGMA cache_size=-524288;")
                con.execute(
                    """INSERT OR REPLACE INTO candidatos_3d
                       (case_id, timestamp, round, mecanismo_id, tag_forma, score, dpd_ami_pct,
                        d_etad_mrf_pct, pd_sp_w, spec_json, metrics_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        case_id,
                        datetime.now().isoformat(timespec="seconds"),
                        rd,
                        mecanismo_id,
                        tag_forma,
                        round(sc, 5),
                        round(dpd, 5),
                        round(float(met.get("dEtaD_MRF_3d_pct", 0.0)), 5),
                        round(float(met.get("PD_SP_W", 30.83)), 4),
                        json.dumps(spec, ensure_ascii=False),
                        json.dumps(met, ensure_ascii=False),
                    ),
                )
                # Retem ate 100.000 candidatos validados aproveitando os 20 GB de RAM
                if rd % 200 == 0:
                    con.execute(
                        """DELETE FROM candidatos_3d WHERE case_id NOT IN (
                               SELECT case_id FROM candidatos_3d ORDER BY score DESC LIMIT 80000
                           ) AND case_id NOT IN (
                               SELECT case_id FROM candidatos_3d ORDER BY timestamp DESC LIMIT 20000
                           )"""
                    )
                con.commit()
                con.close()
            except Exception:
                pass

    def retreinar_surrogate(self):
        """Treina Ridge + Ensemble RFF (aproximacao GP-RBF) para previsao + incerteza UCB."""
        with self.lock:
            n = len(self.X_mem)
            if n < 35:
                return
            X = np.vstack(self.X_mem)
            y = np.asarray(self.y_mem, dtype=float)

        # Clip outliers extremos de penalidade para nao distorcer regressao
        y_clipped = np.clip(y, np.percentile(y, 5), np.max(y))
        xm = X.mean(axis=0)
        ym = float(y_clipped.mean())
        Xc = X - xm
        yc = y_clipped - ym

        # 1) Modelo Ridge interpretavel (importancia direcional dos parametros)
        d = X.shape[1]
        lam_r = max(1.5, 0.015 * n)
        w_ridge = np.linalg.solve(Xc.T @ Xc + lam_r * np.eye(d), Xc.T @ yc)

        # 2) Ensemble de 8 cabecas Random Fourier Features de Alta Resolucao (256 harmonicos RBF em RAM)
        n_rff = 256
        gamma = 1.4
        heads = []
        preds_all = []
        # Se X for muito grande, treina sobre os ate 20.000 mais recentes + melhores para resposta instantanea
        if n > 20000:
            top_idx = np.argsort(y_clipped)[-10000:]
            rec_idx = np.arange(n - 10000, n)
            use_idx = np.unique(np.concatenate([top_idx, rec_idx]))
            Xt, yt = X[use_idx], y_clipped[use_idx]
        else:
            Xt, yt = X, y_clipped
        nt = len(Xt)
        for h_idx in range(8):
            rng_h = np.random.default_rng(1000 + h_idx * 37)
            idx_boot = rng_h.integers(0, nt, size=nt)
            Xb, yb = Xt[idx_boot], yt[idx_boot]
            W = rng_h.normal(0.0, math.sqrt(2.0 * gamma), size=(d, n_rff))
            b_ph = rng_h.uniform(0.0, 2.0 * math.pi, size=n_rff)
            Z = math.sqrt(2.0 / n_rff) * np.cos(Xb @ W + b_ph)
            ybm = float(yb.mean())
            theta = np.linalg.solve(Z.T @ Z + 1.2 * np.eye(n_rff), Z.T @ (yb - ybm))
            heads.append((W, b_ph, theta, ybm))
            Z_full = math.sqrt(2.0 / n_rff) * np.cos(Xt @ W + b_ph)
            preds_all.append(Z_full @ theta + ybm)

        y_hat = np.mean(preds_all, axis=0)
        ss_res = float(np.sum((yt - y_hat) ** 2))
        ss_tot = float(np.sum((yt - float(yt.mean())) ** 2)) + 1e-12
        r2 = max(0.0, min(0.999, 1.0 - ss_res / ss_tot))

        # Ranking de importancia dos parametros
        order = np.argsort(np.abs(w_ridge))[::-1]
        imp = []
        for idx in order[:10]:
            imp.append({
                "parametro": FEATURE_NAMES[idx],
                "efeito": round(float(w_ridge[idx]), 4),
                "direcao": "aumentar ajuda" if w_ridge[idx] > 0 else "reduzir ajuda",
            })

        with self.lock:
            self._ridge_w = w_ridge
            self._ridge_b = ym - float(xm @ w_ridge)
            self._rff_heads = heads
            self.r2_score = round(r2, 4)
            self.feature_importance = imp

    def pontuar_ucb_lote(self, specs: list[dict], kappa_ucb: float = 0.35) -> np.ndarray:
        """Avalia centenas de candidatos em microssegundos via Ensemble RFF retornando media + kappa*incerteza."""
        with self.lock:
            heads = list(self._rff_heads)
        if not heads or not specs:
            return np.zeros(len(specs), dtype=float)
        X = np.vstack([spec_to_vector(s) for s in specs])
        n_rff = heads[0][0].shape[1]
        scale = math.sqrt(2.0 / n_rff)
        preds = np.zeros((len(heads), len(specs)), dtype=float)
        for i, (W, b_ph, theta, ybm) in enumerate(heads):
            Z = scale * np.cos(X @ W + b_ph)
            preds[i] = Z @ theta + ybm
        mu = preds.mean(axis=0)
        sig = preds.std(axis=0)
        return mu + kappa_ucb * sig

    def buscar_novos_artigos_web(self, query_idx: int = 0) -> tuple[int, int, str]:
        """Consulta OpenAlex + arXiv para expandir continuamente a biblioteca cientifica."""
        q = CONSULTAS_LITERATURA_WEB[query_idx % len(CONSULTAS_LITERATURA_WEB)]
        novos = 0

        # 1) OpenAlex API
        try:
            url = (
                f"https://api.openalex.org/works?search={urllib.parse.quote(q)}"
                "&per-page=8&sort=cited_by_count:desc"
            )
            req = urllib.request.Request(
                url, headers={"User-Agent": "ESD-Infinite-Discovery/4.0 (mailto:esd@ufrj.local)"}
            )
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8", errors="replace"))
            with self.lock:
                for w in data.get("results", []):
                    wid = w.get("id", "")
                    if wid and wid not in self.artigos and w.get("title"):
                        self.artigos[wid] = {
                            "id": wid,
                            "title": w.get("title", ""),
                            "year": w.get("publication_year"),
                            "cited_by_count": w.get("cited_by_count", 0),
                            "doi": w.get("doi") or wid,
                            "query": q,
                            "source": "OpenAlex",
                        }
                        novos += 1
        except Exception:
            pass

        # 2) arXiv API (preprints recentes de mecanica dos fluidos / hidrodinamica)
        if query_idx % 2 == 1:
            try:
                arq = urllib.parse.quote(f"all:{q}")
                url_ax = f"http://export.arxiv.org/api/query?search_query={arq}&start=0&max_results=4"
                req_ax = urllib.request.Request(url_ax, headers={"User-Agent": "ESD-Infinite-Discovery/4.0"})
                with urllib.request.urlopen(req_ax, timeout=8) as r:
                    xml_txt = r.read().decode("utf-8", errors="replace")
                root = ET.fromstring(xml_txt)
                ns = {"a": "http://www.w3.org/2005/Atom"}
                with self.lock:
                    for entry in root.findall("a:entry", ns):
                        aid = (entry.findtext("a:id", "", ns) or "").strip()
                        title = " ".join((entry.findtext("a:title", "", ns) or "").split())
                        pub = (entry.findtext("a:published", "", ns) or "")[:4]
                        if aid and title and aid not in self.artigos:
                            self.artigos[aid] = {
                                "id": aid,
                                "title": title,
                                "year": int(pub) if pub.isdigit() else 2025,
                                "cited_by_count": 5,
                                "doi": aid,
                                "query": q,
                                "source": "arXiv Fluid Dynamics",
                            }
                            novos += 1
            except Exception:
                pass

        with self.lock:
            if novos > 0:
                self._vincular_artigos_aos_mecanismos()
                papers_sorted = sorted(
                    self.artigos.values(), key=lambda x: (x.get("cited_by_count") or 0), reverse=True
                )
                payload = {
                    "updated": datetime.now().isoformat(timespec="seconds"),
                    "count": len(papers_sorted),
                    "papers": papers_sorted,
                }
                tmp = ARTIGOS_JSON.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
                tmp.replace(ARTIGOS_JSON)
            total = len(self.artigos)

        return total, novos, q

    def snapshot_estado(self) -> dict:
        with self.lock:
            mecs = sorted(
                self.mecanismos_stats.values(),
                key=lambda x: (x["melhor_dpd_pct"] if x["usos"] > 0 else -50.0),
                reverse=True,
            )
            top_papers = sorted(
                self.artigos.values(), key=lambda x: (x.get("cited_by_count") or 0), reverse=True
            )[:35]
            return {
                "n_amostras_ml": len(self.X_mem),
                "r2_surrogate": self.r2_score,
                "importancia_parametros": list(self.feature_importance),
                "n_artigos": len(self.artigos),
                "artigos_destaque": top_papers,
                "mecanismos": mecs,
                "cfd_calibracao": self.cfd_data,
            }
