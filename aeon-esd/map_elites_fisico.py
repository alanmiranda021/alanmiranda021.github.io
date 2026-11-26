#!/usr/bin/env python3
"""
map_elites_fisico.py — Modulo compartilhavel (LAB-LOCAL <-> LAB-12N)
Contem:
  1. reparar_spec_pre_avaliacao(): reparo geometrico deterministico ANTES da avaliacao
     (folga AMI, estol de aletas, convergencia interna do duto e anti-ressonancia Z=4).
  2. hash_quantizado_spec(): deduplicacao em grade 1e-4 antes da avaliacao.
  3. MapElitesFisico: arquivo MAP-Elites por descritores fisicos
     (dRc_N x pre_swirl x cobertura_angular), mantendo em cada celula:
       - media
       - Recomendado = media - sigma  (robusto para selecao conservadora de CFD)
       - Aposta      = media + sigma  (informativo / aprendizado ativo)

Sem dependencias externas (apenas biblioteca padrao Python) para uso direto
tanto no INICIAR_BUSCA_INFINITA_ESD quanto no INICIAR_OTIMIZADOR_MOJO_ESD.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any


def reparar_spec_pre_avaliacao(
    spec: dict[str, Any],
    baseline_cfg: dict[str, Any],
    gap_min_mm: float = 6.8,
) -> tuple[dict[str, Any], list[str]]:
    """
    Repara a geometria ANTES da avaliacao fisica/3D para zerar descartes triviais.
    Regra de governanca: o candidato avaliado e exportado e SEMPRE o ja reparado,
    com case_id recalculado sobre os parametros finais.
    """
    sp = dict(spec)
    if "fins" in sp and isinstance(sp["fins"], list):
        sp["fins"] = [dict(f) for f in sp["fins"]]

    reparos: list[str] = []
    lam = float(baseline_cfg.get("scale", baseline_cfg.get("scale_lambda", 32.7273)))
    D_model = float(baseline_cfg.get("diameter_m", float(baseline_cfg.get("D_ship_m", 7.25)) / lam))
    x_prop_model = float(baseline_cfg.get("propeller_center_model_m", [0.300972, 0.0, 0.122222])[0])
    x_rotor_front = float(baseline_cfg.get("rotor_front_model_m", 0.3199))
    r_hub_ship = float(baseline_cfg.get("hub_radius_ship_m", 0.70))

    has_duct = bool(sp.get("has_duct", 1))
    fins = sp.get("fins", [])

    # 1) Reparo de convergencia interna e diametro de saida do duto
    if has_duct:
        d_in = float(sp.get("duct_in_ship_m", 5.05))
        d_len = float(sp.get("duct_length_ship_m", 0.70))
        conv = float(sp.get("duct_convergence_deg", 5.0))
        d_out_min = 2.0 * r_hub_ship + 0.60
        d_out = d_in - 2.0 * d_len * math.tan(math.radians(conv))
        if d_out < d_out_min:
            max_conv = math.degrees(math.atan(max(0.02, (d_in - d_out_min) / max(0.15, 2.0 * d_len))))
            conv = round(max(1.5, min(conv, max_conv)), 2)
            sp["duct_convergence_deg"] = conv
            reparos.append("conv_dout")
        # Garante convergencia interna real >= 0.65 mm no modelo (~0.043 m raio navio)
        dr_ship = d_len * math.tan(math.radians(conv))
        if dr_ship < 0.045:
            conv_min = math.degrees(math.atan(0.048 / max(0.20, d_len)))
            sp["duct_convergence_deg"] = round(max(conv, conv_min), 2)
            reparos.append("dr_inner")

    # 2) Reparo anti-estol nas aletas (preservando contra-swirl negativo)
    hole_cnt = int(sp.get("hole_count", 0)) + int(sp.get("fin_holes", 0))
    bleed_bonus = 1.6 if hole_cnt >= 4 else 0.0
    max_eff_deg = 11.4 + bleed_bonus
    repaired_stall = False
    for f in fins:
        pt = float(f.get("pitch_deg", -6.0))
        tw = float(f.get("twist_deg", -1.5))
        eff = abs(pt + 0.75 * tw)
        if eff > max_eff_deg:
            # Reduz |pitch_deg| mantendo sinal negativo (contra-swirl)
            lim_pt = max(2.2, max_eff_deg - abs(0.75 * tw))
            f["pitch_deg"] = round(-lim_pt, 2)
            repaired_stall = True
    if repaired_stall:
        reparos.append("estol")

    # 3) Reparo anti-ressonancia Z=4 (quebra simetria de 90 deg)
    if len(fins) == 4:
        azs = sorted(float(f["az_deg"]) % 360.0 for f in fins)
        diffs = [(azs[(i + 1) % 4] - azs[i]) % 360.0 for i in range(4)]
        if max(abs(d - 90.0) for d in diffs) < 26.0:
            fins[0]["az_deg"] = round((float(fins[0]["az_deg"]) + 28.0) % 360.0, 1)
            if 155.0 <= fins[0]["az_deg"] <= 205.0:
                fins[0]["az_deg"] = 142.0
            reparos.append("anti_z4")

    # 4) Reparo de folga AMI (recua x_over_D para vante (+X) se folga < gap_min_mm)
    # No frame OpenFOAM deste navio: +X = vante (montante), x_center = x_prop - x_over_D * D_model
    # (como x_over_D < 0, x_center > x_prop, ou seja, a montante do helice).
    x_over_D = float(sp.get("x_over_D", -0.18))
    d_len_m = (float(sp.get("duct_length_ship_m", 0.65)) / lam) if has_duct else 0.0
    wave_fac = 1.0 + 0.55 * float(sp.get("duct_wave_amp", 0.0)) + 0.60 * float(sp.get("te_serration_amp", 0.0))
    half_len_duct = 0.5 * d_len_m * wave_fac
    c_max_m = 0.0
    if fins:
        c_max_ship = max(float(f.get("chord_root_ship_m", 0.25)) * max(1.0, float(f.get("taper", 1.0))) for f in fins)
        sweep_fac = 1.0 + 0.35 * math.tan(math.radians(float(sp.get("fin_sweep_deg", 10.0))))
        c_max_m = (c_max_ship / lam) * sweep_fac
    r_mid_m = (0.5 * float(sp.get("duct_in_ship_m", 5.05)) / lam) if has_duct else 0.0
    tilt_ext = r_mid_m * math.sin(math.radians(abs(float(sp.get("duct_tilt_deg", 0.0)))))
    half_axial_m = max(half_len_duct + tilt_ext, 0.55 * c_max_m)
    x_center_m = x_prop_model - x_over_D * D_model
    x_rear_m = x_center_m - half_axial_m
    gap_req_m = gap_min_mm / 1000.0
    if x_rear_m < x_rotor_front + gap_req_m:
        x_center_req = x_rotor_front + gap_req_m + half_axial_m
        x_over_D_new = -((x_center_req - x_prop_model) / D_model)
        x_over_D_new = round(max(-0.44, min(-0.145, x_over_D_new)), 5)
        if x_over_D_new != x_over_D:
            sp["x_over_D"] = x_over_D_new
            reparos.append("folga_ami")

    if reparos:
        sp["reparos_pre"] = reparos
        sp_hash = {k: v for k, v in sp.items() if k not in ("case_id", "reparos_pre")}
        sp["case_id"] = "ESD_" + hashlib.sha1(json.dumps(sp_hash, sort_keys=True).encode("utf-8")).hexdigest()[:10]
    return sp, reparos


def hash_quantizado_spec(spec: dict[str, Any], step: float = 1e-4) -> str:
    """Hash deterministico em grade quantizada (step=1e-4) para eliminar duplicados antes da avaliacao."""
    def _q(val: Any) -> Any:
        if isinstance(val, bool):
            return int(val)
        if isinstance(val, int):
            return val
        if isinstance(val, float):
            return int(round(val / step))
        if isinstance(val, list):
            return [_q(x) for x in val]
        if isinstance(val, dict):
            return {k: _q(val[k]) for k in sorted(val.keys()) if k not in ("case_id", "reparos_pre", "descricao_forma")}
        return str(val)

    payload = json.dumps(_q(spec), separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.blake2b(payload, digest_size=10).hexdigest()


class MapElitesFisico:
    """
    Grade MAP-Elites por descritores fisicos (4 x 4 x 3 = 48 celulas):
      - bin_drc:      custo de succao/arrasto no casco dRc_N [N]
      - bin_preswirl: ganho de pre-swirl / carga tangencial (d_etaR ou |dt|)
      - bin_cob:      cobertura angular do duto (sem_duto / arco_parcial / anel_cheio)

    Em cada celula mantem 3 visoes com incerteza (proposta LAB-12N + CODEX):
      - media:       melhor previsao central
      - recomendado: melhor (media - sigma) -> robusto para CFD
      - aposta:      melhor (media + sigma) -> aprendizado ativo / VOI
    """

    DRC_EDGES = (0.25, 0.45, 0.75)          # 4 faixas [N]
    SWIRL_EDGES = (0.004, 0.014, 0.028)     # 4 faixas de d_etaR (ou proxy de pre-swirl)

    def __init__(self) -> None:
        self.celulas: dict[str, dict[str, Any]] = {}
        self.total_inseridos: int = 0

    @classmethod
    def _bin_idx(cls, val: float, edges: tuple[float, ...]) -> int:
        for i, e in enumerate(edges):
            if val < e:
                return i
        return len(edges)

    @classmethod
    def chave_celula(cls, drc_n: float, pre_swirl: float, has_duct: bool, duct_arc_deg: float) -> str:
        b_drc = cls._bin_idx(float(drc_n), cls.DRC_EDGES)
        b_sw = cls._bin_idx(float(pre_swirl), cls.SWIRL_EDGES)
        if not has_duct:
            b_cob = 0
        elif float(duct_arc_deg) < 300.0:
            b_cob = 1
        else:
            b_cob = 2
        return f"dRc{b_drc}_sw{b_sw}_cob{b_cob}"

    def atualizar(
        self,
        case_id: str,
        media: float,
        sigma: float,
        drc_n: float,
        pre_swirl: float,
        has_duct: bool,
        duct_arc_deg: float,
        spec: dict[str, Any],
        metrics: dict[str, Any],
        mecanismo: str = "",
    ) -> dict[str, bool]:
        """Insere candidato na celula fisica; retorna quais criterios (media/recomendado/aposta) bateram recorde."""
        chave = self.chave_celula(drc_n, pre_swirl, has_duct, duct_arc_deg)
        rec = float(media) - float(sigma)
        apo = float(media) + float(sigma)
        self.total_inseridos += 1

        d_etar_val = float(metrics.get("d_etaR_3d", metrics.get("d_etaR", pre_swirl))) if isinstance(metrics, dict) else float(pre_swirl)
        carga_tang_val = float(metrics.get("port_fin_frac", 0.0)) * float(d_etar_val) if isinstance(metrics, dict) else float(pre_swirl)
        registro = {
            "case_id": case_id,
            "media": round(float(media), 4),
            "beneficio_pct": round(float(media), 4),
            "custo_pct": round(-float(media), 4),
            "sigma": round(float(sigma), 4),
            "recomendado": round(rec, 4),
            "aposta": round(apo, 4),
            "dRc_N": round(float(drc_n), 4),
            "d_etaR": round(d_etar_val, 5),
            "carga_tangencial": round(carga_tang_val, 5),
            "pre_swirl": round(float(pre_swirl), 5),
            "mecanismo": mecanismo,
            "spec": spec,
            "metrics": metrics,
        }

        cel = self.celulas.get(chave)
        flags = {"media": False, "recomendado": False, "aposta": False}
        if cel is None:
            self.celulas[chave] = {
                "celula": chave,
                "visitas": 1,
                "melhor_media": registro,
                "melhor_recomendado": registro,
                "melhor_aposta": registro,
            }
            return {"media": True, "recomendado": True, "aposta": True}

        cel["visitas"] += 1
        if registro["media"] > cel["melhor_media"]["media"]:
            cel["melhor_media"] = registro
            flags["media"] = True
        if registro["recomendado"] > cel["melhor_recomendado"]["recomendado"]:
            cel["melhor_recomendado"] = registro
            flags["recomendado"] = True
        # Anti-gaming UCB (diagnostico LAB-12N 21:16): nao promove Aposta se media cair > 0.35 pp abaixo da melhor_media da celula
        if (registro["aposta"] > cel["melhor_aposta"]["aposta"]) and (registro["media"] >= cel["melhor_media"]["media"] - 0.35):
            cel["melhor_aposta"] = registro
            flags["aposta"] = True
        return flags

    def resumo(self) -> dict[str, Any]:
        melhor_rec = None
        melhor_apo = None
        for cel in self.celulas.values():
            r = cel["melhor_recomendado"]
            a = cel["melhor_aposta"]
            if melhor_rec is None or r["recomendado"] > melhor_rec["recomendado"]:
                melhor_rec = r
            if melhor_apo is None or a["aposta"] > melhor_apo["aposta"]:
                melhor_apo = a
        return {
            "celulas_ocupadas": len(self.celulas),
            "celulas_totais": 48,
            "cobertura_pct": round(100.0 * len(self.celulas) / 48.0, 1),
            "total_inseridos": self.total_inseridos,
            "melhor_recomendado": {
                "case_id": melhor_rec["case_id"],
                "media": melhor_rec["media"],
                "sigma": melhor_rec["sigma"],
                "recomendado": melhor_rec["recomendado"],
                "dRc_N": melhor_rec["dRc_N"],
            } if melhor_rec else None,
            "melhor_aposta": {
                "case_id": melhor_apo["case_id"],
                "media": melhor_apo["media"],
                "sigma": melhor_apo["sigma"],
                "aposta": melhor_apo["aposta"],
                "dRc_N": melhor_apo["dRc_N"],
            } if melhor_apo else None,
        }
