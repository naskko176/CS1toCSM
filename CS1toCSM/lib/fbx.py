"""Minimal binary FBX 7.4 writer: one mesh, one material, normals and UVs.

Layout follows Blender's FBX exporter (io_scene_fbx/encode_bin.py), which the
CS2 Asset Importer accepts.
"""
import struct
import zlib

import numpy as np

_HEAD = b'Kaydara FBX Binary  \x00\x1a\x00'
_SENTINEL = b'\x00' * 13
_FOOT_ID = b'\xfa\xbc\xab\x09\xd0\xc8\xd4\x66\xb1\x76\xfb\x83\x1c\xf7\x26\x7e'
_TIME_ID = '1970-01-01 10:00:00:000'
_FILE_ID = b'\x28\xb3\x2a\xeb\xb6\x24\xcc\xc2\xbf\xc8\xb0\x2a\xa9\x2b\xfc\xf1'
_VERSION = 7400


class Node:
    def __init__(self, name, *props):
        self.name = name.encode('ascii')
        self.props = []
        self.children = []
        for p in props:
            self.add(p)

    def add(self, p):
        if isinstance(p, bool):
            self.props.append(b'C' + struct.pack('<B', p))
        elif isinstance(p, int):
            if -2**31 <= p < 2**31:
                self.props.append(b'I' + struct.pack('<i', p))
            else:
                self.props.append(b'L' + struct.pack('<q', p))
        elif isinstance(p, float):
            self.props.append(b'D' + struct.pack('<d', p))
        elif isinstance(p, str):
            b = p.encode('utf-8')
            self.props.append(b'S' + struct.pack('<I', len(b)) + b)
        elif isinstance(p, bytes):
            self.props.append(b'R' + struct.pack('<I', len(p)) + p)
        elif isinstance(p, Long):
            self.props.append(b'L' + struct.pack('<q', p.v))
        elif isinstance(p, np.ndarray):
            if p.dtype.kind == 'f':
                code, arr = b'd', p.astype('<f8')
            elif p.dtype == np.int64:
                code, arr = b'l', p.astype('<i8')
            else:
                code, arr = b'i', p.astype('<i4')
            raw = arr.tobytes()
            comp = zlib.compress(raw, 6)
            self.props.append(code + struct.pack('<III', arr.size, 1, len(comp)) + comp)
        else:
            raise TypeError(type(p))
        return self

    def child(self, name, *props):
        n = Node(name, *props)
        self.children.append(n)
        return n

    def write(self, out, is_last):
        start = len(out)
        out += b'\0' * 12  # placeholder: end offset, prop count, prop length
        out += struct.pack('<B', len(self.name)) + self.name
        pstart = len(out)
        for p in self.props:
            out += p
        plen = len(out) - pstart
        if self.children:
            for i, c in enumerate(self.children):
                c.write(out, i == len(self.children) - 1)
            out += _SENTINEL
        elif not self.props and not is_last:
            out += _SENTINEL
        struct.pack_into('<III', out, start, len(out), len(self.props), plen)


class Long:
    def __init__(self, v):
        self.v = v


def _p70(parent, items):
    p = parent.child('Properties70')
    for it in items:
        p.child('P', *it)
    return p


