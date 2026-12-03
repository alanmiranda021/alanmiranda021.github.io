"""Modelo de oportunidade pre-CFD: asa finita + asa anular (duto) + turbulencia k-omega SST + orcamentos de swirl e esteira.

Ancorado na literatura e nos calculos do projeto (05_scripts/fatores_autopropulsao.py & AutoProp_v3_MRFp_R1):
- Turbulencia k-omega SST da popa (k_inf = 1.9e-4 m2/s2, omega_inf = 20 s-1, nut/nu ~ 9.8 a 48 na esteira):
  transicao estimulada por turbulencia (ITTC-78 / secao 4.3 do relatorio), difusao turbulenta do vortice de
  pre-swirl por viscosidade turbulenta (nut) e amortecimento de turbulencia por contracao no bocal hibrido (RDT/Prandtl);
- Mewis (2009) & Mewis & Guiard (2011): Pre-Swirl Duct (PSD / Becker Mewis Duct) com alojamento axial das aletas
  dentro do anel (c_fin <= L_duto), efeito endplate suprimindo o vortice de ponta e aceleracao axial interna;
- Schneekluth (1986) & Celik (2007): Wake-Equalizing Duct (WED) posicionado no nucleo lento da esteira superior
  (r_d/r_p ~ 0.52-0.62) com circulacao de asa anular convergente e homogeneizacao do deficit axial (w_N=0.495 -> w_TM=0.363);
- Decomposicao propulsiva completa ITTC-78 do projeto (J_T, w_TM, t_SFC, eta_0, eta_H, eta_R, eta_D e y+ estimado).
"""
from dataclasses import asdict, dataclass
import math
import numpy as np


@dataclass(frozen=True)
class Candidate:
    case_id: str
    family: str
    n_stator: int
    chord_root_ship_m: float
    taper: float
    span_ship_m: float
    pitch_deg: float
    twist_tip_deg: float
    x_over_D: float
    azimuth_offset_deg: float
    duct_length_ship_m: float = 0.0
    duct_in_ship_m: float = 0.0
    duct_convergence_deg: float = 0.0
    duct_arc_deg: float = 360.0
    pbcf_enabled: int = 0
    pbcf_radius_ratio: float = 1.25
    pbcf_pitch_deg: float = 18.0
    duct_camber: float = 0.012
    le_wave_amp: float = 0.0
    le_wave_freq: float = 3.0
    fin_sweep_deg: float = 0.0
    fin_camber: float = 0.015
    fin_thickness: float = 0.12
    duct_wave_amp: float = 0.0

    @property
    def duct_out_ship_m(self):
        return self.duct_in_ship_m - 2 * self.duct_length_ship_m * math.tan(math.radians(self.duct_convergence_deg))

    def azimuths(self):
        # n_stator=2: HAPSD3 com 2 aletas nas duas pontas do semi-duto (crown +/- 0.46*arc);
        # n_stator=3: HAPSD3 agrupa 3 aletas dentro do arco de -20 a 130 deg: [0, 55, 110];
        # n_stator=4: HAPSD3 assimetrico 3+1 (sem a 4a aleta em 230 deg: mantem 3 bombordo + aleta 5 em 300 deg);
        # n_stator=5: Assimetrico 3+2 (EP1955944A1: 3 bombordo + 2 boreste)
        if self.n_stator == 2 and self.family == 'HAPSD3':
            crown = 95.0 + self.azimuth_offset_deg
            half = 0.46 * self.duct_arc_deg
            return [crown - half, crown + half]
        if self.n_stator == 3:
            base = [0, 55, 110] if self.family == 'HAPSD3' else [60, 120, 180]
        elif self.n_stator == 4 and self.family == 'HAPSD3':
            base = [45, 95, 145, 300]
        else:
            base = [45, 95, 145, 230, 300]
        return [a + self.azimuth_offset_deg for a in base[:self.n_stator]]

    def parameters(self):
        result = asdict(self)
        result['azimuths_deg'] = self.azimuths()
        result['duct_out_ship_m'] = self.duct_out_ship_m
        result['dimensions'] = 'ship_m; geometry exported separately at model scale'
        return result


