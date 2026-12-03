"""Superficies parametricas dos candidatos (PSS, PSD Hibrido estilo Mewis Duct, e WED estilo Schneekluth).

Ancoragem geometrica:
- Para PSD Hibrido, as aletas internas conectam-se do raio do cubo ate a parede interna do anel convergente,
  garantindo integracao estrutural e efeito endplate real sem protusao externa;
- Todas as malhas sao fechadas (watertight), orientadas consistentemente e validadas para snappyHexMesh.
"""
import json
import math
from pathlib import Path
import numpy as np

_HULL_PROFILE_CACHE = None


def _load_hull_profile():
    global _HULL_PROFILE_CACHE
    if _HULL_PROFILE_CACHE is None:
        cands = [
            Path(__file__).resolve().parent / 'dados' / 'hull_stern_profile.json',
            Path(__file__).resolve().parent / 'data' / 'hull_stern_profile.json',
            Path(__file__).resolve().parents[1] / 'data' / 'hull_stern_profile.json',
            Path(__file__).resolve().parents[1] / 'dados' / 'hull_stern_profile.json',
        ]
        for p in cands:
            if p.is_file():
                d = json.loads(p.read_text(encoding='utf-8'))
                _HULL_PROFILE_CACHE = (
                    np.asarray(d['x_over_D_grid'], dtype=float),
                    np.asarray(d['azimuth_deg_grid'], dtype=float),
                    np.asarray(d['r_hull_ship_m'], dtype=float),
                )
                break
        if _HULL_PROFILE_CACHE is None:
            _HULL_PROFILE_CACHE = False
    return _HULL_PROFILE_CACHE


def hull_root_radius_ship_m(x_over_D, azimuth_deg, default_hub_ship_m=0.70):
    """Raio da superficie externa do bosso/skeg do casco na posicao (x/D, azimute), com penetracao interna para solda watertight sem vazamento."""
    prof = _load_hull_profile()
    if not prof:
        return default_hub_ship_m * 0.72
    xg, azg, rtab = prof
    x_clamped = float(np.clip(x_over_D, xg[0], xg[-1]))
    az_mod = float(azimuth_deg) % 360.0
    ix = float(np.interp(x_clamped, xg, np.arange(len(xg))))
    i0 = int(min(max(math.floor(ix), 0), len(xg) - 2))
    tx = ix - i0
    r_az = (1.0 - tx) * rtab[i0] + tx * rtab[i0 + 1]
    az_ext = np.append(azg, 360.0)
    r_ext = np.append(r_az, r_az[0])
    r_surf = float(np.interp(az_mod, az_ext, r_ext))
    # Ancora a raiz 22 cm (escala navio, ~6.7 mm no modelo) para dentro da superficie externa do bosso
    # para que toda a largura da corda da aleta penetre o casco sem nenhuma fresta flutuante.
    return max(0.38, min(default_hub_ship_m * 0.85, r_surf - 0.22))


def naca0012(points=36, camber=0.0, thickness=0.12):
    x = .5*(1-np.cos(np.linspace(0,math.pi,points)))
    yt = 5.0*thickness*(.2969*np.sqrt(x)-.126*x-.3516*x*x+.2843*x**3-.1036*x**4)
    yc = camber * 4.0 * x * (1.0 - x)
    return np.concatenate([x[::-1],x[1:-1]]), np.concatenate([(yc - yt)[::-1], (yc + yt)[1:-1]])


