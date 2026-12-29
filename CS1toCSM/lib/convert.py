"""CS1 .crp building -> CS2 Asset Importer folder.

Output (CS2 wiki "Asset Pipeline: Buildings"):
  <Project Root>/<Name>/
      <Name>.fbx                main mesh: CS1 main building + its opaque sub-buildings, merged
      <Name>_LOD1.fbx           simplified main mesh, shares main textures
      <Name>_LOD2.fbx           CS1's LOD (own textures) or one built from the main mesh
      <Name>_Gls.fbx / _LOD1_Gls.fbx    CS1 transparent parts (Rotors shader) -> CS2 glass
      <Name>_Clt.fbx / _LOD1_Clt.fbx    solid frames of transparency parts (cut-out)
      <Name>_Win.fbx / _LOD1_Win.fbx    lit areas of CS1's night-light map -> CS2 night windows
      <Name>_BaseColor / _Normal / _MaskMap / _ControlMask / _Emissive .png  (one atlas)
      <Name>_LOD2_*.png
      conversion_report.txt
"""
import json
import math
import os
import re
import sys

import numpy as np
from PIL import Image

from crp import Package
from fbx import write_mesh_fbx
from simplify import make_lod, _weld
from textures import convert_set
import windows
import cs2type

LOD2_MAX_TRIS = 500
# night windows: 'always_on' = every lit CS1 window shines at night while the building is working;
# 'random' = CS2 rooms lit at random by how many people are inside (stays dark with nobody in)
NIGHT_ROOMS = 'always_on'
# 'emissive': CS1 night-window map -> _Emissive (clean facade by day); 'win': CS2 _Win window rooms
NIGHT_MODE = 'emissive'
GENERATED = ('.fbx', '.png')
WATER_UV_METRES = 2.0   # water ripple UVs: one texture repeat per 2 m, same in every direction
TRANSPARENT_SHADERS = ('Rotors', 'Glass', 'Transparent')


def safe_name(s):
    """CS2 splits file names at '_' to find its tags (_LOD1, _BaseColor, ...), so the asset name
    itself must not contain any: '23 Marina V2' -> '23MarinaV2'. Letters of any script are kept."""
    s = re.sub(r'_sub_building_(\d+)$', r' Sub\1', s)
    parts = re.split(r'[\W_]+', s)
    return ''.join(p[:1].upper() + p[1:] for p in parts if p)


def unique_name(name, cs1_key, package, project_root):
    """Folder/prefab name for this asset; another CS1 asset with the same name gets the package added."""
    name = name or safe_name(package) or 'Asset'
    candidates = [name, name + safe_name(package)] + [f'{name}{i}' for i in range(2, 100)]
    for cand in candidates:
        src = os.path.join(project_root, cand, 'source.json')
        if not os.path.isdir(os.path.join(project_root, cand)):
            return cand
        if not os.path.exists(src) and os.path.exists(os.path.join(project_root, cand, cand + '.fbx')):
            return cand              # made by an older converter version (before source.json): reuse it
        try:
            with open(src, encoding='utf-8') as f:
                if json.load(f).get('cs1_key') == cs1_key:
                    return cand          # same asset converted again: reuse its folder
        except Exception:
            pass
    return candidates[-1]


# ----------------------------------------------------------------------------- geometry helpers
def placed(mesh, pos=(0, 0, 0), angle_deg=0.0):
    """Mesh vertices/normals moved to where CS1 puts the sub-building."""
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    v = mesh.verts.copy()
    x, z = v[:, 0].copy(), v[:, 2].copy()
    v[:, 0] = x * c - z * s + pos[0]
    v[:, 2] = x * s + z * c + pos[2]
    v[:, 1] += pos[1]
    n = None
    if mesh.normals is not None:
        n = mesh.normals.copy()
        nx, nz = n[:, 0].copy(), n[:, 2].copy()
        n[:, 0] = nx * c - nz * s
        n[:, 2] = nx * s + nz * c
    return v, n


def is_transparent(part):
    return any(k in part.material.shader for k in TRANSPARENT_SHADERS)


