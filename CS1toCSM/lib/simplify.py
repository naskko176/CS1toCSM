"""Mesh simplifier for LODs that keeps the original UVs.

Quadric-error half-edge collapse done on *positions*: a position (with all the
UV/normal copies that sit on it) is merged onto a neighbouring position, and
each copy is merged onto the copy it shares a triangle with. Vertices are never
moved to new places or given new UVs, so LOD1 can share the main textures as
CS2 requires, and UV seams slide together instead of tearing.
"""
import heapq

import numpy as np


def _weld(verts, uv, normals, tris):
    nrm = normals if normals is not None else np.zeros_like(verts)
    key = np.round(np.hstack([verts * 1e4, uv * 1e5, nrm * 100])).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    return first, inv.ravel()[tris]


def simplify(verts, uv, normals, tris, target_tris, max_error=None):
    if len(tris) <= target_tris:
        return verts, uv, normals, tris
    keep, t = _weld(verts, uv, normals, tris)
    V = verts[keep].astype(np.float64)
    UV = uv[keep]
    N = normals[keep] if normals is not None else None
    t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
    na = len(V)

    # position groups
    _, grp = np.unique(np.round(V * 1e4).astype(np.int64), axis=0, return_inverse=True)
    grp = grp.ravel()
    ng = int(grp.max()) + 1
    G = grp.tolist()
    P = np.zeros((ng, 3))
    P[grp] = V
    attrs = [[] for _ in range(ng)]
    for a in range(na):
        attrs[G[a]].append(a)

    tg = grp[t]
    good = (tg[:, 0] != tg[:, 1]) & (tg[:, 1] != tg[:, 2]) & (tg[:, 0] != tg[:, 2])
    t, tg = t[good], tg[good]

    # quadrics per position group
    fn = np.cross(P[tg[:, 1]] - P[tg[:, 0]], P[tg[:, 2]] - P[tg[:, 0]])
    area = np.linalg.norm(fn, axis=1)
    n = fn / np.maximum(area, 1e-20)[:, None]
    d = -np.einsum('ij,ij->i', n, P[tg[:, 0]])
    p = np.hstack([n, d[:, None]])
    Kf = np.einsum('ij,ik->ijk', p, p) * np.maximum(area, 1e-8)[:, None, None]
    Q = np.zeros((ng, 4, 4))
    for k in range(3):
        np.add.at(Q, tg[:, k], Kf)

    tris_l = t.tolist()
    nf = len(tris_l)
    faces_a = [set() for _ in range(na)]
    faces_g = [set() for _ in range(ng)]
    edge_faces = {}
    for fi, tri in enumerate(tris_l):
        gs = [G[x] for x in tri]
        for x in tri:
            faces_a[x].add(fi)
        for x in gs:
            faces_g[x].add(fi)
        for i in range(3):
            x, y = gs[i], gs[(i + 1) % 3]
            e = (x, y) if x < y else (y, x)
            edge_faces[e] = edge_faces.get(e, 0) + 1

    locked = [False] * ng
    border_deg = [0] * ng
    for (x, y), c in edge_faces.items():
        if c == 1:
            border_deg[x] += 1
            border_deg[y] += 1
        elif c > 2:
            locked[x] = locked[y] = True
    border_nb = [set() for _ in range(ng)]
    for (x, y), c in edge_faces.items():
        if c == 1:
            border_nb[x].add(y)
            border_nb[y].add(x)
    for g in range(ng):
        if border_deg[g] not in (0, 2):
            locked[g] = True

    alive = [True] * nf
    live = nf
    ver = [0] * ng
    heap = []
    Ph = np.hstack([P, np.ones((ng, 1))])

    def push(u, v):
        if locked[u]:
            return
        if border_deg[u]:
            if v not in border_nb[u]:
                return
        x = Ph[v]
        heapq.heappush(heap, (float(x @ (Q[u] + Q[v]) @ x), u, v, ver[u], ver[v]))

    for (x, y) in edge_faces:
        push(x, y)
        push(y, x)

    def plan(u, v):
        """Map each attribute copy at u to the copy at v it shares a face with."""
        mp = {}
        for a in attrs[u]:
            fa = [fi for fi in faces_a[a] if alive[fi]]
            if not fa:
                continue
            targets = set()
            for fi in fa:
                for w in tris_l[fi]:
                    if G[w] == v:
                        targets.add(w)
            if len(targets) != 1:
                return None
            mp[a] = targets.pop()
        return mp

    def flips(u, v, mp):
        for fi in faces_g[u]:
            if not alive[fi]:
                continue
            tri = tris_l[fi]
            if any(G[w] == v for w in tri):
                continue
            pa, pb, pc = (V[w] for w in tri)
            old = np.cross(pb - pa, pc - pa)
            qa, qb, qc = (P[v] if G[w] == u else V[w] for w in tri)
            new = np.cross(qb - qa, qc - qa)
            ln = np.linalg.norm(new)
            if ln < 1e-12 or np.dot(old, new) <= 0.25 * np.linalg.norm(old) * ln:
                return True
        return False

    removed = [False] * ng
    while live > target_tris and heap:
        cost, u, v, vu, vv = heapq.heappop(heap)
        if vu != ver[u] or vv != ver[v] or removed[u] or removed[v] or locked[u]:
            continue
        if max_error is not None and cost > max_error:
            break
        mp = plan(u, v)
        if not mp or flips(u, v, mp):
            continue
        for fi in list(faces_g[u]):
            if not alive[fi]:
                continue
            tri = tris_l[fi]
            if any(G[w] == v for w in tri):
                alive[fi] = False
                live -= 1
                for w in tri:
                    faces_a[w].discard(fi)
                    faces_g[G[w]].discard(fi)
            else:
                nt = [mp.get(w, w) for w in tri]
                for w in tri:
                    if G[w] == u:
                        faces_a[w].discard(fi)
                for w in nt:
                    faces_a[w].add(fi)
                tris_l[fi] = nt
                faces_g[v].add(fi)
        faces_g[u] = set()
        removed[u] = True
        Q[v] += Q[u]
        if border_deg[u]:
            # v takes over u's place in the border chain
            for o in border_nb[u]:
                border_nb[o].discard(u)
                if o != v:
                    border_nb[o].add(v)
                    border_nb[v].add(o)
            border_nb[v].discard(u)
            border_nb[u] = set()
        ver[u] += 1
        ver[v] += 1
        nb = set()
        for fi in faces_g[v]:
            for w in tris_l[fi]:
                nb.add(G[w])
        nb.discard(v)
        for w in nb:
            ver[w] += 1
        for w in nb:
            push(v, w)
            push(w, v)

    out = np.array([tris_l[i] for i in range(nf) if alive[i]], np.int64).reshape(-1, 3)
    used, remap = np.unique(out.ravel(), return_inverse=True)
    out = remap.reshape(-1, 3)
    return V[used], UV[used], (N[used] if N is not None else None), out


