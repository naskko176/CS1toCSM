"""CS1 night-window map (_ACIMap blue channel) -> CS2 _Win window sub-mesh.

CS2 lights building windows at night only through the _Win sub-mesh: the game draws a room behind
each window and turns it on/off itself. Which room comes from where the window's UVs sit on the
5 x 5 reference grid (wiki "Window Illumination Room Map Reference", 1280 px, 256 px per cell):

    row 0: ALWAYS ON, ROOM 01, ROOM 02, ROOM 03, ROOM 04
    row 1: ROOM 05 ... ROOM 09
    ...
    row 4: ROOM 19 ... ROOM 23, NEVER ON          (image top = V 1, window top = +V)

So the CS1 map only tells WHERE the windows are. For every lit area of the map this module
  1. cuts it into window-sized pieces (about one room each, in metres on the building),
  2. lays a copy of the facade under each piece slightly in front of the facade (same shape,
     follows curved facades triangle by triangle),
  3. gives each piece its own UV island, upright and not stretched, inside a room cell of the grid.
Rules from the wiki: islands upright like the window in the world, correct aspect ratio, never
overlapping, as many rooms as possible.
"""
import numpy as np
from PIL import Image
from scipy import ndimage as ndi

from textures import load

LIT_LEVEL = 0.2          # CS1 illumination above its baseline that counts as a lit window
MIN_LIT_FRACTION = 0.2   # a window piece needs at least this much lit texture
ROOM_WIDTH_M = 6.0       # one room about this wide ...
ROOM_HEIGHT_M = 4.0      # ... and one floor high
OFFSET_M = 0.03          # window surface sits this far in front of the facade
MAX_TILES = 64
GLASS_OPACITY = 0.6     # window glass over the room: 0 = clear, 1 = only the glass colour
GLASS_GLOSS = 0.85

ALWAYS_ON = 0
NEVER_ON = 24
ROOMS = list(range(1, 24))


def illumination(part):
    """CS1 night-light map of a part as 0..1 (None if it has none). Same rule as textures.py."""
    aci = load(part.textures.get('_ACIMap'))
    if aci is None:
        return None
    from textures import night_lights
    il = night_lights(np.asarray(aci.getchannel('B'), np.float32) / 255.0)
    return il if il.any() else None


def lit_rects(il):
    """Lit areas of the map as UV rectangles (u0, v0, u1, v1). Window bars and the dark parts of
    painted interiors inside a lit area are closed over, so each area is one rectangle."""
    h, w = il.shape
    m = il > LIT_LEVEL
    if not m.any():
        return []
    k = max(3, w // 128)
    c = ndi.binary_fill_holes(ndi.binary_closing(m, structure=np.ones((k, k), bool)))
    lab, _ = ndi.label(c)
    out = []
    min_px = (w / 256.0) ** 2 * 16
    for s in ndi.find_objects(lab):
        y0, y1, x0, x1 = s[0].start, s[0].stop, s[1].start, s[1].stop
        if (y1 - y0) * (x1 - x0) < min_px:
            continue
        out.append((x0 / w, 1.0 - y1 / h, x1 / w, 1.0 - y0 / h))
    return out


def _clip(poly, axis, value, keep_greater):
    """Sutherland-Hodgman against one axis-aligned line. poly: list of (uv(2), bary(3))."""
    out = []
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        ina = (a[0][axis] >= value) if keep_greater else (a[0][axis] <= value)
        inb = (b[0][axis] >= value) if keep_greater else (b[0][axis] <= value)
        if ina:
            out.append(a)
        if ina != inb:
            t = (value - a[0][axis]) / (b[0][axis] - a[0][axis])
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return out


def _clip_rect(tri_uv, rect):
    eye = np.eye(3)
    poly = [(tri_uv[i].astype(np.float64), eye[i]) for i in range(3)]
    u0, v0, u1, v1 = rect
    for axis, val, g in ((0, u0, True), (0, u1, False), (1, v0, True), (1, v1, False)):
        poly = _clip(poly, axis, val, g)
        if len(poly) < 3:
            return None
    return poly


def _uv_to_world(P, U):
    """Per triangle: 3x2 matrices dP/du, dP/dv (world metres per UV unit); None where UV is degenerate."""
    e1, e2 = P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]
    d1, d2 = U[:, 1] - U[:, 0], U[:, 2] - U[:, 0]
    det = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    ok = np.abs(det) > 1e-12
    det = np.where(ok, det, 1.0)
    dPdu = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) / det[:, None]
    dPdv = (e2 * d1[:, 0:1] - e1 * d2[:, 0:1]) / det[:, None]
    return dPdu, dPdv, ok