def _tri_samples(part, tris, samples):
    rng = np.random.default_rng(1)
    r = rng.random((samples, 2))
    flip = r.sum(1) > 1
    r[flip] = 1 - r[flip]
    r = np.vstack([r, [[0, 0], [1, 0], [0, 1], [0.5, 0], [0, 0.5], [0.5, 0.5]]])
    U = part.mesh.uv
    p0, p1, p2 = U[tris[:, 0]], U[tris[:, 1]], U[tris[:, 2]]
    pts = p0[:, None] + (p1 - p0)[:, None] * r[None, :, :1] + (p2 - p0)[:, None] * r[None, :, 1:]
    return pts % 1.0


def frame_mask(part, tris):
    """Which texels of a CS1 transparency part are frames (solid) rather than glass.

    The glass is the opacity that covers most of the surface; texels whose opacity is
    clearly different (more opaque like fence posts, or less like a canopy's grid lines)
    are frames. Returns (alpha array, frame bool array) or (None, None) without an ACI map.
    """
    from textures import load
    aci = load(part.textures.get('_ACIMap'))
    if aci is None:
        return None, None
    a = 1.0 - np.asarray(aci.getchannel('R'), np.float32) / 255.0
    h, w = a.shape
    pts = _tri_samples(part, tris, 24).reshape(-1, 2)
    vals = a[((1 - pts[:, 1]) * (h - 1)).astype(int), (pts[:, 0] * (w - 1)).astype(int)]
    hist, edges = np.histogram(vals, bins=20, range=(0, 1))
    glass_a = (edges[hist.argmax()] + edges[hist.argmax() + 1]) / 2
    if glass_a > 0.9:          # mostly opaque: only the see-through texels are glass
        return a, a > 0.9
    return a, np.abs(a - glass_a) > 0.15