def fin_mesh(chord_root, taper, span, hub, azimuth, pitch, twist, x_center,
             le_wave_amp=0.0, le_wave_freq=3.0, fin_sweep_deg=0.0,
             fin_camber=0.015, fin_thickness=0.12):
    xp, yp = naca0012(camber=-fin_camber, thickness=fin_thickness)
    rings = 32 if le_wave_amp > 1e-4 else 16
    verts = []
    az = math.radians(azimuth)
    sector_mod = -0.45 * math.cos(math.radians(azimuth - 120.0))
    tan_sweep = math.tan(math.radians(fin_sweep_deg))
    for fraction in np.linspace(0, 1, rings):
        wave_env = math.sin(math.pi * fraction)
        wave_mod = 1.0 + le_wave_amp * wave_env * math.sin(2.0 * math.pi * le_wave_freq * fraction)
        chord = chord_root * (1 - (1 - taper) * fraction) * wave_mod
        theta = math.radians(pitch + sector_mod + twist * fraction)
        # Bordo de fuga alinhado; ondulacao projetada principalmente no bordo de ataque (tuberculos)
        le_shift = 0.5 * chord_root * (1 - (1 - taper) * fraction) * (wave_mod - 1.0)
        sweep_x = (fraction - 0.5) * span * tan_sweep
        axial = (xp - .5) * chord - le_shift
        tangent = yp * chord
        u = axial * math.cos(theta) - tangent * math.sin(theta)
        v = axial * math.sin(theta) + tangent * math.cos(theta)
        radius = hub + span * fraction
        verts.extend(np.column_stack([x_center - u + sweep_x,
            radius * math.cos(az) - v * math.sin(az), radius * math.sin(az) + v * math.cos(az)]))
    n = len(xp)
    faces = []
    for i in range(rings - 1):
        for j in range(n):
            a = i * n + j; b = i * n + (j + 1) % n; c = (i + 1) * n + (j + 1) % n; d = (i + 1) * n + j
            faces.extend([[a, b, c], [a, c, d]])
    # Triangulacao em leque das tampas de raiz e ponta.
    for j in range(1, n - 1):
        faces.append([0, j + 1, j])
        offset = (rings - 1) * n
        faces.append([offset, offset + j, offset + j + 1])
    import trimesh
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    mesh.fix_normals()
    return mesh


def duct_mesh(length, d_in, d_out, x_center, az_offset_deg=0.0, arc_deg=360.0, camber=0.012,
              family='PSD', n_stator=3, duct_wave_amp=0.0):
    xp, yp = naca0012(camber=camber)
    verts = []
    phi_crown = math.radians((55.0 + az_offset_deg) if (family == 'HAPSD3' and n_stator == 3) else ((95.0 + az_offset_deg) if family == 'HAPSD3' else (120.0 + 0.5 * az_offset_deg)))
    dr_base = (d_out - d_in) / 2.0
    x_te = x_center - 0.5 * length
    is_partial = arc_deg < 359.0
    sections = 64 if (is_partial and duct_wave_amp > 1e-4) else (48 if is_partial else 72)
    if is_partial:
        half_arc = math.radians(0.5 * arc_deg)
        thetas = np.linspace(phi_crown - half_arc, phi_crown + half_arc, sections, endpoint=True)
    else:
        thetas = np.linspace(0, 2 * math.pi, sections, endpoint=False)
    # Transicao longitudinal cubica Hermite s_hermite = 3*s^2 - 2*s^3 (com s = 1 - xp do LE ao TE) para HAPSD3
    s_long = 1.0 - xp
    s_profile = (3.0 * (s_long ** 2) - 2.0 * (s_long ** 3)) if family == 'HAPSD3' else s_long
    for theta in thetas:
        # Duto AS-PSD + VCD-PSD / SC-PSD / HAPSD-3: comprimento axial L_d(theta), ondulacao de bordo e convergencia variaveis
        l_ratio = max(0.45, 1.0 + 0.18 * math.cos(theta - phi_crown) + duct_wave_amp * math.cos(3.0 * (theta - phi_crown)))
        len_sec = length * l_ratio
        conv_mod = 1.0 + 0.15 * math.cos(theta - phi_crown)
        r = d_out / 2.0 + s_profile * (-dr_base * conv_mod) + yp * len_sec
        verts.extend(np.column_stack([x_te + (1.0 - xp) * len_sec,
                                      r * math.cos(theta), r * math.sin(theta)]))
    n = len(xp)
    faces = []
    limit_sec = sections - 1 if is_partial else sections
    for i in range(limit_sec):
        nxt = (i + 1) % sections
        for j in range(n):
            a = i * n + j; b = i * n + (j + 1) % n; c = nxt * n + (j + 1) % n; d = nxt * n + j
            faces.extend([[a, c, b], [a, d, c]])
    if is_partial:
        for j in range(1, n - 1):
            faces.append([0, j, j + 1])
            off = (sections - 1) * n
            faces.append([off, off + j + 1, off + j])
    import trimesh
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    mesh.fix_normals()
    return mesh