def collect(parts, rooms='random', seed=7):
    """parts: list of (Part, verts, normals, tris) already placed in the asset's space.
    Returns ((V, N, UV, T), notes) for the _Win sub-mesh, or (None, notes)."""
    tint = []          # facade colour under the lit windows (for the window glass)
    pieces = []        # (part index, rect, list of (P(3), N(3), uv_local(2)) polygons)
    notes = []
    for pi, (p, verts, norms, tris) in enumerate(parts):
        il = illumination(p)
        if il is None:
            continue
        rects = lit_rects(il)
        if not rects:
            continue
        main_tex = load(p.textures.get('_MainTex'))
        if main_tex is not None:
            d = np.asarray(main_tex.convert('RGB').resize(il.shape[::-1]), np.float32) / 255.0
            lit = il > LIT_LEVEL
            if lit.any():
                tint.append((np.median(d[lit], axis=0), int(lit.sum())))
        uv = p.mesh.uv
        if norms is None:
            norms = np.zeros_like(verts)
        P, U = verts[tris], uv[tris]
        dPdu, dPdv, ok = _uv_to_world(P, U)
        fn = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
        fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
        upright = np.abs(fn[:, 1]) < 0.7                   # facades only, not roofs or floors
        tile0 = np.floor(U.min(1))
        tile1 = np.ceil(U.max(1)) - 1
        h, w = il.shape
        for rect in rects:
            # how big is this rectangle on the building? (median over the triangles that use it)
            r0, r1 = np.array(rect[:2]), np.array(rect[2:])
            cand = []
            for tu in range(int(tile0[:, 0].min()), int(tile1[:, 0].max()) + 1):
                for tv in range(int(tile0[:, 1].min()), int(tile1[:, 1].max()) + 1):
                    off = np.array([tu, tv], float)
                    lo, hi = U.min(1) - off, U.max(1) - off
                    hit = ok & upright & (lo[:, 0] < r1[0]) & (hi[:, 0] > r0[0]) & (lo[:, 1] < r1[1]) & (hi[:, 1] > r0[1])
                    for ti in np.nonzero(hit)[0]:
                        cand.append((ti, off))
                    if len(cand) > 200000:
                        break
            if not cand:
                continue
            ts = np.array([c[0] for c in cand])
            cand_t = ts
            cand_o = np.array([c[1] for c in cand])
            wid = np.median(np.linalg.norm(dPdu[ts], axis=1)) * (r1[0] - r0[0])
            hgt = np.median(np.linalg.norm(dPdv[ts], axis=1)) * (r1[1] - r0[1])
            # world up may run along U instead of V for this texture
            up_v = np.median(np.abs(dPdv[ts, 1]) / np.maximum(np.linalg.norm(dPdv[ts], axis=1), 1e-9))
            up_u = np.median(np.abs(dPdu[ts, 1]) / np.maximum(np.linalg.norm(dPdu[ts], axis=1), 1e-9))
            if up_u > up_v:
                wid, hgt = hgt, wid
            ncol = max(1, int(round(wid / ROOM_WIDTH_M)))
            nrow = max(1, int(round(hgt / ROOM_HEIGHT_M)))
            if up_u > up_v:
                nu, nv = nrow, ncol
            else:
                nu, nv = ncol, nrow
            us = np.linspace(r0[0], r1[0], nu + 1)
            vs = np.linspace(r0[1], r1[1], nv + 1)
            for a in range(nu):
                for b in range(nv):
                    sub = (us[a], vs[b], us[a + 1], vs[b + 1])
                    x0, x1 = int(sub[0] * w), max(int(sub[2] * w), int(sub[0] * w) + 1)
                    y0, y1 = int((1 - sub[3]) * h), max(int((1 - sub[1]) * h), int((1 - sub[3]) * h) + 1)
                    if (il[y0:y1, x0:x1] > LIT_LEVEL).mean() < MIN_LIT_FRACTION:
                        continue
                    # cut every triangle that uses this piece of texture, per texture repeat
                    groups = {}
                    lo_c = U[cand_t].min(1) - cand_o
                    hi_c = U[cand_t].max(1) - cand_o
                    near = ((lo_c[:, 0] < sub[2]) & (hi_c[:, 0] > sub[0]) & (lo_c[:, 1] < sub[3]) & (hi_c[:, 1] > sub[1]))
                    for ci in np.nonzero(near)[0]:
                        ti, off = cand_t[ci], cand_o[ci]
                        su = (sub[0] + off[0], sub[1] + off[1], sub[2] + off[0], sub[3] + off[1])
                        poly = _clip_rect(U[ti], su)
                        if poly is None:
                            continue
                        tri = tris[ti]
                        pts, nrm, loc = [], [], []
                        for q, bary in poly:
                            pts.append(bary @ verts[tri])
                            nn = bary @ norms[tri]
                            if not np.any(nn):
                                nn = fn[ti]
                            nn = nn / max(np.linalg.norm(nn), 1e-9)
                            if np.dot(nn, fn[ti]) < 0:       # normals inwards: follow the face
                                nn = -nn
                            nrm.append(nn)
                            loc.append(((q[0] - su[0]) / (su[2] - su[0]), (q[1] - su[1]) / (su[3] - su[1])))
                        groups.setdefault(ti, []).append((np.array(pts), np.array(nrm), np.array(loc)))
                    if groups:
                        pieces.append((pi, groups, ts, dPdu, dPdv, fn))
    if not pieces:
        return None, notes, None

    # the same texture piece can be used on many floors: split each piece into separate windows
    # (connected groups of triangles in the world), each gets its own room and UV island
    windows = []
    for pi, groups, ts, dPdu, dPdv, fn in pieces:
        polys = [(ti, g) for ti, gl in groups.items() for g in gl]
        cent = np.array([g[0].mean(0) for _, g in polys])
        lo = np.array([g[0].min(0) for _, g in polys]) - 0.05
        hi = np.array([g[0].max(0) for _, g in polys]) + 0.05
        parent = list(range(len(polys)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        order = np.argsort(cent[:, 1])
        for ii in range(len(order)):
            i = order[ii]
            for jj in range(ii + 1, len(order)):
                j = order[jj]
                if lo[j, 1] > hi[i, 1]:
                    break
                if np.all(lo[i] <= hi[j]) and np.all(lo[j] <= hi[i]):
                    parent[find(i)] = find(j)
        comp = {}
        for i in range(len(polys)):
            comp.setdefault(find(i), []).append(polys[i])
        for members in comp.values():
            windows.append((members, dPdu, dPdv, fn))

    rng = np.random.default_rng(seed)
    if rooms == 'always_on':
        zones = [ALWAYS_ON] * len(windows)
    else:
        start = int(rng.integers(len(ROOMS)))
        zones = [ROOMS[(start + i * 7) % len(ROOMS)] for i in range(len(windows))]
        rng.shuffle(zones)
    per_zone = {}
    for wi, z in enumerate(zones):
        per_zone.setdefault(z, []).append(wi)

    V, N, UV, T = [], [], [], []
    for z, members in per_zone.items():
        zr, zc = divmod(z, 5)
        cell = 0.2
        for k, wi in enumerate(members):
            polys, dPdu, dPdv, fn = windows[wi]
            ti_all = [ti for ti, _ in polys]
            # orientation of this window in the world: which local axis points up, mirrored or not
            du = np.median(dPdu[ti_all], axis=0)
            dv = np.median(dPdv[ti_all], axis=0)
            nrm = np.median(fn[ti_all], axis=0)
            # (new_a, new_b) with new_b = up; the other axis is mirrored below if needed
            cands = [(dv, lambda a, b: (a, b), du), (du, lambda a, b: (b, a), dv),
                     (-dv, lambda a, b: (a, 1 - b), du), (-du, lambda a, b: (b, 1 - a), dv)]
            up_vec, rot, a_axis = max(cands, key=lambda c: c[0][1] / max(np.linalg.norm(c[0]), 1e-9))
            right_world = np.cross([0.0, 1.0, 0.0], nrm)
            mirror = np.dot(a_axis, right_world) < 0
            pts = np.vstack([g[0] for _, g in polys])
            wm = max(np.ptp(pts @ (right_world / max(np.linalg.norm(right_world), 1e-9))), 0.1)
            hm = max(np.ptp(pts[:, 1]), 0.1)
            # every window fills its room cell (keeping its shape): CS2 draws the room picture over the
            # island, so a small island would show a blown-up sliver of it. Windows that share a room
            # cell show the same room; that is what CS2 does for repeated windows too.
            sc = cell * 0.96 / max(wm, hm)
            ox = zc * 0.2 + (cell - wm * sc) / 2
            oy = 1.0 - (zr + 1) * 0.2 + (cell - hm * sc) / 2
            # emit the triangles (fan per polygon), a little in front of the facade
            for _, (pp, nn, ll) in polys:
                ab_ = np.array([rot(a, b) for a, b in ll])
                if mirror:
                    ab_[:, 0] = 1 - ab_[:, 0]
                base = len(V)
                for q in range(len(pp)):
                    V.append(pp[q] + nn[q] * OFFSET_M)
                    N.append(nn[q])
                    UV.append((ox + ab_[q, 0] * wm * sc, oy + ab_[q, 1] * hm * sc))
                for q in range(1, len(pp) - 1):
                    T.append((base, base + q, base + q + 1))
    V, N, UV, T = (np.array(V, np.float32), np.array(N, np.float32), np.array(UV, np.float32),
                   np.array(T, np.int64))
    # triangles keep the facade's own winding, so they face the same way as the facade
    notes.append(f'{len(windows)} lit windows from the CS1 night-light map, in '
                 f'{len(per_zone)} CS2 room{"s" if len(per_zone) > 1 else ""}'
                 + (' (always on at night)' if rooms == 'always_on' else ' (lit at random at night by the game)'))
    glass = None
    if tint:
        w_ = np.array([t[1] for t in tint], np.float64)
        glass = (np.array([t[0] for t in tint]) * w_[:, None]).sum(0) / w_.sum()
    return (V, N, UV, T), notes, glass


def glass_textures(color, size=512):
    """_Win_BaseColor / _MaskMap / _Normal: the window glass tinted like the CS1 facade glass, so the
    windows match the building by day; the rooms and night lights show through it."""
    c = np.clip(np.asarray(color if color is not None else (0.25, 0.3, 0.35), np.float32), 0, 1)
    base = np.zeros((size, size, 4), np.uint8)
    base[..., :3] = (c * 255 + 0.5).astype(np.uint8)
    base[..., 3] = int(GLASS_OPACITY * 255)
    mask = np.zeros((size, size, 4), np.uint8)
    mask[..., 3] = int(GLASS_GLOSS * 255)
    normal = np.zeros((size, size, 3), np.uint8)
    normal[...] = (128, 128, 255)
    return {'BaseColor': Image.fromarray(base, 'RGBA'), 'MaskMap': Image.fromarray(mask, 'RGBA'),
            'Normal': Image.fromarray(normal, 'RGB')}