def write_mesh_fbx(path, obj_name, verts, tris, normals, uv, material=True):
    """verts/normals in CS (Unity, left-handed, metres); tris (n,3); uv (n,2)."""
    v = np.array(verts, np.float64).copy()
    v[:, 0] = -v[:, 0]                       # Unity left-handed -> FBX right-handed
    v *= 100.0                               # metres -> centimetres (FBX default unit; CS2 reads cm)
    t = np.array(tris, np.int64)[:, ::-1]    # mirror -> flip winding
    if normals is None:
        normals = _vertex_normals(np.array(verts, np.float64), np.array(tris, np.int64))
    nrm = np.array(normals, np.float64).copy()
    nrm[:, 0] = -nrm[:, 0]

    pvi = t.copy()
    pvi[:, 2] = -pvi[:, 2] - 1               # last index of each polygon is bitwise-negated
    corner = t.ravel()

    top = []
    hdr = Node('FBXHeaderExtension')
    hdr.child('FBXHeaderVersion', 1003)
    hdr.child('FBXVersion', _VERSION)
    hdr.child('EncryptionType', 0)
    ts = hdr.child('CreationTimeStamp')
    for k, val in (('Version', 1000), ('Year', 2026), ('Month', 1), ('Day', 1), ('Hour', 0), ('Minute', 0), ('Second', 0), ('Millisecond', 0)):
        ts.child(k, val)
    hdr.child('Creator', 'CS1toCS2 converter')
    top.append(hdr)
    top.append(Node('FileId', _FILE_ID))
    top.append(Node('CreationTime', _TIME_ID))
    top.append(Node('Creator', 'CS1toCS2 converter'))

    gs = Node('GlobalSettings')
    gs.child('Version', 1000)
    _p70(gs, [
        ('UpAxis', 'int', 'Integer', '', 1), ('UpAxisSign', 'int', 'Integer', '', 1),
        ('FrontAxis', 'int', 'Integer', '', 2), ('FrontAxisSign', 'int', 'Integer', '', 1),
        ('CoordAxis', 'int', 'Integer', '', 0), ('CoordAxisSign', 'int', 'Integer', '', 1),
        ('OriginalUpAxis', 'int', 'Integer', '', 1), ('OriginalUpAxisSign', 'int', 'Integer', '', 1),
        ('UnitScaleFactor', 'double', 'Number', '', 1.0),
        ('OriginalUnitScaleFactor', 'double', 'Number', '', 1.0),
    ])
    top.append(gs)

    docs = Node('Documents')
    docs.child('Count', 1)
    d = docs.child('Document', Long(1000000), 'Scene', 'Scene')
    _p70(d, [('SourceObject', 'object', '', ''), ('ActiveAnimStackName', 'KString', '', '', '')])
    d.child('RootNode', Long(0))
    top.append(docs)
    top.append(Node('References'))

    defs = Node('Definitions')
    defs.child('Version', 100)
    types = [('GlobalSettings', 1), ('Model', 1), ('Geometry', 1)] + ([('Material', 1)] if material else [])
    defs.child('Count', len(types))
    for typ, cnt in types:
        ot = defs.child('ObjectType', typ)
        ot.child('Count', cnt)
    top.append(defs)

    GEO, MDL, MAT = 2000001, 2000002, 2000003
    objs = Node('Objects')
    g = objs.child('Geometry', Long(GEO), obj_name + '\x00\x01Geometry', 'Mesh')
    g.child('Properties70')
    g.child('GeometryVersion', 124)
    g.child('Vertices', v.ravel())
    g.child('PolygonVertexIndex', pvi.ravel().astype(np.int32))
    le = g.child('LayerElementNormal', 0)
    le.child('Version', 101)
    le.child('Name', '')
    le.child('MappingInformationType', 'ByPolygonVertex')
    le.child('ReferenceInformationType', 'Direct')
    le.child('Normals', nrm[corner].ravel())
    lu = g.child('LayerElementUV', 0)
    lu.child('Version', 101)
    lu.child('Name', 'UVMap')
    lu.child('MappingInformationType', 'ByPolygonVertex')
    lu.child('ReferenceInformationType', 'IndexToDirect')
    lu.child('UV', np.array(uv, np.float64).ravel())
    lu.child('UVIndex', corner.astype(np.int32))
    if material:
        lm = g.child('LayerElementMaterial', 0)
        lm.child('Version', 101)
        lm.child('Name', '')
        lm.child('MappingInformationType', 'AllSame')
        lm.child('ReferenceInformationType', 'IndexToDirect')
        lm.child('Materials', np.zeros(1, np.int32))
    layer = g.child('Layer', 0)
    layer.child('Version', 100)
    for typ in ('LayerElementNormal', 'LayerElementUV') + (('LayerElementMaterial',) if material else ()):
        x = layer.child('LayerElement')
        x.child('Type', typ)
        x.child('TypedIndex', 0)

    m = objs.child('Model', Long(MDL), obj_name + '\x00\x01Model', 'Mesh')
    m.child('Version', 232)
    _p70(m, [('DefaultAttributeIndex', 'int', 'Integer', '', 0)])
    m.child('MultiLayer', 0)
    m.child('MultiTake', 0)
    m.child('Shading', True)
    m.child('Culling', 'CullingOff')

    if material:  # CS2 sub meshes (_Gls, _Wat, ...) must have no material
        mt = objs.child('Material', Long(MAT), obj_name + '\x00\x01Material', '')
        mt.child('Version', 102)
        mt.child('ShadingModel', 'phong')
        mt.child('MultiLayer', 0)
        _p70(mt, [('DiffuseColor', 'Color', '', 'A', 0.8, 0.8, 0.8)])
    top.append(objs)

    con = Node('Connections')
    con.child('C', 'OO', Long(MDL), Long(0))
    con.child('C', 'OO', Long(GEO), Long(MDL))
    if material:
        con.child('C', 'OO', Long(MAT), Long(MDL))
    top.append(con)

    out = bytearray(_HEAD + struct.pack('<I', _VERSION))
    for i, n in enumerate(top):
        n.write(out, i == len(top) - 1)
    out += _SENTINEL
    out += _FOOT_ID + b'\x00' * 4
    pad = ((len(out) + 15) & ~15) - len(out)
    out += b'\x00' * (pad or 16)
    out += struct.pack('<I', _VERSION) + b'\x00' * 120
    out += b'\xf8\x5a\x8c\x6a\xde\xf5\xd9\x7e\xec\xe9\x0c\xe3\x75\x8f\x29\x0b'
    with open(path, 'wb') as f:
        f.write(out)


def _vertex_normals(v, t):
    fn = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
    n = np.zeros_like(v)
    for k in range(3):
        np.add.at(n, t[:, k], fn)
    l = np.linalg.norm(n, axis=1, keepdims=True)
    return n / np.maximum(l, 1e-12)