def monolithic_arch_2fin_mesh(chord_root, taper, span, r_root1, r_root2,
                              pitch, twist, x_center, d_len, d_in, d_out,
                              az_offset_deg, arc_deg, duct_camber,
                              le_wave_amp=0.0, le_wave_freq=3.0, fin_sweep_deg=0.0,
                              fin_camber=0.015, fin_thickness=0.12, duct_wave_amp=0.0):
    """Peca unica monolitica (1 corpo fechado watertight): aleta 1 -> curva arredondada -> semi-duto -> curva arredondada -> aleta 2."""
    phi_c = math.radians(95.0 + az_offset_deg)
    half_arc = math.radians(0.5 * arc_deg)
    th1 = phi_c - half_arc
    th2 = phi_c + half_arc
    r_duct = 0.25 * (d_in + d_out)
    r_max_root = max(r_root1, r_root2)
    # Raio de concordancia arredondado suave nos dois cantos entre aletas e semi-duto
    r_fillet = min(0.32 * max(1e-4, r_duct - r_max_root), 0.35 * r_duct * math.sin(min(0.45 * math.pi, half_arc)))
    r_fillet = max(r_fillet, 0.08 * (r_duct - r_max_root))
    dth_f = min(0.35 * half_arc, r_fillet / max(r_duct, 1e-6))
    r_bend = r_duct - r_fillet

    def cubic_bezier(p0, p1, p2, p3, ts):
        u = 1.0 - ts
        return (u**3)[:, None]*p0 + (3*u**2*ts)[:, None]*p1 + (3*u*ts**2)[:, None]*p2 + (ts**3)[:, None]*p3

    # 1. Aleta 1 (raiz -> inicio da curva 1)
    n_leg, n_elb, n_arc = 22, 14, 44
    t_leg1 = np.linspace(0.0, 1.0, n_leg, endpoint=False)
    r1 = r_root1 + t_leg1 * (r_bend - r_root1)
    pts_leg1 = np.column_stack([r1 * math.cos(th1), r1 * math.sin(th1)])

    # 2. Curva arredondada 1 (aleta 1 -> semi-duto)
    pa = np.array([r_bend * math.cos(th1), r_bend * math.sin(th1)])
    ta = np.array([math.cos(th1), math.sin(th1)])
    th1_a = th1 + dth_f
    pb = np.array([r_duct * math.cos(th1_a), r_duct * math.sin(th1_a)])
    tb = np.array([-math.sin(th1_a), math.cos(th1_a)])
    k_h = 0.55 * r_fillet
    t_elb = np.linspace(0.0, 1.0, n_elb, endpoint=False)
    pts_elb1 = cubic_bezier(pa, pa + k_h * ta, pb - k_h * tb, pb, t_elb)

    # 3. Arco do semi-duto
    th2_a = th2 - dth_f
    thetas_arc = np.linspace(th1_a, th2_a, n_arc, endpoint=False)
    pts_arc = np.column_stack([r_duct * np.cos(thetas_arc), r_duct * np.sin(thetas_arc)])

    # 4. Curva arredondada 2 (semi-duto -> aleta 2)
    pc = np.array([r_duct * math.cos(th2_a), r_duct * math.sin(th2_a)])
    tc_v = np.array([-math.sin(th2_a), math.cos(th2_a)])
    pd = np.array([r_bend * math.cos(th2), r_bend * math.sin(th2)])
    td_v = np.array([-math.cos(th2), -math.sin(th2)])
    pts_elb2 = cubic_bezier(pc, pc + k_h * tc_v, pd - k_h * td_v, pd, t_elb)

    # 5. Aleta 2 (fim da curva 2 -> raiz 2)
    t_leg2 = np.linspace(0.0, 1.0, n_leg + 1, endpoint=True)
    r2 = r_bend + t_leg2 * (r_root2 - r_bend)
    pts_leg2 = np.column_stack([r2 * math.cos(th2), r2 * math.sin(th2)])

    pts = np.vstack([pts_leg1, pts_elb1, pts_arc, pts_elb2, pts_leg2])
    n_st = len(pts)

    # Tangentes e normais suaves ao longo da curva plana (y, z)
    tang = np.zeros_like(pts)
    tang[1:-1] = pts[2:] - pts[:-2]
    tang[0] = pts[1] - pts[0]
    tang[-1] = pts[-1] - pts[-2]
    tnorm = np.linalg.norm(tang, axis=1, keepdims=True)
    tang = tang / np.maximum(tnorm, 1e-12)
    # Normal apontando para o interior do arco: (-tz, ty)
    norm_in = np.column_stack([-tang[:, 1], tang[:, 0]])

    # Peso suave w_duct (0 nas aletas, 1 no semi-duto, transicao Hermite nas curvas)
    idx_e1_s = n_leg
    idx_e1_e = n_leg + n_elb
    idx_e2_s = n_leg + n_elb + n_arc
    idx_e2_e = n_leg + n_elb + n_arc + n_elb

    def smoothstep(u):
        u = max(0.0, min(1.0, u))
        return 3.0 * u * u - 2.0 * u * u * u

    d_conv_deg = math.degrees(math.atan2(max(0.0, d_in - d_out), 2.0 * max(d_len, 1e-6)))
    tan_sweep = math.tan(math.radians(fin_sweep_deg))
    n_prof_pts = 36
    verts = []

    for k in range(n_st):
        py, pz = pts[k, 0], pts[k, 1]
        ny, nz = norm_in[k, 0], norm_in[k, 1]
        theta_k = math.atan2(pz, py)

        if k < idx_e1_s:
            w_d = 0.0
            frac = k / float(n_leg)
            fin_sign = 1.0
            az_deg_k = math.degrees(th1)
        elif k < idx_e1_e:
            u = (k - idx_e1_s) / float(n_elb)
            w_d = smoothstep(u)
            frac = 1.0
            fin_sign = 1.0
            az_deg_k = math.degrees(th1)
        elif k < idx_e2_s:
            w_d = 1.0
            frac = 1.0
            fin_sign = 0.0
            az_deg_k = math.degrees(theta_k)
        elif k < idx_e2_e:
            u = (k - idx_e2_s) / float(n_elb)
            w_d = 1.0 - smoothstep(u)
            frac = 1.0
            fin_sign = -1.0
            az_deg_k = math.degrees(th2)
        else:
            w_d = 0.0
            frac = 1.0 - (k - idx_e2_e) / float(n_leg)
            fin_sign = -1.0
            az_deg_k = math.degrees(th2)

        # Propriedades da aleta
        wave_env = math.sin(math.pi * max(0.0, min(1.0, frac)))
        wave_mod = 1.0 + le_wave_amp * wave_env * math.sin(2.0 * math.pi * le_wave_freq * frac)
        c_fin = chord_root * (1.0 - (1.0 - taper) * frac) * wave_mod
        sector_mod = -0.45 * math.cos(math.radians(az_deg_k - 120.0))
        ang_fin = fin_sign * (pitch + sector_mod + twist * frac)
        sweep_x_fin = (frac - 0.5) * span * tan_sweep

        # Propriedades do semi-duto
        psi_c = theta_k - phi_c
        l_ratio = max(0.45, 1.0 + 0.18 * math.cos(psi_c) + duct_wave_amp * math.cos(3.0 * psi_c))
        c_duct = d_len * l_ratio
        ang_duct = -d_conv_deg * (1.0 + 0.15 * math.cos(psi_c))

        # Mistura suave continua entre aleta e semi-duto
        chord_k = (1.0 - w_d) * c_fin + w_d * c_duct
        thick_k = (1.0 - w_d) * fin_thickness + w_d * 0.11
        cam_k = (1.0 - w_d) * (-fin_sign * fin_camber) + w_d * (-duct_camber)
        ang_rad = math.radians((1.0 - w_d) * ang_fin + w_d * ang_duct)
        dx_k = (1.0 - w_d) * sweep_x_fin

        xp, yp = naca0012(points=n_prof_pts, camber=cam_k, thickness=thick_k)
        # Bordo de ataque em +x (proa), bordo de fuga em -x (helice)
        axial = (0.5 - xp) * chord_k
        normal_off = yp * chord_k
        u_ax = axial * math.cos(ang_rad) - normal_off * math.sin(ang_rad)
        v_nm = axial * math.sin(ang_rad) + normal_off * math.cos(ang_rad)

        vx = x_center + dx_k + u_ax
        vy = py + v_nm * ny
        vz = pz + v_nm * nz
        verts.extend(np.column_stack([vx, vy, vz]))

    n_ring = len(xp)
    faces = []
    for i in range(n_st - 1):
        for j in range(n_ring):
            a = i * n_ring + j
            b = i * n_ring + (j + 1) % n_ring
            c = (i + 1) * n_ring + (j + 1) % n_ring
            d = (i + 1) * n_ring + j
            faces.extend([[a, b, c], [a, c, d]])
    # Tampas apenas nas duas raizes (ancoradas dentro do bosso do casco)
    for j in range(1, n_ring - 1):
        faces.append([0, j + 1, j])
        off = (n_st - 1) * n_ring
        faces.append([off, off + j, off + j + 1])

    import trimesh
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    mesh.fix_normals()
    return mesh