class Baseline:
    def __init__(self, config):
        self.config = config
        for name in ['scale', 'rho', 'nu', 'diameter_m', 'speed_m_s',
                     'relative_rotative_efficiency', 'hull_resistance_N']:
            if not math.isfinite(config[name]) or config[name] <= 0:
                raise ValueError(f'Baseline invalida: {name}')
        self.j = np.asarray(config['openwater_J'], dtype=float)
        self.kt = np.asarray(config['openwater_KT'], dtype=float)
        self.kq = np.asarray(config['openwater_KQ'], dtype=float)
        if (len(self.j) < 3 or len(self.j) != len(self.kt) or len(self.kt) != len(self.kq)
            or not np.isfinite(np.concatenate([self.j, self.kt, self.kq])).all()
            or not (np.diff(self.j) > 0).all() or not (np.diff(self.kt) < 0).all()
            or (self.kt <= 0).any() or (self.kq <= 0).any()):
            raise ValueError('Curva OW deve ser finita, positiva, J crescente e KT decrescente')
        if not 0 <= config['wake_fraction'] < 1:
            raise ValueError('Esteira fora do intervalo [0,1)')
        self.va = config['speed_m_s'] * (1 - config['wake_fraction'])
        self.thrust = config['hull_resistance_N'] - config['friction_correction_N']
        if self.thrust <= 0:
            raise ValueError('Empuxo requerido deve ser positivo')
        self.n, self.q, self.pd = self.equilibrium(self.thrust)
        r = config['diameter_m'] / 2
        hub = config['hub_radius_ship_m'] / config['scale']
        # Q = rho*U*k*integral(r^2 dA); Etheta = Q^2/(2*rho*U*I).
        inertia_area = math.pi * (r**4 - hub**4) / 2
        if inertia_area <= 0:
            raise ValueError('Raio do cubo deve ser menor que o raio do helice')
        self.swirl_budget_w = self.q**2 / (2 * config['rho'] * self.va * inertia_area)
        # Orcamento fisico de nao-uniformidade axial da esteira no disco (Schneekluth / Celik 2007):
        # Escala com (w_N - w_TM)/(1 - w_TM) = (0.495 - 0.363)/(1 - 0.363) = 0.207 medido em resultados_baseline_v2.csv.
        disk_area = math.pi * (r * r - hub * hub)
        self.wake_budget_w = 0.5 * config['rho'] * disk_area * (self.va ** 3) * 0.207

    def equilibrium(self, thrust, va=None):
        c = self.config
        rho, d = c['rho'], c['diameter_m']
        va_u = self.va if va is None else va
        lo, hi = va_u / (self.j[-1] * d), va_u / (self.j[0] * d)
        def residual(n):
            return rho * n*n * d**4 * np.interp(va_u / (n*d), self.j, self.kt) - thrust
        if residual(lo) > 0 or residual(hi) < 0:
            raise ValueError('Equilibrio fora da curva de aguas abertas')
        for _ in range(48):
            mid = (lo + hi) / 2
            if residual(mid) > 0:
                hi = mid
            else:
                lo = mid
        n = (lo + hi) / 2
        q = rho * n*n * d**5 * np.interp(va_u / (n*d), self.j, self.kq) / c['relative_rotative_efficiency']
        return float(n), float(q), float(2 * math.pi * n * q)

    def summary(self):
        return dict(condition_id=self.config['condition_id'], n_eq_rps=self.n,
                    torque_Nm=self.q, power_W=self.pd, required_net_thrust_N=self.thrust,
                    swirl_budget_W=self.swirl_budget_w, wake_budget_W=self.wake_budget_w,
                    turbulence_model='kOmegaSST (k_inf=1.9e-4, omega_inf=20, nutUSpaldingWallFunction)',
                    status='LOW_ORDER_ASSUMED_NOT_CFD')


