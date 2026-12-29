"""Reader for Cities: Skylines 1 .crp packages (Colossal Raw Asset Package).

Only what the converter needs: meshes, textures, materials, and how they group
into buildings (main mesh + LOD) inside one package.
"""
import io
import struct

import numpy as np

T_OBJECT, T_MATERIAL, T_TEXTURE, T_MESH = 1, 2, 3, 4
T_ASSETMETA = 103


class Reader:
    def __init__(self, data):
        self.b = data
        self.p = 0

    def u8(self):
        v = self.b[self.p]
        self.p += 1
        return v

    def i32(self):
        v = struct.unpack_from('<i', self.b, self.p)[0]
        self.p += 4
        return v

    def u32(self):
        v = struct.unpack_from('<I', self.b, self.p)[0]
        self.p += 4
        return v

    def i64(self):
        v = struct.unpack_from('<q', self.b, self.p)[0]
        self.p += 8
        return v

    def f32(self, n=1):
        v = struct.unpack_from('<%df' % n, self.b, self.p)
        self.p += 4 * n
        return v

    def string(self):
        n = 0
        s = 0
        while True:
            c = self.u8()
            n |= (c & 0x7F) << s
            s += 7
            if c < 0x80:
                break
        v = bytes(self.b[self.p:self.p + n]).decode('utf-8', 'replace')
        self.p += n
        return v

    def array(self, dtype, width):
        n = self.i32()
        a = np.frombuffer(self.b, dtype=dtype, count=n * width, offset=self.p).reshape(n, width) if n else np.zeros((0, width), dtype)
        self.p += n * width * np.dtype(dtype).itemsize
        return a


class Entry:
    def __init__(self, name, checksum, etype, offset, size):
        self.name, self.checksum, self.type, self.offset, self.size = name, checksum, etype, offset, size
        self.cls = None      # serialized class name
        self.objname = ''    # serialized object name
        self.value = None    # parsed content


class Mesh:
    def __init__(self, name, verts, uv, normals, submeshes):
        self.name = name
        self.verts = verts.astype(np.float64)
        self.uv = uv.astype(np.float64) if len(uv) == len(verts) else np.zeros((len(verts), 2))
        self.normals = normals.astype(np.float64) if len(normals) == len(verts) else None
        tris = [s.reshape(-1, 3) for s in submeshes if len(s)]
        self.tris = np.concatenate(tris).astype(np.int64) if tris else np.zeros((0, 3), np.int64)

    @property
    def tri_count(self):
        return len(self.tris)


class Material:
    def __init__(self, name, shader, props):
        self.name, self.shader, self.props = name, shader, props

    def tex(self, key):
        return self.props.get(key)

    def color(self):
        c = self.props.get('_Color')
        return c[:3] if isinstance(c, tuple) else (1.0, 1.0, 1.0)


class Texture:
    def __init__(self, name, data):
        self.name, self.data = name, data   # data: DDS / PNG / JPG bytes


class Part:
    """One mesh with its material (main mesh or LOD)."""
    def __init__(self, mesh, material, textures):
        self.mesh, self.material, self.textures = mesh, material, textures  # textures: dict prop -> Texture


class Building:
    def __init__(self, name):
        self.name = name
        self.main = None
        self.lod = None
        self.kind = 'Building'
        self.info_name = ''   # CS1 prefab name, e.g. '23glass2_Data' (what m_subBuildings refers to)


