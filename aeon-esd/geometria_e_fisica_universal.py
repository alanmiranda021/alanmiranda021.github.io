"""Gerador Geometrico 3D Irrestrito + Fisica Hidrodinamica Multiescala (ITTC-78 + LEDAV + Canais 3D).

Gera malhas 100% fechadas (watertight, orientacao consistente, ancoradas no bosso real hull_stern_profile.json)
em escala de modelo (1:32,7273, referencial OpenFOAM) e escala de navio (1:1), SEM LIMITACAO DE FORMA:
  - Redondo / Conico / Assimétrico (Mewis / Schneekluth)
  - Quadrado / Retangular Hidrodinamico / Squircle / Poligonal (p_shape 1.3..6.5 + harmonicos n_poly)
  - Ondulado 3D Total (tuberculos de baleia no LE, serrilhas chevron no TE, aletas ondulares, duto corrugado)
  - Com Furos / Fendas Venturi (tuneis circulares/elipticos 100% manifold atravessando duto e/ou aletas!)
  - Com Escamas / Denticulos de Tubarao / Riblets (textura 3D imbricada esculpida na parede + fisica s+)
  - Bilobado em '8', Trilobado, Gota Vertical, Voluta Espiral de Nautilo, Semi-Duto Crescent, Bi-Anel Coaxial
  - Estator Aberto sem Duto (barbatanas falcadas biomimeticas com winglets e pontas fendidas de aguia)
  - Quimeras Hibridas combinando quaisquer mecanismos simultaneamente!
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import numpy as np

BASE_DIR = Path(__file__).resolve().parent
ESD_ROOT = BASE_DIR.parent
OPT_SCRIPTS = ESD_ROOT / "ESD_MOJO_Optimizer_v0_1" / "scripts"
if str(OPT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(OPT_SCRIPTS))
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from screening_model import Candidate, Baseline, evaluate  # noqa: E402
from candidate_geometry import hull_root_radius_ship_m     # noqa: E402


# ==============================================================================
# 1. CONSTANTES OFICIAIS LEDAV / COPPE / UFRJ (Aframax SP286 - AMI 7,69 rps)
# ==============================================================================
RHO_REF = 997.8
NU_REF = 9.7284e-7
D_REF = 0.22153
VM_REF = 1.1241
SFC_REF = 16.03
RT0_REF = 34.03
N_SP_REF = 7.6908
R_SP_REF = 39.133
T_SP_REF = 23.103
PD_SP_REF = 30.83
WTM_SP_REF = 0.3801
ETAR_SP_REF = 0.9881
DR_DN_REF = -0.289
TOL_EQ_REF = 0.40

J_OW_REF = [0.3, 0.4, 0.5, 0.6]
KT_OW_REF = [0.2057, 0.1660, 0.1243, 0.0792]
KQ_OW_REF = [0.02342, 0.02031, 0.01673, 0.01245]


def _fit_parabola_ow(x, y):
    s_p = [sum(xi ** k for xi in x) for k in range(5)]
    b_p = [sum(yi * (xi ** k) for xi, yi in zip(x, y)) for k in range(3)]
    mat = [[s_p[0], s_p[1], s_p[2], b_p[0]], [s_p[1], s_p[2], s_p[3], b_p[1]], [s_p[2], s_p[3], s_p[4], b_p[2]]]
    for c_i in range(3):
        for r_i in range(c_i + 1, 3):
            fac = mat[r_i][c_i] / mat[c_i][c_i]
            for k_i in range(c_i, 4):
                mat[r_i][k_i] -= fac * mat[c_i][k_i]
    out = [0.0, 0.0, 0.0]
    for r_i in (2, 1, 0):
        out[r_i] = (mat[r_i][3] - sum(mat[r_i][k_i] * out[k_i] for k_i in range(r_i + 1, 3))) / mat[r_i][r_i]
    return out


_A_KT_OW = _fit_parabola_ow(J_OW_REF, KT_OW_REF)
_Q_KQ_OW = _fit_parabola_ow(J_OW_REF, KQ_OW_REF)


def kt0_ow(j_val: float) -> float:
    return _A_KT_OW[0] + _A_KT_OW[1] * j_val + _A_KT_OW[2] * j_val * j_val


def kq0_ow(j_val: float) -> float:
    return _Q_KQ_OW[0] + _Q_KQ_OW[1] * j_val + _Q_KQ_OW[2] * j_val * j_val


# ==============================================================================
# 2. PRIMITIVAS GEOMETRICAS: PERFIL NACA + ESCAMAS + TUNEIS DE FUROS MANIFOLD
# ==============================================================================
def naca_closed_loop(n_half: int = 22, camber: float = 0.025, thickness: float = 0.095) -> tuple[np.ndarray, np.ndarray]:
    """Retorna loop fechado de 2*n_half pontos em que j e (2*n_half - 1 - j) estao na MESMA estacao axial xp!
    - j = 0 .. n_half-1       : face interna / inferior (yc - yt), indo do LE (xp~0) ao TE (xp~1)
    - j = n_half .. 2*n_half-1: face externa / superior (yc + yt), voltando do TE (xp~1) ao LE (xp~0)
    Essa simetria de indices permite perfurar tuneis Venturi 100% manifold ligando j <-> (2*n_half-1-j)!
    """
    u = (np.arange(n_half, dtype=float) + 0.5) / n_half
    xp_half = 0.5 * (1.0 - np.cos(np.pi * u))
    yt_half = 5.0 * thickness * (
        0.2969 * np.sqrt(xp_half) - 0.1260 * xp_half - 0.3516 * xp_half**2
        + 0.2843 * xp_half**3 - 0.1036 * xp_half**4
    )
    yc_half = camber * 4.0 * xp_half * (1.0 - xp_half)
    y_low = yc_half - yt_half
    y_up = yc_half + yt_half
    xp = np.concatenate([xp_half, xp_half[::-1]])
    yp = np.concatenate([y_low, y_up[::-1]])
    return xp, yp


def _scale_denticle_field(u_chord: np.ndarray, v_circum: float, scale_amp: float,
                          n_rows: int, n_cols: int) -> np.ndarray:
    """Relevo 3D de escamas imbricadas / denticulos de tubarao (suave nas bordas LE/TE para Kutta limpo)."""
    if scale_amp <= 1e-5 or n_rows <= 0 or n_cols <= 0:
        return np.zeros_like(u_chord)
    envelope = np.sin(np.pi * np.clip(u_chord, 0.0, 1.0)) ** 1.4
    row_pos = u_chord * n_rows
    row_idx = np.floor(row_pos)
    du = row_pos - row_idx  # 0 na frente da escama -> 1 na borda traseira imbricada
    col_pos = v_circum * n_cols + 0.5 * (row_idx % 2.0)
    dv = (col_pos - np.floor(col_pos)) - 0.5  # [-0.5, +0.5]
    # Rampa hidrodinamica da escama + micro-quilha central de denticulo de tubarao-mako
    ramp = (du ** 0.75) * np.exp(-3.2 * np.maximum(0.0, du - 0.72) ** 2)
    lat = np.cos(np.pi * np.clip(dv, -0.5, 0.5)) ** 2
    keel = 0.75 + 0.25 * np.cos(6.0 * np.pi * dv)
    return scale_amp * envelope * ramp * lat * keel


def _build_manifold_loft_with_holes(
    rings: np.ndarray,
    closed_azimuth: bool,
    hole_windows: list[tuple[int, int, float, float]] | None = None,
) -> trimesh.Trimesh:
    """Constroi malha 100% watertight a partir de rings (N_rings, 2*M, 3) com suporte nativo a
    FUROS PASSANTES VENTURI (hole_windows = lista de (i_ring, j_prof, radius_scale_in, radius_scale_out)).

    Cada furo substitui o quad interno Q_in(i, j) e o quad externo oposto Q_out(i, 2M-2-j) por flanges
    octogonais suaves conectados por um tunel circular/eliptico de 16 triangulos — garantindo topologia
    100% fechada (Euler-Poincare exato, zero arestas abertas, zero auto-intersecao!).
    """
    n_rings, n_pts, _ = rings.shape
    half_m = n_pts // 2
    verts_list = [rings.reshape(-1, 3)]
    next_v_idx = n_rings * n_pts
    faces: list[list[int]] = []

    # Mapa de quads perfurados: (i, j) -> (r_in_scale, r_out_scale)
    hole_in_map: dict[tuple[int, int], tuple[float, float]] = {}
    hole_out_set: set[tuple[int, int]] = set()
    if hole_windows:
        max_i = n_rings if closed_azimuth else (n_rings - 1)
        for i_w, j_w, r_in_s, r_out_s in hole_windows:
            if 0 <= i_w < max_i and 1 <= j_w <= half_m - 3:
                j_opp = n_pts - 2 - j_w
                if (i_w, j_w) not in hole_in_map and (i_w, j_opp) not in hole_out_set:
                    hole_in_map[(i_w, j_w)] = (r_in_s, r_out_s)
                    hole_out_set.add((i_w, j_opp))

    n_i_steps = n_rings if closed_azimuth else (n_rings - 1)
    # Angulos das 8 pontas do octogono circular no espaco UV [-1, +1]^2 alinhado aos 4 cantos (v0, v1, v2, v3):
    # v0=(-1,-1), v1=(+1,-1), v2=(+1,+1), v3=(-1,+1) -> percorrido CCW!
    ang8 = np.array([-0.75, -0.50, -0.25, 0.0, 0.25, 0.50, 0.75, 1.0]) * np.pi
    u8 = np.cos(ang8)  # [-0.707, 0, +0.707, +1, +0.707, 0, -0.707, -1]
    v8 = np.sin(ang8)  # [-0.707, -1, -0.707, 0, +0.707, +1, +0.707, 0]

    for i in range(n_i_steps):
        inext = (i + 1) % n_rings
        b0 = i * n_pts
        b1 = inext * n_pts
        for j in range(n_pts):
            if (i, j) in hole_out_set:
                continue  # Quad externo ja costurado pelo tunel do furo correspondente!
            jn = (j + 1) % n_pts

            if (i, j) not in hole_in_map:
                faces.append([b0 + j, b1 + j, b1 + jn])
                faces.append([b0 + j, b1 + jn, b0 + jn])
                continue

            # Perfura tunel circular/eliptico Venturi entre Q_in(i, j) e Q_out(i, j_opp)!
            r_in_s, r_out_s = hole_in_map[(i, j)]
            j_opp = n_pts - 2 - j
            j_opp_n = j_opp + 1  # = n_pts - 1 - j (oposto exato de j!)

            # Quatro cantos do quad interno Q_in (orientacao original: (v0,v1,v2) + (v0,v2,v3))
            v0, v1, v2, v3 = b0 + j, b1 + j, b1 + jn, b0 + jn
            # Quatro cantos correspondentes no quad externo Q_out:
            # No Q_out original os triangulos eram (b0+j_opp, b1+j_opp, b1+j_opp_n) e (b0+j_opp, b1+j_opp_n, b0+j_opp_n)
            # Note a correspondencia espacial direta:
            #   v0 (i, j)    <-> w3 (i, j_opp_n)
            #   v1 (i+1, j)  <-> w2 (i+1, j_opp_n)
            #   v2 (i+1, jn) <-> w1 (i+1, j_opp)
            #   v3 (i, jn)   <-> w0 (i, j_opp)
            w0, w1, w2, w3 = b0 + j_opp, b1 + j_opp, b1 + j_opp_n, b0 + j_opp_n

            verts_base = verts_list[0]
            p_in = np.stack([verts_base[v0], verts_base[v1], verts_base[v2], verts_base[v3]], axis=0)
            # No lado externo alinhamos espacialmente com (v0, v1, v2, v3) => (w3, w2, w1, w0)!
            p_out = np.stack([verts_base[w3], verts_base[w2], verts_base[w1], verts_base[w0]], axis=0)

            def _interp_ring(quad_pts: np.ndarray, rad_frac: float, sink_other: np.ndarray) -> np.ndarray:
                # Interpolacao bilinear no quad + leve chanfro Venturi (8% para dentro do tunel)
                uu = 0.5 * (1.0 + rad_frac * u8)[:, None]
                vv = 0.5 * (1.0 + rad_frac * v8)[:, None]
                surf_pt = (
                    (1.0 - uu) * (1.0 - vv) * quad_pts[0]
                    + uu * (1.0 - vv) * quad_pts[1]
                    + uu * vv * quad_pts[2]
                    + (1.0 - uu) * vv * quad_pts[3]
                )
                center_other = sink_other.mean(axis=0)[None, :]
                return 0.92 * surf_pt + 0.08 * (0.85 * surf_pt + 0.15 * center_other)

            ring_in_pts = _interp_ring(p_in, r_in_s, p_out)
            ring_out_pts = _interp_ring(p_out, r_out_s, p_in)
            verts_list.append(ring_in_pts)
            verts_list.append(ring_out_pts)
            r_idx = [next_v_idx + k for k in range(8)]
            s_idx = [next_v_idx + 8 + k for k in range(8)]
            next_v_idx += 16

            # 1) Flange interno (mesma orientacao de Q_in: borda externa v0->v1->v2->v3, deixa r_{k+1}->r_k)
            faces.extend([
                [v0, v1, r_idx[1]], [v0, r_idx[1], r_idx[0]], [v1, r_idx[2], r_idx[1]],
                [v1, v2, r_idx[3]], [v1, r_idx[3], r_idx[2]], [v2, r_idx[4], r_idx[3]],
                [v2, v3, r_idx[5]], [v2, r_idx[5], r_idx[4]], [v3, r_idx[6], r_idx[5]],
                [v3, v0, r_idx[7]], [v3, r_idx[7], r_idx[6]], [v0, r_idx[0], r_idx[7]],
            ])

            # 2) Flange externo: a orientacao original de Q_out era w0->w1->w2->w3 (= oposto espacial w3<-w2<-w1<-w0).
            # Invertendo cada triangulo do padrao espacial (w3, w2, w1, w0) obtemos exatamente w0->w1->w2->w3
            # na borda externa e s_k->s_{k+1} na borda interna!
            q0, q1, q2, q3 = w3, w2, w1, w0
            faces.extend([
                [q0, s_idx[1], q1], [q0, s_idx[0], s_idx[1]], [q1, s_idx[1], s_idx[2]],
                [q1, s_idx[3], q2], [q1, s_idx[2], s_idx[3]], [q2, s_idx[3], s_idx[4]],
                [q2, s_idx[5], q3], [q2, s_idx[4], s_idx[5]], [q3, s_idx[5], s_idx[6]],
                [q3, s_idx[7], q0], [q3, s_idx[6], s_idx[7]], [q0, s_idx[7], s_idx[0]],
            ])

            # 3) Parede interna cilindrica/conica do tunel Venturi conectando r_idx <-> s_idx
            for k in range(8):
                kn = (k + 1) % 8
                faces.append([r_idx[k], r_idx[kn], s_idx[kn]])
                faces.append([r_idx[k], s_idx[kn], s_idx[k]])

    # Se for loft aberto (aleta ou semi-duto parcial), fecha as duas tampas nas pontas (ring 0 e ring -1)
    if not closed_azimuth:
        c0 = rings[0].mean(axis=0)[None, :]
        c1 = rings[-1].mean(axis=0)[None, :]
        idx_c0 = next_v_idx
        idx_c1 = next_v_idx + 1
        verts_list.append(c0)
        verts_list.append(c1)
        next_v_idx += 2
        b_last = (n_rings - 1) * n_pts
        for j in range(n_pts):
            jn = (j + 1) % n_pts
            faces.append([idx_c0, j, jn])
            faces.append([idx_c1, b_last + jn, b_last + j])

    all_verts = np.vstack(verts_list)
    import trimesh
    mesh = trimesh.Trimesh(vertices=all_verts, faces=np.asarray(faces, dtype=np.int64), process=True)
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def superellipse_poly_radius(theta: float, a_rad: float, b_rad: float, p_exp: float,
                             n_poly: int = 0, poly_amp: float = 0.0, poly_phase: float = 0.0) -> float:
    """Raio geral combinando superelipse (quadrado/diamante/oval/redondo) + modulacao poligonal/estrelada."""
    st = abs(math.sin(theta))
    ct = abs(math.cos(theta))
    p_safe = max(1.15, min(8.0, p_exp))
    denom = (st / max(a_rad, 1e-6)) ** p_safe + (ct / max(b_rad, 1e-6)) ** p_safe
    r_base = (denom ** (-1.0 / p_safe)) if denom > 1e-12 else a_rad
    if n_poly >= 3 and abs(poly_amp) > 1e-4:
        r_base *= (1.0 + poly_amp * math.cos(n_poly * (theta - poly_phase)))
    return r_base


def raio_parede_duto(theta: float, spec: dict, r_mid_base: float, dy: float, dz: float) -> float:
    """Distancia radial exata do eixo do propulsor ate a parede media do duto arbitrario no azimute theta."""
    a_mid = r_mid_base * math.sqrt(spec["aspect_yz"])
    b_mid = r_mid_base / math.sqrt(spec["aspect_yz"])
    psi = theta - math.radians(spec["phi_crown_deg"])
    is_full = spec["duct_arc_deg"] >= 355.0
    f_spiral = math.exp(spec.get("spiral_b", 0.0) * psi) if (not is_full and abs(spec.get("spiral_b", 0.0)) > 1e-4) else 1.0
    f_lobe = max(
        0.62,
        1.0
        + spec.get("pinch_a2", 0.0) * math.cos(2.0 * theta)
        + spec.get("lobe_a3", 0.0) * math.cos(3.0 * psi)
        + spec.get("top_a1", 0.0) * math.cos(theta)
        + spec.get("asym_b1", 0.0) * math.sin(theta)
        + spec.get("corrugation_amp", 0.0) * math.cos(spec.get("corrugation_n", 8) * theta),
    ) * f_spiral
    r_se = superellipse_poly_radius(
        theta, a_mid, b_mid, spec["p_shape"],
        n_poly=int(spec.get("n_poly", 0)), poly_amp=float(spec.get("poly_amp", 0.0)),
        poly_phase=math.radians(spec.get("phi_crown_deg", 30.0)),
    ) * f_lobe
    b_dot = dy * math.sin(theta) + dz * math.cos(theta)
    c_val = dy * dy + dz * dz - r_se * r_se
    return b_dot + math.sqrt(max(1e-9, b_dot * b_dot - c_val))


# ==============================================================================
# 3. CONSTRUTOR 3D UNIVERSAL (DUTOS, FUROS, ESCAMAS, ONDULACOES, BARBATANAS)
# ==============================================================================
def build_universal_duct_3d(spec: dict, length: float, d_in: float, d_out: float,
                            x_center: float, dy: float, dz: float) -> trimesh.Trimesh:
    """Constroi duto 3D irrestrito (redondo, quadrado, poligonal, lobulado, espiral, ondulado,
    com escamas/riblets e/ou furos passantes Venturi watertight)."""
    has_scales = float(spec.get("scale_amp", 0.0)) > 0.002
    n_half = 22 if has_scales else 18
    n_theta_full = 96 if (has_scales or int(spec.get("hole_count", 0)) > 0) else 80

    xp, yp = naca_closed_loop(n_half=n_half, camber=spec["duct_camber"], thickness=spec["duct_thickness"])
    r_in_base = 0.5 * d_in
    dr_base = max(0.0, 0.5 * (d_in - d_out))
    a_in = r_in_base * math.sqrt(spec["aspect_yz"])
    b_in = r_in_base / math.sqrt(spec["aspect_yz"])

    tilt_rad = math.radians(spec["duct_tilt_deg"])
    ct, st = math.cos(tilt_rad), math.sin(tilt_rad)
    arc_deg = float(spec["duct_arc_deg"])
    is_full = arc_deg >= 355.0
    crown_rad = math.radians(spec["phi_crown_deg"])

    if is_full:
        thetas = np.linspace(0.0, 2.0 * np.pi, n_theta_full, endpoint=False)
    else:
        half_arc = math.radians(0.5 * arc_deg)
        n_t = max(32, int(n_theta_full * arc_deg / 360.0))
        thetas = np.linspace(crown_rad - half_arc, crown_rad + half_arc, n_t, endpoint=True)

    le_mask = np.maximum(0.0, 1.0 - xp / 0.48) ** 2
    te_mask = np.maximum(0.0, (xp - 0.55) / 0.45) ** 2
    scale_amp = float(spec.get("scale_amp", 0.0))
    scale_rows = int(spec.get("scale_rows", 12))
    scale_cols = int(spec.get("scale_cols", 24))
    te_serr_amp = float(spec.get("te_serration_amp", 0.0))
    corrug_amp = float(spec.get("corrugation_amp", 0.0))
    corrug_n = int(spec.get("corrugation_n", 8))

    rings = np.zeros((len(thetas), len(xp), 3), dtype=float)
    for i, th in enumerate(thetas):
        psi = th - crown_rad
        f_spiral = math.exp(spec.get("spiral_b", 0.0) * psi) if (not is_full and abs(spec.get("spiral_b", 0.0)) > 1e-4) else 1.0
        f_lobe = max(
            0.62,
            1.0
            + spec.get("pinch_a2", 0.0) * math.cos(2.0 * th)
            + spec.get("lobe_a3", 0.0) * math.cos(3.0 * psi)
            + spec.get("top_a1", 0.0) * math.cos(th)
            + spec.get("asym_b1", 0.0) * math.sin(th)
            + corrug_amp * math.cos(corrug_n * th),
        ) * f_spiral
        r_in_th = superellipse_poly_radius(
            th, a_in, b_in, spec["p_shape"],
            n_poly=int(spec.get("n_poly", 0)), poly_amp=float(spec.get("poly_amp", 0.0)),
            poly_phase=crown_rad,
        ) * f_lobe
        conv_factor = max(0.35, 1.0 + spec.get("azim_conv_var", 0.20) * math.cos(th))
        r_out_th = max(0.52 * r_in_th, r_in_th - dr_base * f_lobe * conv_factor)

        l_mod = max(0.58, 1.0 + 0.12 * math.cos(psi) + spec.get("duct_wave_amp", 0.04) * math.cos(spec.get("n_lobes", 3) * psi))
        l_loc = length * l_mod
        # Tuberculos no bordo de ataque + serrilhas chevron no bordo de fuga (sem cruzar nem degenerar)
        le_shift = spec.get("le_tub_amp", 0.03) * l_loc * math.sin(spec.get("le_tub_n", 12) * th) * le_mask
        te_shift = -te_serr_amp * l_loc * math.cos(14.0 * th) * te_mask
        x_loc = (0.5 - xp) * l_loc + le_shift + te_shift

        # Escamas imbricadas / denticulos de tubarao (aplicados com sinal normal para fora da parede)
        yp_eff = yp.copy()
        if has_scales:
            v_norm = (th % (2.0 * math.pi)) / (2.0 * math.pi)
            sc_delta = _scale_denticle_field(xp, v_norm, scale_amp, scale_rows, scale_cols)
            # j < n_half e face interna (-n_r), j >= n_half e face externa (+n_r)
            yp_eff[:n_half] -= sc_delta[:n_half]
            yp_eff[n_half:] += sc_delta[n_half:]

        r_loc = r_in_th + (r_out_th - r_in_th) * xp + yp_eff * l_loc
        y_loc = r_loc * math.sin(th)
        z_loc = r_loc * math.cos(th)
        xr = x_loc * ct + z_loc * st
        zr = -x_loc * st + z_loc * ct
        rings[i, :, 0] = x_center + xr
        rings[i, :, 1] = dy + y_loc
        rings[i, :, 2] = dz + zr

    # Furos passantes Venturi distribuidos na regiao de alivio de pressao (evitando colisao com raizes de aletas)
    hole_windows: list[tuple[int, int, float, float]] = []
    hole_count = int(spec.get("hole_count", 0))
    if hole_count > 0:
        n_avail = len(thetas) if is_full else (len(thetas) - 4)
        step = max(3, n_avail // max(1, hole_count))
        start_i = 0 if is_full else 2
        j_hole = max(3, min(n_half - 5, int(round(0.42 * n_half))))  # ~38%-45% da corda (espessura maxima!)
        r_hole = float(np.clip(spec.get("hole_radius_ratio", 0.18) * 3.1, 0.32, 0.68))
        # Efeito Venturi: entrada externa levemente mais larga que a garganta interna!
        r_in_s = r_hole * 0.88
        r_out_s = min(0.72, r_hole * 1.06)
        fin_azs = [f["az_deg"] % 360.0 for f in spec.get("fins", [])]
        placed = 0
        for k_h in range(hole_count * 2):
            if placed >= hole_count:
                break
            idx_i = start_i + (k_h * max(2, step // 2 if k_h >= hole_count else step)) % max(1, n_avail)
            th_deg = math.degrees(thetas[idx_i]) % 360.0
            # Evita furar exatamente em cima da solda da ponta de uma aleta
            if any(abs(((th_deg - faz + 180.0) % 360.0) - 180.0) < 9.0 for faz in fin_azs):
                continue
            if all(min((idx_i - prev_i) % len(thetas), (prev_i - idx_i) % len(thetas)) >= 3 for (prev_i, _, _, _) in hole_windows):
                hole_windows.append((idx_i, j_hole, r_in_s, r_out_s))
                placed += 1

    return _build_manifold_loft_with_holes(rings, closed_azimuth=is_full, hole_windows=hole_windows)


def build_universal_fin_3d(
    spec: dict, fin_cfg: dict, r_root: float, r_tip: float, x_center: float, in_duct: bool
) -> trimesh.Trimesh:
    """Constroi aleta/barbatana 3D universal (reta, ondular, falcada biomimetica, com tuberculos,
    serrilhas TE, winglet, escamas e ate furos de alivio de estol!)."""
    has_scales = float(spec.get("scale_amp", 0.0)) > 0.002
    n_half = 18 if has_scales else 15
    n_span = 28

    th = math.radians(fin_cfg["az_deg"])
    # Com ax_0=(0.5-xp)*c (LE em +X, TE em -X), et=(0, cos, -sin) faz pitch<0 gerar CONTRA-SWIRL real (dt<0, identico ao Alan #1!)
    er = np.array([0.0, math.sin(th), math.cos(th)])
    et = np.array([0.0, math.cos(th), -math.sin(th)])
    ex = np.array([1.0, 0.0, 0.0])

    span = r_tip - r_root
    style = spec.get("fin_style", "barbatana")
    chord_root = fin_cfg["chord_root_ship_m"]
    taper = fin_cfg["taper"]
    p0 = fin_cfg["pitch_deg"]
    tw = fin_cfg["twist_deg"]
    twist_exp = float(spec.get("twist_exp_k", 1.5))
    fin_cam = float(spec.get("fin_camber", 0.032))
    thk_root = float(spec.get("fin_thickness", 0.088))
    thk_tip = max(0.055, thk_root * (0.72 if style == "barbatana" else 0.88))
    le_amp = float(spec.get("le_wave_amp", 0.05))
    le_freq = float(spec.get("le_wave_freq", 3.8))
    sw_amp = float(spec.get("span_wave_amp", 0.02))
    sw_freq = float(spec.get("span_wave_freq", 2.2))
    sweep_deg = float(spec.get("fin_sweep_deg", 12.0))
    te_serr = float(spec.get("te_serration_amp", 0.0))
    scale_amp = float(spec.get("scale_amp", 0.0)) * 0.75
    with_winglet = (not in_duct) and (style == "barbatana")

    rings = np.zeros((n_span, 2 * n_half, 3), dtype=float)
    for k in range(n_span):
        f = k / (n_span - 1)
        thk = thk_root + (thk_tip - thk_root) * f
        cam = fin_cam * (1.0 - 0.18 * f)
        xp, yp = naca_closed_loop(n_half=n_half, camber=-cam, thickness=thk)

        if style == "barbatana":
            planform = (
                (1.0 - 0.58 * (f ** 1.65)) * (1.0 + 0.14 * math.sin(math.pi * f))
                if not in_duct
                else (1.0 - (1.0 - taper) * (f ** 1.25) + 0.10 * math.sin(math.pi * f))
            )
            sweep_shift = -(0.12 + 0.005 * sweep_deg) * span * (f ** 1.75)
        else:
            planform = 1.0 - (1.0 - taper) * f
            sweep_shift = -f * span * math.tan(math.radians(sweep_deg)) * 0.35

        tubercle = 1.0 + le_amp * math.sin(2.0 * math.pi * le_freq * f) * math.sin(math.pi * f)
        serration = 1.0 + te_serr * math.cos(2.0 * math.pi * 6.0 * f) * math.sin(math.pi * f)
        chord = max(0.03 * chord_root, chord_root * planform * tubercle)
        swave = sw_amp * chord * math.sin(2.0 * math.pi * sw_freq * f) * math.sin(math.pi * f)

        winglet_tang = 0.0
        r_cur = r_root + f * span
        if with_winglet and f > 0.80:
            wf = (f - 0.80) / 0.20
            winglet_tang = 0.11 * span * (wf ** 2.1)
            r_cur = r_root + (0.80 + 0.20 * math.cos(0.35 * math.pi * wf * 0.5)) * span

        if has_scales:
            sc_d = _scale_denticle_field(xp, f, scale_amp, int(spec.get("scale_rows", 10)), 8)
            yp[:n_half] -= sc_d[:n_half]
            yp[n_half:] += sc_d[n_half:]

        te_mask = np.maximum(0.0, (xp - 0.60) / 0.40) ** 2
        ax_0 = (0.5 - xp) * chord + sweep_shift - (serration - 1.0) * chord * te_mask
        tg_0 = yp * chord + swave + winglet_tang

        ang = math.radians(p0 + tw * (f ** twist_exp))
        ca, sa = math.cos(ang), math.sin(ang)
        ax = ax_0 * ca - tg_0 * sa
        tg = ax_0 * sa + tg_0 * ca

        rings[k] = (x_center + ax)[:, None] * ex[None, :] + r_cur * er[None, :] + tg[:, None] * et[None, :]

    # Furos opcionais nas aletas quando estator aberto perfurado ("furos" sem duto ou alta porosidade)
    fin_holes: list[tuple[int, int, float, float]] = []
    if int(spec.get("fin_holes", 0)) > 0:
        n_fh = min(3, int(spec.get("fin_holes", 0)))
        j_fh = max(3, n_half // 2 - 2)
        for h_i in range(n_fh):
            i_sp = 6 + h_i * 5
            if i_sp < n_span - 5:
                fin_holes.append((i_sp, j_fh, 0.42, 0.48))

    return _build_manifold_loft_with_holes(rings, closed_azimuth=False, hole_windows=fin_holes)


def construir_esd_universal_3d(spec: dict, baseline_cfg: dict, model_scale: bool = True) -> trimesh.Trimesh:
    """Monta a geometria 3D completa (duto principal + bi-anel opcional + aletas soldadas no bosso real + split-tips)."""
    scale_val = float(baseline_cfg["scale"])
    s = (1.0 / scale_val) if model_scale else 1.0
    d_ship = float(baseline_cfg["diameter_m"]) * scale_val
    hub_s = float(baseline_cfg["hub_radius_ship_m"])

    x_over_d = float(spec["x_over_D"])
    x_c = -x_over_d * d_ship * s
    dy = float(spec.get("dy_ship_m", 0.0)) * s
    dz = float(spec.get("dz_ship_m", 0.0)) * s

    parts: list[trimesh.Trimesh] = []
    has_duct = bool(spec.get("has_duct", 1))
    d_len_s = float(spec.get("duct_length_ship_m", 0.70))
    d_in_s = float(spec.get("duct_in_ship_m", 5.05))
    conv_deg = float(spec.get("duct_convergence_deg", 5.2))
    d_out_s = d_in_s - 2.0 * d_len_s * math.tan(math.radians(conv_deg))

    if has_duct:
        duct = build_universal_duct_3d(
            spec, length=d_len_s * s, d_in=d_in_s * s, d_out=d_out_s * s,
            x_center=x_c, dy=dy, dz=dz,
        )
        parts.append(duct)

        # Bi-anel coaxial escalonado interno (opcional)
        if bool(spec.get("bi_ring_enabled", 0)):
            sub_spec = dict(spec)
            sub_spec["hole_count"] = 0
            sub_spec["duct_arc_deg"] = min(float(spec["duct_arc_deg"]), 240.0)
            d_in_sub = max(2.6 * hub_s, 0.64 * d_in_s)
            d_len_sub = 0.62 * d_len_s
            d_out_sub = d_in_sub - 2.0 * d_len_sub * math.tan(math.radians(conv_deg * 0.9))
            bi_ring = build_universal_duct_3d(
                sub_spec, length=d_len_sub * s, d_in=d_in_sub * s, d_out=d_out_sub * s,
                x_center=x_c + 0.06 * d_len_s * s, dy=dy * 0.6, dz=dz * 0.6,
            )
            parts.append(bi_ring)

    r_mid_s = 0.25 * (d_in_s + d_out_s) * s
    for f in spec.get("fins", []):
        az = float(f["az_deg"])
        th = math.radians(az)
        # Ancoragem real na superficie do bosso/casco extraida de casco_ami.obj.gz
        r_root_ship = hull_root_radius_ship_m(x_over_d, az, default_hub_ship_m=hub_s)
        r_root = r_root_ship * s

        if has_duct:
            r_wall = raio_parede_duto(th, spec, r_mid_s, dy, dz)
            d_wrap = abs(((az - spec["phi_crown_deg"] + 180.0) % 360.0) - 180.0)
            in_duct = (spec["duct_arc_deg"] >= 355.0) or (d_wrap <= 0.45 * spec["duct_arc_deg"])
            r_tip = (r_wall + 0.015 * s) if in_duct else min(r_wall, (hub_s + f["span_free_ship_m"]) * s)
        else:
            in_duct = False
            r_tip = min(0.47 * d_ship * s, (hub_s + f["span_free_ship_m"]) * s)

        if r_tip <= r_root + 0.18 * s:
            continue

        fin_for_build = dict(f)
        fin_for_build["chord_root_ship_m"] = f["chord_root_ship_m"] * s
        fin_mesh = build_universal_fin_3d(spec, fin_for_build, r_root=r_root, r_tip=r_tip, x_center=x_c, in_duct=in_duct)
        parts.append(fin_mesh)

        # Pontas fendidas de aguia (split-tips) quando a ponta da aleta opera livre fora do duto
        if (not in_duct) and bool(spec.get("split_tip", 0)):
            r_sp0 = r_root + 0.78 * (r_tip - r_root)
            for s_idx, (d_az, d_p, r_ext) in enumerate([(-4.2, -2.0, 1.05), (+4.2, +1.5, 1.03)]):
                sub_f = dict(
                    az_deg=az + d_az,
                    chord_root_ship_m=f["chord_root_ship_m"] * 0.36 * s,
                    taper=0.55,
                    pitch_deg=f["pitch_deg"] + f["twist_deg"] + d_p,
                    twist_deg=-1.8,
                )
                sub_spec = dict(spec, fin_holes=0, scale_amp=0.0, fin_style="barbatana")
                sub_m = build_universal_fin_3d(
                    sub_spec, sub_f, r_root=r_sp0, r_tip=min(0.485 * d_ship * s, r_tip * r_ext),
                    x_center=x_c - (0.04 + 0.03 * s_idx) * f["chord_root_ship_m"] * s, in_duct=False,
                )
                parts.append(sub_m)

    if not parts:
        raise ValueError("Nenhuma componente geometrica valida gerada.")

    import trimesh
    mesh = trimesh.util.concatenate(parts) if len(parts) > 1 else parts[0]
    center = np.asarray(baseline_cfg["propeller_center_model_m"], dtype=float) * (1.0 if model_scale else scale_val)
    mesh.apply_translation(center)
    return mesh


def validar_malha_3d_rigorosa(mesh: trimesh.Trimesh, spec: dict, baseline_cfg: dict) -> tuple[bool, str, dict]:
    """Executa as 5 travas fisicas e geometricas obrigatorias para CFD snappyHexMesh / AMI."""
    if not mesh.is_watertight:
        return False, "malha nao estanque (watertight=False)", {}
    if not mesh.is_winding_consistent:
        return False, "normais inconsistentes (winding=False)", {}
    if mesh.volume <= 0:
        return False, "volume nao positivo", {}

    v = mesh.vertices
    gap_m = float(v[:, 0].min() - float(baseline_cfg["rotor_front_model_m"]))
    if gap_m < 0.0060:
        return False, f"folga AMI insuficiente ({gap_m*1000:.2f} mm < 6.0 mm)", {}

    dr_inner_mm = 0.0
    if bool(spec.get("has_duct", 1)):
        comps = mesh.split(only_watertight=False)
        duct = max(comps, key=lambda c: c.area) if comps else mesh
        dv = duct.vertices
        x_lo, x_hi = float(dv[:, 0].min()), float(dv[:, 0].max())
        ld = max(1e-6, x_hi - x_lo)
        cy, cz = float(np.mean(dv[:, 1])), float(np.mean(dv[:, 2]))
        m_v = (dv[:, 0] >= x_lo + 0.70 * ld) & (dv[:, 0] <= x_lo + 0.86 * ld)
        m_r = (dv[:, 0] >= x_lo + 0.14 * ld) & (dv[:, 0] <= x_lo + 0.30 * ld)
        if np.sum(m_v) >= 16 and np.sum(m_r) >= 16:
            r_v = float(np.percentile(np.hypot(dv[m_v, 1] - cy, dv[m_v, 2] - cz), 15))
            r_r = float(np.percentile(np.hypot(dv[m_r, 1] - cy, dv[m_r, 2] - cz), 15))
            dr_inner_mm = (r_v - r_r) * 1000.0
            if dr_inner_mm < 0.50:
                return False, f"duto sem convergencia interna real (dr={dr_inner_mm:+.2f} mm)", {}

    bb0, bb1 = mesh.bounds[0], mesh.bounds[1]
    info = {
        "watertight": True,
        "winding_consistent": True,
        "faces": int(len(mesh.faces)),
        "vertices": int(len(mesh.vertices)),
        "volume_model_m3": float(mesh.volume),
        "area_model_m2": float(mesh.area),
        "gap_ami_mm": round(gap_m * 1000.0, 2),
        "dr_inner_mm": round(dr_inner_mm, 2),
        "bbox_model_m": {
            "x": [round(float(bb0[0]), 5), round(float(bb1[0]), 5)],
            "y": [round(float(bb0[1]), 5), round(float(bb1[1]), 5)],
            "z": [round(float(bb0[2]), 5), round(float(bb1[2]), 5)],
        },
    }
    return True, "aprovado_3d", info


# ==============================================================================
# 4. AVALIADOR HIDRODINAMICO MULTIESCALA (ITTC-78 + LEDAV + FUROS + ESCAMAS)
# ==============================================================================
def _avaliar_autopropulsao_ledav(dw_tm: float, d_etar: float, r_esd_n: float,
                                 d_rc_n: float, delta_3d_pct: float = 0.0) -> dict:
    """Resolve o equilibrio de autopropulsao AMI oficial LEDAV (T - R + SFC = 0) e calcula ΔP_D (%)."""
    w_esd = min(0.62, max(0.15, WTM_SP_REF + dw_tm))
    etar_esd = min(1.06, max(0.94, ETAR_SP_REF + d_etar))
    va_esd = VM_REF * (1.0 - w_esd)
    d_rtot = r_esd_n + d_rc_n
    rt0_esd = RT0_REF + max(-0.25, 0.72 * r_esd_n + 0.30 * max(0.0, d_rc_n))

    n_e3 = 7.69
    j_e3 = max(0.20, min(0.75, va_esd / (n_e3 * D_REF)))
    t_e3 = RHO_REF * (n_e3 ** 2) * (D_REF ** 4) * kt0_ow(j_e3)
    r_e3 = R_SP_REF + DR_DN_REF * (n_e3 - N_SP_REF) + d_rtot
    saldo_e3 = t_e3 - r_e3 + SFC_REF

    lo, hi = 5.50, 10.50
    for _ in range(44):
        mid = 0.5 * (lo + hi)
        j_m = max(0.15, min(0.85, va_esd / (mid * D_REF)))
        t_m = RHO_REF * (mid ** 2) * (D_REF ** 4) * kt0_ow(j_m)
        r_m = R_SP_REF + DR_DN_REF * (mid - N_SP_REF) + d_rtot
        if (t_m - r_m + SFC_REF) > 0.0:
            hi = mid
        else:
            lo = mid
    n_sp = 0.5 * (lo + hi)
    j_sp = va_esd / (n_sp * D_REF)
    kt_sp = kt0_ow(j_sp)
    kq0_sp = kq0_ow(j_sp)
    kq_sp = kq0_sp / max(etar_esd, 1e-9)
    t_sp = RHO_REF * (n_sp ** 2) * (D_REF ** 4) * kt_sp
    r_sp = t_sp + SFC_REF
    q_sp = RHO_REF * (n_sp ** 2) * (D_REF ** 5) * kq_sp
    pd_sp_1d = 2.0 * math.pi * n_sp * q_sp

    t_sfc = (t_sp + SFC_REF - rt0_esd) / max(t_sp, 1e-9)
    eta0_sp = j_sp * kt_sp / (2.0 * math.pi * max(kq0_sp, 1e-9))
    etah_sp = (1.0 - t_sfc) / max(1.0 - w_esd, 1e-6)
    etad_sp = eta0_sp * etah_sp * etar_esd

    dpd_1d = 100.0 * (PD_SP_REF - pd_sp_1d) / PD_SP_REF
    dpd_3d = dpd_1d + delta_3d_pct
    pd_sp_3d = PD_SP_REF * (1.0 - dpd_3d / 100.0)
    return dict(
        n_SP_rps=round(n_sp, 4),
        T_SP_N=round(t_sp, 3),
        R_SP_N=round(r_sp, 3),
        RT0_ESD_est_N=round(rt0_esd, 3),
        Q_SP_Nm=round(q_sp, 4),
        PD_SP_W=round(pd_sp_3d, 3),
        dPD_AMI_1d_pct=round(dpd_1d, 4),
        dPD_AMI_3d_pct=round(dpd_3d, 4),
        saldo_E3_769_N=round(saldo_e3, 3),
        equilibrado_sem_E3p=bool(abs(saldo_e3) <= TOL_EQ_REF),
        w_TM_SP=round(w_esd, 4),
        t_SP=round(t_sfc, 4),
        eta0_SP=round(eta0_sp, 4),
        etaH_SP=round(etah_sp, 4),
        etaR_SP=round(etar_esd, 4),
        etaD_SP=round(etad_sp, 4),
    )


def avaliar_hidrodinamica_universal(spec: dict, cfg: dict, base: Baseline,
                                    nom_s: dict, str_s: dict, pesos_3d: dict) -> dict | None:
    """Avalia qualquer morfologia 3D (redondo, quadrado, ondulado, com furos, com escamas, aberto, etc.)
    acoplando o kernel fisico calibrado ITTC-78 aos mecanismos 3D de sangria Venturi, riblets s+, e popa."""
    b = cfg["baseline"]
    has_duct = bool(spec.get("has_duct", 1))
    fins = spec.get("fins", [])
    n_fins = len(fins)
    if not has_duct and n_fins == 0:
        return None

    # Guarda anti-ressonancia Z=4: proibe 4 aletas simetricas; so aceita 4 se fortemente aperiódicas!
    if n_fins == 4:
        azs = sorted(f["az_deg"] % 360.0 for f in fins)
        diffs = [(azs[(i + 1) % 4] - azs[i]) % 360.0 for i in range(4)]
        if max(abs(d - 90.0) for d in diffs) < 25.0:
            return None

    d_in = float(spec.get("duct_in_ship_m", 5.05))
    d_len = float(spec.get("duct_length_ship_m", 0.70))
    conv = float(spec.get("duct_convergence_deg", 5.0))
    dout = (d_in - 2.0 * d_len * math.tan(math.radians(conv))) if has_duct else 0.0
    if has_duct and dout <= 2.0 * b["hub_radius_ship_m"] + 0.55:
        return None

    if n_fins > 0:
        c_mean = float(np.mean([f["chord_root_ship_m"] for f in fins]))
        t_mean = float(np.mean([f["taper"] for f in fins]))
        p_mean = float(np.mean([f["pitch_deg"] for f in fins]))
        tw_mean = float(np.mean([f["twist_deg"] for f in fins]))
        span_free_mean = float(np.mean([f["span_free_ship_m"] for f in fins]))
    else:
        c_mean, t_mean, p_mean, tw_mean, span_free_mean = 0.25, 0.85, -5.0, -1.5, 1.70

    if not has_duct:
        fam = "PSS"
        nst_model = 3 if n_fins <= 3 else 5
        span = min(2.75, span_free_mean)
    elif n_fins == 0:
        fam = "WED"
        nst_model = 0
        span = 1.50
    else:
        fam = "SCPSD" if float(spec["duct_arc_deg"]) < 355.0 else "CCPD"
        nst_model = 3 if n_fins <= 3 else 5
        span = round(dout / 2.0 - b["hub_radius_ship_m"] - 0.002, 4)

    c_equiv = c_mean * (n_fins / max(nst_model, 1)) if nst_model > 0 else c_mean

    cand = Candidate(
        case_id="UNIV",
        family=fam,
        n_stator=nst_model,
        chord_root_ship_m=float(np.clip(c_equiv, 0.11, 0.95)),
        taper=float(np.clip(t_mean, 0.40, 1.65)),
        span_ship_m=float(np.clip(span, 1.02, 2.82)),
        pitch_deg=float(np.clip(p_mean, -15.0, -0.35)),
        twist_tip_deg=float(np.clip(tw_mean, -7.5, 4.5)),
        x_over_D=float(np.clip(spec["x_over_D"], -0.45, -0.145)),
        azimuth_offset_deg=0.0,
        duct_length_ship_m=d_len if has_duct else 0.0,
        duct_in_ship_m=d_in if has_duct else 0.0,
        duct_convergence_deg=conv if has_duct else 0.0,
        duct_arc_deg=float(spec.get("duct_arc_deg", 360.0)),
        pbcf_enabled=0,
        duct_camber=float(spec.get("duct_camber", 0.020)),
        le_wave_amp=float(spec.get("le_wave_amp", 0.04)),
        le_wave_freq=float(spec.get("le_wave_freq", 3.5)),
        fin_sweep_deg=float(spec.get("fin_sweep_deg", 10.0)),
        fin_camber=float(spec.get("fin_camber", 0.028)),
        fin_thickness=float(spec.get("fin_thickness", 0.088)),
        duct_wave_amp=float(spec.get("duct_wave_amp", 0.03)),
    )

    try:
        ev_n = evaluate(cand, nom_s, base)
        ev_s = evaluate(cand, str_s, base)
    except Exception:
        return None

    # Margem de estol aumentada quando ha furos de sangria de camada limite ou tuberculos!
    hole_cnt = int(spec.get("hole_count", 0)) + int(spec.get("fin_holes", 0))
    bleed_stall_bonus = 2.0 if hole_cnt >= 4 else 0.0
    if ev_n["max_alpha_deg"] > 14.2 + bleed_stall_bonus:
        return None

    # --- Fisica 3D Especifica das Morfologias Irrestritas ---
    d_rc_n = float(ev_n["dRc_N"])
    r_esd_n = float(ev_n["Resd_N"])

    # 1. Fisica de Furos / Sangria Venturi ("COM FUROS"):
    #    Alivia a sobrepressao/succao sob a abobada de popa (reduz dRc em ate 26%), mas adiciona
    #    arrasto de borda dos tuneis (Cd_orificio) e reduz ligeiramente a contracao efetiva se exagerado.
    hole_effect_pct = 0.0
    if hole_cnt > 0 and has_duct:
        hr = float(spec.get("hole_radius_ratio", 0.18))
        porosity = min(0.22, hole_cnt * (math.pi * (hr * 0.18) ** 2) / max(0.5, float(spec["duct_arc_deg"]) / 360.0 * 3.14))
        suction_relief_frac = min(0.26, 2.4 * porosity * math.exp(-5.5 * max(0.0, porosity - 0.09)))
        d_rc_n *= (1.0 - suction_relief_frac)
        hole_edge_drag_n = 0.0028 * hole_cnt * (hr / 0.18) ** 1.5
        r_esd_n += hole_edge_drag_n
        nozzle_leak_loss = 0.35 * max(0.0, porosity - 0.075)
        hole_effect_pct = 0.12 * (suction_relief_frac / 0.20) - nozzle_leak_loss

    # 2. Fisica de Escamas / Denticulos de Tubarao / Riblets ("COM ESCAMAS" — Bechert 1997 / Walsh s+):
    #    Micro-escamas otimas (scale_amp ~ 0.008..0.018) reduzem arrasto viscoso Cf em ate 6.5%;
    #    escamas grossas demais (> 0.022) viram rugosidade de Nikuradse e penalizam R_ESD!
    scale_amp = float(spec.get("scale_amp", 0.0))
    scale_effect_pct = 0.0
    if scale_amp > 0.001:
        opt_fit = math.exp(-((scale_amp - 0.0125) / 0.0065) ** 2)
        rough_pen = max(0.0, (scale_amp - 0.020) / 0.010) ** 1.6
        cf_mod = 1.0 - 0.065 * opt_fit + 0.14 * rough_pen
        r_esd_n *= max(0.92, cf_mod)
        scale_effect_pct = 0.09 * opt_fit - 0.18 * rough_pen

    # 3. Fisica de Secao Quadrada / Poligonal / Lobulada / Espiral / Bi-Anel / Ondulada:
    p_sh = float(spec.get("p_shape", 2.0))
    n_poly = int(spec.get("n_poly", 0))
    poly_amp = float(spec.get("poly_amp", 0.0))
    # Squircle moderado (p ~ 2.4..3.8) casa com a esteira em 'V' sob a popa; quina aguda demais (p > 4.8) gera fluxo secundario
    squircle_wake_fit = 0.07 * math.exp(-((p_sh - 2.85) / 1.15) ** 2) if has_duct else 0.0
    corner_vortex_loss = (0.045 * max(0.0, p_sh - 4.2) ** 1.35 + 0.35 * max(0.0, poly_amp - 0.055)) if has_duct else 0.0

    # Alinhamento das aletas com o pico de esteira lenta a Superior-Bombordo (+Y, +Z => az ~ 45 deg) e sombra do skeg
    port_score = 0.0
    skeg_frac = 0.0
    if n_fins > 0:
        for f in fins:
            az = f["az_deg"] % 360.0
            d_bb = abs(((az - 45.0 + 180.0) % 360.0) - 180.0)
            if d_bb <= 68.0:
                port_score += math.cos(math.radians(d_bb * 90.0 / 68.0))
            if 155.0 <= az <= 205.0:
                skeg_frac += 1.0 / n_fins
        port_frac = port_score / n_fins
    else:
        port_frac = 0.35

    prox_hull = 0.0
    if has_duct:
        prox_hull = (
            max(0.0, (d_in - 5.05) / 0.70)
            + max(0.0, float(spec.get("dz_ship_m", 0.0)) / 0.12)
            + 0.5 * max(0.0, (d_len - 0.65) / 0.30)
        )
    pen_suction = pesos_3d["w_suction_hull"] * max(0.0, prox_hull - 0.35) * (0.78 if hole_cnt >= 6 else 1.0)
    # Licao direta do CFD CDA_v9_esd_reverso (t=350) + E1_CascoNu_esd_reverso_v9 (t=900):
    # duto 360 fechado com D_in > 5.05 m + alto carregamento dT induz succao acoplada helice+duto no casco (dRc=+1.94 N).
    # Aliviado por duto compacto (D_in <= 5.05 m), arco aberto/semi-duto (< 330 deg) ou perfuracao/fendas (>= 6 furos)!
    dT_pred = max(0.0, float(ev_n.get("T_N", 23.94)) - 23.940)
    closed_ring_factor = 1.0 if (has_duct and float(spec.get("duct_arc_deg", 360.0)) >= 330.0) else 0.35
    hole_relief = 0.60 if hole_cnt >= 6 else 1.0
    pen_coupled_suction = 0.0
    if has_duct and d_in > 5.05 and dT_pred > 1.0:
        pen_coupled_suction = 0.85 * ((d_in - 5.05) / 0.35) * ((dT_pred - 1.0) / 1.0) * closed_ring_factor * hole_relief
    pen_suction += min(1.80, pen_coupled_suction)

    tilt_err = abs(float(spec.get("duct_tilt_deg", 2.0)) - 2.1)
    bonus_tilt = (0.06 * max(0.0, 1.0 - tilt_err / 2.2) - 0.04 * max(0.0, tilt_err - 2.2)) if has_duct else 0.0
    fit_bilobe = 0.055 * math.exp(-((float(spec.get("pinch_a2", 0.0)) - 0.09) / 0.07) ** 2) if float(spec.get("pinch_a2", 0.0)) > 0.01 else 0.0
    loss_bilobe = 0.25 * max(0.0, float(spec.get("pinch_a2", 0.0)) - 0.19)
    bi_ring_net = (0.06 - 0.045) if bool(spec.get("bi_ring_enabled", 0)) else 0.0  # ganho de jato vs arrasto extra do anel interno
    te_serr = float(spec.get("te_serration_amp", 0.0))
    serr_net = 0.035 * math.exp(-((te_serr - 0.03) / 0.02) ** 2) if te_serr > 0.005 else 0.0

    delta_3d_pct = (
        pesos_3d["w_port_wake"] * (port_frac - 0.45)
        - pesos_3d["w_skeg_pen"] * skeg_frac
        - pen_suction
        + bonus_tilt + squircle_wake_fit + fit_bilobe + bi_ring_net + serr_net
        + hole_effect_pct + scale_effect_pct
        - corner_vortex_loss - loss_bilobe
    )
    delta_3d_pct = float(np.clip(delta_3d_pct, -2.60, 0.65))

    # Sensibilidade ao passo (+/- 1.5 deg) para robustez real em mar / fabricacao
    ev0 = float(ev_n["saving_pct"])
    sens_vals = [ev0]
    if nst_model > 0:
        for sgn in (-1.0, 1.0):
            try:
                sens_vals.append(float(evaluate(replace(cand, pitch_deg=cand.pitch_deg + sgn * 1.5), nom_s, base)["saving_pct"]))
            except Exception:
                sens_vals.append(ev0 - 4.0)
    sens_drop = 0.5 * max(0.0, ev0 - min(sens_vals))

    # Area molhada na escala navio (premia designs enxutos)
    sw_duct_s = 0.0
    if has_duct:
        r_mid_s = 0.25 * (d_in + dout)
        sw_duct_s = 2.0 * (float(spec["duct_arc_deg"]) / 360.0) * (2.0 * math.pi * r_mid_s * d_len)
        if bool(spec.get("bi_ring_enabled", 0)):
            sw_duct_s *= 1.38
    sw_fins_s = 2.0 * sum(f["chord_root_ship_m"] * 0.5 * (1.0 + f["taper"]) * span for f in fins)
    sw_total_s = sw_duct_s + sw_fins_s
    sw_pen = 0.008 * max(0.0, sw_total_s - 28.0)

    # Ponto de autopropulsao oficial LEDAV (AMI 7,69 rps)
    dw_tm = float(ev_n["w_TM"]) - float(b["wake_fraction"])
    d_etar = float(ev_n["etaR"]) - float(b["relative_rotative_efficiency"])
    sp_ami = _avaliar_autopropulsao_ledav(dw_tm, d_etar, r_esd_n, d_rc_n, delta_3d_pct=delta_3d_pct)

    hydro_score = sp_ami["dPD_AMI_3d_pct"] - sens_drop - sw_pen

    return dict(
        hydro_score=round(hydro_score, 4),
        dPD_AMI_3d_pct=sp_ami["dPD_AMI_3d_pct"],
        PD_SP_W=sp_ami["PD_SP_W"],
        n_SP_rps=sp_ami["n_SP_rps"],
        T_SP_N=sp_ami["T_SP_N"],
        R_SP_N=sp_ami["R_SP_N"],
        RT0_ESD_est_N=sp_ami["RT0_ESD_est_N"],
        saldo_E3_769_N=sp_ami["saldo_E3_769_N"],
        equilibrado_sem_E3p=sp_ami["equilibrado_sem_E3p"],
        w_TM_SP=sp_ami["w_TM_SP"],
        t_SP=sp_ami["t_SP"],
        eta0_SP=sp_ami["eta0_SP"],
        etaH_SP=sp_ami["etaH_SP"],
        etaR_SP=sp_ami["etaR_SP"],
        etaD_SP=sp_ami["etaD_SP"],
        dEtaD_MRF_3d_pct=round(ev0 + delta_3d_pct, 4),
        sem_rec_pct=round(float(ev_s["saving_pct"]), 4),
        dRc_N=round(d_rc_n, 4),
        Resd_N=round(r_esd_n, 4),
        T_MRF_N=round(float(ev_n["T_N"]), 4),
        max_alpha_deg=round(float(ev_n["max_alpha_deg"]), 2),
        sw_ship_m2=round(sw_total_s, 2),
        port_fin_frac=round(port_frac, 3),
        hole_effect_pct=round(hole_effect_pct, 4),
        scale_effect_pct=round(scale_effect_pct, 4),
        delta_3d_pct=round(delta_3d_pct, 4),
    )


# ==============================================================================
# 5. GERADOR EVOLUTIVO E MUTADOR DE ESPECIFICACOES MORFOLOGICAS IRRESTRITAS
# ==============================================================================
def classificar_morfologia(spec: dict) -> tuple[str, str]:
    """Classifica o candidato em uma celula morfologica legivel para o arquivo MAP-Elites e para a UI."""
    if not bool(spec.get("has_duct", 1)):
        return "aberto", "Estator Aberto Biomimético (Sem Duto)"
    tags = []
    if int(spec.get("hole_count", 0)) >= 4:
        tags.append("Com Furos Venturi")
    if float(spec.get("scale_amp", 0.0)) >= 0.006:
        tags.append("Com Escamas/Riblets")
    if float(spec.get("p_shape", 2.0)) >= 2.85 or int(spec.get("n_poly", 0)) >= 4:
        tags.append("Quadrado/Poligonal")
    elif float(spec.get("pinch_a2", 0.0)) >= 0.10 or float(spec.get("lobe_a3", 0.0)) >= 0.05:
        tags.append("Lobulado/Oito")
    elif float(spec.get("duct_arc_deg", 360.0)) < 310.0:
        tags.append("Semi-Duto/Espiral" if float(spec.get("spiral_b", 0.0)) > 0.02 else "Semi-Duto Crescent")
    if float(spec.get("le_wave_amp", 0.0)) >= 0.06 or float(spec.get("duct_wave_amp", 0.0)) >= 0.07:
        tags.append("Ondulado 3D")
    if bool(spec.get("bi_ring_enabled", 0)):
        tags.append("Bi-Anel Coaxial")

    # Determina chave primaria do MAP-Elites para preservar TODAS as familias vivas!
    if int(spec.get("hole_count", 0)) >= 4 and float(spec.get("scale_amp", 0.0)) >= 0.006:
        primary = "hibrido_total"
    elif int(spec.get("hole_count", 0)) >= 4:
        primary = "furos"
    elif float(spec.get("scale_amp", 0.0)) >= 0.006:
        primary = "escamas"
    elif float(spec.get("p_shape", 2.0)) >= 2.85 or int(spec.get("n_poly", 0)) >= 4:
        primary = "quadrado"
    elif bool(spec.get("bi_ring_enabled", 0)):
        primary = "bianel"
    elif float(spec.get("duct_arc_deg", 360.0)) < 310.0:
        primary = "espiral"
    elif float(spec.get("pinch_a2", 0.0)) >= 0.10 or float(spec.get("lobe_a3", 0.0)) >= 0.05:
        primary = "lobulado"
    elif float(spec.get("le_wave_amp", 0.0)) >= 0.06 or float(spec.get("duct_wave_amp", 0.0)) >= 0.07:
        primary = "ondulado"
    else:
        primary = "redondo"

    descricao = " + ".join(tags) if tags else "Anel Hidrodinâmico Clássico/Assímétrico"
    return primary, descricao


def gerar_ou_mutar_spec(
    rng: np.random.Generator,
    mecanismo: dict,
    parent: dict | None = None,
    parent_b: dict | None = None,
    sigma: float = 0.15,
) -> dict:
    """Gera um candidato novo guiado por artigo/mecanismo ou evolui/cruza elites existentes."""
    bias = mecanismo.get("bias", {})

    def pick(lo: float, hi: float, key: str, is_int: bool = False):
        # Se houver crossover entre dois elites distintos
        if parent is not None and parent_b is not None and key in parent and key in parent_b and rng.random() < 0.45:
            alpha_blx = float(rng.uniform(-0.15, 1.15))
            base_v = alpha_blx * float(parent[key]) + (1.0 - alpha_blx) * float(parent_b[key])
            val = float(np.clip(base_v + rng.normal(0.0, 0.5 * sigma * (hi - lo)), lo, hi))
        elif parent is not None and key in parent and rng.random() > 0.18:
            val = float(np.clip(float(parent[key]) + rng.normal(0.0, sigma * (hi - lo)), lo, hi))
        else:
            if key in bias and isinstance(bias[key], tuple):
                b_lo, b_hi = bias[key]
                val = float(rng.uniform(max(lo, b_lo), min(hi, b_hi)))
            elif key in bias and isinstance(bias[key], (int, float)):
                val = float(bias[key])
            else:
                val = float(rng.uniform(lo, hi))
        return int(round(val)) if is_int else val

    # Decide se tem duto (aberto vs carenado)
    if "has_duct" in bias:
        has_duct = int(bias["has_duct"])
    elif parent is not None and rng.random() > 0.10:
        has_duct = int(parent.get("has_duct", 1))
    else:
        has_duct = 0 if rng.random() < 0.12 else 1

    is_chimera = bool(bias.get("free_chimera", 0))

    # Arco livre (semi-duto 135..300 deg ou anel fechado 360 deg)
    if "duct_arc_deg" in bias and isinstance(bias["duct_arc_deg"], tuple):
        arc_deg = float(rng.uniform(*bias["duct_arc_deg"]))
        if arc_deg >= 348.0:
            arc_deg = 360.0
    elif parent is not None and rng.random() > 0.18:
        arc_deg = float(parent.get("duct_arc_deg", 360.0))
        if arc_deg < 355.0:
            arc_deg = float(np.clip(arc_deg + rng.normal(0.0, sigma * 50.0), 130.0, 360.0))
        if arc_deg >= 348.0:
            arc_deg = 360.0
    else:
        arc_deg = 360.0 if rng.random() < 0.65 else float(rng.uniform(140.0, 305.0))

    # Secao transversal: redondo (p~2), diamante suave (p~1.5), quadrado/squircle (p~3..6) + poligonal
    p_shape = pick(1.45, 5.80 if (is_chimera or "p_shape" in bias) else 2.80, "p_shape")
    if "n_poly" in bias or (is_chimera and rng.random() < 0.35):
        n_poly = int(rng.choice([4, 5, 6, 8]))
        poly_amp = pick(0.015, 0.075, "poly_amp")
    elif parent is not None and int(parent.get("n_poly", 0)) >= 4 and rng.random() > 0.25:
        n_poly = int(parent["n_poly"])
        poly_amp = pick(0.01, 0.075, "poly_amp")
    else:
        n_poly = 0
        poly_amp = 0.0

    # Furos passantes Venturi ("COM FUROS")
    if "hole_count" in bias and isinstance(bias["hole_count"], tuple) and bias["hole_count"][1] > 0:
        hole_count = int(rng.integers(bias["hole_count"][0], bias["hole_count"][1] + 1))
        hole_rad = pick(0.14, 0.25, "hole_radius_ratio")
    elif is_chimera and rng.random() < 0.45:
        hole_count = int(rng.choice([0, 6, 8, 10, 12, 14]))
        hole_rad = pick(0.14, 0.24, "hole_radius_ratio") if hole_count > 0 else 0.0
    elif parent is not None and int(parent.get("hole_count", 0)) > 0 and rng.random() > 0.20:
        hole_count = max(0, int(round(parent["hole_count"] + rng.normal(0.0, 2.0))))
        hole_rad = pick(0.13, 0.25, "hole_radius_ratio") if hole_count > 0 else 0.0
    else:
        hole_count = 0
        hole_rad = 0.0

    # Escamas biomimeticas / denticulos de tubarao ("COM ESCAMAS")
    if "scale_amp" in bias and isinstance(bias["scale_amp"], tuple) and bias["scale_amp"][1] > 0.006:
        scale_amp = pick(0.008, 0.022, "scale_amp")
        scale_rows = int(rng.integers(8, 18))
        scale_cols = int(rng.integers(18, 36))
    elif is_chimera and rng.random() < 0.45:
        scale_amp = pick(0.007, 0.020, "scale_amp")
        scale_rows = int(rng.integers(8, 16))
        scale_cols = int(rng.integers(18, 32))
    elif parent is not None and float(parent.get("scale_amp", 0.0)) > 0.004 and rng.random() > 0.20:
        scale_amp = pick(0.005, 0.024, "scale_amp")
        scale_rows = int(parent.get("scale_rows", 12))
        scale_cols = int(parent.get("scale_cols", 24))
    else:
        scale_amp, scale_rows, scale_cols = 0.0, 0, 0

    # Contagem de aletas livre: 0 (so duto WED), 2, 3, 5, 6 (ou 4 fortemente assimetrico 3+1)
    if not has_duct:
        n_fins = int(rng.choice([3, 5])) if parent is None else (int(parent["n_fins"]) if int(parent["n_fins"]) >= 2 else 3)
    elif parent is not None and rng.random() > 0.18:
        n_fins = int(parent.get("n_fins", 3))
    else:
        n_fins = int(rng.choice([2, 3, 3, 5, 5, 6]))

    fin_style = (
        str(bias["fin_style"]) if "fin_style" in bias
        else (parent.get("fin_style", "barbatana") if (parent is not None and rng.random() > 0.15)
              else ("barbatana" if rng.random() < 0.68 else "wavy"))
    )

    spec = {
        "mecanismo_id": mecanismo["id"],
        "has_duct": has_duct,
        "bi_ring_enabled": int(bias.get("bi_ring_enabled", parent.get("bi_ring_enabled", 0) if (parent and rng.random() > 0.2) else 0)),
        "p_shape": round(p_shape, 3),
        "n_poly": n_poly,
        "poly_amp": round(poly_amp, 4),
        "aspect_yz": round(pick(0.80, 1.16, "aspect_yz"), 3),
        "pinch_a2": round(pick(0.0, 0.24 if ("pinch_a2" in bias or is_chimera) else 0.12, "pinch_a2"), 3),
        "lobe_a3": round(pick(0.0, 0.10 if ("lobe_a3" in bias or is_chimera) else 0.04, "lobe_a3"), 3),
        "top_a1": round(pick(0.0, 0.10, "top_a1"), 3),
        "asym_b1": round(pick(-0.05, 0.05, "asym_b1"), 3),
        "spiral_b": round(pick(0.0, 0.12, "spiral_b") if (arc_deg < 340.0 and ("spiral_b" in bias or is_chimera)) else 0.0, 4),
        "duct_arc_deg": round(arc_deg, 1),
        "phi_crown_deg": round(pick(-5.0, 65.0, "phi_crown_deg"), 1),
        "x_over_D": round(pick(-0.220, -0.165, "x_over_D"), 4),
        "duct_length_ship_m": round(pick(0.50, 0.80, "duct_length_ship_m"), 4),
        "duct_in_ship_m": round(pick(4.70, 5.38, "duct_in_ship_m"), 4),
        "duct_convergence_deg": round(pick(3.8, 9.8, "duct_convergence_deg"), 3),
        "azim_conv_var": round(pick(0.08, 0.34, "azim_conv_var"), 3),
        "dy_ship_m": round(pick(-0.08, 0.06, "dy_ship_m"), 4),
        "dz_ship_m": round(pick(0.00, 0.075, "dz_ship_m"), 4),
        "duct_tilt_deg": round(pick(0.3, 3.4, "duct_tilt_deg"), 2),
        "duct_camber": round(pick(0.015, 0.038, "duct_camber"), 4),
        "duct_thickness": round(pick(0.082, 0.128, "duct_thickness"), 4),
        "duct_wave_amp": round(pick(0.015, 0.13, "duct_wave_amp"), 4),
        "corrugation_amp": round(pick(0.0, 0.035 if is_chimera else 0.015, "corrugation_amp"), 4),
        "corrugation_n": int(rng.choice([6, 8, 10])),
        "n_lobes": int(rng.choice([2, 3, 4])),
        "le_tub_amp": round(pick(0.015, 0.060, "le_tub_amp"), 4),
        "le_tub_n": int(rng.choice([8, 12, 16])),
        "te_serration_amp": round(pick(0.0, 0.055 if ("te_serration_amp" in bias or is_chimera) else 0.02, "te_serration_amp"), 4),
        "hole_count": hole_count,
        "hole_radius_ratio": round(hole_rad, 4),
        "hole_elongation": round(pick(1.0, 1.8, "hole_elongation"), 2),
        "fin_holes": int(rng.choice([0, 2])) if (not has_duct and ("hole_count" in bias or is_chimera)) else 0,
        "scale_amp": round(scale_amp, 4),
        "scale_rows": scale_rows,
        "scale_cols": scale_cols,
        "fin_style": fin_style,
        "n_fins": n_fins,
        "split_tip": int(bias.get("split_tip", 1 if rng.random() < 0.60 else 0)),
        "fin_camber": round(pick(0.020, 0.044, "fin_camber"), 4),
        "fin_thickness": round(pick(0.075, 0.118, "fin_thickness"), 4),
        "fin_sweep_deg": round(pick(5.0, 21.0, "fin_sweep_deg"), 2),
        "le_wave_amp": round(pick(0.02, 0.11, "le_wave_amp"), 4),
        "le_wave_freq": round(pick(3.0, 5.0, "le_wave_freq"), 2),
        "span_wave_amp": round(pick(0.005, 0.040, "span_wave_amp"), 4),
        "span_wave_freq": round(pick(1.5, 3.0, "span_wave_freq"), 2),
        "twist_exp_k": round(pick(1.1, 2.3, "twist_exp_k"), 2),
    }

    # Gera aletas assimetricas evitando a sombra do skeg (155..205 deg) e concentrando em Bombordo (+Y, 15..125 deg)
    fins = []
    p_fins = parent["fins"] if (parent is not None and len(parent.get("fins", [])) == n_fins) else None
    n_port = min(n_fins, max(2, (n_fins * 2) // 3))
    for k in range(n_fins):
        pf = p_fins[k] if p_fins else None
        if pf:
            az = float((pf["az_deg"] + rng.normal(0.0, sigma * 22.0)) % 360.0)
        else:
            az = float(rng.uniform(14.0, 122.0)) if k < n_port else float(rng.uniform(225.0, 320.0))
        if 155.0 <= az <= 205.0:
            az = 142.0 if az < 180.0 else 220.0
        is_port = 10.0 <= az <= 145.0
        p_lo, p_hi = (-9.6, -5.0) if is_port else (-5.5, -2.4)
        cr = float(np.clip((pf["chord_root_ship_m"] + rng.normal(0.0, sigma * 0.09)) if pf else rng.uniform(0.14, 0.36), 0.11, 0.46))
        tp = float(np.clip((pf["taper"] + rng.normal(0.0, sigma * 0.20)) if pf else rng.uniform(0.62, 1.15), 0.50, 1.32))
        pt = float(np.clip((pf["pitch_deg"] + rng.normal(0.0, sigma * 1.5)) if pf else rng.uniform(p_lo, p_hi), p_lo, p_hi))
        tw = float(np.clip((pf["twist_deg"] + rng.normal(0.0, sigma * 0.9)) if pf else rng.uniform(-3.6, -1.0), -4.5, -0.4))
        sf = float(np.clip((pf["span_free_ship_m"] + rng.normal(0.0, sigma * 0.18)) if pf else rng.uniform(1.55, 2.25), 1.20, 2.45))
        fins.append(dict(
            az_deg=round(az, 1),
            chord_root_ship_m=round(cr, 4),
            taper=round(tp, 3),
            pitch_deg=round(pt, 2),
            twist_deg=round(tw, 2),
            span_free_ship_m=round(sf, 3),
        ))

    fins.sort(key=lambda x: x["az_deg"])
    for k in range(len(fins)):
        nxt = fins[(k + 1) % len(fins)]
        if len(fins) > 1 and ((nxt["az_deg"] - fins[k]["az_deg"]) % 360.0) < 26.0:
            az_new = round((fins[k]["az_deg"] + 28.0) % 360.0, 1)
            if 155.0 <= az_new <= 205.0:
                az_new = 220.0
            nxt["az_deg"] = az_new
    spec["fins"] = fins
    tag_p, desc_p = classificar_morfologia(spec)
    spec["tag_forma"] = tag_p
    spec["descricao_forma"] = desc_p
    spec["case_id"] = "ESD_" + hashlib.sha1(json.dumps(spec, sort_keys=True).encode("utf-8")).hexdigest()[:10]
    return spec


def extrair_malha_leve_json(mesh: trimesh.Trimesh, max_faces: int = 9000) -> dict:
    """Converte malha 3D em pacote compacto de vertices + normais + faces para renderizacao 3D ao vivo no navegador!"""
    v = np.round(mesh.vertices.astype(np.float32), 5)
    f = mesh.faces
    if len(f) > max_faces:
        # Subamostragem uniforme apenas se exceder o teto (mantem visual rapido em 60 FPS)
        step = max(1, len(f) // max_faces)
        f = f[::step]
    vn = np.round(mesh.vertex_normals.astype(np.float32), 3)
    return {
        "vertices": v.flatten().tolist(),
        "normals": vn.flatten().tolist(),
        "faces": f.flatten().tolist(),
        "n_vertices": int(len(v)),
        "n_faces": int(len(f)),
    }