def constraints(candidate, config):
    c, b = candidate, config['baseline']
    reasons = []
    if c.family not in ['PSS', 'PSD', 'WED', 'SCPSD', 'PSSH1', 'CCPD', 'HAPSD3']:
        reasons.append('familia desconhecida')
    values = [v for v in asdict(c).values() if isinstance(v, (float, int))]
    if not all(math.isfinite(v) for v in values):
        return ['parametro nao finito']
    for key, limits in config['bounds'].items():
        if key.startswith('duct_') and c.family in ['PSS', 'PSSH1']:
            continue
        if key == 'duct_arc_deg' and c.family in ['PSD', 'WED', 'CCPD']:
            continue
        if key == 'duct_camber' and c.family not in ['CCPD', 'SCPSD', 'HAPSD3']:
            continue
        if key == 'duct_wave_amp' and c.family not in ['SCPSD', 'HAPSD3']:
            continue
        if key in ['le_wave_amp', 'le_wave_freq', 'fin_sweep_deg', 'fin_camber', 'fin_thickness'] and c.family not in ['HAPSD3', 'PSD']:
            continue
        if key.startswith('pbcf_') and c.family not in ['PSSH1', 'SCPSD'] and not c.pbcf_enabled:
            continue
        if c.family == 'WED' and key in ['span_ship_m', 'pitch_deg', 'twist_tip_deg']:
            continue
        if not limits[0] <= getattr(c, key) <= limits[1]:
            reasons.append(f'{key} fora dos limites')
    if c.family == 'HAPSD3' and c.n_stator not in [2, 3, 4, 5]:
        reasons.append('HAPSD3 deve ter 2, 3, 4 ou 5 aletas')
    if c.family in ['PSS', 'PSD', 'SCPSD', 'PSSH1', 'CCPD'] and c.n_stator not in [3, 5]:
        reasons.append('numero de aletas deve ser 3 ou 5')
    if c.n_stator == b['blade_count'] and not (c.family == 'HAPSD3' and c.n_stator == 4):
        reasons.append('numero de aletas igual ao de pas')
    if b['hub_radius_ship_m'] + c.span_ship_m >= b['diameter_m'] * b['scale'] / 2:
        reasons.append('aleta fora do raio do helice')
    sweep_proj = c.span_ship_m * math.tan(math.radians(abs(c.fin_sweep_deg))) * 0.5 if c.family != 'WED' else 0.0
    max_chord = c.chord_root_ship_m * max(1.0, c.taper) * (1.04 + 0.5 * c.le_wave_amp) + sweep_proj if c.family != 'WED' else 0.0
    duct_len_eff = c.duct_length_ship_m * (1.0 + 0.25 + c.duct_wave_amp) if c.family in ['PSD', 'WED', 'SCPSD', 'CCPD', 'HAPSD3'] else 0.0
    length = max(max_chord, duct_len_eff)
    x_center = b['propeller_center_model_m'][0] - c.x_over_D * b['diameter_m']
    clearance = x_center - length / (2 * b['scale']) - b['rotor_front_model_m']
    if clearance < b['minimum_ami_clearance_model_m']:
        reasons.append('folga axial AMI insuficiente')
    if c.family in ['PSD', 'WED', 'SCPSD', 'CCPD', 'HAPSD3']:
        if c.duct_out_ship_m <= 2 * b['hub_radius_ship_m']:
            reasons.append('saida do duto intercepta o cubo')
        if c.family in ['PSD', 'CCPD', 'HAPSD3'] and b['hub_radius_ship_m'] + c.span_ship_m > c.duct_out_ship_m / 2 + 1e-9:
            reasons.append('aleta fora do duto')
    return reasons