class Package:
    def __init__(self, path):
        with open(path, 'rb') as f:
            data = f.read()
        r = Reader(data)
        if bytes(data[:4]) != b'CRAP':
            raise ValueError('Not a Cities: Skylines .crp package')
        r.p = 4
        self.version = struct.unpack_from('<H', data, 4)[0]
        r.p = 6
        self.package_name = r.string()
        r.string()                     # author (encrypted)
        r.u32()                        # package version
        self.main_name = r.string()
        n = r.i32()
        data_off = r.i64()
        self.entries = []
        for _ in range(n):
            name = r.string()
            ck = r.string()
            t = r.i32()
            off = r.i64()
            size = r.i64()
            self.entries.append(Entry(name, ck, t, data_off + off, size))
        self.data = data
        for e in self.entries:
            self._parse(e)
        self.by_checksum = {e.checksum: e for e in self.entries}

    # ------------------------------------------------------------------
    def _parse(self, e):
        if e.type not in (T_OBJECT, T_MATERIAL, T_TEXTURE, T_MESH, T_ASSETMETA):
            return
        r = Reader(self.data)
        r.p = e.offset
        try:
            if r.u8():               # null object
                return
            e.cls = r.string().split(',')[0]
            e.objname = r.string()
            if e.cls == 'UnityEngine.Mesh':
                verts = r.array('<f4', 3)
                r.array('<f4', 4)        # colors
                uv = r.array('<f4', 2)
                normals = r.array('<f4', 3)
                r.array('<f4', 4)        # tangents
                r.array('<f4', 8)        # bone weights
                r.array('<f4', 16)       # bind poses
                subs = []
                for _ in range(r.i32()):
                    subs.append(r.array('<i4', 1).ravel())
                e.value = Mesh(e.objname, verts, uv, normals, subs)
            elif e.cls in ('UnityEngine.Texture2D', 'ColossalFramework.Importers.Image'):
                r.u8()                   # linear flag
                if self.version >= 6:
                    r.i32()              # aniso level
                n = r.i32()
                e.value = Texture(e.objname, bytes(self.data[r.p:r.p + n]))
            elif e.cls == 'UnityEngine.Material':
                shader = r.string()
                props = {}
                for _ in range(r.i32()):
                    pt = r.i32()
                    pn = r.string()
                    if pt in (0, 1):
                        props[pn] = r.f32(4)
                    elif pt == 2:
                        props[pn] = r.f32()[0]
                    elif pt == 3:
                        props[pn] = None if r.u8() else r.string()
                e.value = Material(e.objname, shader, props)
        except Exception as ex:   # keep going; a broken side entry shouldn't stop the asset
            e.value = None
            e.error = str(ex)

    # ------------------------------------------------------------------
    def buildings(self):
        """Group the package into buildings: each has a main part and (usually) a LOD part.

        Packages are written in order: mesh, its textures, material, *InfoGen,
        LOD mesh, LOD textures, LOD material, GameObjects, CustomAssetMetaData.
        Packages with sub-buildings repeat that block per sub-building.
        """
        result = []
        cur_parts = []
        pending_mesh = None
        lod_index = None
        kind = 'Building'
        info_name = ''

        def close(name):
            nonlocal cur_parts, lod_index, kind, info_name
            if cur_parts:
                b = Building(name)
                b.kind = kind
                b.info_name = info_name
                b.main = cur_parts[0]
                if lod_index is not None and lod_index < len(cur_parts) and lod_index > 0:
                    b.lod = cur_parts[lod_index]
                elif len(cur_parts) > 1:
                    b.lod = cur_parts[1]
                result.append(b)
            cur_parts = []
            lod_index = None
            kind = 'Building'
            info_name = ''

        for e in self.entries:
            if e.cls == 'UnityEngine.Mesh' and e.value is not None:
                pending_mesh = e.value
            elif e.cls == 'UnityEngine.Material' and e.value is not None and pending_mesh is not None:
                texs = {}
                for k in ('_MainTex', '_XYSMap', '_ACIMap', '_XYCAMap'):
                    ck = e.value.tex(k)
                    te = self.by_checksum.get(ck) if ck else None
                    if te is not None and isinstance(te.value, Texture):
                        texs[k] = te.value
                cur_parts.append(Part(pending_mesh, e.value, texs))
                pending_mesh = None
            elif e.cls and e.cls.endswith('InfoGen'):
                lod_index = len(cur_parts)
                kind = e.cls[:-len('InfoGen')].replace('Info', '') or 'Building'
                info_name = e.objname
            elif e.type == T_ASSETMETA:
                close(e.objname or self.main_name)
        close(self.main_name)
        return result


    def _field(self, entry, name):
        blob = self.data[entry.offset:entry.offset + entry.size]
        key = bytes([len(name)]) + name.encode()
        i = bytes(blob).find(key)
        if i < 0:
            return None
        r = Reader(self.data)
        r.p = entry.offset + i + len(key)
        return r

    def cs1_type(self):
        """The main building's CS1 class and lot: {'cls': 'High Residential', 'cells': (w, l), 'level': 0}."""
        out = {'cls': '', 'cells': None, 'level': 0}
        objs = [e for e in self.entries if e.type == T_OBJECT]
        main = [e for e in objs if e.name == self.main_name + '_Data'] or objs
        for e in main:
            try:
                r = self._field(e, 'm_class')
                if r is None:
                    continue
                out['cls'] = r.string()
                w, l = self._field(e, 'm_cellWidth'), self._field(e, 'm_cellLength')
                if w is not None and l is not None:
                    out['cells'] = (w.i32(), l.i32())
                break
            except Exception:
                continue
        for e in self.entries:
            if e.type == T_ASSETMETA and e.name == self.main_name:
                try:
                    r = self._field(e, 'level')
                    if r is not None:
                        out['level'] = r.i32()
                except Exception:
                    pass
        return out

    def sub_building_placements(self):
        """Read m_subBuildings from the main building's data: [(prefab name, (x,y,z), angle_deg)].

        Stored as: int count, then per entry: string name, 3 floats position,
        float angle (degrees), bool fixedHeight.
        """
        key = b'\x0em_subBuildings'
        for e in self.entries:
            if e.type != T_OBJECT:
                continue
            blob = self.data[e.offset:e.offset + e.size]
            i = blob.find(key)
            if i < 0:
                continue
            r = Reader(self.data)
            r.p = e.offset + i + len(key)
            try:
                n = r.i32()
                if not 0 < n < 1000:
                    continue
                out = []
                for _ in range(n):
                    name = r.string()
                    x, y, z, ang = r.f32(4)
                    r.u8()
                    out.append((name, (x, y, z), ang))
                return out
            except Exception:
                continue
        return []