def build_geometry(candidate, baseline, model_scale=True):
    scale = 1 / baseline['scale'] if model_scale else 1.0
    d_ship = baseline['diameter_m'] * baseline['scale']
    x = -candidate.x_over_D * d_ship * scale
    hub_s = baseline['hub_radius_ship_m']
    r_outer_s = hub_s + candidate.span_ship_m
    if candidate.family in ['PSD', 'SCPSD', 'CCPD', 'HAPSD3'] and candidate.duct_out_ship_m > 2 * hub_s:
        # Ancora a ponta da aleta dentro da parede do anel quando esta dentro da envergadura do duto
        if candidate.family in ['PSD', 'CCPD', 'HAPSD3'] or r_outer_s >= candidate.duct_out_ship_m / 2.0 - 0.05:
            r_outer_s = min(r_outer_s, candidate.duct_out_ship_m / 2.0 + 0.020)
    le_wave_amp = getattr(candidate, 'le_wave_amp', 0.0)
    le_wave_freq = getattr(candidate, 'le_wave_freq', 3.0)
    fin_sweep_deg = getattr(candidate, 'fin_sweep_deg', 0.0)
    fin_camber = getattr(candidate, 'fin_camber', 0.015)
    fin_thickness = getattr(candidate, 'fin_thickness', 0.12)
    duct_wave_amp = getattr(candidate, 'duct_wave_amp', 0.0)

    # HAPSD3 com 2 aletas: peca unica monolitica (arco arredondado continuo unindo aleta 1 + semi-duto + aleta 2)
    if candidate.family == 'HAPSD3' and candidate.n_stator == 2:
        azs = candidate.azimuths()
        r_root1_s = hull_root_radius_ship_m(candidate.x_over_D, azs[0], hub_s)
        r_root2_s = hull_root_radius_ship_m(candidate.x_over_D, azs[1], hub_s)
        span_avg_s = max(0.35, r_outer_s - 0.5 * (r_root1_s + r_root2_s))
        mesh = monolithic_arch_2fin_mesh(
            candidate.chord_root_ship_m * scale, candidate.taper,
            span_avg_s * scale, r_root1_s * scale, r_root2_s * scale,
            candidate.pitch_deg, candidate.twist_tip_deg, x,
            candidate.duct_length_ship_m * scale,
            candidate.duct_in_ship_m * scale,
            candidate.duct_out_ship_m * scale,
            candidate.azimuth_offset_deg,
            getattr(candidate, 'duct_arc_deg', 140.0),
            getattr(candidate, 'duct_camber', 0.035),
            le_wave_amp=le_wave_amp, le_wave_freq=le_wave_freq,
            fin_sweep_deg=fin_sweep_deg, fin_camber=fin_camber,
            fin_thickness=fin_thickness, duct_wave_amp=duct_wave_amp
        )
        center = np.asarray(baseline['propeller_center_model_m']) * (1 if model_scale else baseline['scale'])
        mesh.apply_translation(center)
        return mesh

    parts = []
    for a_idx, az in enumerate(candidate.azimuths()):
        # Assimetria 3+2 (EP1955944A1): aletas de boreste (a_idx >= 3) tem 80% da corda e 75% do pitch
        c_scale = 0.80 if a_idx >= 3 else 1.0
        p_scale = 0.75 if a_idx >= 3 else 1.0
        r_root_s = hull_root_radius_ship_m(candidate.x_over_D, az, hub_s)
        span_az_s = max(0.35, r_outer_s - r_root_s)
        parts.append(fin_mesh(candidate.chord_root_ship_m * c_scale * scale, candidate.taper,
                              span_az_s * scale, r_root_s * scale,
                              az, candidate.pitch_deg * p_scale, candidate.twist_tip_deg, x,
                              le_wave_amp=le_wave_amp, le_wave_freq=le_wave_freq,
                              fin_sweep_deg=fin_sweep_deg, fin_camber=fin_camber,
                              fin_thickness=fin_thickness))
    if candidate.family in ['PSD', 'WED', 'SCPSD', 'CCPD', 'HAPSD3']:
        arc = getattr(candidate, 'duct_arc_deg', 360.0) if candidate.family in ['SCPSD', 'HAPSD3'] else 360.0
        camber = getattr(candidate, 'duct_camber', 0.012) if candidate.family in ['CCPD', 'SCPSD', 'HAPSD3'] else 0.012
        parts.append(duct_mesh(candidate.duct_length_ship_m * scale,
                               candidate.duct_in_ship_m * scale,
                               candidate.duct_out_ship_m * scale, x,
                               candidate.azimuth_offset_deg, arc_deg=arc, camber=camber,
                               family=candidate.family, n_stator=candidate.n_stator,
                               duct_wave_amp=duct_wave_amp))
    if candidate.family in ['PSSH1', 'SCPSD'] or getattr(candidate, 'pbcf_enabled', 0):
        # 4 aletas de PBCF no cone do cubo atras do disco (x_pbcf = -0.14 * D)
        x_pbcf = -0.14 * d_ship * scale
        r_pbcf_root = hub_s * 0.85 * scale
        span_pbcf = max(0.08 * hub_s, (getattr(candidate, 'pbcf_radius_ratio', 1.25) - 0.85) * hub_s) * scale
        c_pbcf = 0.35 * hub_s * scale
        p_pbcf = getattr(candidate, 'pbcf_pitch_deg', 18.0)
        for k_pbcf in range(4):
            parts.append(fin_mesh(c_pbcf, 0.75, span_pbcf, r_pbcf_root, 45.0 + 90.0 * k_pbcf, p_pbcf, -4.0, x_pbcf))
    if not parts:
        raise ValueError('Candidato sem superficies')
    import trimesh
    mesh=trimesh.util.concatenate(parts)
    center=np.asarray(baseline['propeller_center_model_m'])*(1 if model_scale else baseline['scale'])
    mesh.apply_translation(center)
    return mesh