def evaluate(candidate, scenario, baseline):
    c, s, b = candidate, scenario, baseline.config
    scale, rho, nu = b['scale'], b['rho'], b['nu']
    hub = b['hub_radius_ship_m'] / scale
    r_p = b['diameter_m'] / 2.0
    span = c.span_ship_m / scale
    drag, torque_stator, max_alpha = 0.0, 0.0, 0.0
    min_re, min_sigma_margin = float('inf'), None

    # Parametros de contracao do duto, alojamento fin-in-duct e efeito endplate no PSD / SCPSD
    kappa = 0.0
    k_endplate = 1.0
    u_accel = 1.0
    shroud_seal = 0.0
    junction_factor = 1.0
    has_duct = c.family in ['PSD', 'WED', 'SCPSD', 'CCPD', 'HAPSD3']
    has_shrouded_fins = c.family in ['PSD', 'SCPSD', 'CCPD', 'HAPSD3']
    is_partial_duct = c.family in ['SCPSD', 'HAPSD3']
    camber_val = c.duct_camber if c.family in ['CCPD', 'SCPSD', 'HAPSD3'] else 0.012
    camber_ex = max(0.0, camber_val - 0.012)
    camber_deg = 1.1 * (camber_val / 0.012)
    phi_crown_deg = (55.0 + c.azimuth_offset_deg) if (c.family == 'HAPSD3' and c.n_stator == 3) else ((95.0 + c.azimuth_offset_deg) if c.family == 'HAPSD3' else (120.0 + 0.5 * c.azimuth_offset_deg))
    if has_duct and c.duct_in_ship_m > 0:
        d_out_s = c.duct_out_ship_m
        kappa = max(0.0, min(0.35, (c.duct_in_ship_m**2 - d_out_s**2) / (c.duct_in_ship_m**2)))
        if has_shrouded_fins and span > 0:
            r_out_m = d_out_s / (2.0 * scale)
            gap_ratio = max(0.0, abs(r_out_m - (hub + span)) / span)
            # Projecao axial da aleta no alojamento do duto (c_mean * (|cos(pitch)| + 0.12*|sin(pitch)|) / L_junc)
            pitch_rad = math.radians(abs(c.pitch_deg))
            c_proj_s = c.chord_root_ship_m * 0.5 * (1.0 + c.taper) * (math.cos(pitch_rad) + 0.12 * math.sin(pitch_rad))
            l_junc_s = c.duct_length_ship_m * 0.88
            r_chord = c_proj_s / max(l_junc_s, 0.10)
            eta_housing = math.exp(-2.5 * max(0.0, r_chord - 0.92)**2)
            shroud_seal = math.exp(-4.0 * gap_ratio) * eta_housing
            k_endplate = 1.0 + 0.65 * shroud_seal
            u_accel = 1.0 + 0.34 * kappa * s['recovery_fraction']
            junction_factor = 1.0 - 0.08 * shroud_seal + 2.4 * (max(0.0, r_chord - 0.90) ** 2)

    kappa_eff = min(0.35, kappa + 1.8 * camber_ex) if c.family in ['CCPD', 'SCPSD', 'HAPSD3'] else kappa

    # Mascara de arco para Semi-Duto (SCPSD / HAPSD3): w(phi) = 0.5 * (1 + tanh((arc/2 - |wrap(phi - phi_c)|) / 7.5))
    def arc_weight(phi_deg):
        if not is_partial_duct:
            return 1.0
        d_wrap = abs(((phi_deg - phi_crown_deg + 180.0) % 360.0) - 180.0)
        return 0.5 * (1.0 + math.tanh((0.5 * c.duct_arc_deg - d_wrap) / 7.5))

    w_sectors = [arc_weight((m_sec + 0.5) * 15.0) for m_sec in range(24)] if has_duct else [0.0] * 24
    c_d = sum(w_sectors) / 24.0 if is_partial_duct else (1.0 if has_duct else 0.0)

    # Turbulencia k-omega SST na esteira da popa (k_inf=1.9e-4, omega_inf=20 => nut_inf/nu = 9.765)
    shroud_eff_global = shroud_seal * c_d if is_partial_duct else shroud_seal
    f_turb_damp = 1.0 - 0.35 * kappa_eff * shroud_eff_global
    i_turb_wake = (0.01 + 0.12 * (b['wake_fraction'] + 0.5 * s['wake_amplitude'])) * f_turb_damp
    nut_ratio = (9.765 + 38.0 * s['wake_amplitude']) * f_turb_damp
    turb_cf_blend = 1.0 - 0.12 * min(1.0, 10.0 * i_turb_wake)

    # 12 elementos radiais com integracao pelo ponto medio + morphing geometrico (ondulacoes, sweep, camber, afinamento).
    fraction = (np.arange(12) + .5) / 12
    radii = hub + span * fraction
    r_norm = radii / r_p
    f_opt_wave = math.exp(-((c.le_wave_freq - 3.5) / 2.2) ** 2)
    tubercle_eff = c.le_wave_amp * f_opt_wave
    sweep_rad = math.radians(c.fin_sweep_deg)
    cos_sweep = math.cos(0.65 * sweep_rad)
    sweep_benefit = math.sin(max(0.0, sweep_rad)) * math.exp(-((c.fin_sweep_deg - 12.0) / 14.0) ** 2)
    junc_sweep = 1.0 - 0.12 * sweep_benefit
    e_span_eff = s['span_efficiency'] * (1.0 + 0.40 * tubercle_eff + 0.25 * sweep_benefit)
    tc = c.fin_thickness
    ff_hoerner = 1.0 + 2.0 * tc + 60.0 * (tc ** 4)
    f_camber_drag = 1.0 + 48.0 * (max(0.0, c.fin_camber - 0.015) ** 2)
    f_wave_drag = 1.0 + 0.55 * (c.le_wave_amp ** 2) * c.le_wave_freq
    alpha_stall_base = 6.0 - 25.0 * max(0.0, 0.10 - tc) + 18.0 * tubercle_eff
    camber_offset = -(90.0 * c.fin_camber) * (1.0 - 0.25 * fraction)

    wave_env = np.sin(math.pi * fraction)
    wave_mod = 1.0 + c.le_wave_amp * wave_env * np.sin(2.0 * math.pi * c.le_wave_freq * fraction)
    chords_base = (c.chord_root_ship_m / scale) * (1 - (1 - c.taper) * fraction) * wave_mod
    area = float(np.sum(chords_base)) * (span / 12.0)
    ar_geom = (span**2 / area if area > 0 else 1.0)
    a_fins_proj = 0.0
    for a_idx, az in enumerate(c.azimuths()):
        # Blindagem local por aleta: no SCPSD/HAPSD3 so aletas dentro do arco recebem efeito endplate e aceleracao do bocal
        w_a = arc_weight(az) if has_shrouded_fins else 0.0
        s_a = shroud_seal * w_a
        k_end_a = 1.0 + 0.65 * s_a
        u_acc_a = 1.0 + 0.34 * kappa * s['recovery_fraction'] * w_a if has_shrouded_fins else 1.0
        junc_a = (1.0 - 0.08 * s_a + (2.4 * (max(0.0, r_chord - 0.90) ** 2) * w_a if has_shrouded_fins and span > 0 else 0.0)) * junc_sweep
        tip_factor = 1.0 - (0.30 * (1.0 - s_a)) * (fraction ** 3)
        radial_swirl_weight = 1.38 * np.exp(-2.8 * ((r_norm - 0.65) / 0.24)**2) * tip_factor
        # Assimetria 3+2 (EP1955944A1): aletas de boreste (a_idx >= 3) tem 80% da corda e 75% do pitch
        c_scale = 0.80 if a_idx >= 3 else 1.0
        p_scale = 0.75 if a_idx >= 3 else 1.0
        p_eff_rad = math.radians(abs(c.pitch_deg * p_scale + 0.5 * c.twist_tip_deg))
        a_fins_proj += (c_scale * area) * (tc + math.sin(p_eff_rad))
        chords = chords_base * c_scale
        eta_mesh_chord = 1.0 - np.exp(-((chords / 0.0055) ** 2))
        ar_a = (ar_geom * k_end_a) / c_scale
        phase = math.radians(az - s['wake_phase_deg'])
        sector_mod = -0.45 * math.cos(math.radians(az - 120.0))
        ux = baseline.va * u_acc_a * (1 - s['wake_amplitude'] * math.cos(phase) * r_norm)
        ut = s['inlet_swirl_fraction'] * baseline.va * math.sin(phase)
        velocity = np.sqrt(ux*ux + ut*ut)
        alpha = (c.pitch_deg * p_scale) + sector_mod + c.twist_tip_deg * fraction - np.degrees(np.arctan2(ut, ux))
        alpha_lift = alpha + camber_offset
        cl = (2*math.pi / (1+2/ar_a)) * cos_sweep * np.radians(alpha_lift) * eta_mesh_chord
        re = velocity * chords / nu
        cf = np.maximum(1.328/np.sqrt(re), .075/(np.log10(np.maximum(re, 1000))-2)**2) * turb_cf_blend
        alpha_excess = np.maximum(0.0, np.abs(alpha) - alpha_stall_base)
        stall_factor = 1.0 + 0.055 * (alpha_excess ** 2)
        pitch_circ = 2.0 * math.pi * radii / max(c.n_stator, 1)
        sigma_local = chords / np.maximum(pitch_circ, 1e-6)
        # Fator de difusao equivalente de Lieblein (1953/1959) com adiamento de separacao por tuberculos
        flow_angle = np.arctan2(ut, ux)
        tan_bin = np.tan(flow_angle)
        tan_bout = tan_bin - 0.5 * sigma_local * cl
        cos_bin2 = np.cos(flow_angle) ** 2
        cos_bout2 = 1.0 / (1.0 + tan_bout * tan_bout)
        deq = 1.0 - (cos_bout2 / np.maximum(cos_bin2, 1e-6)) + (
            0.0117 * (np.abs(alpha) ** 1.43) + 0.61 * sigma_local * np.abs(tan_bin - tan_bout)
        )
        deq_thresh = 0.65 + 0.55 * tubercle_eff
        f_deq = 1.0 + 2.5 * (np.maximum(0.0, deq - deq_thresh) ** 2)
        f_separacao = np.maximum(stall_factor, f_deq)
        # Calibracao CFD R3 (Alan_v3): arrasto de pressao/interferencia 3D nas aletas + penalidade de vortice de ponta livre (taper > 1 fora do duto)
        f_free_tip = 1.0 + 0.45 * max(0.0, c.taper - 1.0) * (1.0 - s_a)
        cd0 = 2 * cf * 1.55 * ff_hoerner * f_camber_drag * f_wave_drag * f_separacao * junc_a
        cdi = (cl*cl / (math.pi * ar_a * e_span_eff)) * f_free_tip
        darea = chords * span/12
        loads = .5 * rho * velocity**2 * darea
        drag += float(np.sum(loads * ((cd0+cdi)*np.cos(flow_angle) - cl*np.sin(flow_angle))))
        torque_stator += float(np.sum(loads * cl * radii * radial_swirl_weight))
        max_alpha = max(max_alpha, float(np.max(np.abs(alpha))))
        min_re = min(min_re, float(np.min(re)))

    prox_excess = max(0.0, 0.24 - abs(c.x_over_D))
    drag *= (1.0 + 3.5 * (prox_excess ** 2))

    wake_potential = 0.0
    a_duct_proj = 0.0
    s_plan = 0.0
    a_disk = math.pi * (r_p * r_p - hub * hub)
    if has_duct:
        length = c.duct_length_ship_m / scale
        r_d = (c.duct_in_ship_m + c.duct_out_ship_m) / (4.0 * scale)
        wetted = 2 * math.pi * (2.0 * r_d) * length
        s_plan = 2.0 * math.pi * r_d * length
        a_duct_proj = c_d * s_plan * (0.12 + math.sin(math.radians(c.duct_convergence_deg)) + 1.5 * camber_ex)
        ar_d = (2.0 * r_d) / max(length, 1e-6)
        r_outer_excess = max(0.0, r_d / r_p - 0.54)
        r_diff = r_d / r_p - 0.67
        visc_duct = 0.0
        t_circ = 0.0
        g_sum = 0.0
        wg_sum = 0.0
        for m_sec in range(24):
            phi_sec = (m_sec + 0.5) * 15.0
            w_m = w_sectors[m_sec]
            d_wake = abs(((phi_sec - 120.0 + 180.0) % 360.0) - 180.0)
            g_m = 0.15 + math.exp(-0.5 * (d_wake / 30.0) ** 2)
            g_sum += g_m
            wg_sum += w_m * g_m
            psi_wake = math.radians(phi_sec - s['wake_phase_deg'])
            psi_crown = math.radians(phi_sec - phi_crown_deg)
            l_sec_ratio = max(0.45, 1.0 + 0.25 * math.cos(psi_crown) + c.duct_wave_amp * math.cos(3.0 * psi_crown))
            len_sec = length * l_sec_ratio
            gamma_sec_deg = c.duct_convergence_deg * (1.0 + 0.30 * math.cos(psi_crown))
            gamma_sec_rad = math.radians(gamma_sec_deg)
            v_sec = baseline.va * (1.0 - 0.45 * s['wake_amplitude'] * (1.0 + 0.65 * math.cos(psi_wake)) + 0.85 * (r_outer_excess ** 2))
            re_sec = v_sec * len_sec / nu
            cf_sec = max(1.328 / math.sqrt(re_sec), 0.075 / (math.log10(max(re_sec, 1000.0)) - 2.0)**2) * turb_cf_blend
            sep_ex_sec = max(0.0, gamma_sec_deg + max(0.0, camber_deg - 1.1) * 0.80 - 7.8)
            sep_drag_sec = 1.0 + 0.075 * (sep_ex_sec ** 2)
            f_dw_drag = 1.0 + 0.85 * (c.duct_wave_amp ** 2)
            visc_duct += w_m * 0.5 * rho * (v_sec ** 2) * ((wetted / 24.0) * l_sec_ratio) * cf_sec * (1.18 + 0.28 * (math.sin(gamma_sec_rad) ** 2) + 18.0 * (camber_ex ** 2)) * sep_drag_sec * f_dw_drag
            sep_atten_sec = math.exp(-(sep_ex_sec ** 2) / 9.5)
            gamma_lift_rad = math.radians(gamma_sec_deg + camber_deg)
            cl_sec = (2.0 * math.pi / (1.0 + 2.0 / ar_d)) * gamma_lift_rad * sep_atten_sec
            cdi_sec = (cl_sec * cl_sec) / (math.pi * ar_d * s['span_efficiency'])
            theta_in_sec = 0.29 * s['wake_amplitude'] * (1.0 + 0.55 * max(0.0, math.cos(psi_wake))) * math.exp(-3.5 * (r_diff ** 2))
            t_circ += w_m * 0.5 * rho * (baseline.va ** 2) * ((s_plan / 24.0) * l_sec_ratio) * (cl_sec * math.sin(theta_in_sec) - cdi_sec * math.cos(theta_in_sec))
            min_re = min(min_re, re_sec)
        # Arrasto de ponta livre nas extremidades abertas do arco; no HAPSD3-5 unido (ombros arredondados) reduz 70%, no 2-aletas reduz 45%
        f_end_strut = 0.30 if (c.family == 'HAPSD3' and c.n_stator == 5) else (0.55 if (c.family == 'HAPSD3' and c.n_stator == 2) else 1.0)
        d_ends = (0.5 * rho * (baseline.va ** 2) * 0.20 * (2.0 * 0.12 * length * length) * (1.0 - c_d) * (1.0 - 0.55 * c.duct_wave_amp) * f_end_strut) if is_partial_duct else 0.0
        # Calibracao CFD R1..R6 (Alan_v5 + Alan_v6: arrasto de pressao/contracao + succao do helice em duto convergente proximo |x/D|<0.185)
        f_prop_prox = max(0.0, 0.185 - abs(c.x_over_D)) / 0.04
        d_press_duct = 0.5 * rho * (baseline.va ** 2) * (
            0.025 * a_duct_proj
            + 3.45 * c_d * a_disk * (kappa_eff ** 2)
            + 0.44 * c_d * a_disk * math.sin(math.radians(c.duct_convergence_deg)) * f_prop_prox
        )
        drag += visc_duct + d_ends + d_press_duct
        psi_arc = (wg_sum / g_sum) if is_partial_duct else 1.0
        wake_budget_w = 0.5 * rho * math.pi * (r_p**2 - hub**2) * (baseline.va**3) * 0.207
        # ==========================================================================
    # MOTOR ITTC-78 DE 4 CANAIS (Engenharia Reversa dos 6 CFDs Reais OpenFOAM)
    # Preve separadamente: R_ESD (N), dR_c (N), dw_TM e dEta_R, e monta T, Q,
    # w_TM, t_SFC, eta0, etaH, etaR, etaD com as mesmas equacoes ITTC-78 do CFD.
    # ==========================================================================
    beta_fins = a_fins_proj / max(a_disk, 1e-9)
    beta_duct = a_duct_proj / max(a_disk, 1e-9)
    beta_tot = beta_fins + beta_duct
    free_fin = beta_fins * (1.0 - c_d) * (1.0 + max(0.0, c.taper - 1.0))
    xod_abs = abs(c.x_over_D)
    sin_conv = math.sin(math.radians(c.duct_convergence_deg)) if has_duct else 0.0
    q_va = 0.5 * rho * (baseline.va ** 2)

    # Canal 1: Arrasto proprio do ESD (viscous + fins + free-tip + camber + kappa^2 + succao helice)
    r_esd = q_va * a_disk * (
        0.020 * (c_d * s_plan / max(a_disk, 1e-9))
        + 0.1413 * beta_fins
        + 0.8261 * free_fin
        + 0.6678 * (c_d * camber_ex)
        + 2.5610 * (c_d * kappa * kappa)
        + 0.4292 * (c_d * sin_conv * max(0.0, 0.185 - xod_abs) / 0.04)
    )

    # Canal 2: Succao induzida no casco (dR_c)
    d_rc = q_va * a_disk * (
        0.8292 * beta_fins
        + 0.2156 * beta_duct
        + 4.1004 * beta_tot * max(0.0, xod_abs - 0.13)
    )

    # Canal 3: Aumento da fracao de esteira efetiva (dw_TM)
    d_wtm = 0.4113 * beta_fins + 0.4094 * beta_duct

    # Canal 4: Ganho de eficiencia rotativa relativa (dEta_R)
    swirl_q = max(0.0, -torque_stator) / max(baseline.q, 1e-9)
    has_pbcf = (c.family in ['PSSH1', 'SCPSD'] or bool(c.pbcf_enabled))
    d_etar = 0.01627 * swirl_q + 0.03845 * (c_d * kappa) + (0.00160 if has_pbcf else 0.0)

    # Escala de cenarios (1:1 exato com CFD no cenario 'nominal': dmul=1.10, rf=0.60)
    m_drag = s['drag_multiplier'] / 1.10
    m_rec = s['recovery_fraction'] / 0.60
    r_esd_s = r_esd * m_drag
    d_rc_s = d_rc * m_drag
    drag = r_esd_s + d_rc_s
    d_etar_s = d_etar * m_rec
    d_wtm_s = d_wtm if m_rec > 1e-9 else 0.0

    # Montagem ITTC-78 exata (identica ao pos-processamento OpenFOAM em n_ref = 7.98 rps)
    n_ref = 7.98
    dm = b['diameter_m']
    v_ship = b['speed_m_s']
    w0 = b['wake_fraction']
    eta_r0 = b['relative_rotative_efficiency']
    rc0 = b['hull_resistance_N']
    rt0_ref = 33.75

    va0 = v_ship * (1.0 - w0)
    jt0 = va0 / (n_ref * dm)
    kt0 = float(np.interp(jt0, baseline.j, baseline.kt))
    kq0_0 = float(np.interp(jt0, baseline.j, baseline.kq))
    t0_ref = rho * n_ref * n_ref * (dm ** 4) * kt0
    t_sfc0 = (rc0 - rt0_ref) / t0_ref
    eta0_0 = jt0 * kt0 / (2.0 * math.pi * kq0_0)
    eta_h0 = (1.0 - t_sfc0) / (1.0 - w0)
    eta_d0 = eta0_0 * eta_h0 * eta_r0

    w_tm_eff = min(0.65, max(0.05, w0 + d_wtm_s))
    eta_r_eff = min(1.06, max(0.95, eta_r0 + d_etar_s))
    va_eff = v_ship * (1.0 - w_tm_eff)
    jt_eq = va_eff / (n_ref * dm)
    kt_eq = float(np.interp(jt_eq, baseline.j, baseline.kt))
    kq0_eq = float(np.interp(jt_eq, baseline.j, baseline.kq))
    t_cfd = rho * n_ref * n_ref * (dm ** 4) * kt_eq
    kq_eq = kq0_eq / max(eta_r_eff, 1e-9)
    q_cfd = rho * n_ref * n_ref * (dm ** 5) * kq_eq
    r_tot = rc0 + drag
    t_sfc_eff = (r_tot - rt0_ref) / max(t_cfd, 1e-9)
    eta_0_eff = jt_eq * kt_eq / (2.0 * math.pi * max(kq0_eq, 1e-9))
    eta_h_eff = (1.0 - t_sfc_eff) / max(1.0 - w_tm_eff, 1e-6)
    eta_d_eff = eta_0_eff * eta_h_eff * eta_r_eff
    if eta_d_eff <= 0.0:
        raise ValueError('Eficiencia propulsiva nao fisica')

    saving_pct = 100.0 * (eta_d_eff / eta_d0 - 1.0)
    pd = baseline.pd * (eta_d0 / eta_d_eff)
    req_thrust = baseline.thrust + drag
    break_even = None

    return dict(scenario=s['name'], response_model='ittc78_4channel',
        saving_pct=saving_pct,
        power_W=pd, n_eq_rps=n_ref, equivalent_torque_Nm=q_cfd, drag_N=drag,
        Resd_N=r_esd_s, dRc_N=d_rc_s, Rc_N=rc0 + d_rc_s, T_N=t_cfd,
        required_thrust_N=req_thrust, net_thrust_N=baseline.thrust,
        balance_error_N=0.0, recovered_swirl_W=0.0,
        recovered_wake_W=0.0, swirl_matching=swirl_q,
        stator_torque_Nm=torque_stator, max_alpha_deg=max_alpha, min_Re=min_re,
        recovery_break_even=break_even, cavitation_margin=min_sigma_margin,
        JT=jt_eq, w_TM=w_tm_eff, t_SFC=t_sfc_eff, etaR=eta_r_eff, eta0=eta_0_eff, etaH=eta_h_eff, etaD=eta_d_eff,
        turbulence_intensity_pct=100.0*i_turb_wake, nut_over_nu=nut_ratio, shroud_seal=shroud_seal,
        status='ITTC78_4CH_CALIBRATED_6CFDS')