def triangle_alpha(part, tris, samples=24):
    """Per triangle: (mean CS1 opacity, contains frame texels)."""
    from PIL import ImageFilter
    a, frame = frame_mask(part, tris)
    if a is None:
        return np.full(len(tris), 0.5), np.zeros(len(tris), bool)
    h, w = a.shape
    k = max(3, (w // 128) | 1)   # widen so thin frame lines are not missed by sampling
    wide = np.asarray(Image.fromarray((frame * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(k))) > 0
    pts = _tri_samples(part, tris, samples)
    iy = ((1 - pts[..., 1]) * (h - 1)).astype(int)
    ix = (pts[..., 0] * (w - 1)).astype(int)
    return a[iy, ix].mean(1), wide[iy, ix].any(1)


def looks_like_water(name, verts, normals, tris):
    """Flat, upward-facing transparent part whose name says water/pool (CS1 creators name them W.., pool..)."""
    if normals is None or len(tris) == 0:
        return False
    up = np.abs(normals[tris[:, 0], 1]) > 0.9
    n = name.lower()
    named = bool(re.match(r'^w\d', n)) or any(k in n for k in ('water', 'pool', 'wat'))
    return up.mean() > 0.9 and named


def merge(meshes):
    """meshes: list of (verts, normals, uv, tris) -> one mesh."""
    vs, ns, us, ts = [], [], [], []
    off = 0
    for v, n, u, t in meshes:
        vs.append(v)
        ns.append(n if n is not None else np.zeros_like(v))
        us.append(u)
        ts.append(t + off)
        off += len(v)
    return np.concatenate(vs), np.concatenate(ns), np.concatenate(us), np.concatenate(ts)


# ----------------------------------------------------------------------------- texture atlas
def pack_squares(sizes):
    """Buddy-pack power-of-two squares (largest first). Returns atlas size and top-left pixel of each."""
    order = sorted(range(len(sizes)), key=lambda i: -sizes[i])
    S = 1
    while S * S < sum(s * s for s in sizes) or S < max(sizes):
        S *= 2
    while True:
        free = [(0, 0, S)]
        pos = [None] * len(sizes)
        ok = True
        for i in order:
            s = sizes[i]
            cand = [f for f in free if f[2] >= s]
            if not cand:
                ok = False
                break
            f = min(cand, key=lambda f: (f[2], f[1], f[0]))
            free.remove(f)
            x, y, fs = f
            while fs > s:  # split down to size
                fs //= 2
                free += [(x + fs, y, fs), (x, y + fs, fs), (x + fs, y + fs, fs)]
            pos[i] = (x, y)
        if ok:
            return S, pos
        S *= 2


def tiling_of(uv, tris):
    """If a part repeats its texture across many triangles, return (u0, v0, nu, nv) to bake the repeats."""
    cuv = uv[tris]
    lo = np.floor(cuv.min(1))
    spans = ((cuv.max(1) - lo) > 1.0 + 1e-4).any(1)
    if spans.mean() < 0.05:
        return None
    u0, v0 = np.floor(cuv.reshape(-1, 2).min(0))
    u1, v1 = np.ceil(cuv.reshape(-1, 2).max(0))
    nu, nv = int(u1 - u0), int(v1 - v0)
    if nu * nv > 64:
        return None
    return (u0, v0, max(nu, 1), max(nv, 1))


def atlas_uv(uv, tris, x, y, size, S, tile=None):
    """Per-corner UVs moved into a part's atlas square.

    tile: the part's repeats were baked into its square, so UVs are just rescaled.
    Otherwise tiling UVs are folded into one tile per triangle."""
    cuv = uv[tris].copy()                      # (n,3,2)
    if tile is not None:
        u0, v0, nu, nv = tile
        cuv = (cuv - [u0, v0]) / [nu, nv]
        spans = np.zeros(len(tris), bool)
    else:
        shift = np.floor(cuv.min(1, keepdims=True))
        cuv -= shift
        spans = (cuv.max(1) > 1.0 + 1e-4).any(1)
    cuv = np.clip(cuv, 0.0, 1.0)
    u = (x + cuv[..., 0] * size) / S
    v = 1.0 - (y + (1.0 - cuv[..., 1]) * size) / S
    return np.stack([u, v], -1), int(spans.sum())


def build_atlas(parts, solid=(), mode=None):
    """parts: list of (Part, verts, normals, tris). Returns merged mesh + atlas images + notes."""
    sets, sizes, notes, tiles = [], [], [], []
    for p, v, n, t in parts:
        frame = frame_mask(p, p.mesh.tris)[1] if mode in ('glass', 'frames') else None
        m_ = 'solid' if id(p) in solid else mode
        texs, nt = convert_set(p, 64, 4096, mode=m_, frame=frame)
        tile = tiling_of(p.mesh.uv, t)
        if tile is not None:
            u0, v0, nu, nv = tile
            s0 = texs['BaseColor'].size[0]
            big = 1
            while big < s0 * max(nu, nv) and big < 2048:
                big *= 2
            for k, im in texs.items():
                a = np.tile(np.asarray(im), (nv, nu, 1))
                texs[k] = Image.fromarray(a, im.mode).resize((big, big), Image.LANCZOS)
            notes.append(f'{p.mesh.name}: texture repeats {nu}x{nv} baked into the atlas')
        tiles.append(tile)
        sets.append(texs)
        sizes.append(texs['BaseColor'].size[0])
        notes += nt
    S, pos = pack_squares(sizes)
    if S < 512:  # CS2 needs 512-4096
        sizes = [s * (512 // S) for s in sizes]
        S, pos = pack_squares(sizes)
    if S > 4096:
        scale = S // 4096
        sizes = [max(64, s // scale) for s in sizes]
        S, pos = pack_squares(sizes)
        notes.append(f'atlas would exceed 4096px: parts scaled down {scale}x')
    images = {}
    for key in sets[0]:
        mode = sets[0][key].mode
        bg = (0, 0, 0, 255) if mode == 'RGBA' else (0, 0, 0)
        if key == 'Normal':
            bg = (128, 128, 255)
        elif key == 'MaskMap':
            bg = (0, 0, 0, 26)      # unused atlas area: matte
        img = Image.new(mode, (S, S), bg)
        for st, (x, y), s in zip(sets, pos, sizes):
            im = st[key].convert(mode)
            if im.size != (s, s):
                im = im.resize((s, s), Image.LANCZOS)
            img.paste(im, (x, y))
        images[key] = img
    meshes, folded = [], 0
    for (p, v, n, t), (x, y), s, tile in zip(parts, pos, sizes, tiles):
        cuv, f = atlas_uv(p.mesh.uv, t, x, y, s, S, tile)
        folded += f
        # unweld to per-corner vertices so every triangle can have its own UVs, then weld back
        cv = v[t].reshape(-1, 3)
        cn = (n[t] if n is not None else np.zeros_like(v)[t]).reshape(-1, 3)
        meshes.append((cv, cn, cuv.reshape(-1, 2), np.arange(len(cv)).reshape(-1, 3)))
    V, N, U, T = merge(meshes)
    keep, T = _weld(V, U, N, T)
    V, N, U = V[keep], N[keep], U[keep]
    if len(parts) > 1:
        notes.append(f'{len(parts)} parts share one {S}px texture atlas')
    if folded:
        notes.append(f'{folded} triangles used tiling UVs across more than one tile; their texture is squeezed into one tile')
    return (V, N, U, T), images, notes


def lighten_for_recolor(images, s=None):
    """CS2's colour tool multiplies the texture by the chosen colour, so it can only darken. Store the
    colourable areas brighter (x s) and give the asset a default colour of 1/s: it looks the same by
    default, and raising the colour toward white makes it lighter. Returns s (reuse it for the LOD2)."""
    b = np.asarray(images['BaseColor']).astype(np.float32) / 255.0
    m = np.asarray(images['ControlMask']).astype(np.float32)[..., 0] / 255.0
    if s is None:
        sel = (m > 0.5) & (b[..., 3] > 0.5)
        if sel.sum() < 16:
            return 1.0
        lum = b[..., :3][sel].max(axis=1)
        s = float(np.clip(1.0 / max(np.percentile(lum, 99), 1e-3), 1.0, 4.0))
    if s <= 1.01:
        return 1.0
    f = 1.0 + (s - 1.0) * m
    b[..., :3] = np.clip(b[..., :3] * f[..., None], 0, 1)
    images['BaseColor'] = Image.fromarray((b * 255 + 0.5).astype(np.uint8), 'RGBA')
    return s


def _binary_alpha(img):
    """Main BaseColor alpha strictly 0/255: CS2's AlphaDetect turns any in-between alpha into a
    transparent building (no depth). Fully opaque unless the CS1 asset really has cut-outs."""
    a = np.asarray(img).copy()
    a[..., 3] = np.where(a[..., 3] >= 128, 255, 0)
    return Image.fromarray(a, 'RGBA')


# ----------------------------------------------------------------------------- one CS2 asset
def convert_asset(name, kind, main, extras, lod, project_root, turn180=False, log=print, source=None,
                  night_rooms=None, cs2_type=None, cells=None, cs1_class='', floating=False, lighter=False):
    """main: Part; extras: list of (label, Part, verts, normals) already placed in main's space."""
    folder = os.path.join(project_root, name)
    os.makedirs(folder, exist_ok=True)
    # converting again: remove what the last conversion made, so no stale sub-mesh is imported
    for f in os.listdir(folder):
        if f.startswith(name + '.') or f.startswith(name + '_'):
            if f.lower().endswith(GENERATED):
                try:
                    os.remove(os.path.join(folder, f))
                except OSError:
                    pass
    report = [f'CS2 name:  {name}', f'CS1 type:  {kind}', '']
    if source:
        with open(os.path.join(folder, 'source.json'), 'w', encoding='utf-8') as f:
            json.dump(source, f, indent=2, ensure_ascii=False)
        report.insert(0, f'CS1 asset: {source["cs1_key"]}')

    def prep(v, n):
        v = v.copy()
        n = None if n is None else n.copy()
        if turn180:
            v[:, [0, 2]] *= -1
            if n is not None:
                n[:, [0, 2]] *= -1
        return v, n

    m = main.mesh
    opaque = [(main, m.verts, m.normals, m.tris)]
    glass, water = [], []
    frames = []           # frame/post triangles of transparency parts -> _Clt cut-out sub-mesh
    solid_parts = set()   # transparency parts whose solid triangles join the main mesh (alpha forced opaque)
    for label, p, v, n in extras:
        t = p.mesh.tris
        if is_transparent(p):
            # CS1 transparency parts mix opaque frames with see-through panes, often in the same
            # triangle. Frames stay in the glass sub-mesh at full opacity, so the main building keeps
            # no partial alpha (CS2 would then render the whole building as transparent, without
            # depth, and screen effects draw what is behind it onto it). Fully solid triangles go
            # to the main mesh as ordinary opaque surface.
            mean_a, has_frame = triangle_alpha(p, t)
            solid = mean_a > 0.97
            fr_t = t[has_frame & ~solid]
            if len(fr_t):
                frames.append((label, p, v, n, fr_t))
            if solid.any():
                opaque.append((p, v, n, t[solid]))
                solid_parts.add(id(p))
                report.append(f'merged into main mesh: {label} (solid parts, {solid.sum()} triangles)')
            tt = t[~solid]
            if len(tt):
                # pools too: CS2's water material replaces the creator's own colour and ripple
                # specular with its own animated surface, so every CS1 transparency part keeps its
                # own textures as a transparent (_Gls) surface, as it was set up in CS1
                glass.append((label, p, v, n, tt))
        else:
            opaque.append((p, v, n, t))
            report.append(f'merged into main mesh: {label}')

    # night windows: the lit areas of CS1's light map become a CS2 _Win sub-mesh (see windows.py)
    import textures
    textures.NIGHT_EMISSIVE = NIGHT_MODE == 'emissive'
    win, win_notes, win_glass = None, [], None
    if NIGHT_MODE == 'win':
        win, win_notes, win_glass = windows.collect([(p, v_, n_ if n_ is not None else None, t_) for p, v_, n_, t_ in opaque
                                          if id(p) not in solid_parts], rooms=night_rooms or NIGHT_ROOMS)

    (V, N, U, T), images, notes = build_atlas(opaque, solid_parts)
    images['BaseColor'] = _binary_alpha(images['BaseColor'])
    light = lighten_for_recolor(images) if lighter else 1.0
    v, n = prep(V, N)
    write_mesh_fbx(os.path.join(folder, name + '.fbx'), name, v, T, n, U)
    for suffix, im in images.items():
        im.save(os.path.join(folder, f'{name}_{suffix}.png'))
    size = V.max(0) - V.min(0)
    report.append(f'Main mesh: {len(T)} triangles, size {size[0]:.1f} x {size[2]:.1f} m, height {size[1]:.1f} m')
    if kind == 'Building':
        report.append(f'  lot needs about {int(np.ceil(size[0] / 8))} x {int(np.ceil(size[2] / 8))} cells (8 m each)')
    report.append(f'Textures: {images["BaseColor"].size[0]}px')
    report += ['  ' + x for x in dict.fromkeys(notes)]
    if win is not None:
        wv, wn, wu, wt = win
        v, n = prep(wv, wn)
        for fn in (f'{name}_Win', f'{name}_LOD1_Win'):
            write_mesh_fbx(os.path.join(folder, fn + '.fbx'), fn, v, wt, n, wu, material=False)
        # CS2's default window glass is grey: give it the CS1 facade's glass colour
        for suffix, im in windows.glass_textures(win_glass).items():
            im.save(os.path.join(folder, f'{name}_Win_{suffix}.png'))
        report.append(f'_Win (night windows) sub-mesh: {len(wt)} triangles; ' + '; '.join(win_notes))
    elif NIGHT_MODE == 'emissive':
        report.append('  night lights: CS1 night-window map -> _Emissive (warm light on the lit windows only)')
    else:
        report.append('  night lights: no lit windows in the CS1 light map')

    # sub meshes: no material, same pivot as main
    if glass:
        # CS2 glass is clear unless it gets its own textures: <Name>_Gls_BaseColor.png etc.
        # carry the CS1 pane colour and opacity (alpha) over, in a small atlas of their own
        (gv, gn, gu, gt), gimgs, _ = build_atlas([(p, v_, n_, t_) for _, p, v_, n_, t_ in glass], mode='glass')
        # CS2 glass doesn't render back faces, but CS1's transparency shader drew both sides and
        # many panes face inwards: add a flipped copy of every pane so each side has a front face
        # Both layers are seen (CS2's glass surface is double-sided too), so split CS1's opacity a
        # over the two: each layer gets 1 - sqrt(1 - a), together exactly a again.
        bc = np.asarray(gimgs['BaseColor']).astype(np.float32)
        a = bc[..., 3] / 255.0
        bc[..., 3] = (1.0 - np.sqrt(np.clip(1.0 - a, 0.0, 1.0))) * 255.0
        gimgs['BaseColor'] = Image.fromarray(np.clip(bc + 0.5, 0, 255).astype(np.uint8), 'RGBA')
        k = len(gv)
        gv = np.vstack([gv, gv])
        gn = np.vstack([gn, -gn])
        gu = np.vstack([gu, gu])
        gt = np.vstack([gt, gt[:, ::-1] + k])
        v, n = prep(gv, gn)
        for fn in (f'{name}_Gls', f'{name}_LOD1_Gls'):
            write_mesh_fbx(os.path.join(folder, fn + '.fbx'), fn, v, gt, n, gu, material=False)
        for suffix in ('BaseColor', 'Normal', 'MaskMap'):
            gimgs[suffix].save(os.path.join(folder, f'{name}_Gls_{suffix}.png'))
        a = np.asarray(gimgs['BaseColor'])[..., 3]
        report.append(f'_Gls (transparent: glass, water) sub-mesh: {len(gt)} triangles from ' + ', '.join(l for l, *_ in glass)
                      + f'; own tint textures {gimgs["BaseColor"].size[0]}px (CS1 opacity kept)')
    if frames:
        # CS2 glass barely lights its colour, so solid frames (posts, rails, canopy grid) drawn in it
        # turn dark. They go to a _Clt sub-mesh instead: normal lit surface, on/off alpha cut-out,
        # double-sided, without making the main building transparent.
        (fv, fn_, fu, ft), fimgs, _ = build_atlas([(p, v_, n_, t_) for _, p, v_, n_, t_ in frames], mode='frames')
        fimgs['BaseColor'] = _binary_alpha(fimgs['BaseColor'])
        v, n = prep(fv, fn_)
        for fn in (f'{name}_Clt', f'{name}_LOD1_Clt'):
            write_mesh_fbx(os.path.join(folder, fn + '.fbx'), fn, v, ft, n, fu, material=False)
        for suffix, im in fimgs.items():
            im.save(os.path.join(folder, f'{name}_Clt_{suffix}.png'))
        report.append(f'_Clt (solid frames, cut-out) sub-mesh: {len(ft)} triangles from '
                      + ', '.join(dict.fromkeys(l for l, *_ in frames)))
    if water:
        wv, wn, _, wt = merge([(v_, n_, p.mesh.uv, t_) for _, p, v_, n_, t_ in water])
        # CS1 water UVs are tiled/rotated per face, which stretches CS2's ripples: project from above
        wu = np.stack([wv[:, 0], wv[:, 2]], 1) / WATER_UV_METRES
        v, n = prep(wv, wn)
        for fn in (f'{name}_Wat', f'{name}_LOD1_Wat'):
            write_mesh_fbx(os.path.join(folder, fn + '.fbx'), fn, v, wt, n, wu, material=False)
        report.append(f'_Wat (water) sub-mesh: {len(wt)} triangles from ' + ', '.join(l for l, *_ in water))

    # LOD1: simplified merged main mesh, shares main textures
    target = int(len(T) * 0.49)
    lv, luv, ln, lt, dropped = make_lod(V, U, N, T, target)
    v, n = prep(lv, ln)
    write_mesh_fbx(os.path.join(folder, name + '_LOD1.fbx'), name + '_LOD1', v, lt, n, luv)
    pct = len(lt) / len(T)
    line = f'LOD1: {len(lt)} triangles ({pct:.0%} of main)'
    if dropped:
        line += f', {dropped} small pieces removed'
    if pct >= 0.5:
        line += ' -- above the 50% CS2 asks for; the main mesh is already very simple'
    report.append(line)

    # LOD2: CS1's own LOD (own textures) unless missing or clearly incomplete
    def area(v_, t_):
        return np.linalg.norm(np.cross(v_[t_[:, 1]] - v_[t_[:, 0]], v_[t_[:, 2]] - v_[t_[:, 0]]), axis=1).sum() / 2

    use_cs1 = lod is not None and lod.mesh.tri_count > 0
    reason = 'CS1 asset had no LOD'
    if use_cs1 and area(lod.mesh.verts, lod.mesh.tris) < 0.5 * area(m.verts, m.tris):
        use_cs1 = False
        reason = 'CS1 LOD covers less than half of the building'
    built = None
    if not use_cs1:
        built = make_lod(V, U, N, T, LOD2_MAX_TRIS)
        if len(built[3]) > LOD2_MAX_TRIS and lod is not None and lod.mesh.tri_count > 0:
            report.append(f'LOD2: {reason}, but the main mesh cannot be reduced to {LOD2_MAX_TRIS} triangles; '
                          'kept the CS1 LOD (you may want to make a better one)')
            use_cs1, built = True, None
    if use_cs1:
        lm = lod.mesh
        lv, luv, ln, lt = lm.verts, lm.uv, lm.normals, lm.tris
        if len(lt) > LOD2_MAX_TRIS:
            lv, luv, ln, lt, _ = make_lod(lv, luv, ln, lt, LOD2_MAX_TRIS)
        v, n = prep(lv, ln)
        write_mesh_fbx(os.path.join(folder, name + '_LOD2.fbx'), name + '_LOD2', v, lt, n, luv)
        ltex, _ = convert_set(lod, 512, 1024)
        ltex['BaseColor'] = ltex['BaseColor'].convert('RGBA')
        if light > 1.0:
            lighten_for_recolor(ltex, light)
        for suffix, im in ltex.items():
            im.save(os.path.join(folder, f'{name}_LOD2_{suffix}.png'))
        report.append(f'LOD2: {len(lt)} triangles from the CS1 LOD ({lm.tri_count}), own textures {ltex["BaseColor"].size[0]}px')
    else:
        lv, luv, ln, lt, _ = built
        v, n = prep(lv, ln)
        write_mesh_fbx(os.path.join(folder, name + '_LOD2.fbx'), name + '_LOD2', v, lt, n, luv)
        report.append(f'LOD2: {reason}; built {len(lt)} triangles from the main mesh (shares main textures)')
    if len(lt) > LOD2_MAX_TRIS:
        report.append(f'  above the {LOD2_MAX_TRIS} triangles CS2 allows')

    preset = 'Building' if kind == 'Building' else 'static object'
    # import preset for the CS1 Batch Importer mod (AssetImportPanel.Preset names)
    cs2_preset = {'Building': 'Building', 'Tree': 'SimplePlant'}.get(kind, 'StaticObject')
    info = {'preset': cs2_preset, 'cs1_type': kind, 'cs1_class': cs1_class}
    if light > 1.0:
        info['color0'] = [round(1.0 / light, 4)] * 3     # default recolour; white = up to x%.2f lighter
        report.append(f'Colour: colourable areas stored {light:.2f}x brighter, default colour {1/light:.2f} '
                      '(the colour tool can now lighten them too)')
    if floating:
        # boats and ships: a plain building (so CS2's colour tools work on it) that leaves the terrain alone
        # and is placed at any height; the mod can also make it float (its 'Boats float on the water' option)
        info['preset'] = 'Building'
        info['floating'] = True
        if not cells:                       # CS1 props and vehicles have no lot: cover the hull
            xs, zs = V[:, 0], V[:, 2]
            cells = (max(1, int(np.ceil((xs.max() - xs.min()) / 8.0))), max(1, int(np.ceil((zs.max() - zs.min()) / 8.0))))
        info['lot'] = list(cells)
        report.append(f'CS2 type: boat (plain building, terrain untouched, lot {cells[0]} x {cells[1]})')
    elif kind == 'Building':
        if cells:
            info['lot'] = list(cells)              # CS1 cells are 8 m, like CS2 lot cells
        if cs2_type:
            # the mod imports it from a vanilla building of this type (zone, people, upkeep)
            info['preset'] = 'ExistingPrefab'
            info['template'] = cs2_type
        report.append(f'CS2 type: {cs2type.describe(cs2_type)}'
                      + (f' (CS1 class {cs1_class})' if cs1_class else '')
                      + (f', lot {cells[0]} x {cells[1]}' if cells else ''))
    with open(os.path.join(folder, 'cs2.json'), 'w', encoding='utf-8') as f:
        json.dump(info, f, indent=2)
    if kind == 'Tree':
        report.append('Note: CS1 trees are converted as plain static objects; CS2 aging trees need their own pipeline.')
    report += ['', 'Import in CS2: Editor > Asset Importer > Project Root = the folder above this one,',
               f'Assets Folder = {name}, Prefab Preset = {preset}, then Import.']
    with open(os.path.join(folder, 'conversion_report.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(report) + '\n')
    for line in report[:-3]:
        log('  ' + line)
    return folder


# ----------------------------------------------------------------------------- package
def convert_file(path, project_root, turn180=False, log=print, cs1_key=None, unique_as=None, floating=False,
                 lighter=False):
    """unique_as: what CS1 unique buildings become (cs2type.UNIQUE_CHOICES), set per Find It tag."""
    log(f'Reading {os.path.basename(path)}')
    pkg = Package(path)
    blds = [b for b in pkg.buildings() if b.main.mesh.tri_count > 0]
    if not blds:
        log('  nothing convertible found (no mesh + material) in this package')
        return []
    main = next((b for b in blds if b.name == pkg.main_name), blds[-1])
    subs = [b for b in blds if b is not main]
    extras = []
    if subs:
        placements = pkg.sub_building_placements()
        by_name = {}
        for nm, p, a in placements:
            by_name.setdefault(nm, []).append((p, a))
        for i, b in enumerate(subs):
            spots = by_name.get(b.info_name)
            if not spots and i < len(placements):
                spots = [placements[i][1:]]
            for pos, ang in (spots or [((0, 0, 0), 0.0)]):
                v, n = placed(b.main.mesh, pos, ang)
                extras.append((b.main.mesh.name or b.info_name, b.main, v, n))
        log(f'  {len(subs)} sub-buildings placed into one CS2 asset')
    # the Find It 2 key (when converting from the asset browser) names the asset the way the
    # player knows it; the package's internal name can differ ('Opera Grand' vs 'Grand')
    cs1_key = cs1_key or f'{pkg.package_name}.{pkg.main_name}'
    shown = cs1_key.split('.', 1)[1] if '.' in cs1_key else main.name
    name = unique_name(safe_name(shown) or safe_name(main.name), cs1_key, pkg.package_name, project_root)
    source = {'cs1_key': cs1_key, 'package': pkg.package_name, 'asset': shown, 'crp': os.path.abspath(path)}
    t = pkg.cs1_type()
    cs2_type = None
    if floating:
        log(f"  {main.kind} -> boat (plain building, terrain untouched)")
    elif main.kind == 'Building':
        cs2_type = cs2type.classify(t['cls'], t['level']) or cs2type.unique_type(unique_as)
        log(f"  CS1 class {t['cls'] or '?'} -> CS2 {cs2type.describe(cs2_type)}")
    folder = convert_asset(name, main.kind, main.main, extras, main.lod, project_root, turn180, log, source,
                           cs2_type=cs2_type, cells=t['cells'], cs1_class=t['cls'], floating=floating, lighter=lighter)
    log('')
    return [folder]


if __name__ == '__main__':
    if len(sys.argv) < 3:
        print('usage: python convert.py <file.crp or folder> <CS2 Project Root folder> [--turn180]')
        sys.exit(1)
    src, dst = sys.argv[1], sys.argv[2]
    t180 = '--turn180' in sys.argv
    files = [src] if src.lower().endswith('.crp') else [
        os.path.join(r, f) for r, _, fs in os.walk(src) for f in fs if f.lower().endswith('.crp')]
    for p in files:
        try:
            convert_file(p, dst, t180)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f'  FAILED: {e}')