def export_shortlist(out,selected,config):
    b=config['baseline']
    manifest=[]
    for index,row in enumerate(selected,1):
        c=row['candidate']
        dest=Path(out)/'geometry'/f'{index:02d}_{c.case_id}'
        dest.mkdir(parents=True)
        meshes={}
        for model_scale,label in [(True,'model'),(False,'ship')]:
            mesh=build_geometry(c,b,model_scale)
            if not mesh.is_watertight or not mesh.is_winding_consistent or mesh.volume<=0:
                raise ValueError(f'Geometria invalida: {c.case_id}')
            mesh.export(dest/f'{c.case_id}_{label}.stl')
            mesh.export(dest/f'{c.case_id}_{label}.obj')
            meshes[label]=mesh
        actual_gap=float(meshes['model'].bounds[0,0]-b['rotor_front_model_m'])
        if actual_gap < b['minimum_ami_clearance_model_m']:
            raise ValueError(f'Geometria viola folga AMI: {c.case_id}')
        entry=dict(case_id=c.case_id,parameters=c.parameters(),
            model_bounds_m=meshes['model'].bounds.tolist(),
            ship_bounds_m=meshes['ship'].bounds.tolist(),
            model_watertight=bool(meshes['model'].is_watertight),
            winding_consistent=bool(meshes['model'].is_winding_consistent),
            model_volume_m3=float(meshes['model'].volume),
            component_count=int(meshes['model'].body_count),
            axial_ami_clearance_model_m=actual_gap,
            hull_collision='NOT_CHECKED',structural_mounts='NOT_DESIGNED',
            between_component_intersections='NOT_CHECKED',
            status='CANDIDATE_SURFACES_FOR_CAD_REVIEW')
        (dest/'geometry_manifest.json').write_text(json.dumps(entry,indent=2),encoding='utf-8')
        manifest.append(entry)
    (Path(out)/'geometry_manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    return manifest


def preview_lead(out,candidate,baseline):
    """Vista de revisao com a zona do rotor; nao representa o casco ausente."""
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    mesh=build_geometry(candidate,baseline)
    fig=plt.figure(figsize=(13,5),layout='constrained')
    ax=fig.add_subplot(121,projection='3d')
    collection=Poly3DCollection(mesh.triangles,facecolor='#2692a4',edgecolor='none',alpha=.85)
    ax.add_collection3d(collection)
    center=np.array(baseline['propeller_center_model_m'])
    radius=baseline['diameter_m']/2
    theta=np.linspace(0,2*np.pi,120)
    for x in [center[0],baseline['rotor_front_model_m']]:
        ax.plot(np.full_like(theta,x),center[1]+radius*np.cos(theta),center[2]+radius*np.sin(theta),color='#d47b3b',lw=1)
    ax.set(xlim=(center[0]-.02,mesh.bounds[1,0]+.02),
           ylim=(center[1]-radius,center[1]+radius),zlim=(center[2]-radius,center[2]+radius),
           xlabel='x (m)',ylabel='y (m)',zlabel='z (m)',title=f'{candidate.case_id} - modelo 1:{baseline["scale"]:g}')
    ax.set_box_aspect([1,1,1])
    side=fig.add_subplot(122)
    for component in mesh.split():
        vertices=component.vertices
        side.scatter(vertices[:,0],vertices[:,2],s=.3,color='#2692a4')
    side.axvline(baseline['rotor_front_model_m'],color='#d47b3b',label='Face anterior do rotor')
    side.axvline(center[0],color='gray',ls='--',label='Plano do helice')
    side.set(xlabel='x modelo (m), proa em +x',ylabel='z modelo (m)',title='Posicao axial; casco e fixacoes nao incluidos')
    side.set_aspect('equal',adjustable='datalim')
    side.legend(fontsize=8)
    fig.savefig(Path(out)/'candidato_principal.png',dpi=160)
    plt.close(fig)