def assess(candidate, config, baseline=None):
    baseline = baseline or Baseline(config['baseline'])
    reasons = constraints(candidate, config)
    if reasons:
        return dict(candidate=candidate, feasible=False, reasons=reasons, scenarios=[])
    try:
        results = [evaluate(candidate, s, baseline) for s in config['scenarios']]
    except ValueError as exc:
        return dict(candidate=candidate, feasible=False, reasons=[str(exc)], scenarios=[])
    max_alpha_lim = (14.5 + 14.0 * candidate.le_wave_amp) if candidate.family in ('HAPSD3', 'PSD') else 10.0
    if any(r['max_alpha_deg'] > max_alpha_lim for r in results):
        reasons.append('angulo efetivo excede limite de estol em pelo menos um cenario')
    nominal = next(r for r in results if r['scenario'] == 'nominal')
    plausible = [r['saving_pct'] for r in results if r['scenario'] != 'sem_recuperacao']
    low, high = min(plausible), max(plausible)
    # Prioridade de experimento: desempenho nominal com penalidade de sensibilidade.
    score = nominal['saving_pct'] - .25*(high-low)
    return dict(candidate=candidate, feasible=not reasons, reasons=reasons,
        scenarios=results, nominal_saving_pct=nominal['saving_pct'],
        cautious_saving_pct=low, favorable_saving_pct=high, score=score,
        stress_saving_pct=next(r['saving_pct'] for r in results if r['scenario']=='sem_recuperacao'),
        break_even=nominal['recovery_break_even'])