def drop_small_parts(verts, uv, normals, tris, target_tris):
    """Remove the smallest separate pieces (by size) until the triangle budget is met.

    The CS2 wiki suggests removing door handles, ornaments, rooftop details etc.
    from LOD1; small disconnected pieces are exactly those.
    """
    if len(tris) <= target_tris:
        return verts, uv, normals, tris, 0
    _, grp = np.unique(np.round(verts * 1e4).astype(np.int64), axis=0, return_inverse=True)
    grp = grp.ravel()
    parent = np.arange(grp.max() + 1)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    tg = grp[tris]
    for a, b, c in tg.tolist():
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = ra
    comp = np.array([find(x) for x in tg[:, 0].tolist()])
    ids, inv, counts = np.unique(comp, return_inverse=True, return_counts=True)
    lo = np.full((len(ids), 3), np.inf)
    hi = np.full((len(ids), 3), -np.inf)
    for k in range(3):
        pts = verts[tris[:, k]]
        np.minimum.at(lo, inv, pts)
        np.maximum.at(hi, inv, pts)
    size = np.linalg.norm(hi - lo, axis=1)
    whole = np.linalg.norm(verts.max(0) - verts.min(0))
    keep = np.ones(len(ids), bool)
    total = len(tris)
    dropped = 0
    for ci in np.argsort(size):
        if total <= target_tris:
            break
        if size[ci] > 0.15 * whole:   # only small details, never parts of the body
            break
        keep[ci] = False
        total -= counts[ci]
        dropped += 1
    t = tris[keep[inv]]
    used, remap = np.unique(t.ravel(), return_inverse=True)
    return verts[used], uv[used], (normals[used] if normals is not None else None), remap.reshape(-1, 3), dropped


def make_lod(verts, uv, normals, tris, target_tris):
    """Simplify, then drop small pieces if still over budget. Returns mesh + note."""
    v, u, n, t = simplify(verts, uv, normals, tris, target_tris)
    v, u, n, t, dropped = drop_small_parts(v, u, n, t, target_tris)
    if len(t) > target_tris:
        v, u, n, t = simplify(v, u, n, t, target_tris)
    return v, u, n, t, dropped
