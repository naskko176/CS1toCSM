"""CS1 -> Citystate Metropolis building converter.

Citystate Metropolis has no content type for a unique building with textures of its own: building styles are
modular blocks the game assembles, and props share one texture atlas. So each CS1 building becomes an ordinary
prop of one mod ("CS1 Buildings": placed with the prop tool, saved with cities, Workshop-ready), and that mod's
small DLL (CS1Buildings.dll, built from the mod\\ folder) puts the building's own textures on it.

The geometry and textures come from the CS1toCS2 converter next to this folder (its .crp reader, sub-building
placement, texture atlas, CS1 colour baking): its output is caught in memory and rewritten the Citystate way:
  Mods\\CS1 Buildings\\
      mod.json, preview.png, CS1Buildings.dll
      <Item>.csmpkg                          built by the game (-modbuild)
      CS1Textures\\<Item>_albedo/_normal/_mask.png   read by the DLL at city load
      Source\\<Item>.json                     prop item file (never uploaded)
      Source\\<Item>\\<Item>.fbx

Transparent CS1 parts (glass, pools) stay transparent: a prop has one material, so they are written as a second mesh
(CS1Textures\\<Item>_glass.fbx + _glass.json tint) that the DLL attaches to the prop as a child with the game's own
transparent glass material (Assets.modGlass). Cut-out frames (_Clt) are not carried over.
"""
import hashlib
import math
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(HERE, 'settings.json')
DEFAULTS = {
    'cs1tocs2': os.path.join(os.path.dirname(HERE), 'CS1toCS2'),
    'game': r'C:\Program Files (x86)\Steam\steamapps\common\Citystate Metropolis',
    'workshop_dir': r'C:\Program Files (x86)\Steam\steamapps\workshop\content\255710',   # Steam Workshop folder of Cities: Skylines 1
    'appdata_dir': os.path.join(os.path.expanduser('~'), 'AppData'),                      # the AppData folder (holds Local and LocalLow)
    'findit_xml': '',                                                                     # Find It 2 tags file; empty = look in the AppData folder
    'mod_title': 'CS1 Buildings',
    'one_folder': True,        # own-mod mode: True puts every building into the one mod named own_mod_name; False makes one mod per building
    'own_mod': False,          # zoned buildings into the creator's own mod (own_mod_name) instead of the CSMzoned mod's folder
    'own_mod_name': 'My CS1 Buildings',
    'engine_workshop_id': '',  # Workshop id of the CSMzoned mod: written into the creator mod's dependencies, so Steam installs it with it
    'import_as': 'zoned',      # 'zoned': a building of the CS1 Zoned mod (placed on a lot of its category); 'prop': a prop of the CS1 Buildings mod
    'zone_category': 'auto',   # zoned buildings: 'auto' (from the CS1 class), Residential, Commercial, Office, Industrial or Unique (a landmark)
    'fbx_scale': 1.0,          # corrected automatically if the game reads the models 100x too big or small
    'footprint': True,          # our own ground layer, cut to the building's footprint outline and carried to the road, with the road sidewalk's texture (instead of the game's cell slab)
    'slab': False,              # concrete slab under the building (off: the terrain shows wherever the CS1 model has no floor)
    'lift': 1.45,              # brightness lift of the building textures (1 = none): CS1 lights and tone-maps buildings brighter than the city does, so raw CS1 albedo looks dark here
    'vibrance': 0.6,           # colour vibrance of the building textures (0 = none): muted colours gain most, strong ones little; brightness and hue stay
    'drop_floor_glass': False,  # True removes flat glass lying on a floor (pools and fake water are lost with it); off keeps them
    'white_max': 222,          # brightest value a building texture may reach (255 = no limit); only the top tones are pulled down, from 180 up
    'night_contrast': 2.0,     # lit windows (illumination 128-255): 1 = the value as it is, higher = darker mid tones, so the picture inside a window shows
    'max_texture': 8192,       # longest side; textures keep the CS1 size and proportions up to this (the game compresses them)
}
WORK = os.path.join(HERE, 'work')        # CS1toCS2's intermediate output (keeps names stable between runs)


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS, encoding='utf-8') as f:
            s.update(json.load(f))
    except Exception:
        pass
    return s


def save_settings(s):
    with open(SETTINGS, 'w', encoding='utf-8') as f:
        json.dump(s, f, indent=2)


SET = load_settings()
sys.path.insert(0, SET['cs1tocs2'])
import convert as cs2conv          # noqa: E402  (CS1toCS2's converter)
import fbx as cs2fbx               # noqa: E402

# --- catch CS1toCS2's meshes instead of only writing them
_captured = {}
_real_write = cs2conv.write_mesh_fbx


def _capture(path, obj_name, verts, tris, normals, uv, material=True):
    _captured[obj_name] = (np.array(verts, np.float64), np.array(tris, np.int64),
                           None if normals is None else np.array(normals, np.float64), np.array(uv, np.float64))
    return _real_write(path, obj_name, verts, tris, normals, uv, material)


cs2conv.write_mesh_fbx = _capture


# --- sub-meshes: some CS1 buildings are built from several sub-meshes (BuildingInfo.m_subMeshes), each with its own
# model and textures, drawn together at the building's origin. CS1toCS2 reads only the main mesh and the sub-buildings,
# so such a building comes out with missing walls. Here every sub-mesh is added as one more sub-building.
import crp as cs1crp               # noqa: E402  (CS1toCS2's .crp reader)

_NOT_BUILDING = ('Particles', 'Additive', 'Vehicle/Vehicle/Default')      # LED glow planes: not part of the walls (the 'Rotors' shader is a glass-roof trick: kept)


def _skip_shader(sh):
    """Shaders that are not part of the walls. Additive (neon / LED) meshes are kept: they become glow parts."""
    if 'Additive' in sh:
        return False
    return any(k in sh for k in _NOT_BUILDING)


_REF = re.compile(rb' [0-9a-f]{32}')                               # a reference: length byte (32) + checksum


_BasePackage = cs2conv.Package


_LOCAL_CRPS = {}


def _prop_file(pid, name, own_path):
    """The .crp of a prop a building lists ('<package>.<name>_Data'): in the building's own Workshop folder, in the Workshop
    folder of that package id, or among the local assets. None when it is not a custom asset (a game prop) or not installed."""
    from library import crp_header
    own = os.path.abspath(own_path)
    folders = []
    d = os.path.dirname(own)
    if os.path.basename(d) == pid:
        folders.append(d)
    wd = os.path.join(SET['workshop_dir'], pid)
    if os.path.isdir(wd) and wd not in folders:
        folders.append(wd)
    for folder in folders:
        crps = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith('.crp')]
        for want in ('stem', 'main'):
            for c in crps:
                if os.path.abspath(c) == own:
                    continue
                if want == 'stem' and os.path.splitext(os.path.basename(c))[0] == name:
                    return c
                if want == 'main':
                    try:
                        if crp_header(c)[1] == name:
                            return c
                    except Exception:
                        pass
    if not _LOCAL_CRPS:
        _LOCAL_CRPS['done'] = {}
        root = local_assets_dir()
        for r, _, fs in os.walk(root) if os.path.isdir(root) else []:
            for fn in fs:
                if fn.lower().endswith('.crp'):
                    p = os.path.join(r, fn)
                    try:
                        _LOCAL_CRPS['done'].setdefault(crp_header(p), p)
                    except Exception:
                        pass
    p = _LOCAL_CRPS['done'].get((pid, name))
    return p if p and os.path.abspath(p) != own else None


_PKGS = []


_LIGHT_COLORS = ('orange', 'yellow', 'white', 'red', 'blue', 'green')
_LOW_WORDS = ('bollard', 'short', 'floor', 'path', 'garden', 'ground', 'step', 'stair')
_TALL_WORDS = ('street', 'lamp', 'pole', 'tall', 'long', 'post')
_VANILLA_LIGHT = ('wall light', 'light bollard', 'bollard light', 'floodlight', 'flood light', 'spotlight', 'spot light',
                  'street lamp', 'streetlamp', 'street light', 'garden light', 'path light', 'floor light', 'lantern',
                  'wall lamp', 'wall-light')


_FX_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cs1_light_effects.txt')


def light_effects():
    """CS1's own light effects, read from the game: {name: (type, r, g, b, intensity, range, spot angle, leak)}."""
    out = {}
    try:
        with open(_FX_FILE, encoding='utf-8') as f:
            for line in f:
                p = line.rstrip('\n').split('\t')
                if len(p) >= 9:
                    out[p[0]] = tuple(p[1:9])
    except OSError:
        pass
    return out


_PFX_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cs1_prop_effects.txt')
_PFX = None


def prop_effects_table():
    """CS1's own list of light effects per prop, read from the game: {prop name: [(effect, (x,y,z), (rx,ry,rz) Euler)]}."""
    global _PFX
    if _PFX is None:
        _PFX = {}
        try:
            with open(_PFX_FILE, encoding='utf-8') as f:
                for line in f:
                    p = line.rstrip('\n').split('\t')
                    if len(p) >= 4:
                        _PFX.setdefault(p[0], []).append((p[1], tuple(float(v) for v in p[2].split(',')), tuple(float(v) for v in p[3].split(','))))
        except (OSError, ValueError):
            pass
    return _PFX


_FWD_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cs1_effect_forward.txt')
_FWD = None


def effect_forward(name):
    """The way a CS1 light effect points inside its own frame (its prefab's local forward); straight ahead when not known."""
    global _FWD
    if _FWD is None:
        _FWD = {}
        try:
            with open(_FWD_FILE, encoding='utf-8') as f:
                for line in f:
                    p = line.rstrip('\n').split('\t')
                    if len(p) >= 4:
                        _FWD[p[0]] = tuple(float(v) for v in p[1:4])
        except (OSError, ValueError):
            pass
    return _FWD.get(name, (0.0, 0.0, 1.0))


def light_direction(vec, local=(0.0, 0.0, 1.0)):
    """The direction a CS1 prop light shines. The game builds the effect's frame with Quaternion.LookRotation(prop effect
    direction) and shines along the effect's own forward in that frame."""
    def cross(a, b):
        return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])

    def norm(v):
        n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2)
        return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-9 else None
    z = norm(vec)
    if z is None:
        return local
    x = norm(cross((0.0, 1.0, 0.0), z)) or (1.0, 0.0, 0.0)
    y = cross(z, x)
    return (x[0] * local[0] + y[0] * local[1] + z[0] * local[2],
            x[1] * local[0] + y[1] * local[1] + z[1] * local[2],
            x[2] * local[0] + y[2] * local[1] + z[2] * local[2])


def light_kind(name, height=None):
    """The CS1 effect that stands for a game light prop (the game does not say which effect a prop uses): by its name, the
    colour and whether it is a low floodlight, a tall floodlight, a street lamp or a small wall lamp."""
    n = name.lower()
    colour = next((c for c in ('orange', 'red', 'blue', 'green', 'pink', 'turquoise', 'white') if c in n), None)
    if any(w in n for w in _LOW_WORDS):
        return {'red': 'Flood Light Short Red', 'white': 'Flood Light Short White'}.get(colour, 'Flood Light Short Orange')
    if 'flood' in n or 'spot' in n:
        return {'orange': 'Flood Light Orange', 'red': 'Flood Light Red', 'blue': 'Flood Light Blue', 'green': 'Flood Light Green',
                'pink': 'Flood Light Pink', 'turquoise': 'Flood Light Turquoise'}.get(colour, 'Flood Light White')
    if any(w in n for w in _TALL_WORDS) or (height is not None and height >= 4.0):
        return 'Street Lamp'
    if 'wall' in n:
        return 'Takamon.Wall light 04'
    return 'Street Lamp Dim'


_EFFECT_CACHE = {}


def _prop_effects(path):
    """The light effects of a custom prop (.crp): [(effect name, (x, y, z) offset on the prop)].
    PropInfo.m_effects is stored as: int count, then per effect: string name, 3 floats position, 3 floats direction, bool."""
    if path in _EFFECT_CACHE:
        return _EFFECT_CACHE[path]
    out = []
    try:
        pk = _BasePackage(path)
        key = b'\tm_effects'
        for e in pk.entries:
            if e.type != cs1crp.T_OBJECT:
                continue
            blob = bytes(pk.data[e.offset:e.offset + e.size])
            i = blob.find(key)
            if i < 0:
                continue
            r = cs1crp.Reader(pk.data)
            r.p = e.offset + i + len(key)
            n = r.i32()
            if not 0 < n <= 32:
                continue
            for _ in range(n):
                nm = r.string(); pos = r.f32(3); dr = r.f32(3); r.u8()
                if nm and all(abs(c) < 100 for c in pos):
                    out.append((nm, tuple(pos), tuple(dr)))
            break
    except Exception:
        out = []
    _EFFECT_CACHE[path] = out
    return out


class SubMeshPackage(_BasePackage):
    def __init__(self, path):
        _BasePackage.__init__(self, path)
        self._crp_path = path
        _PKGS.append(self)

    def lights(self):
        """[(kind, x, y, z)] in the building's model space (CS1 metres): the light effects of its custom props (read from the
        prop files) and the game's own light props (by name: their effect lives in CS1's game data)."""
        out, seen = [], set()
        for prop, pos, ang, prob in self._props(every=True):
            if prob < 50 or len(out) >= 400:
                continue
            base = prop[:-5] if prop.endswith('_Data') else prop
            found = []
            tbl = prop_effects_table()
            if base in tbl or prop in tbl:
                found = list(tbl.get(base) or tbl[prop])
            elif '.' in base:
                pid, name = base.split('.', 1)
                try:
                    path = _prop_file(pid, name, self._crp_path)
                except Exception:
                    path = None
                if path:
                    found = [(nm, off, dr) for nm, off, dr in _prop_effects(path)]
            elif any(w in base.lower() for w in _VANILLA_LIGHT):
                found = [(light_kind(base), (0.0, 0.0, 0.0), (0.0, -1.0, 0.0))]
            a = math.radians(ang)
            c, s = math.cos(a), math.sin(a)
            for kind, off, dr in found:
                fx_, fy_, fz_ = light_direction(dr, effect_forward(kind))
                dx, dy, dz = fx_ * c - fz_ * s, fy_, fx_ * s + fz_ * c
                x = off[0] * c - off[2] * s + pos[0]
                z = off[0] * s + off[2] * c + pos[2]
                y = off[1] + pos[1]
                k = (kind, round(x, 2), round(y, 2), round(z, 2))
                if k not in seen:
                    seen.add(k)
                    out.append((kind, x, y, z, dx, dy, dz))
        return out

    def _props(self, every=False):
        """BuildingInfo.m_props of the main building: [(prop prefab name, (x, y, z), angle in degrees, probability)].
        Stored as: int count, then per prop: string prop, string tree, 3 floats position, float angle, int probability, bool fixedHeight."""
        out = []
        key = b'\x07m_props'
        try:
            main = [e for e in self.entries if e.type == cs1crp.T_OBJECT and e.name == self.main_name + '_Data'] or \
                   [e for e in self.entries if e.type == cs1crp.T_OBJECT]
            for e in main:
                blob = bytes(self.data[e.offset:e.offset + e.size])
                i = blob.find(key)
                if i < 0 or blob.find(b'm_subMeshes', i) < 0:
                    continue
                r = cs1crp.Reader(self.data)
                r.p = e.offset + i + len(key)
                n = r.i32()
                if not 0 < n <= 4000:
                    continue
                # the props belong to the building that holds them: when that is a sub-building the main one places (the first
                # entry of a package can be one), they sit where it sits, not at the main building's origin
                try:
                    opos, oang = {nm: (p_, a_) for nm, p_, a_ in _BasePackage.sub_building_placements(self)}.get(e.name, ((0.0, 0.0, 0.0), 0.0))
                except Exception:
                    opos, oang = (0.0, 0.0, 0.0), 0.0
                oc, os_ = math.cos(math.radians(oang)), math.sin(math.radians(oang))
                for _ in range(n):
                    prop = r.string(); r.string()
                    pos = r.f32(3); ang = r.f32()[0]; prob = r.i32(); r.u8()
                    if prop and all(abs(c) < 1e4 for c in pos) and abs(ang) < 1e4:
                        pos = (pos[0] * oc - pos[2] * os_ + opos[0], pos[1] + opos[1], pos[0] * os_ + pos[2] * oc + opos[2])
                        out.append((prop, tuple(pos), float(ang) + oang, prob))
                if not every:
                    break
        except Exception:
            pass
        return out

    def _prop_parts(self):
        """-> [(prop prefab name, Part, (x, y, z), angle)]: the custom props of the building (the foundation, windows, roof... that
        some assets are made of, each its own .crp), placed where CS1 puts them. Game props (not .crp files) are not found here."""
        found, seen = [], set()
        if not SET.get('include_props', True):
            return found
        for prop, pos, ang, prob in self._props():
            if prob < 50 or len(found) >= 64:
                continue
            base = prop[:-5] if prop.endswith('_Data') else prop
            if '.' not in base:
                continue
            pid, name = base.split('.', 1)
            key = (base, tuple(round(c, 2) for c in pos), round(ang, 1))
            if key in seen:
                continue
            seen.add(key)
            try:
                path = _prop_file(pid, name, self._crp_path)
                if not path:
                    continue
                pk = _BasePackage(path)
                b = next((x for x in pk.buildings() if x.main.mesh.tri_count > 0), None)
                if b is None or _skip_shader(b.main.material.shader):
                    continue
                found.append((base, b.main, pos, ang))
            except Exception:
                continue
        return found

    def _sub_meshes(self):
        """-> [(prefab name, Part, (x, y, z), angle)] for every sub-mesh the package's buildings reference."""
        if getattr(self, '_sm', None) is not None:
            return self._sm
        found, seen = [], set()
        try:
            base = {nm: (p, a) for nm, p, a in _BasePackage.sub_building_placements(self)}
            for e in self.entries:
                if e.type != cs1crp.T_OBJECT:
                    continue
                blob = bytes(self.data[e.offset:e.offset + e.size])
                i = blob.find(b'm_subMeshes')
                if i < 0:
                    continue
                j = blob.find(b'm_subBuildings', i)
                if j < 0:
                    continue            # not a building's data (the refs after m_subMeshes would be something else)
                seg = blob[i:j]
                owner_pos, owner_ang = base.get(e.name, ((0.0, 0.0, 0.0), 0.0))
                refs = list(_REF.finditer(seg))
                # the size of a record differs between CS1 versions (28 bytes, 24 in older assets): measured from the gap
                # between two references (or to the end of the list). The position and the angle are the last 16 bytes.
                if len(refs) >= 2:
                    rec = refs[1].start() - refs[0].end()
                else:
                    mk = seg.find(b'\x5eBuildingInfo+SubInfo[]', refs[0].end()) if refs else -1
                    rec = mk - refs[0].end() - 1 if mk > 0 else 28
                if rec not in (24, 28):
                    rec = 28
                for m in refs:
                    ent = self.by_checksum.get(seg[m.start() + 1:m.end()].decode())
                    if ent is None or not ent.objname:
                        continue
                    # a record after the reference: three ints (flags), then m_position (3 floats), then m_angle (degrees)
                    pos, sang = (0.0, 0.0, 0.0), 0.0
                    if len(seg) >= m.end() + rec:
                        pos = struct.unpack_from('<3f', seg, m.end() + rec - 16)
                        sang = struct.unpack_from('<f', seg, m.end() + rec - 4)[0]
                    if not all(abs(c) < 1e4 for c in pos):
                        pos = (0.0, 0.0, 0.0)
                    if not abs(sang) < 1e4:
                        sang = 0.0
                    key = (ent.objname, tuple(round(c, 3) for c in pos))
                    if key in seen:
                        continue
                    seen.add(key)
                    part = self._mesh_part(ent.objname)
                    if part is not None:
                        at = (owner_pos[0] + pos[0], owner_pos[1] + pos[1], owner_pos[2] + pos[2])
                        found.append((ent.objname, part, at, owner_ang + sang))
        except Exception:
            found = []
        if not hasattr(self, '_pp'):
            self._pp = self._prop_parts()
        found = found + [t for t in self._pp if (t[0], tuple(round(c, 3) for c in t[2])) not in seen]
        self._sm = found
        return found

    def _mesh_part(self, name):
        ents = self.entries
        start = None
        for idx, e in enumerate(ents):
            if e.cls == 'UnityEngine.Mesh' and e.value is not None and e.objname == name and e.value.tri_count > 0:
                start = idx
                break
        if start is None:
            # the prefab's own definition points at its mesh (an asset can store all its meshes first and all its prefabs after them,
            # so the nearest mesh before the prefab is then the wrong one, or too far away to be found)
            start = self._mesh_by_reference(name)
        if start is None:
            # the prefab can be named differently from its mesh: the mesh is the nearest one before the prefab's entry
            for idx, e in enumerate(ents):
                if e.objname == name and e.cls in ('UnityEngine.GameObject', 'BuildingInfoGen'):
                    for j in range(idx - 1, max(idx - 12, -1), -1):
                        if ents[j].cls == 'UnityEngine.Mesh':
                            if ents[j].value is not None and ents[j].value.tri_count > 0:
                                start = j
                            break
                    if start is not None:
                        break
        if start is None:
            return None
        e = ents[start]
        mat = None
        for f in ents[start + 1:]:
            if f.cls == 'UnityEngine.Mesh':
                break
            if f.cls == 'UnityEngine.Material' and f.value is not None:
                mat = f
                break
        if mat is None:
            # a material shared with another sub-mesh is stored only once, after the first mesh that uses it: follow
            # the references of the object that holds this mesh (it names the mesh and its material)
            mat = self._material_by_reference(e)
        if mat is None:
            return None
        f = mat
        if _skip_shader(f.value.shader):
            return None
        texs = {}
        for k in ('_MainTex', '_XYSMap', '_ACIMap', '_XYCAMap'):
            ck = f.value.tex(k)
            te = self.by_checksum.get(ck) if ck else None
            if te is not None and isinstance(te.value, cs1crp.Texture):
                texs[k] = te.value
        return cs1crp.Part(e.value, f.value, texs)

    def _mesh_by_reference(self, name):
        """Index of the mesh entry that the prefab `name` refers to, when its definition refers to exactly one mesh with triangles; else None."""
        try:
            ents = self.entries
            hit = set()
            for o in ents:
                if o.type != cs1crp.T_OBJECT or o.cls != 'UnityEngine.GameObject' or o.objname != name:
                    continue
                blob = bytes(self.data[o.offset:o.offset + o.size])
                for m in _REF.finditer(blob):
                    t = self.by_checksum.get(blob[m.start() + 1:m.end()].decode())
                    if t is not None and t.cls == 'UnityEngine.Mesh' and t.value is not None and t.value.tri_count > 0 and not (t.objname or '').endswith('_lod'):
                        hit.add(ents.index(t))        # a prefab refers to its mesh and to its far (_lod) mesh: the far one is not the part
            if len(hit) == 1:
                return hit.pop()
        except Exception:
            pass
        return None

    def _material_by_reference(self, mesh_entry):
        want = mesh_entry.checksum
        for o in self.entries:
            if o.type != cs1crp.T_OBJECT or o.cls != 'UnityEngine.GameObject':
                continue
            blob = bytes(self.data[o.offset:o.offset + o.size])
            refs = [blob[m.start() + 1:m.end()].decode() for m in _REF.finditer(blob)]
            if want not in refs:
                continue
            for r in refs:
                t = self.by_checksum.get(r)
                if t is not None and t.cls == 'UnityEngine.Material' and t.value is not None:
                    return t
        return None

    def buildings(self):
        out = list(_BasePackage.buildings(self))
        have = {b.info_name for b in out}
        done = set()
        for name, part, pos, ang in self._sub_meshes():
            if name in have or name in done:
                continue
            done.add(name)
            b = cs1crp.Building(name)
            b.main, b.kind, b.info_name = part, 'Building', name
            out.append(b)
        return out

    def sub_building_placements(self):
        return list(_BasePackage.sub_building_placements(self)) + [(n, p, a) for n, _, p, a in self._sub_meshes()]


cs2conv.Package = SubMeshPackage


# --- one mesh + one texture set per CS1 part (no shared atlas): CS1's repeating (tiling) textures keep their repeats
# and every part keeps its own resolution. CS1toCS2's atlas builder is replaced by one that only records the parts.
_PARTS = []


def _compact(v, n, uv, t):
    """The triangles t of one part -> its own vertex list (a vertex per distinct position + uv)."""
    t = np.asarray(t, np.int64)
    corners = t.reshape(-1)
    uvc = np.asarray(uv, np.float64)[corners]
    key = np.concatenate([corners[:, None].astype(np.float64), np.round(uvc, 6)], 1)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    nv = np.asarray(v, np.float64)[corners[first]]
    nn = None if n is None else np.asarray(n, np.float64)[corners[first]]
    return nv, nn, uvc[first], inv.reshape(-1, 3)


_SMOOTH_HIT = [False]       # set by the night-light step when a map is a smooth glow (see _night_lights)


def _colour_variations(mat):
    """The four colours CS1 picks from, one per placed copy (_ColorV0..3 of the material), when they really differ; else None."""
    try:
        vc = [mat.props.get('_ColorV%d' % i) for i in range(4)]
        if not all(isinstance(c, (tuple, list)) and len(c) >= 3 for c in vc):
            return None
        if max(abs(a[j] - b[j]) for a in vc for b in vc for j in range(3)) < 0.12:
            return None
        return [tuple(float(x) for x in c[:3]) for c in vc]
    except Exception:
        return None


def _record_parts(parts, solid=(), mode=None):
    kind = {'glass': 'glass', 'frames': 'cut'}.get(mode, 'main')
    meshes, first = [], None
    for p, v, n, t in parts:
        frame = cs2conv.frame_mask(p, p.mesh.tris)[1] if mode in ('glass', 'frames') else None
        vcol = _colour_variations(p.material) if mode in (None, 'solid') else None
        orig_c = p.material.props.get('_Color')
        if vcol:
            p.material.props['_Color'] = (1.0, 1.0, 1.0, 1.0)       # no colour baked: the mod tints the colour-mask area with one of the four CS1 colours
        _SMOOTH_HIT[0] = False
        try:
            texs, _ = cs2conv.convert_set(p, 64, 4096, mode='solid' if id(p) in solid else mode, frame=frame)
        finally:
            if vcol:
                p.material.props['_Color'] = orig_c
        _PARTS.append({'kind': kind, 'label': p.mesh.name, 'shader': str(getattr(p.material, 'shader', '')), 'uvanim': _uvanim(p.material), 'v': np.asarray(v), 'n': n, 'uv': p.mesh.uv, 't': t, 'texs': texs,
                       'vcolors': vcol, 'smooth': bool(_SMOOTH_HIT[0])})
        first = first or texs
        cv = np.asarray(v)[t].reshape(-1, 3)
        cn = (n[t] if n is not None else np.zeros_like(v)[t]).reshape(-1, 3)
        meshes.append((cv, cn, p.mesh.uv[t].reshape(-1, 2), np.arange(len(cv)).reshape(-1, 3)))
    V, N, U, T = cs2conv.merge(meshes)
    keep, T = cs2conv._weld(V, U, N, T)
    # placeholder pictures: CS1toCS2 saves them next to its output, which only this converter reads
    images = {k: Image.new(im.mode, (8, 8), (128, 128, 255, 255)[:len(im.getbands())]) for k, im in first.items()}
    return (V[keep], N[keep], U[keep], T), images, []


cs2conv.build_atlas = _record_parts


# ----------------------------------------------------------------------------- glass panes keep their own opacity
# CS1toCS2 reads every texel whose opacity differs from the part's dominant opacity by more than 0.15 as a solid frame and
# draws it fully opaque. A CS1 glass texture often holds several pane opacities (15 %, 35 %, 70 %, 90 %): the more opaque
# panes are still glass, not frames, so they came out as solid walls. Here only texels that are really solid (> 0.9) are
# frames; the in-between opacities stay in the glass layer, which groups them into up to three opacity tints.
def _frame_mask(part, tris):
    from textures import load
    aci = load(part.textures.get('_ACIMap'))
    if aci is None:
        return None, None
    a = 1.0 - np.asarray(aci.getchannel('R'), np.float32) / 255.0
    h, w = a.shape
    pts = cs2conv._tri_samples(part, tris, 24).reshape(-1, 2)
    vals = a[((1 - pts[:, 1]) * (h - 1)).astype(int), (pts[:, 0] * (w - 1)).astype(int)]
    hist, edges = np.histogram(vals, bins=20, range=(0, 1))
    glass_a = (edges[hist.argmax()] + edges[hist.argmax() + 1]) / 2
    if glass_a > 0.9:
        return a, a > 0.9
    diff = np.abs(a - glass_a) > 0.15
    return a, diff & ((a > 0.9) | (a < glass_a))      # more opaque than the panes: a frame only when truly solid


cs2conv._orig_frame_mask = cs2conv.frame_mask
cs2conv.frame_mask = _frame_mask


# ----------------------------------------------------------------------------- long texture strips keep their shape
# CS1toCS2 squares every texture (CS2 needs it). Citystate does not, and an 8192x256 strip squeezed into a square loses
# three quarters of its horizontal detail: narrow lawn or road tiles smear into their neighbours. Here a strip keeps its
# proportions: convert_set is re-compiled with separate width and height.
def _aspect_size(w, h, lo, hi):
    """The CS1 size, as it is (only rounded to a multiple of 4, which the GPU compression needs)."""
    return max(4, (int(w) + 3) // 4 * 4), max(4, (int(h) + 3) // 4 * 4)


def _patch_convert_set():
    import inspect
    src = inspect.getsource(cs2tex.convert_set)
    src = src.replace('s = pow2_size(w, h, size_lo, size_hi)', 'sw, sh = _aspect_size(w, h, size_lo, size_hi)\n    s = sw')
    src = re.sub(r'np\.(full|ones|zeros)\(\(s, s', lambda m: 'np.%s((sh, sw' % m.group(1), src)
    src = src.replace('(s, s)', '(sw, sh)')
    src = src.replace("{s}x{s}", "{sw}x{sh}")
    ns = dict(vars(cs2tex)); ns['_aspect_size'] = _aspect_size
    ns['NIGHT_EMISSIVE'] = True          # the lit windows of CS1's illumination map are carried over (night lights)
    _orig_nl = cs2tex.night_lights

    def _night_lights(b):
        # an illumination channel whose flat baseline is already (almost) full light is a surface that is lit everywhere (a glowing
        # crown, a lit band): CS1 shows all of it lit at night. The original reads that baseline as 'nothing lit'.
        if float(np.median(b)) >= 0.93:
            return np.clip((b - 0.55) / 0.4, 0.0, 1.0).astype(np.float32)
        # CS1's illumination values (the guide "Illumination Map Value Overview"): 0 none; 1-120 a constant glow growing with the
        # value, 120 = full (lit at night only); 192 neutral; 128-255 windows lit at random, more likely and brighter towards 128 / 255.
        glow = 120.0 / 255.0
        base = float(np.median(b))
        if 0.08 <= base < 0.5:
            # a dim baseline (shop textures at ~0.2): the channel is the light itself, picture-like (CS1 lights the diffuse by it), and black
            # is 'no light' (floors, slabs, unused space). The value is the strength: a dim store stays dim next to a bright one.
            if float(np.percentile(b, 99.9)) < 0.08:
                return np.zeros_like(b)
            return np.clip(b / glow, 0.0, 1.0).astype(np.float32)
        # a smooth glow over a whole surface (a lit tube, a lantern: the values spread over the range with no flat baseline, unlike a
        # window map where most pixels sit at one value): the channel is the light itself, so the whole surface glows by its value
        # and the pattern is not read as 'windows lit at random' (that showed as blotches)
        lit = b[b > 0.03]
        if lit.size > 2000 and float(np.percentile(b, 99.9)) > 0.5:
            med = float(np.median(lit))
            near = float(np.mean(np.abs(lit - med) < 0.04))
            p5, p95 = np.percentile(lit, [5, 95])
            if near < 0.35 and (p95 - p5) > 0.4:
                _SMOOTH_HIT[0] = True
                return np.where(b > 0.03, np.clip(b / 0.95, 0.0, 1.0), 0.0).astype(np.float32)
        light = _orig_nl(b).astype(np.float32)
        low = b <= 127.5 / 255.0
        if base < 0.08 and low.any():
            light = np.where(low, np.clip(b / glow, 0.0, 1.0), light).astype(np.float32)
        # Per pixel: the picture inside a window (rooms, blinds) lives in a narrow band near the top (230-255 on a 192 baseline): a
        # straight scale puts it all in the top half of the brightness range, where the game's night exposure turns it flat white.
        # The 'night contrast' setting is the power of the value (1 = straight, 2 = a square: 255 stays full light, 240 is about 0.6).
        c = float(SET.get('night_contrast', 2.0))
        high = ~low
        return np.where(high, np.power(np.clip(light, 0.0, 1.0), c), light).astype(np.float32)
    ns['night_lights'] = _night_lights
    exec(compile(src, 'convert_set_aspect', 'exec'), ns)
    cs2tex.convert_set = ns['convert_set']
    cs2conv.convert_set = ns['convert_set']


import textures as cs2tex          # noqa: E402


# ----------------------------------------------------------------------------- picture overrides (extract / replace a map of one asset)
# Textures\ ... overrides\<asset>\<map>_<id>.png replaces that map of that asset only (same pixel size: the UVs point into it);
# <map>_<id>_illum.png replaces only the illumination channel (the blue channel of the _ACIMap).
# <map>_<id>_spec.png replaces only the specular (reflection) of the _XYSMap: a grey picture, white = reflects. CS1 keeps it inverted in the
# blue channel of the _XYSMap (255 = matte, 0 = reflective), next to the normal in red and green, which stay as they are. The .crp is never changed.
_OVR = {'dir': None}
_ORIG_LOAD = cs2tex.load


def override_key(crp_path):
    p = os.path.abspath(crp_path)
    key = os.path.basename(os.path.dirname(p)) + '__' + os.path.splitext(os.path.basename(p))[0]
    return re.sub(r'[^\w .-]', '_', key)


def override_dir(crp_path):
    return os.path.join(HERE, 'overrides', override_key(crp_path))


def map_id(tex):
    return f"{tex.name or 'tex'}_{hashlib.md5(bytes(tex.data)).hexdigest()[:8]}"


def _load_with_overrides(tex):
    im = _ORIG_LOAD(tex)
    d = _OVR.get('dir')
    if tex is None or not d or im is None or not os.path.isdir(d):
        return im
    mid = map_id(tex)
    full, illum, spec = os.path.join(d, mid + '.png'), os.path.join(d, mid + '_illum.png'), os.path.join(d, mid + '_spec.png')
    if os.path.isfile(full):
        ov = Image.open(full).convert('RGBA')
        if ov.size == im.size:
            im = ov
    if os.path.isfile(illum) and tex.name == '_ACIMap':
        g = Image.open(illum).convert('L')
        if g.size == im.size:
            a = np.asarray(im).copy()
            a[..., 2] = np.asarray(g)
            im = Image.fromarray(a, 'RGBA')
    if os.path.isfile(spec) and tex.name == '_XYSMap':
        g = Image.open(spec).convert('L')
        if g.size == im.size:
            a = np.asarray(im.convert('RGBA')).copy()
            a[..., 2] = 255 - np.asarray(g)
            im = Image.fromarray(a, 'RGBA')
    return im


cs2tex.load = _load_with_overrides


def asset_maps(crp_path):
    """[(map id, name, (w, h), texture)] of the pictures of an asset that can be extracted or replaced."""
    pk = _BasePackage(crp_path)
    out = []
    for e in pk.entries:
        if e.type == 3:
            t = e.value
            if t is not None and t.name in ('_MainTex', '_XYSMap', '_ACIMap', '_XYCAMap'):
                im = _ORIG_LOAD(t)
                out.append((map_id(t), t.name, im.size, t))
    return out


def extract_map(tex, path, illum=False, spec=False):
    im = _ORIG_LOAD(tex)
    if spec:
        Image.fromarray(255 - np.asarray(im.convert('RGBA'))[..., 2], 'L').save(path)      # white = reflects
    elif illum:
        Image.fromarray(np.asarray(im)[..., 2], 'L').save(path)
    else:
        im.save(path)


def replace_map(crp_path, mid, size, src, illum=False, spec=False):
    """Copies the picture `src` in as the override of map `mid`. -> (True, message) or (False, why not)."""
    try:
        im = Image.open(src)
        im.load()
    except Exception as ex:
        return False, f'Not swapped: the file cannot be read ({ex}).'
    if im.size != tuple(size):
        return False, (f'Not swapped: the picture is {im.size[0]} x {im.size[1]} px but the original is {size[0]} x {size[1]} px. '
                       f'The building\'s model points into the picture by position, so the size must be exactly the same.')
    d = override_dir(crp_path)
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, mid + ('_spec.png' if spec else '_illum.png' if illum else '.png'))
    (im.convert('L') if (illum or spec) else im.convert('RGBA')).save(out)
    return True, 'Swapped: used for this asset from the next conversion on.'


def remove_override(crp_path, mid, illum=False, spec=False):
    p = os.path.join(override_dir(crp_path), mid + ('_spec.png' if spec else '_illum.png' if illum else '.png'))
    if os.path.isfile(p):
        os.remove(p)
        return True
    return False


def has_override(crp_path, mid, illum=False, spec=False):
    return os.path.isfile(os.path.join(override_dir(crp_path), mid + ('_spec.png' if spec else '_illum.png' if illum else '.png')))


try:
    _patch_convert_set()
except Exception as _ex:           # the squared textures are only a little blurrier
    print('texture shape patch skipped:', _ex)



# ----------------------------------------------------------------------------- the mod folder
def mods_dir():
    """The game's Mods folder (AppData\\LocalLow\\Andy Sztark\\Citystate Metropolis\\Mods)."""
    return os.path.join(SET['appdata_dir'], 'LocalLow', 'Andy Sztark', 'Citystate Metropolis', 'Mods')


def local_assets_dir():
    """CS1 assets made or downloaded outside the workshop (AppData\\Local\\Colossal Order\\Cities_Skylines\\Addons\\Assets)."""
    return os.path.join(SET['appdata_dir'], 'Local', 'Colossal Order', 'Cities_Skylines', 'Addons', 'Assets')


def findit_xml():
    """Find It 2's custom tags file of Cities: Skylines 1: the file picked in "Folders…", or the one in the AppData folder."""
    if SET.get('findit_xml'):
        return SET['findit_xml']
    return os.path.join(SET['appdata_dir'], 'Local', 'Colossal Order', 'Cities_Skylines', 'FindItCustomTags.xml')


_FINDIT = {}


def findit_tags(key):
    """The Find It 2 tags the player gave this CS1 asset ('<package>.<name>' key): a list of names; [] when it has none. The file
    holds one entry per asset, its value the tags separated by spaces."""
    if not key:
        return []
    path = findit_xml()
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return []
    if _FINDIT.get('stamp') != (path, stamp):
        import xml.etree.ElementTree as ET
        table = {}
        try:
            for e in ET.parse(path).getroot():
                k, v = e.get('key'), e.get('value')
                if k and v:
                    table.setdefault(k, []).extend(t for t in v.split() if t)
        except Exception:
            table = {}
        _FINDIT.clear()
        _FINDIT.update({'stamp': (path, stamp), 'table': table})
    out = []
    for t in _FINDIT['table'].get(key, []):
        if t not in out:
            out.append(t)
    return out


ZONED_FOLDER = 'CS1 Zoned'      # the folder of the CSMzoned mod (kept: buildings already converted live there)
ZONED_TITLE = 'CSMzoned'        # the name the player sees


def zoned():
    """The old CS1 Zoned way (a building only on a lot of the zoning tool) is retired: CS1 Zoned now places buildings as props
    (see testmode()), so nothing takes this branch any more."""
    return False


TEST_TITLE = 'Test'


def testmode():
    """'test': a prop exactly as in 'prop' mode (prop tool, road snap, flush terrain), from its own mod (Test.dll); the building's
    category (residential, commercial...) is written beside it for the experimental real-building behaviour."""
    return SET.get('import_as', 'zoned') in ('test', 'zoned')


def is_zoned_mod():
    return SET.get('import_as', 'zoned') == 'zoned'


def own_mod():
    """Zoned buildings written into a mod of the creator's own (to publish on the Workshop): only the buildings, drawn by CSMzoned."""
    return is_zoned_mod()          # always: every building is its own mod; the CSMzoned mod's folder never receives a converted building


_OWN_NAME = None          # New building: the mod gets the building's own name (one Workshop page per building)


def per_building():
    """True: one mod (one Workshop page) per building, named after it. False: every building goes into the one mod of the creator's own (own_mod_name)."""
    return not SET.get('one_folder', True)


def own_mod_title():
    return (_OWN_NAME or str(SET.get('own_mod_name') or '').strip()) or 'My CS1 Buildings'


def own_mod_folder_name():
    return re.sub(r'[\\/:*?"<>|]', '', own_mod_title()).strip(' .') or 'My CS1 Buildings'


def own_sources():
    """Source folders of every creator's own mod (one mod per building) in the Mods folder."""
    out = []
    try:
        for d in sorted(os.listdir(mods_dir())):
            if d in (ZONED_FOLDER, 'CS1 Buildings'):
                continue
            sp = os.path.join(mods_dir(), d, 'Source')
            if os.path.isdir(sp) and os.path.isdir(os.path.join(mods_dir(), d, 'CS1Textures')):
                out.append(sp)
    except OSError:
        pass
    return out


def item_mod_folder(item):
    """The mod folder that holds this item (own mods: the building's own mod), else the current output mod."""
    if own_mod():
        for sp in own_sources():
            if os.path.isdir(os.path.join(sp, item)):
                return os.path.dirname(sp)
    return mod_folder()


def mod_folder():
    if own_mod():
        return os.path.join(mods_dir(), own_mod_folder_name())
    return os.path.join(mods_dir(), ZONED_FOLDER if is_zoned_mod() else TEST_TITLE if testmode() else SET['mod_title'])


def ensure_mod(log=print):
    folder = mod_folder()
    os.makedirs(os.path.join(folder, 'Source'), exist_ok=True)
    os.makedirs(os.path.join(folder, 'CS1Textures'), exist_ok=True)
    manifest = os.path.join(folder, 'mod.json')
    if not os.path.isfile(manifest):
        with open(manifest, 'w', encoding='utf-8') as f:
            json.dump({'id': secrets.token_hex(16), 'title': own_mod_title() if own_mod() else ZONED_TITLE if is_zoned_mod() else TEST_TITLE if testmode() else SET['mod_title'],
                       'description': ('Cities: Skylines 1 buildings, converted with CS1toCSM. They are drawn and placed by the CSMzoned mod, a separate mod on the Workshop: '
                                       'subscribe to it as well, otherwise this building does not show in the game.')
                                      if own_mod() else
                                      ('Cities: Skylines 1 buildings, converted with CS1toCSM: residential, commercial, office and '
                                       'industrial buildings you place on a road from the CS1 buildings panel. They never change.')
                                      if is_zoned_mod() else ('Experimental: Cities: Skylines 1 buildings placed with the prop tool that also work as real buildings.'
                                                       if testmode() else 'Cities: Skylines 1 buildings, converted with CS1toCSM. Place them with the prop tool.'),
                       'author': '', 'version': '1.0', 'workshopId': '', 'visibility': 'private',
                       'dependencies': []},
                      f, indent=2)
        log(f'New mod: {folder}')
    if own_mod():
        if folder not in _TOUCHED:
            _TOUCHED.append(folder)
        return folder          # buildings only: the engine (CSMzoned.dll, its icon, vpig.txt) stays in the CSMzoned mod
    if is_zoned_mod():          # the title the player sees in the game's mod list
        try:
            with open(manifest, encoding='utf-8') as f:
                mj = json.load(f)
            if mj.get('title') != ZONED_TITLE:
                mj['title'] = ZONED_TITLE
                with open(manifest, 'w', encoding='utf-8') as f:
                    json.dump(mj, f, indent=2)
        except (OSError, ValueError):
            pass
    if testmode():
        # CS1 Zoned (DLL and toolbar icon from the CS1Zoned folder) or the Test mod (Test.dll from the Test folder), next to this program
        dll = 'CS1Zoned.dll' if is_zoned_mod() else 'Test.dll'
        sub = 'CS1Zoned' if is_zoned_mod() else 'Test'
        names = (dll, 'icon.png') if is_zoned_mod() else (dll,)
        for name in names:
            src = os.path.join(HERE, sub, name)
            target = os.path.join(folder, name)
            if os.path.isfile(src):
                if not os.path.isfile(target) or os.path.getmtime(target) < os.path.getmtime(src):
                    shutil.copy2(src, target)
            elif name.endswith('.dll'):
                log(f'{sub}\\{name} is missing next to this program: the buildings will not show up in the game.')
        flag = os.path.join(folder, 'vpig.txt')          # the building is drawn by the game's prop renderer (as in CS1 Buildings)
        if not os.path.isfile(flag):
            open(flag, 'w').close()
        return folder
    dll = os.path.join(HERE, 'CS1Buildings.dll')
    if os.path.isfile(dll):
        target = os.path.join(folder, 'CS1Buildings.dll')
        if not os.path.isfile(target) or os.path.getmtime(target) < os.path.getmtime(dll):
            shutil.copy2(dll, target)
    else:
        log('CS1Buildings.dll is missing next to this program: the buildings will show the prop atlas instead of their textures.')
    return folder


def item_name(name):
    """Citystate item names: letters, digits, spaces, '-' and '_'."""
    return re.sub(r'[^\w\- ]', '', name).strip() or 'Building'


def size_class(size):
    """Prop size 0-6 sets draw distance: buildings take the big classes."""
    m = float(max(size))
    return 6 if m >= 12 else 5 if m >= 6 else 4 if m >= 3 else 3


def _resize(im, top):
    """Keeps the CS1 size and proportions; only a side longer than `top` is scaled down (proportionally)."""
    w, h = im.size
    if max(w, h) <= top:
        return im
    k = top / float(max(w, h))
    return im.resize((max(4, int(w * k) // 4 * 4), max(4, int(h * k) // 4 * 4)), Image.LANCZOS)


def _uvanim(mat):
    """CS1 animated UV (the AnimUV shader, 'AnimUV Params'): the material's _UvAnimation = (x step, y step, frames, frames per second).
    The picture holds all frames; the mesh shows one, and the offset moves by one step per frame. -> 'x:y:frames:fps' or None."""
    try:
        if 'animuv' not in str(getattr(mat, 'shader', '')).lower():
            return None
        v = getattr(mat, 'props', {}).get('_UvAnimation')
        if v is None or len(v) < 4 or (abs(v[0]) + abs(v[1])) == 0 or v[2] < 2 or v[3] <= 0:
            return None
        return '%g:%g:%g:%g' % (v[0], v[1], v[2], v[3])
    except Exception:
        return None


def _glow_params(P):
    """CS1 additive light meshes are named 'AdditiveShader <on hour> <off hour> <fade> <intensity>' (the Additive Shader mod): the light
    shows between those hours. -> 'on:off:intensity' (defaults 18.5:6:1)."""
    import re as _re
    m = _re.search(r'AdditiveShader\s+([-\d.]+)\s+([-\d.]+)(?:\s+[-\d.]+\s+([-\d.]+))?', str(P.get('label', '')))
    if m:
        try:
            return '%g:%g:%g' % (float(m.group(1)), float(m.group(2)), float(m.group(3) or 1))
        except ValueError:
            pass
    return '18.5:6:1'


def _samples_hole(P, texs):
    """True when some triangle of the part is drawn with transparent (alpha < 128) texels of its diffuse. The old rule looked at the
    share of transparent texels in the whole atlas (> 3 %), so a handful of cut-out triangles in a big atlas stayed opaque."""
    try:
        if 'BaseColor' not in texs:
            return False
        al = np.asarray(texs['BaseColor'].convert('RGBA'))[..., 3]
        if (al < 128).sum() == 0:
            return False
        t = np.asarray(P['t'], np.int64)
        if not len(t):
            return False
        uv = np.asarray(P['uv'], np.float64)[t]                         # (tri, 3, 2)
        h, w = al.shape
        hit = np.zeros(len(t), bool)
        for bw in ((1 / 3, 1 / 3, 1 / 3), (0.6, 0.2, 0.2), (0.2, 0.6, 0.2), (0.2, 0.2, 0.6)):
            c = (uv * np.asarray(bw)[None, :, None]).sum(1) % 1.0
            a = al[((1.0 - c[:, 1]) * h).astype(int) % h, (c[:, 0] * w).astype(int) % w]
            hit |= a < 128
        return bool(hit.any())
    except Exception:
        return False


def finish_set(texs, kind, glow=False):
    """CS2 maps (BaseColor, Normal, MaskMap) of one part -> Citystate prop maps. Mask: R metallic, G ambient occlusion,
    B detail mask, A smoothness. The game treats a surface as window glass when its mask metallic is above 0.9 (clean,
    and mirrored by its city reflections), so the glossy texels CS1 marks as windows get metallic 1 and smoothness 1,
    and a neutral albedo. -> (albedo, normal or None, mask or None, cut-out?)"""
    glow_emit = None
    if glow:
        # CS1 additive light meshes (neon signs, logos: shader "Particles/Additive"): the picture is light itself, black = nothing.
        # By day the surface is a dull dark version of it, at night the whole picture glows (emissive map = the picture).
        bc = texs['BaseColor'].convert('RGBA')
        rgb = np.asarray(bc).astype(np.float32)
        glow_emit = Image.fromarray(np.clip(rgb[..., :3], 0, 255).astype(np.uint8), 'RGB')
        lit = rgb[..., :3].max(-1) >= 50.0                       # black = no light: those texels are cut away (invisible)
        rgb[..., 3] = np.where(lit, 255.0, 0.0)                   # the picture keeps its own CS1 colours by day, only the shape is cut out
        gl = np.asarray(glow_emit).copy()
        gl[~lit] = 0
        glow_emit = Image.fromarray(gl, 'RGB')
        texs = dict(texs)
        texs['BaseColor'] = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), 'RGBA')
    albedo = texs['BaseColor'].convert('RGBA')
    a = np.asarray(albedo).copy()
    cut = kind == 'cut' or glow or (a[..., 3] < 128).mean() > 0.03           # real holes (fences, lattice): alpha clip
    a[..., 3] = np.where(a[..., 3] >= 128, 255, 0) if cut else 255
    mask = None
    glossy_small = None
    if 'MaskMap' in texs:
        m = np.asarray(texs['MaskMap'].convert('RGBA')).copy()
        glossy_small = m[..., 3] >= 170
        m[..., 0] = np.where(glossy_small, 255, m[..., 0])
        m[..., 3] = np.where(glossy_small, 255, m[..., 3])
        m[..., 1] = 255          # no AO in CS1 maps: full light
        m[..., 2] = 0            # no detail map
        mask = Image.fromarray(m, 'RGBA')
    if glossy_small is not None and glossy_small.any():
        a = a.astype(np.float32)
        g = np.asarray(Image.fromarray((glossy_small * 255).astype(np.uint8)).resize(albedo.size, Image.NEAREST)) > 127
        luma = (a[..., 0] * 0.3 + a[..., 1] * 0.59 + a[..., 2] * 0.11)[..., None]
        grey = np.clip(luma * 0.5 + 110.0, 0, 255)           # metallic 1 tints the reflection by the albedo: keep it nearly neutral
        mix = 0.8 * grey + 0.2 * a[..., :3]
        a[..., :3] = np.where(g[..., None], mix, a[..., :3])
        a = np.clip(a, 0, 255).astype(np.uint8)
    normal = texs['Normal'].convert('RGB') if 'Normal' in texs else None
    try:
        lift = float(load_settings().get('lift', 1.45))
    except Exception:
        lift = 1.45
    if lift > 1.001:      # curve, not a multiplier: white stays white, dark tones (lawns, asphalt) come up
        a = np.asarray(a).copy()
        lut = np.clip(255.0 * (np.arange(256) / 255.0) ** (1.0 / lift) + 0.5, 0, 255).astype(np.uint8)
        a[..., :3] = lut[a[..., :3]]
    try:
        vib = float(load_settings().get('vibrance', 0.6))
    except Exception:
        vib = 0.6
    if vib > 0.001:       # vibrance: chroma grows around the brightest channel, more where the colour is muted (ratio ~1.5 at s=.15, ~1.3 at s=.5)
        f = np.asarray(a[..., :3]).astype(np.float32)
        mx = f.max(-1, keepdims=True)
        sat = (mx - f.min(-1, keepdims=True)) / np.maximum(mx, 1.0)
        gain = 1.0 + vib * (1.0 - sat)
        f = mx - (mx - f) * gain
        a = np.asarray(a).copy()
        a[..., :3] = np.clip(f + 0.5, 0, 255).astype(np.uint8)
    try:
        wmax = float(load_settings().get('white_max', 222))
    except Exception:
        wmax = 222.0
    knee = 180.0
    if wmax < 254.5:      # highlight roll-off: tones above the knee are compressed so pure white tops out at wmax; everything below is untouched
        f = np.asarray(a[..., :3]).astype(np.float32)
        mx = f.max(-1, keepdims=True)
        new = np.where(mx > knee, knee + (mx - knee) * (wmax - knee) / (255.0 - knee), mx)
        f = f * (new / np.maximum(mx, 1.0))
        a = np.asarray(a).copy()
        a[..., :3] = np.clip(f + 0.5, 0, 255).astype(np.uint8)
    # night: CS1's illumination map (lit windows, warm light on black). Kept only when something is really lit.
    emit = glow_emit
    if glow_emit is None and 'Emissive' in texs and kind != 'glass':
        e = texs['Emissive'].convert('RGB')
        if int(np.asarray(e).max()) >= 16:
            # coloured light (neon signs, logos): where the lit texel is bright, saturated paint in the diffuse map, the light takes
            # that colour (CS1 lights the diffuse colour); plain windows keep the warm white
            try:
                # the light map is often smaller than the diffuse: lit pictures (ads, shop interiors) would come out soft. Work at the
                # larger of the two sizes so the picture keeps the diffuse's sharpness (the window shapes just get a smooth edge).
                tw, th = max(e.size[0], albedo.size[0]), max(e.size[1], albedo.size[1])
                if e.size != (tw, th):
                    e = e.resize((tw, th), Image.BILINEAR)
                ea = np.asarray(e).astype(np.float32) / 255.0
                lv = ea.max(-1, keepdims=True)                              # light level (0..1), warm-white * level
                if (lv > 0.3).mean() > 0.5:
                    # lit everywhere (see _night_lights): CS1 lights the diffuse itself, so the light is the diffuse colour at full strength
                    dif = np.asarray(texs['BaseColor'].convert('RGB').resize(e.size, Image.BILINEAR)).astype(np.float32) / 255.0
                    mxs = dif.max(-1)
                    norm = max(float(np.percentile(mxs[lv[..., 0] > 0.3], 99)), 0.2)
                    out = lv * np.clip(np.power(np.clip(dif / norm, 0, 1), 0.8) * 1.05, 0, 1)      # the 99th percentile, not the 95th: bright floors keep their detail
                    emit = Image.fromarray(np.clip(out * 255 + 0.5, 0, 255).astype(np.uint8), 'RGB')
                    return Image.fromarray(a, 'RGBA'), normal, mask, cut, emit
                dif = np.asarray(texs['BaseColor'].convert('RGB').resize(e.size, Image.BILINEAR)).astype(np.float32) / 255.0
                mx = dif.max(-1, keepdims=True)
                sat = (mx - dif.min(-1, keepdims=True)) / np.maximum(mx, 1e-3)
                w = np.clip((sat - 0.15) / 0.25, 0, 1) * np.clip((mx - 0.3) / 0.2, 0, 1)      # any coloured paint, not only strongly saturated
                tint = dif / np.maximum(mx, 1e-3)
                out = ea * (1 - w) + lv * tint * w
                # a screen or poster (a picture lit all over): the light level is full and flat over the area while the diffuse is a
                # real picture there. CS1 shows that picture lit, so the light is the picture, not the warm white of a window.
                import cv2
                k = max(5, int(min(e.size) // 64) | 1)
                lv2 = lv[..., 0]
                m1 = cv2.blur(lv2, (k, k)); s1 = np.sqrt(np.maximum(cv2.blur(lv2 * lv2, (k, k)) - m1 * m1, 0))
                g = dif.mean(-1)
                m2 = cv2.blur(g, (k, k)); s2 = np.sqrt(np.maximum(cv2.blur(g * g, (k, k)) - m2 * m2, 0))
                pic = ((m1 > 0.55) & (s1 < 0.1) & (s2 > 0.08)).astype(np.float32)
                pic = cv2.blur(pic, (k, k))[..., None]
                out = out * (1 - pic) + lv * np.clip(dif * 1.25, 0, 1) * pic
                emit = Image.fromarray(np.clip(out * 255 + 0.5, 0, 255).astype(np.uint8), 'RGB')
            except Exception:
                emit = e
    return Image.fromarray(a, 'RGBA'), normal, mask, cut, emit


def glass_tint(texs):
    """Average pane colour and opacity of a transparent part (for the game's glass)."""
    tint = {'r': 0.55, 'g': 0.7, 'b': 0.8, 'a': 0.35}
    if 'BaseColor' in texs:
        px = np.asarray(texs['BaseColor'].convert('RGBA').resize((64, 64))).astype(np.float32) / 255.0
        w = px[..., 3:4] + 1e-4
        rgb = (px[..., :3] * w).sum((0, 1)) / w.sum()
        tint = {'r': round(float(rgb[0]), 3), 'g': round(float(rgb[1]), 3), 'b': round(float(rgb[2]), 3),
                'a': round(float(np.clip(px[..., 3].mean(), 0.15, 0.8)), 2)}
    return tint



def glass_clusters(P, texs, maxk=3):
    """A glass part -> [(tint, triangle indices)]: the CS1 texture sampled at every triangle (colour + opacity), grouped by
    opacity into up to maxk groups, so clear panes and frame-like areas get different tints. (The game's glass takes one
    flat colour per material, so this is as close to the texture as it gets.)"""
    t = np.asarray(P['t'], np.int64)
    base = glass_tint(texs)
    if 'BaseColor' not in texs or not len(t):
        return [(base, t)]
    px = np.asarray(texs['BaseColor'].convert('RGBA')).astype(np.float64) / 255.0
    h, w = px.shape[:2]
    # long fan triangles span many texture repeats: one centroid sample lands on a frame or a pane by chance (white
    # wedges across a canopy), so each triangle is sampled at many points and the samples averaged
    tuv = np.asarray(P['uv'], np.float64)[t]
    rng = np.random.RandomState(7)
    bw = rng.dirichlet((1, 1, 1), 24)                                # (24, 3) barycentric points
    pts = np.einsum('sk,tkc->tsc', bw, tuv) % 1.0                    # (tri, 24, 2)
    sm = px[((1.0 - pts[..., 1]) * h).astype(int) % h, (pts[..., 0] * w).astype(int) % w]
    smp = sm.mean(1)
    a = smp[:, 3]
    if len(t) < 6 or float(a.max() - a.min()) < 0.15:
        rgb = smp[:, :3].mean(0)
        return [({'r': round(float(rgb[0]), 3), 'g': round(float(rgb[1]), 3), 'b': round(float(rgb[2]), 3),
                  'a': round(float(a.mean()), 2)}, t)]
    # one tint when the panes hardly differ (the 10-90 % spread, so a few odd triangles do not force a split)
    if float(np.quantile(a, 0.9) - np.quantile(a, 0.1)) < 0.2:
        rgb = smp[:, :3].mean(0)
        return [({'r': round(float(rgb[0]), 3), 'g': round(float(rgb[1]), 3), 'b': round(float(rgb[2]), 3),
                  'a': round(float(a.mean()), 2)}, t)]
    # k-means on colour AND opacity: a CS1 glass texture is often a palette of swatches (navy, teal, grey, gold trim), each its
    # own colour and opacity; grouping on opacity alone averaged those colours into one flat tint per group
    maxk = max(maxk, 6)
    feat = np.concatenate([smp[:, :3], (a * 1.2)[:, None]], 1)
    cen = feat[np.argsort(a)[np.linspace(0, len(a) - 1, maxk).astype(int)]].copy()
    for _ in range(14):
        lab = ((feat[:, None, :] - cen[None, :, :]) ** 2).sum(2).argmin(1)
        cen = np.array([feat[lab == k].mean(0) if (lab == k).any() else cen[k] for k in range(maxk)])
    # groups that differ by less than a visible step become one: stretched fan triangles otherwise show as light streaks
    for _ in range(maxk):
        used = [k for k in range(maxk) if (lab == k).any()]
        merged = False
        for i, p in enumerate(used):
            for q in used[i + 1:]:
                if np.abs(cen[p] - cen[q]).max() < 0.15:
                    lab[lab == q] = p
                    cen[p] = feat[lab == p].mean(0)
                    merged = True
                    break
            if merged:
                break
        if not merged:
            break
    out = []
    for k in range(maxk):
        m = lab == k
        if not m.any():
            continue
        rgb = smp[m, :3].mean(0)
        out.append(({'r': round(float(rgb[0]), 3), 'g': round(float(rgb[1]), 3), 'b': round(float(rgb[2]), 3),
                     'a': round(float(a[m].mean()), 2)}, t[m]))
    return out


def footprint_points(v):
    """The vertices that stand on the ground. Some models carry a few stray points at the origin (a helper or a
    pivot marker) that make the bottom look like a single spot; those are skipped: the footprint is taken from the
    first height band that is at least 4 m wide and deep, plus the next 20 m, so a raised base still counts."""
    top = float(v[:, 1].max())
    for h in (0.5, 2, 5, 10, 20, 30, 40, 60, 80, 120, top + 1):
        band = v[v[:, 1] < h]
        if len(band) >= 3 and np.ptp(band[:, 0]) >= 4 and np.ptp(band[:, 2]) >= 4:
            return v[v[:, 1] < (h if h <= 0.5 else h + 20)]
    return v


def proxy_mesh(v, box=None):
    """The prop the game places: a thin slab on the building's footprint (the game takes the parts below 0.3 m as the
    footprint for placement, collision and the bulldozer). The visible building is a separate mesh the DLL attaches,
    because the game draws props itself from one shared atlas and ignores any other texture on them.
    box = (x0, x1, z0, z1): the footprint layer's extent (Footprint option), which is then what meets the road."""
    pts = footprint_points(v)
    inset = 0.3          # the invisible collision slab stays clear of the road
    if box is not None:
        bx0, bx1, bz0, bz1 = box
    else:
        bx0, bx1, bz0, bz1 = pts[:, 0].min(), pts[:, 0].max(), pts[:, 2].min(), pts[:, 2].max()
    x0, x1 = bx0 + inset, bx1 - inset
    z0, z1 = bz0 + inset, bz1 - inset
    if x1 <= x0 or z1 <= z0:
        x0, x1, z0, z1 = pts[:, 0].min(), pts[:, 0].max(), pts[:, 2].min(), pts[:, 2].max()
    h = 0.2
    pv = np.array([[x0, 0, z0], [x1, 0, z0], [x1, 0, z1], [x0, 0, z1],
                   [x0, h, z0], [x1, h, z0], [x1, h, z1], [x0, h, z1]], np.float64)
    pt = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                   [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]], np.int64)
    uv = np.full((8, 2), 0.5)
    return pv, pt, None, uv


GROUND_CELL = 1.0           # m: the ground map and the concrete are built on a 1 m grid (the game's terrain has a point per metre)
DIG_MIN, DIG_MAX = 0.1, -500.0   # the building's own ground level is 0: any floor lower than 0.1 m under it is dug, however deep


def top_heights(meshes, x0, z0, nx, nz, step):
    """Highest surface of the building over every sample point of a grid (-inf where there is none): a top-down raster."""
    top = np.full((nz, nx), -np.inf)
    for v, t in meshes:
        v = np.asarray(v, np.float64)
        t = np.asarray(t, np.int64).reshape(-1, 3)
        if not len(t):
            continue
        a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
        det = (b[:, 0] - a[:, 0]) * (c[:, 2] - a[:, 2]) - (c[:, 0] - a[:, 0]) * (b[:, 2] - a[:, 2])
        ok = np.abs(det) > 1e-9
        a, b, c, det = a[ok], b[ok], c[ok], det[ok]
        lo = np.minimum(np.minimum(a, b), c)
        hi = np.maximum(np.maximum(a, b), c)
        ix0 = np.floor((lo[:, 0] - x0) / step - 0.5).astype(int) + 1
        iz0 = np.floor((lo[:, 2] - z0) / step - 0.5).astype(int) + 1
        ix1 = np.floor((hi[:, 0] - x0) / step - 0.5).astype(int)
        iz1 = np.floor((hi[:, 2] - z0) / step - 0.5).astype(int)
        ix0, iz0 = np.maximum(ix0, 0), np.maximum(iz0, 0)
        ix1, iz1 = np.minimum(ix1, nx - 1), np.minimum(iz1, nz - 1)
        sx, sz = ix1 - ix0 + 1, iz1 - iz0 + 1
        keep = (sx > 0) & (sz > 0)
        small = keep & (sx <= 4) & (sz <= 4)
        large = np.flatnonzero(keep & ~small)

        def raster(idx, ox, oz):
            ix, iz = ix0[idx] + ox, iz0[idx] + oz
            inb = (ix <= ix1[idx]) & (iz <= iz1[idx])
            px, pz = x0 + (ix + 0.5) * step, z0 + (iz + 0.5) * step
            A, B, C, D = a[idx], b[idx], c[idx], det[idx]
            w1 = ((px - A[:, 0]) * (C[:, 2] - A[:, 2]) - (C[:, 0] - A[:, 0]) * (pz - A[:, 2])) / D
            w2 = ((B[:, 0] - A[:, 0]) * (pz - A[:, 2]) - (px - A[:, 0]) * (B[:, 2] - A[:, 2])) / D
            w0 = 1 - w1 - w2
            e = -1e-6
            ins = inb & (w0 >= e) & (w1 >= e) & (w2 >= e)
            y = w0 * A[:, 1] + w1 * B[:, 1] + w2 * C[:, 1]
            np.maximum.at(top, (iz[ins], ix[ins]), y[ins])

        sm = np.flatnonzero(small)
        for ox in range(4):
            for oz in range(4):
                raster(sm, ox, oz)
        for i in large:
            for oz in range(int(sz[i])):
                raster(np.full(int(sx[i]), i), np.arange(int(sx[i])), oz)
    return top


FINE = 2                    # the Footprint outline is read at 1/2 of a ground cell (50 cm), then smoothed


def _nb_count(m):
    pad = np.pad(m, 1, constant_values=False)
    h, w = m.shape
    return sum(pad[1 + dz:1 + dz + h, 1 + dx:1 + dx + w].astype(np.int8) for dz in (-1, 0, 1) for dx in (-1, 0, 1) if dz or dx)


def fine_cover(meshes, x0, z0, nx, nz, c, coarse):
    """What the building covers seen from above at 25 cm, so the footprint follows curves and diagonals of the model itself.
    Deep inside the coarse cover everything counts as covered (no pinholes); only the outline comes from the fine raster."""
    f = c / FINE
    top = top_heights(meshes, x0, z0, nx * FINE, nz * FINE, f)
    cov = np.isfinite(top)
    for _ in range(FINE):                                           # the same "small gaps are still the model" rule as the 1 m cover
        cov = cov | (_nb_count(cov) >= 6)
    up = np.kron(coarse, np.ones((FINE, FINE), bool))
    cn = _nb_count(coarse)
    inner = np.kron(coarse & (cn >= 8), np.ones((FINE, FINE), bool))
    near = np.kron(coarse | (cn > 0) | (_nb_count(coarse) > 0), np.ones((FINE, FINE), bool))
    return (inner | (cov & near)) & (up | cov)


SLIGHT_DIP = 0.6         # m: in a building without a real underground level, floors dipping less than this under the ground are not cut out
SHALLOW_DEPTH = 3.0      # m: floors no deeper than this (steps, a sunken forecourt) are not an underground level


def _front_line(pts, span=6.0):
    """The +Z front line of the model: the farthest z where the points within 30 cm of it reach at least `span` m across.
    A ramp tip, a rail or a post that sticks out alone is not the front."""
    z = pts[:, 2]
    for zz in np.unique(np.round(z, 1))[::-1]:
        sel = pts[z >= zz - 0.3]
        if np.ptp(sel[:, 0]) >= span:
            return float(zz)
    return float(z.max())


def ground_map(meshes, main_v):
    """Where the building has a floor at or below ground level with nothing above it (a sunken courtyard, a ramp, a
    lowered garden): the game levels the terrain under a placed prop to the prop's collision shape, so the mod gives the
    prop a collider following these floors and the terrain is dug down to them.
    -> dict(x0, z0, cell, g (nz, nx) terrain height per cell, floor (nz, nx) floor height or nan), or None."""
    pts = footprint_points(main_v)
    x0, x1, z0, z1 = pts[:, 0].min(), pts[:, 0].max(), pts[:, 2].min(), pts[:, 2].max()
    lot = _LOT if _LOT.get('paved') is not None and _LOT['paved'].any() else None
    if lot is not None:                                             # the paved lot reaches past the model (a cut corner, a yard)
        x0, x1 = min(x0, -lot['w'] * 4.0), max(x1, lot['w'] * 4.0)
        z0, z1 = min(z0, -lot['l'] * 4.0), max(z1, lot['l'] * 4.0)
    c = GROUND_CELL
    nx, nz = int(np.ceil((x1 - x0) / c)), int(np.ceil((z1 - z0) / c))
    if nx < 2 or nz < 2 or nx * nz > 90000:
        return None
    top = top_heights(meshes, x0, z0, nx * 2, nz * 2, c / 2)
    low = (top < DIG_MIN) & (top > DIG_MAX)                         # a sample that is a floor at or below ground level
    low4 = low.reshape(nz, 2, nx, 2).transpose(0, 2, 1, 3).reshape(nz, nx, 4)
    top4 = top.reshape(nz, 2, nx, 2).transpose(0, 2, 1, 3).reshape(nz, nx, 4)
    cnt = low4.sum(2)
    ssum = np.where(low4, top4, 0.0).sum(2)
    open_ = cnt >= 2                                                # most of the cell is open floor (rails and lamps don't count)
    floor = np.where(open_, ssum / np.maximum(cnt, 1), np.nan)
    # floors hidden under something (an overhanging road, a canopy, a podium): the top-down view only sees what is on top,
    # so the shallow floor-level surfaces are rasterised on their own
    lows = []
    lt = None
    for v_, t_ in meshes:
        v_ = np.asarray(v_, np.float64)
        t_ = np.asarray(t_, np.int64).reshape(-1, 3)
        if not len(t_):
            continue
        tv = v_[t_]
        nrm = np.cross(tv[:, 1] - tv[:, 0], tv[:, 2] - tv[:, 0])
        nl = np.linalg.norm(nrm, axis=1) + 1e-12
        ok = (np.abs(nrm[:, 1]) / nl > 0.3) & (tv[:, :, 1].max(1) < DIG_MIN + 0.05)
        if ok.any():
            lows.append((v_, t_[ok]))
    if lows:
        lt = top_heights(lows, x0, z0, nx * 2, nz * 2, c / 2)
        l4 = lt.reshape(nz, 2, nx, 2).transpose(0, 2, 1, 3).reshape(nz, nx, 4)
        lc = np.isfinite(l4).sum(2)
        lm = np.where(np.isfinite(l4), l4, 0.0).sum(2) / np.maximum(lc, 1)
        floor = np.where(np.isnan(floor) & (lc >= 2), lm, floor)
    for _ in range(2):                                              # a lone post or column in the middle of a floor is still floor
        pad = np.pad(floor, 1, constant_values=np.nan)
        nb = np.stack([pad[1 + dz:1 + dz + nz, 1 + dx:1 + dx + nx] for dz in (-1, 0, 1) for dx in (-1, 0, 1) if dz or dx])
        have = ~np.isnan(nb)
        fill = np.isnan(floor) & (have.sum(0) >= 6)
        mean = np.where(have, nb, 0.0).sum(0) / np.maximum(have.sum(0), 1)
        floor = np.where(fill, mean, floor)
    g = np.where(np.isnan(floor), 0.0, np.minimum(0.0, floor - 0.08))
    # where the model has anything at all (floor, wall, roof): the rest of the lot is left to the terrain and its grass
    cover = np.isfinite(top4).sum(2) >= 2
    for _ in range(2):                                              # small gaps inside the model are still the model
        pad = np.pad(cover, 1, constant_values=False)
        nbc = sum(pad[1 + dz:1 + dz + nz, 1 + dx:1 + dx + nx].astype(int) for dz in (-1, 0, 1) for dx in (-1, 0, 1) if dz or dx)
        cover = cover | (nbc >= 6)
    cover = cover | ~np.isnan(floor)
    model_cover = cover.copy()
    fine = None
    if SET.get('footprint') and not zoned():
        fine = fine_cover(meshes, x0, z0, nx, nz, c, model_cover)      # the outline from the mesh itself, not from 1 m cells
        try:                                                        # only vertical walls that reach the ground make the footprint: a roof or an overhang does not
            touch = np.zeros((nz * 2, nx * 2), bool)
            st = c / 2
            for v_, t_ in meshes:
                v_ = np.asarray(v_, np.float64); t_ = np.asarray(t_, np.int64).reshape(-1, 3)
                if not len(t_):
                    continue
                tv = v_[t_]
                nrm = np.cross(tv[:, 1] - tv[:, 0], tv[:, 2] - tv[:, 0])
                nl = np.linalg.norm(nrm, axis=1) + 1e-12
                wall = ((np.abs(nrm[:, 1]) / nl < 0.3) & (tv[:, :, 1].min(1) < 0.5) & (tv[:, :, 1].max(1) > 1.0)) | (tv[:, :, 1].min(1) < -0.3)     # also anything that goes under the ground (a stepped underside, a footing)
                for q in tv[wall]:
                    for a_, b_ in ((0, 1), (1, 2), (0, 2)):
                        pa, pb = q[a_][[0, 2]], q[b_][[0, 2]]
                        ln = float(np.hypot(*(pb - pa)))
                        if ln < 1e-6:
                            continue
                        k = np.linspace(0.0, 1.0, int(ln / (st * 0.5)) + 2)
                        px = pa[0] + (pb[0] - pa[0]) * k; pz = pa[1] + (pb[1] - pa[1]) * k
                        ix_ = np.floor((px - x0) / st).astype(int); iz_ = np.floor((pz - z0) / st).astype(int)
                        ok = (ix_ >= 0) & (ix_ < nx * 2) & (iz_ >= 0) & (iz_ < nz * 2)
                        touch[iz_[ok], ix_[ok]] = True
            flr = []                                                # original floors at ground level also belong to the footprint
            for v_, t_ in meshes:
                v_ = np.asarray(v_, np.float64); t_ = np.asarray(t_, np.int64).reshape(-1, 3)
                if not len(t_):
                    continue
                tv = v_[t_]
                nrm = np.cross(tv[:, 1] - tv[:, 0], tv[:, 2] - tv[:, 0])
                up = (nrm[:, 1] / (np.linalg.norm(nrm, axis=1) + 1e-12) > 0.5) & (tv[:, :, 1].max(1) < 0.4) & (tv[:, :, 1].min(1) > -0.5)
                if up.any():
                    flr.append((v_, t_[up]))
            if flr:
                touch |= np.isfinite(top_heights(flr, x0, z0, nx * 2, nz * 2, st))
            for _ in range(3):                                      # 1.5 m: wall thickness, gaps between ground parts
                touch = _max3(touch)
            if fine is not None and fine.shape == touch.shape and touch.any():
                fine = fine & touch
        except Exception:
            pass
    lot_open = np.zeros((nz, nx), bool)
    if lot is not None:                                             # lot cells CS1 paints (pavement/gravel): paved here too
        iz, ix = np.mgrid[0:nz, 0:nx]
        u = np.floor((x0 + (ix + 0.5) * c + lot['w'] * 4.0) / 8.0).astype(int)
        v = np.floor((z0 + (iz + 0.5) * c + lot['l'] * 4.0) / 8.0).astype(int)
        ok = (u >= 0) & (u < lot['w']) & (v >= 0) & (v < lot['l'])
        pv = np.zeros((nz, nx), bool)
        pv[ok] = lot['paved'][v[ok], u[ok]]
        cover = cover | pv
        lot_open = pv & ~model_cover & np.isnan(floor)     # painted lot cells with no building on them
    hid = np.zeros(top.shape, bool)                                 # floors lower than ground hidden under a canopy, an overhang, a roof
    if lt is not None:
        hid = np.isfinite(lt) & (lt < -0.03) & (lt > DIG_MAX)
    dug_fine = (low & (top < -0.03)) | hid                          # every 50 cm sample with a floor below the layer, seen from above or not
    solid_fine = np.isfinite(top) | (np.isfinite(lt) if lt is not None else False)   # samples where the model has any surface
    if fine is not None and fine.shape == dug_fine.shape:           # an underground floor is ground: it is always inside the footprint
        hid_deep = (np.isfinite(lt) & (lt < -SLIGHT_DIP) & (lt > DIG_MAX)) if lt is not None else hid
        deep_fine = (low & (top < -SLIGHT_DIP)) | hid_deep                # a floor that only dips slightly under the ground (a ramp's tip) never makes the footprint bigger
        fine = fine | _max3(_max3(deep_fine))
    return {'dug_fine': dug_fine, 'solid_fine': solid_fine, 'model_cover': model_cover, 'fine': fine, 'lot_open': lot_open, 'zfront': _front_line(pts), 'shallow': bool(-float(g.min()) < SHALLOW_DEPTH), 'x0': float(x0), 'z0': float(z0), 'cell': c, 'g': g, 'floor': floor, 'nx': nx, 'nz': nz, 'cover': cover}


def foundation_from_map(gm, only=None, top=0.10, uvmap=None):
    """The concrete under the building, only where the ground stays level (cells with a floor of the building's own
    are left out: the building's floor is the surface there). Top faces plus the sides facing an open cell.
    uvmap = (xa, zf, tile): the top faces get world-anchored uvs (Footprint's cell fallback)."""
    x0, z0, c = gm['x0'], gm['z0'], gm['cell']
    F = np.isnan(gm['floor']) & gm.get('cover', True)
    if only is not None:
        F = F & only
    nz, nx = F.shape
    bot = -5.0
    V, N = [], []

    def quad(p, nrm):
        p = np.array(p, np.float64)
        if np.dot(np.cross(p[1] - p[0], p[2] - p[0]), nrm) < 0:
            p = p[::-1]
        V.extend([p[0], p[1], p[2], p[0], p[2], p[3]])
        N.extend([nrm] * 6)

    for iz in range(nz):
        ix = 0
        while ix < nx:
            if not F[iz, ix]:
                ix += 1
                continue
            j = ix
            while j < nx and F[iz, j]:
                j += 1
            xa, xb, za, zb = x0 + ix * c, x0 + j * c, z0 + iz * c, z0 + (iz + 1) * c
            quad([[xa, top, za], [xb, top, za], [xb, top, zb], [xa, top, zb]], (0, 1, 0))
            ix = j
    for iz in range(nz):
        for ix in range(nx):
            if not F[iz, ix]:
                continue
            xa, xb, za, zb = x0 + ix * c, x0 + (ix + 1) * c, z0 + iz * c, z0 + (iz + 1) * c
            if ix == 0 or not F[iz, ix - 1]:
                quad([[xa, bot, za], [xa, top, za], [xa, top, zb], [xa, bot, zb]], (-1, 0, 0))
            if ix == nx - 1 or not F[iz, ix + 1]:
                quad([[xb, bot, za], [xb, top, za], [xb, top, zb], [xb, bot, zb]], (1, 0, 0))
            if iz == 0 or not F[iz - 1, ix]:
                quad([[xa, bot, za], [xa, top, za], [xb, top, za], [xb, bot, za]], (0, 0, -1))
            if iz == nz - 1 or not F[iz + 1, ix]:
                quad([[xa, bot, zb], [xa, top, zb], [xb, top, zb], [xb, bot, zb]], (0, 0, 1))
    if not V:
        return None
    v, n = np.array(V), np.array(N, np.float64)
    ax = np.abs(n)
    uv = np.where((ax[:, 1] > 0.5)[:, None], v[:, [0, 2]], np.where((ax[:, 0] > 0.5)[:, None], v[:, [2, 1]], v[:, [0, 1]])) / 8.0
    if uvmap is not None:
        uv = _foot_uv(v, n, uvmap)
    v = np.concatenate([v, v.reshape(-1, 3, 3)[:, ::-1].reshape(-1, 3)])        # drawn from both sides, as the block
    n = np.concatenate([n, n.reshape(-1, 3, 3)[:, ::-1].reshape(-1, 3)])
    uv = np.concatenate([uv, uv.reshape(-1, 3, 2)[:, ::-1].reshape(-1, 2)])
    return v, n, uv, np.arange(len(v)).reshape(-1, 3)


def write_ground(folder, item, gm, log):
    """<item>_ground.txt for the DLL (and ground.npz in Source, kept so nothing needs reconverting): 'G x0 z0 cell nx nz',
    then one line per row of cells with the terrain height in centimetres. Only written when some ground is really dug."""
    tex = os.path.join(folder, 'CS1Textures')
    out = os.path.join(tex, item + '_ground.txt')
    if os.path.isfile(out):
        os.remove(out)
    cover = gm['cover'] if gm is not None else None
    # zoned buildings always get it: the CSMzoned mod also reads where the ground floor is (no lot paving there)
    if gm is None or (not zoned() and float(gm['g'].min()) > -0.15 and bool(cover.all())):
        return False
    if not cover.any():
        return False
    gg = gm['g']
    if gm.get('lift'):                               # Footprint: dig one cell wider (only a little, never a hole: the floor and the ground
        wid = _min3(gg)                              # layer both have to cover it) and only inside the envelope, so no terrain is dug outside it
        rim = (gg >= -0.15) & (wid < -0.15) & gm['hull1']
        gg = np.where(rim, np.maximum(wid, -0.2), gg)
    g = np.round((gg + gm.get('lift', 0.0) * (gg < -0.15)) * 100).astype(int)       # dug floors rise with the building (Footprint)
    g = np.where(cover, g, 32000)                    # 32000: no collider here, the terrain stays as it is
    with open(out, 'w', encoding='utf-8', newline='\n') as f:
        env = gm['hull1'] if gm.get('lift') and gm.get('hull1') is not None else None
        f.write('\t'.join(['G', repr(gm['x0']), repr(gm['z0']), repr(gm['cell']), str(gm['nx']), str(gm['nz'])] + (['E'] if env is not None else [])) + '\n')
        for row in g:
            f.write(' '.join(str(int(x)) for x in row) + '\n')
        if env is not None:                          # the envelope (1 = inside): the terrain is only cut open where a whole hole cell lies inside it
            for row in env:
                f.write(''.join('1' if x else '0' for x in row) + '\n')
    dug = int((gm['g'] < -0.15).sum())
    log(f'  ground: {int((~cover).sum())} cells of the lot stay untouched terrain')
    log(f'  ground: {dug} cells of {GROUND_CELL:g} m are dug down to the building\'s own floors (down to {-gm["g"].min():.1f} m)')
    return True


FOUNDATION_SET = 'f00dd001'



def foundation_mesh(main_v):
    """A concrete block under the building (the footprint's bounding box, from 5 m below the ground to 0.10 m above it),
    drawn as one more part of the building. The game's own footprint slab is left exactly as it was (it decides placement
    and the bulldozer) and hides inside this block, so uneven terrain never shows through as grass/concrete patches."""
    pts = footprint_points(main_v)
    x0, x1, z0, z1 = pts[:, 0].min(), pts[:, 0].max(), pts[:, 2].min(), pts[:, 2].max()
    top, bot = 0.10, -5.0
    c = np.array([[x0, bot, z0], [x1, bot, z0], [x1, bot, z1], [x0, bot, z1],
                  [x0, top, z0], [x1, top, z0], [x1, top, z1], [x0, top, z1]], np.float64)
    tri = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                    [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]], np.int64)
    v = c[tri].reshape(-1, 3)
    nrm = np.cross(c[tri[:, 1]] - c[tri[:, 0]], c[tri[:, 2]] - c[tri[:, 0]])
    nrm /= np.linalg.norm(nrm, axis=1)[:, None]
    # outward normals from the geometry itself (the face's axis, pointing away from the block's centre), whatever the winding
    ctr = c.mean(0)
    fc = c[tri].mean(1) - ctr
    ax_ = np.argmax(np.abs(nrm), axis=1)
    n_face = np.zeros_like(nrm)
    n_face[np.arange(len(tri)), ax_] = np.sign(fc[np.arange(len(tri)), ax_])
    n = np.repeat(n_face, 3, axis=0)
    # planar uvs (metres / 8): a constant uv gives the mesh zero tangents, which the game's shader cannot normalise
    ax = np.abs(n)
    uv = np.where((ax[:, 1] > 0.5)[:, None], v[:, [0, 2]], np.where((ax[:, 0] > 0.5)[:, None], v[:, [2, 1]], v[:, [0, 1]])) / 8.0
    # drawn from both sides (second copy: reversed winding, opposite normals), so it shows whichever way the game culls
    v = np.concatenate([v, v.reshape(-1, 3, 3)[:, ::-1].reshape(-1, 3)])
    n = np.concatenate([n, n.reshape(-1, 3, 3)[:, ::-1].reshape(-1, 3)])      # same outward normals on both copies
    uv = np.concatenate([uv, uv.reshape(-1, 3, 2)[:, ::-1].reshape(-1, 2)])
    return v, n, uv, np.arange(len(v)).reshape(-1, 3)


def foundation_set():
    """Tileable paving: one tile = 8 m (the block's uvs are metres / 8), 4 x 4 slabs with fine joints, speckle and soft
    blotches. Built from periodic noise so it repeats without seams."""
    N = 512
    rng = np.random.RandomState(7)

    def noise(cut):                      # periodic noise: random phases, low-pass in the Fourier domain
        f = np.fft.fftfreq(N)[:, None] ** 2 + np.fft.fftfreq(N)[None, :] ** 2
        spec = np.fft.fft2(rng.randn(N, N)) * np.exp(-f / (cut * cut))
        r = np.real(np.fft.ifft2(spec))
        return (r - r.mean()) / (r.std() + 1e-9)

    big, mid, fine = noise(0.012), noise(0.05), noise(0.25)
    y, x = np.mgrid[0:N, 0:N]
    cell = N // 4
    dx = np.minimum(x % cell, cell - 1 - x % cell)
    dy = np.minimum(y % cell, cell - 1 - y % cell)
    d = np.minimum(dx, dy).astype(np.float64)
    joint = np.clip(1.0 - d / 1.6, 0, 1)                      # 1 on a joint line
    slab = rng.rand(4, 4) * 0.04                              # a slightly different shade per slab
    shade = slab[(y // cell) % 4, (x // cell) % 4]
    h = 0.5 + 0.05 * mid + 0.05 * fine - 0.3 * joint          # height field -> normal map
    base = 214 + 6 * big + 4 * mid + 6 * fine + 40 * shade - 30 * joint     # light pavement like the CS1/CSM sidewalks
    base = np.clip(base, 90, 245)
    albedo = np.stack([base + 3, base, base - 6, np.full_like(base, 255)], -1).clip(0, 255).astype(np.uint8)
    gx = np.roll(h, -1, 1) - np.roll(h, 1, 1)
    gy = np.roll(h, -1, 0) - np.roll(h, 1, 0)
    k = 6.0
    nx, ny, nz = -gx * k, -gy * k, np.ones_like(h)
    ln = np.sqrt(nx * nx + ny * ny + nz * nz)
    normal = np.stack([nx / ln, ny / ln, nz / ln], -1) * 0.5 + 0.5
    mask = np.stack([np.zeros_like(base), np.clip(255 - 90 * joint, 0, 255), np.zeros_like(base),
                     np.clip(40 + 6 * mid, 0, 255)], -1).astype(np.uint8)
    return (Image.fromarray(albedo, 'RGBA'), Image.fromarray((normal * 255).astype(np.uint8), 'RGB'),
            Image.fromarray(mask, 'RGBA'))


FOOTPRINT_SET = 'f00dd002'
FOOT_RING = 4                                 # metres of flat terrain around the Footprint envelope
FOOT_LIFT = 0.10           # m: the footprint layer's own ground stands this much above the terrain (the building's floors sit on it)
SIDEWALK_TILE = 2.6        # m: one square slab of the road's sidewalk (measured against the road in game); the texture holds 2 x 2 of them


def footprint_set():
    """The footprint layer's texture: the game's own road sidewalk (cut from Road_AtlasUltra.png, made by extract_sidewalk.py),
    smooth like the road, 2 x 2 slabs per tile. Without that file: the generated paving."""
    base = foundation_set()
    atlas = os.path.join(HERE, 'game_textures', 'Road_AtlasUltra.png')
    if not os.path.exists(atlas):
        return base
    try:
        N = 512
        slab = Image.open(atlas).convert('RGB').crop((532, 8, 1306, 1030)).resize((N, N), Image.LANCZOS)
        alb = Image.new('RGBA', (N * 2, N * 2), (255, 255, 255, 255))
        for i in range(2):
            for j in range(2):
                alb.paste(slab, (i * N, j * N))
        normal = np.zeros((N * 2, N * 2, 3), np.uint8); normal[..., 0] = 128; normal[..., 1] = 128; normal[..., 2] = 255
        mask = np.zeros((N * 2, N * 2, 4), np.uint8); mask[..., 1] = 235; mask[..., 3] = 40
        return alb, Image.fromarray(normal, 'RGB'), Image.fromarray(mask, 'RGBA')
    except Exception:
        return base


def _foot_uv(v, n, uvmap):
    """World-anchored uvs: one joint exactly on the front (road) edge, slabs of SIDEWALK_TILE, cut off on the other sides."""
    xa, zf = uvmap
    t = 2.0 * SIDEWALK_TILE
    ax = np.abs(n)
    uv = np.stack([(v[:, 0] - xa) / t, (zf - v[:, 2]) / t], 1)
    sx = ax[:, 0] > 0.5
    uv[sx] = np.stack([(zf - v[sx, 2]) / t, v[sx, 1] / t], 1)
    sz = ax[:, 2] > 0.5
    uv[sz] = np.stack([(v[sz, 0] - xa) / t, v[sz, 1] / t], 1)
    return uv


def _front_carry(M):
    """Every column filled from its frontmost covered cell to the frontmost row of the whole footprint (+z is the road side)."""
    front = int(np.flatnonzero(M.any(1)).max())
    P = M.copy()
    for ix in np.flatnonzero(M.any(0)):
        r = int(np.flatnonzero(M[:, ix]).max())
        P[r:front + 1, ix] = True
    return P


def footprint_mask(gm):
    """The footprint polygon on the ground grid: everything the building covers seen from above (02.png), carried to the
    front (the +z side is the road side: columns are filled from the building's front edge to the frontmost point) and
    with no holes. Dug cells are left to the building's own floors. -> (mask, dug) or None."""
    M = gm['model_cover'].copy()
    if not M.any():
        return None
    nz, nx = M.shape
    P = _front_carry(M)
    out = ~P                                    # enclosed holes: flood the outside from the grid's border
    seen = np.zeros_like(P)
    stack = [(z, x) for z in range(nz) for x in (0, nx - 1) if out[z, x]] + [(z, x) for x in range(nx) for z in (0, nz - 1) if out[z, x]]
    while stack:
        z, x = stack.pop()
        if seen[z, x] or not out[z, x]:
            continue
        seen[z, x] = True
        for dz, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            a, b = z + dz, x + dx
            if 0 <= a < nz and 0 <= b < nx and out[a, b] and not seen[a, b]:
                stack.append((a, b))
    P = P | (out & ~seen)
    dug = P & (gm['g'] < -0.15)
    return P, dug


def footprint_fine(gm):
    """The footprint at 25 cm: the model's own outline (fine raster), carried to the front (+z, the road) column by column,
    enclosed holes filled (from the 1 m map). -> (P fine, missing area fine, step) or None."""
    fp = footprint_mask(gm)
    fine = gm.get('fine')
    if fp is None or fine is None:
        return None
    Pc, dugc = fp
    F = FINE
    M = fine.copy()
    if not M.any():
        return None
    rows = np.flatnonzero(M.any(1))
    front = int(rows.max())
    P = M.copy()
    hh = M.shape[0]
    last = hh - 1 - np.argmax(M[::-1, :], axis=0)                  # the frontmost covered row of every column
    has = M.any(0)
    zi = np.arange(hh)[:, None]
    P |= has[None, :] & (zi >= last[None, :]) & (zi <= front)
    holes = np.kron(Pc & ~_front_carry(gm['model_cover']), np.ones((F, F), bool))
    P |= holes & ~P
    # the missing area: inside the footprint, where the building has nothing of its own. The building's cover is eroded by
    # one cell so the layer tucks 25 cm under its edge (no hairline gap), 3 cm below its floors.
    mine = M & (_nb_count(M) >= 8)
    return P, P & ~mine, gm['cell'] / F


def _trace_loops(mask):
    """Boundary loops of a cell mask on the lattice, the filled side always on the left (x right, z up): outer loops
    run counter-clockwise, holes clockwise. Where two cells only touch at a corner they stay separate loops."""
    nz, nx = mask.shape
    nxt = {}

    def add(a, b):
        nxt.setdefault(a, []).append(b)
    for iz, ix in zip(*np.nonzero(mask)):
        ix, iz = int(ix), int(iz)
        if ix == nx - 1 or not mask[iz, ix + 1]:
            add((ix + 1, iz), (ix + 1, iz + 1))
        if ix == 0 or not mask[iz, ix - 1]:
            add((ix, iz + 1), (ix, iz))
        if iz == nz - 1 or not mask[iz + 1, ix]:
            add((ix + 1, iz + 1), (ix, iz + 1))
        if iz == 0 or not mask[iz - 1, ix]:
            add((ix, iz), (ix + 1, iz))
    loops = []
    while nxt:
        a = next(iter(nxt))
        loop = [a]
        d_in = None
        cur = a
        while True:
            outs = nxt[cur]
            if len(outs) > 1 and d_in is not None:                  # take the rightmost turn
                outs.sort(key=lambda o: d_in[0] * (o[1] - cur[1]) - d_in[1] * (o[0] - cur[0]))
            b = outs.pop(0)
            if not outs:
                del nxt[cur]
            d_in = (b[0] - cur[0], b[1] - cur[1])
            cur = b
            if cur == a:
                break
            loop.append(cur)
            if cur not in nxt:
                break
        loops.append(loop)
    return loops


def _simplify(loop, tol):
    """A closed lattice loop -> only its corners, with 1 m staircases straightened into the diagonal they trace."""
    pts = [np.array(p, np.float64) for p in loop]
    n = len(pts)
    keep = []
    for i in range(n):                                              # drop collinear points
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
        if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) > 1e-9:
            keep.append(pts[i])
    pts = keep
    n = len(pts)
    if n < 4:
        return [tuple(p) for p in pts]

    def dp(i, j, out):                                              # Douglas-Peucker between pts[i] and pts[j] (j may wrap)
        a, b = pts[i % n], pts[j % n]
        d = b - a
        L = np.hypot(d[0], d[1]) + 1e-12
        best, bi = -1.0, None
        for k in range(i + 1, j):
            p = pts[k % n]
            e = abs(d[0] * (p[1] - a[1]) - d[1] * (p[0] - a[0])) / L
            if e > best:
                best, bi = e, k
        if best > tol:
            dp(i, bi, out)
            out.append(bi % n)
            dp(bi, j, out)
    far = int(np.argmax([np.hypot(*(p - pts[0])) for p in pts]))
    idx = [0]
    dp(0, far, idx)
    idx.append(far)
    dp(far, n, idx)
    return [tuple(pts[k % n]) for k in idx]


def _area(poly):
    return 0.5 * sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1] for i in range(len(poly)))


def _in_poly(p, poly):
    x, y = p
    ins = False
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        if (a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
            ins = not ins
    return ins


def _bridge(outer, hole):
    """Joins a clockwise hole into a counter-clockwise outer polygon with a two-way cut (Eberly)."""
    hm = max(range(len(hole)), key=lambda i: hole[i][0])
    M = hole[hm]
    best, bi = None, None
    n = len(outer)
    for i in range(n):
        a, b = outer[i], outer[(i + 1) % n]
        if (a[1] - M[1]) * (b[1] - M[1]) <= 0 and a[1] != b[1]:
            t = (M[1] - a[1]) / (b[1] - a[1])
            x = a[0] + t * (b[0] - a[0])
            if x >= M[0] - 1e-9 and (best is None or x < best):
                best, bi = x, i
    if bi is None:
        return None
    a, b = outer[bi], outer[(bi + 1) % n]
    pi = bi if a[0] > b[0] else (bi + 1) % n
    I = (best, M[1])
    P = outer[pi]
    inside = []
    for k in range(n):
        q = outer[k]
        if q == P or q == a or q == b:
            continue
        # reflex vertices inside the triangle M, I, P
        pr, nx_ = outer[k - 1], outer[(k + 1) % n]
        if (q[0] - pr[0]) * (nx_[1] - q[1]) - (q[1] - pr[1]) * (nx_[0] - q[0]) < 0:
            d1 = (I[0] - M[0]) * (q[1] - M[1]) - (I[1] - M[1]) * (q[0] - M[0])
            d2 = (P[0] - I[0]) * (q[1] - I[1]) - (P[1] - I[1]) * (q[0] - I[0])
            d3 = (M[0] - P[0]) * (q[1] - P[1]) - (M[1] - P[1]) * (q[0] - P[0])
            if (d1 >= 0 and d2 >= 0 and d3 >= 0) or (d1 <= 0 and d2 <= 0 and d3 <= 0):
                inside.append(k)
    if inside:
        def ang(k):
            q = outer[k]
            return abs(np.arctan2(q[1] - M[1], q[0] - M[0]))
        pi = min(inside, key=ang)
        P = outer[pi]
    h = hole[hm:] + hole[:hm]
    return outer[:pi + 1] + h + [h[0], P] + outer[pi + 1:]


def _ear_clip(poly):
    """Triangles (index triples into poly) of a counter-clockwise polygon that may repeat vertices (bridges)."""
    idx = list(range(len(poly)))
    tris = []
    guard = 0
    while len(idx) > 3 and guard < 100000:
        guard += 1
        n = len(idx)
        for k in range(n):
            ia, ib, ic = idx[k - 1], idx[k], idx[(k + 1) % n]
            a, b, c = poly[ia], poly[ib], poly[ic]
            cr = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            if cr <= 1e-12:
                continue
            ok = True
            for m in idx:
                if m in (ia, ib, ic):
                    continue
                p = poly[m]
                if p == a or p == b or p == c:
                    continue
                d1 = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
                d2 = (c[0] - b[0]) * (p[1] - b[1]) - (c[1] - b[1]) * (p[0] - b[0])
                d3 = (a[0] - c[0]) * (p[1] - c[1]) - (a[1] - c[1]) * (p[0] - c[0])
                if d1 >= -1e-12 and d2 >= -1e-12 and d3 >= -1e-12:
                    ok = False
                    break
            if ok:
                tris.append((ia, ib, ic))
                idx.pop(k)
                break
        else:
            return None
    if len(idx) == 3:
        tris.append(tuple(idx))
    return tris


def _smooth_loop(loop, passes=8, k=6, corner_deg=55.0):
    """The 25 cm staircase of a traced loop -> a smooth line: moving average along the loop, except at real corners
    (the direction turns by more than corner_deg within k points either side), which stay exactly where they are."""
    P = np.array(loop, np.float64)
    n = len(P)
    if n < 3 * k:
        return [tuple(p) for p in P]
    a = P - np.roll(P, k, axis=0)
    b = np.roll(P, -k, axis=0) - P
    ang = np.degrees(np.abs(np.arctan2(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0], (a * b).sum(1))))
    fixed = np.zeros(n, bool)
    for i in np.flatnonzero(ang > corner_deg):
        win = [(i + j) % n for j in range(-k, k + 1)]
        if ang[i] >= max(ang[w] for w in win):
            fixed[i] = True
            fixed[[(i + j) % n for j in (-1, 0, 1)]] = True
    for _ in range(passes):
        Q = 0.25 * np.roll(P, 1, axis=0) + 0.5 * P + 0.25 * np.roll(P, -1, axis=0)
        P = np.where(fixed[:, None], P, Q)
    return [tuple(p) for p in P]


def _quality(a, b, c):
    """Smallest angle of a triangle (radians)."""
    def ang(p, q, r):
        u, v = np.subtract(q, p), np.subtract(r, p)
        return np.arccos(np.clip(np.dot(u, v) / (np.hypot(*u) * np.hypot(*v) + 1e-18), -1, 1))
    return min(ang(a, b, c), ang(b, c, a), ang(c, a, b))


def _flip_improve(poly, tris, rounds=40):
    """Ear clipping makes long slivers. Flip diagonals shared by two triangles whenever that raises their smallest angle
    (Delaunay-like), until nothing improves. Bridge copies of a vertex are separate indices, so those edges never flip."""
    tris = [list(t) for t in tris]
    cr = lambda a, b, c: (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    for _ in range(rounds):
        edge = {}
        for ti, t in enumerate(tris):
            for j in range(3):
                edge[(t[j], t[(j + 1) % 3])] = ti
        changed = False
        done = set()
        for (u, v), t1 in list(edge.items()):
            t2 = edge.get((v, u))
            if t2 is None or t1 in done or t2 in done:
                continue
            p = next(x for x in tris[t1] if x not in (u, v))
            q = next(x for x in tris[t2] if x not in (u, v))
            U, V, Pp, Q = poly[u], poly[v], poly[p], poly[q]
            if cr(Pp, U, Q) <= 1e-9 or cr(Q, V, Pp) <= 1e-9:        # the quad is not strictly convex: no flip
                continue
            old = min(_quality(U, V, Pp), _quality(V, U, Q))
            new = min(_quality(Pp, U, Q), _quality(Q, V, Pp))
            if new > old + 1e-6:
                tris[t1] = [p, u, q]
                tris[t2] = [q, v, p]
                done.update((t1, t2))
                changed = True
        if not changed:
            break
    return [tuple(t) for t in tris]


def _tidy(poly, eps=0.04, merge=0.6):
    """Leftovers of the 25 cm raster at corners: corners closer than `merge` metres become one, points within `eps` of the
    line between their neighbours are dropped."""
    pts = [np.array(p, np.float64) for p in poly]
    SHORT = 1.8
    again = True
    while again and len(pts) > 4:                                   # a cluster of short edges between two long ones is a rounded corner: put it back
        again = False
        n = len(pts)
        ln = [np.hypot(*(pts[(i + 1) % n] - pts[i])) for i in range(n)]
        for i in range(n):                                          # edge i runs pts[i] -> pts[i+1]
            if ln[i] < SHORT:
                continue
            j = (i + 1) % n
            run = []
            while ln[j] < SHORT and len(run) < n - 2:
                run.append(j)
                j = (j + 1) % n
            if not run or ln[j] < SHORT:
                continue
            a, b = pts[i], pts[(i + 1) % n]                         # long edge in: a -> b
            c, d = pts[(run[-1] + 1) % n], pts[(run[-1] + 2) % n]   # long edge out: c -> d
            r, t = b - a, d - c
            den = r[0] * t[1] - r[1] * t[0]
            if abs(den) < 1e-6 * np.hypot(*r) * np.hypot(*t):
                continue
            u = ((c[0] - a[0]) * t[1] - (c[1] - a[1]) * t[0]) / den
            X = a + u * r
            if np.hypot(*(X - pts[(i + 1) % n])) > 2.0 or np.hypot(*(X - c)) > 2.0:
                continue
            cluster = [(i + 1) % n] + [(r + 1) % n for r in run]
            pts[cluster[0]] = X
            gone = set(cluster[1:])
            pts = [q for k, q in enumerate(pts) if k not in gone]
            again = True
            break
    changed = True
    while changed and len(pts) > 3:
        changed = False
        for i in range(len(pts)):
            j = (i + 1) % len(pts)
            if np.hypot(*(pts[i] - pts[j])) < merge:
                pts[i] = 0.5 * (pts[i] + pts[j])
                del pts[j]
                changed = True
                break
        if changed:
            continue
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            d = c - a
            L = np.hypot(*d)
            if L > 1e-9 and abs(d[0] * (b[1] - a[1]) - d[1] * (b[0] - a[0])) / L < eps:
                del pts[i]
                changed = True
                break
    return [tuple(p) for p in pts]


def _loops_of(mask, x0, z0, cc, tol=0.25, min_area=0.5):
    """Smooth, simplified loops (metres) of a fine mask; specks smaller than min_area m2 are dropped."""
    out = []
    for lp in _trace_loops(mask):
        lp = _smooth_loop(lp, passes=max(2, int(2.0 / cc)), k=max(3, int(1.5 / cc)))
        poly = _tidy([(x0 + p[0] * cc, z0 + p[1] * cc) for p in _simplify(lp, tol / cc)])
        if len(poly) >= 3 and abs(_area(poly)) >= min_area:
            out.append(poly)
    return out


def _triangulate(loops):
    """Triangles ((x, z) x 3) filling the outer loops minus their holes, or None if anything does not add up."""
    outers = [p for p in loops if _area(p) > 0]
    holes = [p for p in loops if _area(p) < 0]
    comp = [[] for _ in outers]
    for h in holes:                                                 # a hole belongs to the smallest outline around it
        best = None
        for i, o in enumerate(outers):
            if _in_poly(h[0], o) and (best is None or _area(o) < _area(outers[best])):
                best = i
        if best is not None:
            comp[best].append(h)
    out, total, got = [], 0.0, 0.0
    for o, mine in zip(outers, comp):
        keys = (lambda h: -max(p[0] for p in h), lambda h: min(p[0] for p in h), lambda h: -max(p[1] for p in h),
                lambda h: min(p[1] for p in h), lambda h: _area(h), lambda h: -_area(h))
        tris = merged = None
        for key in keys:                                            # the bridges between holes can cross: another order often does not
            order = sorted(mine, key=key)
            merged = list(o)
            for h in order:
                merged = _bridge(merged, list(h))
                if merged is None:
                    break
            if merged is None:
                continue
            tris = _ear_clip(merged)
            if tris is not None:
                break
        if tris is None:
            return None
        tris = _flip_improve(merged, tris)
        total += _area(o) + sum(_area(h) for h in mine)
        for a, b, c in tris:
            t = (merged[a], merged[b], merged[c])
            got += abs(_area(list(t)))
            out.append(t)
    if total > 0 and abs(got - total) / total > 0.01:
        return None
    return out


def _run_tris(mask, x0, z0, cc):
    """Last resort: one quad per run of cells of a fine (25 cm) mask."""
    out = []
    for iz in range(mask.shape[0]):
        row = mask[iz]
        d = np.diff(np.concatenate([[0], row.astype(np.int8), [0]]))
        for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
            xa, xb, za, zb = x0 + a * cc, x0 + b * cc, z0 + iz * cc, z0 + (iz + 1) * cc
            out.append(((xa, za), (xb, za), (xb, zb)))
            out.append(((xa, za), (xb, zb), (xa, zb)))
    return out


def _hull(points):
    """Convex hull (counter-clockwise) of (x, z) points: Andrew's monotone chain."""
    pts = sorted(set((round(float(x), 4), round(float(z), 4)) for x, z in points))
    if len(pts) < 3:
        return pts

    def half(seq):
        h = []
        for p in seq:
            while len(h) >= 2 and (h[-1][0] - h[-2][0]) * (p[1] - h[-2][1]) - (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0]) <= 0:
                h.pop()
            h.append(p)
        return h
    lo, up = half(pts), half(pts[::-1])
    return lo[:-1] + up[:-1]


def _offset_convex(poly, d):
    """Every edge of a convex counter-clockwise polygon moved outward by d metres (neighbouring edges re-intersected)."""
    n = len(poly)
    lines = []
    for i in range(n):
        a, b = np.array(poly[i], float), np.array(poly[(i + 1) % n], float)
        e = b - a
        L = np.hypot(*e)
        if L < 1e-9:
            continue
        nrm = np.array([e[1], -e[0]]) / L                           # outward for a counter-clockwise polygon
        lines.append((a + nrm * d, e / L))
    out = []
    for i in range(len(lines)):
        p, r = lines[i - 1]
        q, t = lines[i]
        den = r[0] * t[1] - r[1] * t[0]
        if abs(den) < 1e-9:
            out.append(tuple(q))
            continue
        u = ((q[0] - p[0]) * t[1] - (q[1] - p[1]) * t[0]) / den
        out.append(tuple(p + u * r))
    return out


def _line_x(p, r, q, t):
    """Crossing of the lines p + u r and q + w t, or None when they run parallel."""
    den = r[0] * t[1] - r[1] * t[0]
    if abs(den) < 1e-9 * np.hypot(*r) * np.hypot(*t):
        return None
    u = ((q[0] - p[0]) * t[1] - (q[1] - p[1]) * t[0]) / den
    return p + u * r


def _envelope_lines(h, dense, min_len=6.0, near=0.5, step=0.25):
    """The hull as straight lines through the farthest points, corners where neighbouring lines cross: edges that run on
    (almost) one line become a single line, and a long hull edge that the outline does not really follow (it only bridges two
    far points, cutting a corner of the footprint off) is dropped, its two neighbours then cross in a sharp corner.
    Short edges (the chords of a curve) stay as they are. h: convex counter-clockwise polygon; dense: outline points (n, 2)."""
    L = []                                                          # lines (point, unit direction), counter-clockwise
    n = len(h)
    for i in range(n):
        a, b = np.array(h[i], float), np.array(h[(i + 1) % n], float)
        e = b - a
        ln = np.hypot(*e)
        if ln > 1e-9:
            L.append([a, e / ln])

    def corners(lines):
        m = len(lines)
        out = []
        for i in range(m):
            X = _line_x(lines[i - 1][0], lines[i - 1][1], lines[i][0], lines[i][1])
            out.append(X if X is not None else lines[i][0])
        return out

    def turn(d1, d2):
        return np.degrees(np.arctan2(d1[0] * d2[1] - d1[1] * d2[0], d1[0] * d2[0] + d1[1] * d2[1]))

    changed = True
    while changed and len(L) > 3:
        changed = False
        C = corners(L)
        m = len(L)
        for i in range(m):                                          # 1. neighbours that run on one line: merge, the line touching the farthest point
            j = (i + 1) % m
            if abs(turn(L[i][1], L[j][1])) < 8.0 and m > 3:
                pa = C[i]
                pb = C[(j + 1) % m]
                d = pb - pa
                if np.hypot(*d) < 1e-9:
                    continue
                d = d / np.hypot(*d)
                nrm = np.array([d[1], -d[0]])
                dev = float(np.dot(C[j] - pa, nrm))                 # how far the corner between the two sits off the joined line
                long_ = np.hypot(*(C[j] - C[i])) >= 12.0 and np.hypot(*(C[(j + 1) % m] - C[j])) >= 12.0
                if abs(dev) > (1.5 if (long_ and abs(turn(L[i][1], L[j][1])) < 5.0) else 0.12):    # two long walls that nearly line up are one line; a curve's chords stay
                    continue
                far = max(float(np.dot(C[k] - pa, nrm)) for k in (i, j, (j + 1) % m))
                L[i] = [pa + nrm * max(far, 0.0), d]
                del L[j]
                changed = True
                break
        if changed:
            continue
        for i in range(m):                                          # 2. long edges the outline does not follow
            a, b = C[i], C[(i + 1) % m]
            ln = float(np.hypot(*(b - a)))
            if ln < 2.5 or len(dense) == 0:
                continue
            lp_, ln_ = np.hypot(*(C[i] - C[i - 1])), np.hypot(*(C[(i + 2) % m] - C[(i + 1) % m]))
            bevel = lp_ >= 2.5 * ln and ln_ >= 2.5 * ln and min(lp_, ln_) >= 10.0     # one straight cut between two long walls, however long: the walls cross at the corner
            if bevel:                                               # ... real walls: the outline runs along them (the chords of a curve are not walls)
                for p0, p1 in ((C[i - 1], C[i]), (C[(i + 1) % m], C[(i + 2) % m])):
                    le = float(np.hypot(*(p1 - p0)))
                    ee = (p1 - p0) / le
                    rr = dense - p0
                    tt = rr @ ee
                    dd = np.abs(rr[:, 0] * ee[1] - rr[:, 1] * ee[0])
                    if float(((tt > -near) & (tt < le + near) & (dd < near)).sum()) * step < 0.8 * le:
                        bevel = False
            if ln < min_len and not bevel:
                continue
            e = (b - a) / ln
            rel = dense - a
            t = rel @ e
            dist = np.abs(rel[:, 0] * e[1] - rel[:, 1] * e[0])
            sup = float(((t > -near) & (t < ln + near) & (dist < near)).sum()) * step
            if not bevel and sup >= max(0.4 * ln, 8.0):
                continue
            P, N = L[i - 1], L[(i + 1) % m]
            if abs(turn(P[1], L[i][1]) + turn(L[i][1], N[1])) > 150.0 or turn(P[1], N[1]) < 5.0:
                continue
            X = _line_x(P[0], P[1], N[0], N[1])
            if X is None or max(np.hypot(*(X - a)), np.hypot(*(X - b))) > 1.0 * ln + 2.0:
                continue
            if len(dense) and (X < dense.min(0) - 4.0).any() or (X > dense.max(0) + 4.0).any():     # a corner never reaches past the model's own extent
                continue
            del L[i]
            changed = True
            break
    return [tuple(p) for p in corners(L)]


def _longest_run(t, gap=1.0):
    """Length of the longest continuous run in the sorted-able values t (a break is a gap of more than `gap`)."""
    if len(t) == 0:
        return 0.0
    t = np.sort(t)
    cuts = np.nonzero(np.diff(t) > gap)[0]
    return float(max(t[hi] - t[lo] for lo, hi in zip(np.r_[0, cuts + 1], np.r_[cuts, len(t) - 1])))


def _first_line(D, n, span, depth):
    """Along direction n: the first line (from the outermost point inwards, up to `depth` m) with a continuous run of at least
    `span` m of outline beyond it -> (how flat the outline lies on it, outermost value, the line, how far the line is behind
    the outermost point) or None."""
    q = D @ n
    t = D @ np.array([-n[1], n[0]])
    qm = float(q.max())
    for L in np.arange(qm, qm - depth - 1e-9, -0.05):
        if _longest_run(t[q >= L]) >= span:
            return _longest_run(t[np.abs(q - L) <= 0.15]), qm, L, qm - L
    return None


def _drop_slivers(pts, dense, span=6.0, band=0.3, depth=1.0, min_edge=8.0, min_cut=0.3):
    """A thin strip that sticks out past a long outer edge (a ramp's tip, a rail, a step) is not the building's edge. Along
    the direction the edge really runs (where its outline lies flattest), when what sticks out past the first line that has a
    continuous run of at least `span` m of outline beyond it is less than `depth` m deep (and over `min_cut`), it is ignored. A real protrusion (deeper, or wider) stays.
    pts: list of (x, z); dense: list of arrays (n, 2) -> the same two, minus the slivers."""
    P = np.array(pts, float).reshape(-1, 2)
    D = np.concatenate(dense) if dense else np.zeros((0, 2))
    if len(P) < 3 or len(D) < 3:
        return pts, dense
    for _ in range(8):
        h = _hull([tuple(p) for p in P])
        if len(h) < 3:
            break
        H = np.array(h, float)
        cen = H.mean(0)
        cut = None
        for i in range(len(H)):
            a, b = H[i], H[(i + 1) % len(H)]
            e = b - a
            ln = float(np.hypot(*e))
            if ln < min_edge:
                continue
            n0 = np.array([e[1], -e[0]]) / ln
            if float((a + b) / 2 @ n0 - cen @ n0) < 0:
                n0 = -n0
            rel = D - a
            tt = rel @ (e / ln)
            dd = np.abs(rel @ n0)
            if _longest_run(tt[(dd < 0.6) & (tt > -0.5) & (tt < ln + 0.5)]) < min_edge:
                continue                                            # the outline does not run along this edge: it only bridges two far points
            best = None
            for ang in np.radians(np.arange(-4.0, 4.01, 0.5)):      # the direction the outline of this edge lies flattest
                ca, sa = np.cos(ang), np.sin(ang)
                n = np.array([n0[0] * ca - n0[1] * sa, n0[0] * sa + n0[1] * ca])
                got = _first_line(D, n, span, depth)
                if got is not None and (best is None or got[0] > best[0]):
                    best = (got[0], got[1], n)
            if best is None:
                continue
            n = best[2]
            for _r in range(2):                                     # straighten on the run itself
                got = _first_line(D, n, span, depth)
                if got is None:
                    break
                flat, qm, L = got[0], got[1], got[2]
                R = D[np.abs(D @ n - L) <= 0.15]
                t_ = R @ np.array([-n[1], n[0]])
                keep = np.zeros(len(R), bool)
                order = np.argsort(t_)
                ts = t_[order]
                cuts_ = np.nonzero(np.diff(ts) > 1.0)[0]
                lo_hi = [(lo, hi) for lo, hi in zip(np.r_[0, cuts_ + 1], np.r_[cuts_, len(ts) - 1])]
                lo, hi = max(lo_hi, key=lambda r_: ts[r_[1]] - ts[r_[0]])
                R = R[order[lo:hi + 1]]
                if len(R) < 8:
                    break
                dirv = np.linalg.svd(R - R.mean(0), full_matrices=False)[2][0]
                n2 = np.array([dirv[1], -dirv[0]])
                n = n2 if float(n2 @ n) > 0 else -n2
            got = _first_line(D, n, span, depth)
            if got is None:
                continue
            best = (got[0], got[1], n, got[2], got[3])
            if best is not None and best[4] >= min_cut:
                n_, m_ = best[2], best[3] + 0.06
                gone = D[(D @ n_) > m_]
                if len(gone) and _longest_run(gone @ np.array([-n_[1], n_[0]])) < span:   # only thin strips go; a wing or a corner stays
                    cut = (n_, m_)
                    break
        if cut is None:
            break
        n, m = cut
        keepP, keepD = (P @ n) <= m + 0.04, (D @ n) <= m
        if keepP.sum() < 3 or keepD.sum() < 3:
            break
        P, D = P[keepP], D[keepD]
    return [tuple(p) for p in P], [D]


def footprint_hull(gm):
    """The shape of the footprint: straight lines through the points of the model that are farthest out, corners where the
    lines cross (a curve stays a few chords), everything inside is ground, notches between wings included.
    -> polygon (metres) or None."""
    fine = gm.get('fine')
    if fine is None:
        fine = np.kron(gm['model_cover'], np.ones((FINE, FINE), bool))
    if not fine.any():
        return None
    cc = gm['cell'] / FINE
    pts = []
    dense = []
    for lp in _trace_loops(fine):
        sm = _smooth_loop(lp, passes=max(2, int(2.0 / cc)), k=max(3, int(1.5 / cc)))
        if abs(_area(sm)) * cc * cc < 2.0:                          # a speck (a lamp, a post) is not the building
            continue
        q = np.array([(gm['x0'] + p[0] * cc, gm['z0'] + p[1] * cc) for p in sm], float)
        pts += [tuple(p) for p in q]
        for k in range(len(q)):                                     # the outline, a point every 25 cm
            a, b = q[k], q[(k + 1) % len(q)]
            nn = max(1, int(np.hypot(*(b - a)) / 0.25))
            dense.append(a + (b - a) * (np.arange(nn) / nn)[:, None])
    def outline(pts, dense):
        h = _hull(pts)
        if len(h) < 3:
            return None
        h = _simplify(h, 0.15)
        h = _tidy(h, eps=0.04, merge=0.6)
        if len(h) < 3:
            return None
        h = _envelope_lines(h, np.concatenate(dense) if dense else np.zeros((0, 2)))
        if len(h) < 3:
            return None
        return _offset_convex(h, 0.25)                              # a hair outside, so nothing of the model pokes past it

    res = outline(pts, dense)
    if dense and res is not None:
        try:
            p2, d2 = _drop_slivers(pts, dense)
            if len(p2) != len(pts):
                r2 = outline(p2, d2)
                if r2 is not None and len(r2) >= len(res):         # a cut that costs the footprint a corner was not a sliver
                    res = r2
        except Exception:
            pass
    return res


def _in_convex(poly, x0, z0, step, nz, nx):
    """Grid (nz, nx) of the sample points that lie inside a convex counter-clockwise polygon."""
    xs = x0 + (np.arange(nx) + 0.5) * step
    zs = z0 + (np.arange(nz) + 0.5) * step
    X, Z = np.meshgrid(xs, zs)
    ok = np.ones((nz, nx), bool)
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        ok &= (b[0] - a[0]) * (Z - a[1]) - (b[1] - a[1]) * (X - a[0]) >= -1e-9
    return ok


def _snap(loop, hull, vtol=0.9, etol=0.75):
    """Loop vertices that sit on the hull's outline (within a raster cell) go exactly onto it."""
    out = []
    H = [np.array(p, float) for p in hull]
    for p in loop:
        q = np.array(p, float)
        dv = [np.hypot(*(q - h)) for h in H]
        i = int(np.argmin(dv))
        if dv[i] < vtol:
            q = H[i]
        else:
            best, bq = etol, None
            for j in range(len(H)):
                a, b = H[j], H[(j + 1) % len(H)]
                e = b - a
                t = np.clip(np.dot(q - a, e) / (np.dot(e, e) + 1e-12), 0.0, 1.0)
                pr = a + t * e
                d = np.hypot(*(q - pr))
                if d < best:
                    best, bq = d, pr
            if bq is not None:
                q = bq
        if not out or np.hypot(*(q - out[-1])) > 1e-6:
            out.append(q)
    if len(out) > 1 and np.hypot(*(out[0] - out[-1])) < 1e-6:
        out.pop()
    return [tuple(q) for q in out]


def _up_bilinear(m, F):
    """A coarse boolean mask -> F times finer float mask, bilinear (so 1 m steps turn into straight diagonals)."""
    d = m.astype(np.float64)
    nz, nx = d.shape
    pad = np.pad(d, 1, mode='edge')
    ys = (np.arange(nz * F) + 0.5) / F - 0.5
    xs = (np.arange(nx * F) + 0.5) / F - 0.5
    y0 = np.floor(ys).astype(int)
    x0 = np.floor(xs).astype(int)
    fy = (ys - y0)[:, None]
    fx = (xs - x0)[None, :]
    a = pad[y0[:, None] + 1, x0[None, :] + 1]
    b = pad[y0[:, None] + 1, x0[None, :] + 2]
    c = pad[y0[:, None] + 2, x0[None, :] + 1]
    e = pad[y0[:, None] + 2, x0[None, :] + 2]
    return a * (1 - fx) * (1 - fy) + b * fx * (1 - fy) + c * (1 - fx) * fy + e * fx * fy


def _min3(a):
    """3 x 3 minimum filter."""
    pad = np.pad(a, 1, mode='edge')
    h, w = a.shape
    return np.min(np.stack([pad[1 + dz:1 + dz + h, 1 + dx:1 + dx + w] for dz in (-1, 0, 1) for dx in (-1, 0, 1)]), axis=0)


def _max3(a):
    """3 x 3 maximum filter of a boolean mask."""
    pad = np.pad(a, 1, mode='edge')
    h, w = a.shape
    return np.any(np.stack([pad[1 + dz:1 + dz + h, 1 + dx:1 + dx + w] for dz in (-1, 0, 1) for dx in (-1, 0, 1)]), axis=0)


def close_dug(g, rad=2):
    """Terrain heights of a sunken area, completed: gaps of up to 2 * rad m inside it (between stair flights, behind posts,
    narrow strips) are sunken too, at the depth of their neighbours, so no terrain is left standing inside an underground level."""
    dug = g < -0.15
    if not dug.any():
        return g
    d = np.where(dug, g, 0.0)
    for _ in range(rad):
        d = _min3(d)
    grown = d < -0.15
    inner = grown.copy()
    for _ in range(rad):
        pad = np.pad(inner, 1, constant_values=False)
        h, w = inner.shape
        inner = np.all(np.stack([pad[1 + dz:1 + dz + h, 1 + dx:1 + dx + w] for dz in (-1, 0, 1) for dx in (-1, 0, 1)]), axis=0)
    return np.where(dug, g, np.where(inner, d, g))


def _front_to_road(hull, zf, reach=0.3):
    """The edge on the building's front (+Z, the side that snaps to the road) runs out to the model's front line plus the snap gap, so the
    layer meets the road edge without a strip of grass. The neighbouring edges are extended (or cut) along their own lines."""
    if zf is None or len(hull) < 3:
        return hull
    H = [np.array(p, float) for p in hull]
    m = len(H)
    best, bi = None, None
    for i in range(m):
        a, b = H[i], H[(i + 1) % m]
        ln = float(np.hypot(*(b - a)))
        if ln < 6.0 or abs(b[1] - a[1]) > 0.35 * ln:                 # long and (nearly) straight across: a front that slants up to about 19 degrees is made straight too
            continue
        zm = 0.5 * (a[1] + b[1])
        if zm < zf - 6.0:
            continue
        if best is None or zm > best:
            best, bi = zm, i
    if bi is None:
        return hull
    zt = zf + reach
    out = [h.copy() for h in H]
    for vi, ni in ((bi, (bi - 1) % m), ((bi + 1) % m, (bi + 2) % m)):
        v, w = H[vi], H[ni]                                          # the neighbouring edge runs from v to w
        d = w - v
        if abs(d[1]) < 1e-6:
            out[vi] = np.array([v[0], zt])
        else:
            t = (zt - v[1]) / d[1]
            if t > 1.0 or t < -0.5:
                return hull
            out[vi] = v + d * t
    return [tuple(float(x) for x in p) for p in out]


def _runs(t, gap):
    """Lengths of the runs of sorted positions t where neighbours are at most `gap` apart."""
    if len(t) == 0:
        return []
    t = np.sort(t)
    cuts = np.nonzero(np.diff(t) > gap)[0]
    starts = np.r_[0, cuts + 1]
    ends = np.r_[cuts, len(t) - 1]
    return [float(t[e] - t[b_]) for b_, e in zip(starts, ends)]


def _support_lines(hull, pts, span=8.0, tol=0.3, rng_seed=3):
    """Every edge of the envelope is the outermost straight line that the ground really follows over at least `span` m, within 5 degrees of
    the hull's own edge. Whatever sticks out beyond that line over a shorter stretch (a ramp tip, a rail end, a lone step) is not the edge.
    The corners are the crossings of the neighbouring lines."""
    m = len(hull)
    if m < 3 or len(pts) < 20:
        return hull
    H = [np.array(q, float) for q in hull]
    rs = np.random.RandomState(rng_seed)
    lines = []
    for i in range(m):
        a, b = H[i], H[(i + 1) % m]
        d = b - a
        ln = float(np.hypot(*d))
        if ln < 1e-6:
            return hull
        u0 = d / ln
        n0 = np.array([u0[1], -u0[0]])
        off0 = (pts - a) @ n0
        near = pts[(off0 > -4.0) & (off0 < 0.6)]                    # the ground along this edge, up to 4 m inside it
        keep = (a, u0)
        if len(near) >= 20:
            idx = rs.choice(len(near), min(len(near), 220), replace=False)
            C = near[idx]
            best = None
            for p1 in range(len(C)):
                dv = C - C[p1]
                dl = np.hypot(dv[:, 0], dv[:, 1])
                ok = np.nonzero(dl > span * 0.5)[0]
                for p2 in ok[::3]:
                    u = dv[p2] / dl[p2]
                    if abs(u @ u0) < 0.9962:                         # within 5 degrees of the hull edge
                        continue
                    if u @ u0 < 0:
                        u = -u
                    n = np.array([u[1], -u[0]])
                    o = (near - C[p1]) @ n
                    al = (near - C[p1]) @ u
                    inl = np.abs(o) <= tol
                    if inl.sum() < 4:
                        continue
                    if max(_runs(al[inl], 1.0), default=0.0) < span:
                        continue
                    out = o > tol
                    if out.any() and max(_runs(al[out], 1.0), default=0.0) >= 6.0:
                        continue                                       # something long stands out beyond this line: not the edge
                    off_here = float(((C[p1] - a) @ n0))
                    score = (round(off_here, 1), int(inl.sum()))
                    if best is None or score > best[0]:
                        best = (score, C[p1].copy(), u.copy())
            if best is not None:
                n = np.array([best[2][1], -best[2][0]])
                p_, u_ = best[1] + n * 0.5, best[2]                # 25 cm cell centre + 25 cm margin
                mid = 0.5 * (a + b)
                n_ = np.array([u_[1], -u_[0]])
                ends = [float((e - p_) @ n_) for e in (a, b)]        # the hull's end points seen from the new line (positive: outside it)
                if min(ends) > -0.05 and float(((mid - p_) @ n_)) > 0.3:   # the new line only ever cuts something off, and really does
                    keep = (p_, u_)
        lines.append(keep)
    out = []
    for i in range(m):
        p1, u1 = lines[(i - 1) % m]
        p2, u2 = lines[i]
        den = u1[0] * u2[1] - u1[1] * u2[0]
        if abs(den) < 1e-6:
            return hull
        t = ((p2[0] - p1[0]) * u2[1] - (p2[1] - p1[1]) * u2[0]) / den
        out.append(tuple(float(x) for x in (p1 + u1 * t)))
    return out


def footprint_layer(gm, log):
    """Our own ground for the building (Footprint option): the footprint is the envelope drawn through the farthest points of
    the model (straight lines, notches included), with side planes down to -5 m along it so uneven terrain never shows a gap,
    and a flat ground over all of it in the road sidewalk's texture (anchored to the front edge), cut out only over the
    underground levels. -> (mesh, box (x0, x1, z0, z1), mask of the 1 m cells it stands on) or None."""
    hull = footprint_hull(gm)
    if hull is None:
        return None
    try:
        fn = gm.get('fine')
        if fn is not None and fn.any():
            edge = fn & ~(_max3(~fn))                               # boundary cells of the ground footprint
            iz, ix = np.nonzero(edge)
            cst = gm['cell'] / FINE
            P_ = np.stack([gm['x0'] + (ix + 0.5) * cst, gm['z0'] + (iz + 0.5) * cst], 1)
            pass                                                    # (_support_lines stays available, not used)
    except Exception:
        pass
    hull = _front_to_road(hull, gm.get('zfront'))
    x0, z0 = gm['x0'], gm['z0']
    cc = gm['cell'] / FINE
    nz_, nx_ = gm['model_cover'].shape
    ytop = FOOT_LIFT - 0.03                       # 3 cm under the building's floors (they are lifted by FOOT_LIFT)
    bot = -5.0
    hx = [p[0] for p in hull]
    hz = [p[1] for p in hull]
    box = (min(hx), max(hx), min(hz), max(hz))
    uvmap = (box[0], box[3])
    Pf = _in_convex(hull, x0, z0, cc, nz_ * FINE, nx_ * FINE)
    P = Pf.reshape(nz_, FINE, nx_, FINE).mean((1, 3)) >= 0.5         # the 1 m cells the terrain is levelled on
    if gm.get('dug_fine') is not None and gm['dug_fine'].shape == Pf.shape and gm.get('shallow'):
        # No real underground level (only steps and sunken forecourts): the layer reaches 50 cm further into the cut-out all round, so no
        # sliver of terrain or void can show between the steps, the walls and the layer's edge. The original model stays on top.
        df = gm['dug_fine']
        deep = _up_bilinear(gm['g'] < -SLIGHT_DIP, FINE) >= 0.5     # a floor that sinks only slightly under the ground is the creator's slip: it stays ground
        if deep.shape == df.shape:
            df = df & deep
        df = ~_max3(~df)
        try:                                                        # a few stray cells under the ground are not a level of their own: ignored
            from scipy import ndimage as _ndi
            lab, n = _ndi.label(df)
            if n:
                sz = _ndi.sum(df, lab, range(1, n + 1))
                df = np.isin(lab, [i + 1 for i, v in enumerate(sz) if v >= 6.0 * FINE * FINE])
        except Exception:
            pass
        dug = df & Pf
    elif gm.get('dug_fine') is not None and gm['dug_fine'].shape == Pf.shape:
        df = gm['dug_fine']                                         # underground floors as the model has them, at 50 cm (stair edges included)
        for _ in range(2):                                          # gaps of up to 1 m inside them (a post, a rail) are not ground
            df = _max3(df)
        for _ in range(2):
            df = ~_max3(~df)
        sf = gm.get('solid_fine')
        if sf is not None and sf.shape == df.shape:                 # the outline is simplified: keep a 50 cm margin, but only over what the model covers
            df = df | (_max3(df) & sf)
        dug = df & Pf
    else:
        dug = (_up_bilinear(gm['g'] < -0.15, FINE) >= 0.6) & Pf      # underground levels: no ground over them
    _rim = ~_max3(_max3(~np.pad(Pf, 2, constant_values=False)))[2:-2, 2:-2]     # padded: an envelope that reaches the grid edge keeps its rim too
    dug = dug & _rim                                  # the layer always keeps a rim (1 m) along the envelope: no cut-out reaches the outer edge
    how = 'straight edges'
    if dug.any():
        tris = None
        for tol in (0.25, 0.4, 0.6, 0.9, 1.4):                      # a slightly coarser outline when the fine one does not triangulate
            loops = [_snap(l, hull) if _area(l) > 0 else l for l in _loops_of(Pf & ~dug, x0, z0, cc, tol=tol)]       # (a hole is never pulled onto the outline)
            loops = [_tidy(l, eps=0.04, merge=0.3) for l in loops if len(l) >= 3]
            tris = _triangulate([l for l in loops if len(l) >= 3])
            if tris is not None:
                break
        if tris is None:                                            # never lose the ground: 50 cm runs instead
            log('  footprint: the ground could not be triangulated, it follows 50 cm cells instead')
            tris = _run_tris(Pf & ~dug, x0, z0, cc)
            how = '50 cm cells'
    else:
        tris = _triangulate([hull])
    V, N = [], []
    for t in tris or []:
        for p in t:
            V.append([p[0], ytop, p[1]])
            N.append([0.0, 1.0, 0.0])
    SV, SN = [], []
    for i in range(len(hull)):                                      # side planes on every edge of the envelope
        (ax_, az_), (bx_, bz_) = hull[i], hull[(i + 1) % len(hull)]
        dx, dz = bx_ - ax_, bz_ - az_
        ln = np.hypot(dx, dz)
        if ln < 1e-9:
            continue
        nrm = [dz / ln, 0.0, -dx / ln]                              # outward: the filled side is on the left
        a0, a1, b0, b1 = [ax_, bot, az_], [ax_, ytop, az_], [bx_, bot, bz_], [bx_, ytop, bz_]
        SV.extend([a0, a1, b1, a0, b1, b0])
        SN.extend([nrm] * 6)
    v = np.array(V + SV, np.float64).reshape(-1, 3)
    n = np.array(N + SN, np.float64).reshape(-1, 3)
    uv = _foot_uv(v, n, uvmap)
    v = np.concatenate([v, v.reshape(-1, 3, 3)[:, ::-1].reshape(-1, 3)])        # drawn from both sides
    n = np.concatenate([n, n.reshape(-1, 3, 3)[:, ::-1].reshape(-1, 3)])
    uv = np.concatenate([uv, uv.reshape(-1, 3, 2)[:, ::-1].reshape(-1, 2)])
    area = sum(abs(_area(list(t))) for t in (tris or []))
    log(f'  footprint: envelope of {len(hull)} corners ({box[1] - box[0]:.0f} x {box[3] - box[2]:.0f} m), side planes all round, '
        f'ground {area:.0f} m2 ({len(tris or [])} triangles, {how}), cut out over {int(dug.sum() * cc * cc)} m2 of underground levels')
    return (v, n, uv, np.arange(len(v)).reshape(-1, 3)), box, P, hull


import contextlib


@contextlib.contextmanager
def own_scope():
    """Everything inside writes to the creator's own mod (the 'Zoned building in my own mod' output), whatever the list at the top says."""
    saved = (SET.get('import_as'), SET.get('own_mod'))
    SET['import_as'], SET['own_mod'] = 'zoned', True
    try:
        yield
    finally:
        SET['import_as'], SET['own_mod'] = saved


def _own_texture(path, top, neutral=None, size=None):
    """A creator's picture, at its own size and proportions (only a side longer than `top` is scaled down). neutral: colour of a
    plain picture made when the creator gave none."""
    if path:
        im = Image.open(path)
        im.load()
        return _resize(im.convert('RGBA'), top)
    return Image.new('RGBA', size or (64, 64), neutral)


_TOKENS = {'albedo': ('_d', '_diffuse', '_albedo', '_basecolor', '_base_color', '_color'), 'normal': ('_n', '_normal'),
           'mask': ('_s', '_spec', '_specular', '_mask', '_orm'), 'alpha': ('_a', '_alpha', '_opacity'),
           'lights': ('_i', '_illum', '_illumination', '_emissive', '_emit', '_lights'), 'icon': ('_icon', '_thumb')}
_IMG_EXT = ('.png', '.jpg', '.jpeg', '.tga', '.bmp')


def find_companions(path):
    """The pictures that belong to a model or to a colour picture, by name, in the same folder: 23.fbx -> 23_d.jpg, 23_n, 23_s, 23_a, 23_i,
    23_icon (and _diffuse, _normal, _specular, _alpha, _illumination...). A colour picture 23_d.jpg finds the others the same way.
    -> dict albedo/normal/mask/alpha/lights/icon (the ones found)."""
    folder = os.path.dirname(path) or '.'
    base = os.path.splitext(os.path.basename(path))[0]
    low = base.lower()
    for tok in _TOKENS['albedo']:                  # a colour picture: its stem is what comes before the token
        if low.endswith(tok):
            base = base[:len(base) - len(tok)]
            break
    found = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return found
    for n in sorted(names):
        stem, ext = os.path.splitext(n)
        if ext.lower() not in _IMG_EXT or not stem.lower().startswith(base.lower()):
            continue
        rest = stem[len(base):].lower()
        for key, toks in _TOKENS.items():
            if rest in toks and key not in found:
                found[key] = os.path.join(folder, n)
    return found


class _Tex:
    def __init__(self, im):
        import io as _io
        b = _io.BytesIO()
        im.save(b, 'PNG')
        self.data = b.getvalue()


class _Mat:
    def color(self):
        return (1.0, 1.0, 1.0)


class _PartShim:
    def __init__(self, textures):
        self.textures, self.material = textures, _Mat()


def _gray(path, size):
    im = Image.open(path)
    im.load()
    im = im.convert('L')
    if im.size != size:
        im = im.resize(size, Image.LANCZOS)
    return np.asarray(im, np.float32) / 255.0


def cs1_style_maps(diffuse, normal=None, spec=None, alpha=None, illum=None, kind='opaque', top=4096):
    """A creator's CS1-style pictures -> the maps of the game, by the converter's own route (so it looks like a converted CS1 building):
      _d diffuse (RGB)   _n normal (RGB)   _s specular (grey, white = shiny)   _a alpha (grey, white = opaque; a flat one is ignored)
      _i illumination (grey: the CS1 night-light map, 192 baseline with brighter windows, or a plain light picture on black)
    They are packed the way CS1 packs them inside a .crp (XYS, ACI) and go through the same conversion and look rules.
    -> (albedo, normal, mask, cut-out?, emit) PIL images (emit None without lights)."""
    main = Image.open(diffuse)
    main.load()
    main = main.convert('RGBA')
    size = main.size
    h, w = size[1], size[0]
    xys = np.zeros((h, w, 4), np.uint8)
    xys[..., 3] = 255
    if normal and os.path.isfile(normal):
        n = Image.open(normal)
        n.load()
        n = np.asarray(n.convert('RGB').resize(size, Image.LANCZOS))
        xys[..., 0], xys[..., 1] = n[..., 0], n[..., 1]
    else:
        xys[..., 0] = xys[..., 1] = 128
    sp = _gray(spec, size) if spec and os.path.isfile(spec) else np.zeros((h, w), np.float32)
    xys[..., 2] = np.clip((1.0 - sp) * 255 + 0.5, 0, 255).astype(np.uint8)
    if alpha and os.path.isfile(alpha):
        al = _gray(alpha, size)
        if float(al.std()) < 0.02:
            al = np.ones((h, w), np.float32)           # a flat grey: no cut-out painted
    else:
        da = np.asarray(main)[..., 3].astype(np.float32) / 255.0
        al = da if float(da.min()) < 0.5 else np.ones((h, w), np.float32)
    aci = np.zeros((h, w, 4), np.uint8)
    aci[..., 3] = 255
    aci[..., 0] = np.clip((1.0 - al) * 255 + 0.5, 0, 255).astype(np.uint8)
    if illum and os.path.isfile(illum):
        aci[..., 2] = np.clip(_gray(illum, size) * 255 + 0.5, 0, 255).astype(np.uint8)
    part = _PartShim({'_MainTex': _Tex(main.convert('RGB')), '_XYSMap': _Tex(Image.fromarray(xys, 'RGBA')),
                      '_ACIMap': _Tex(Image.fromarray(aci, 'RGBA'))})
    texs, _notes = cs2tex.convert_set(part, 64, 4096)
    alb, nor, msk, cut, emit = finish_set(texs, 'cut' if kind == 'cut' else 'main')
    return _resize(alb, top), _resize(nor, top) if nor is not None else None, _resize(msk, top) if msk is not None else None, cut, \
        (_resize(emit, top) if emit is not None else None), texs


def _own_set(tex, item, imgs, top):
    """One texture set of an own part: (albedo, normal, mask, emit) PIL images or None -> (set id, file names for the S line)."""
    alb, nor, msk, emi = imgs
    h = hashlib.md5()
    for im in imgs:
        h.update(im.convert('RGBA').tobytes() if im is not None else b'-')
    sid = h.hexdigest()[:8]
    names = {}
    for key, im in (('albedo', alb), ('normal', nor), ('mask', msk), ('emit', emi)):
        if im is None:
            names[key] = '-'
            continue
        names[key] = f'{item}_t{sid}_{key}.png'
        im.save(os.path.join(tex, names[key]))
    return sid, names


def _own_glow_images(img):
    """The picture of a glowing part is the light itself: black = no light (those texels are cut away), at night the whole picture glows
    (the same rule the converter applies to CS1's additive light meshes)."""
    rgb = np.asarray(img.convert('RGBA')).astype(np.float32)
    lit = rgb[..., :3].max(-1) >= 50.0
    emit = np.clip(rgb[..., :3], 0, 255).astype(np.uint8).copy()
    emit[~lit] = 0
    rgb[..., 3] = np.where(lit, 255.0, 0.0)
    return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), 'RGBA'), Image.fromarray(emit, 'RGB')


# ----------------------------------------------------------------------------- the size of a creator's model, read from its .fbx
import struct
import zlib



class _FN:
    __slots__ = ('name', 'props', 'kids', 'doff')
    def __init__(self, name, props, kids, doff=None): self.name, self.props, self.kids, self.doff = name, props, kids, doff or {}
    def find(self, name): return [k for k in self.kids if k.name == name]

def _fbx_parse(path):
    d = open(path, 'rb').read()
    if not d.startswith(b'Kaydara FBX Binary'):
        raise ValueError('not a binary FBX')
    ver = struct.unpack_from('<I', d, 23)[0]
    big = ver >= 7500
    pos = 27
    def node(pos):
        if big:
            end, nprop, plen = struct.unpack_from('<QQQ', d, pos); pos += 24
        else:
            end, nprop, plen = struct.unpack_from('<III', d, pos); pos += 12
        nl = d[pos]; pos += 1
        if end == 0: return None, pos
        name = d[pos:pos+nl].decode('latin1'); pos += nl
        props = []
        doff = {}
        pend = pos + plen
        for _ in range(nprop):
            t = chr(d[pos]); pos += 1
            if t == 'Y': props.append(struct.unpack_from('<h', d, pos)[0]); pos += 2
            elif t == 'C': props.append(d[pos]); pos += 1
            elif t == 'I': props.append(struct.unpack_from('<i', d, pos)[0]); pos += 4
            elif t == 'F': props.append(struct.unpack_from('<f', d, pos)[0]); pos += 4
            elif t == 'D': doff[len(props)] = pos; props.append(struct.unpack_from('<d', d, pos)[0]); pos += 8
            elif t == 'L': props.append(struct.unpack_from('<q', d, pos)[0]); pos += 8
            elif t in 'fdlib':
                n, enc, cl = struct.unpack_from('<III', d, pos); pos += 12
                raw = d[pos:pos+cl]; pos += cl
                if enc == 1: raw = zlib.decompress(raw)
                props.append(np.frombuffer(raw, {'f':'<f4','d':'<f8','l':'<i8','i':'<i4','b':'u1'}[t], count=n))
            elif t == 'S':
                n = struct.unpack_from('<I', d, pos)[0]; pos += 4; props.append(d[pos:pos+n].decode('latin1')); pos += n
            elif t == 'R':
                n = struct.unpack_from('<I', d, pos)[0]; pos += 4; props.append(d[pos:pos+n]); pos += n
            else: raise ValueError('bad property type ' + t)
        pos = pend
        kids = []
        while pos < end:
            k, pos = node(pos)
            if k is None: break
            kids.append(k)
        return _FN(name, props, kids, doff), end
    top = []
    while pos < len(d) - 40:
        n, pos2 = node(pos)
        if n is None: break
        top.append(n); pos = pos2
    return top


def _rot(deg):
    rx, ry, rz = (np.radians(float(a)) for a in deg)
    cx, sx, cy, sy, cz, sz = np.cos(rx), np.sin(rx), np.cos(ry), np.sin(ry), np.cos(rz), np.sin(rz)
    X = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    Y = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Z = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return Z @ Y @ X                      # FBX's default order: X first


def fbx_bounds(path):
    """The model's extent in metres as the game sees it, from the binary .fbx itself: every geometry's vertices through its model's
    scaling, rotation (and pre-rotation) and translation, then the file's unit (UnitScaleFactor, centimetres per unit) and its up axis.
    -> (min xyz, max xyz) arrays (x across, y up, z deep), or None when the file cannot be read (ASCII fbx, odd structure)."""
    try:
        top = {n.name: n for n in _fbx_parse(path)}
        unit, up = 1.0, 1
        gs = top.get('GlobalSettings')
        if gs is not None and gs.find('Properties70'):
            for q in gs.find('Properties70')[0].kids:
                if q.props and q.props[0] == 'UnitScaleFactor':
                    unit = float(q.props[4])
                if q.props and q.props[0] == 'UpAxis':
                    up = int(q.props[4])
        obj = top['Objects']
        models = {m.props[0]: m for m in obj.find('Model')}
        parent = {}
        for c in top['Connections'].find('C'):
            if len(c.props) >= 3 and c.props[0] == 'OO':
                parent[c.props[1]] = c.props[2]
        lo, hi = None, None
        for g in obj.find('Geometry'):
            vs = g.find('Vertices')
            if not vs:
                continue
            v = np.asarray(vs[0].props[0], np.float64).reshape(-1, 3)
            if not len(v):
                continue
            m = models.get(parent.get(g.props[0]))
            if m is not None:
                pr = {q.props[0]: [float(x) for x in q.props[4:7]] for q in (m.find("Properties70") or N0)[0].kids if len(q.props) >= 7}
                if 'GeometricTranslation' in pr or 'GeometricRotation' in pr or 'GeometricScaling' in pr:      # 3ds Max keeps the pivot offset here
                    v = v * np.array(pr.get('GeometricScaling', [1, 1, 1]))
                    v = v @ _rot(pr.get('GeometricRotation', [0, 0, 0])).T + np.array(pr.get('GeometricTranslation', [0, 0, 0]))
                v = v * np.array(pr.get('Lcl Scaling', [1, 1, 1]))
                R = _rot(pr.get('PreRotation', [0, 0, 0])) @ _rot(pr.get('Lcl Rotation', [0, 0, 0]))
                v = v @ R.T + np.array(pr.get('Lcl Translation', [0, 0, 0]))
            a, b = v.min(0), v.max(0)
            lo = a if lo is None else np.minimum(lo, a)
            hi = b if hi is None else np.maximum(hi, b)
        if lo is None:
            return None
        k = unit / 100.0                     # file units -> metres
        lo, hi = lo * k, hi * k
        if up == 2:                          # Z up: (x, y, z) -> (x, z, -y)
            lo, hi = np.array([lo[0], lo[2], -hi[1]]), np.array([hi[0], hi[2], -lo[1]])
        return lo, hi
    except Exception:
        return None


class _N0:
    kids = []


N0 = [_N0()]


def own_size(paths):
    """width, depth, height (metres) of the building made of these .fbx files (the _LOD ones left out), or None."""
    lo = hi = None
    for f in paths:
        if os.path.splitext(os.path.basename(f))[0].lower().endswith('_lod'):
            continue
        b = fbx_bounds(f)
        if b is None:
            continue
        lo = b[0] if lo is None else np.minimum(lo, b[0])
        hi = b[1] if hi is None else np.maximum(hi, b[1])
    if lo is None:
        return None
    d = hi - lo
    return float(d[0]), float(d[2]), float(hi[1] - max(float(lo[1]), 0.0))      # height above the ground (levels below it do not count)


def fbx_recentre(src, dst, dx, dz, turn=False, dy=0.0):
    """Copy a binary .fbx with every root model moved by (dx, dz) metres on the ground (game axes: x across, z deep; the height stays).
    The model's own Lcl Translation is rewritten in place, so nothing else in the file changes. -> True, or False when this file has
    no Lcl Translation to move (then nothing is written). turn=True first turns every root model half a turn around the vertical axis through
    the origin (its front goes to the other side): its translation is turned and the half turn is added to its PreRotation."""
    top = {n.name: n for n in _fbx_parse(src)}
    unit, up = 1.0, 1
    gs = top.get('GlobalSettings')
    if gs is not None and gs.find('Properties70'):
        for q in gs.find('Properties70')[0].kids:
            if q.props and q.props[0] == 'UnitScaleFactor': unit = float(q.props[4])
            if q.props and q.props[0] == 'UpAxis': up = int(q.props[4])
    k = 100.0 / unit                          # metres -> file units
    obj = top['Objects']
    models = {m.props[0]: m for m in obj.find('Model')}
    parent = {}
    for c in top['Connections'].find('C'):
        if len(c.props) >= 3 and c.props[0] == 'OO':
            parent[c.props[1]] = c.props[2]
    shift = (dx * k, dy * k, dz * k) if up == 1 else (dx * k, -dz * k, dy * k)
    flip = (-1.0, 1.0, -1.0) if up == 1 else (-1.0, -1.0, 1.0)         # half a turn around the up axis
    turnm = _rot((0, 180, 0)) if up == 1 else _rot((0, 0, 180))
    data = bytearray(open(src, 'rb').read())
    done = 0
    for mid, m in models.items():
        if parent.get(mid) in models:         # a child follows its parent
            continue
        hit = False
        kids = (m.find('Properties70') or N0)[0].kids
        for q in kids:
            if q.props and q.props[0] == 'Lcl Translation' and len(q.doff) >= 3:
                for i in range(3):
                    pos = q.doff[4 + i]
                    old = q.props[4 + i] * (flip[i] if turn else 1.0)
                    struct.pack_into('<d', data, pos, old + shift[i])
                hit = True
        if turn and hit:
            pre = [q for q in kids if q.props and q.props[0] == 'PreRotation' and len(q.doff) >= 3]
            if not pre:
                return False
            R = turnm @ _rot(pre[0].props[4:7])
            if abs(R[2, 0]) < 0.999999:
                e = (np.arctan2(R[2, 1], R[2, 2]), np.arcsin(-R[2, 0]), np.arctan2(R[1, 0], R[0, 0]))
            else:
                e = (np.arctan2(-R[1, 2], R[1, 1]), np.arcsin(-R[2, 0]), 0.0)
            e = [float(np.degrees(a)) for a in e]
            if np.abs(_rot(e) - R).max() > 1e-6:
                return False
            for i in range(3):
                struct.pack_into('<d', data, pre[0].doff[4 + i], e[i])
        if not hit:
            return False
        done += 1
    if not done:
        return False
    with open(dst, 'wb') as f:
        f.write(data)
    return True


def fbx_world_mesh(path):
    """The mesh of a binary .fbx the way the game reads it (SGFbxParser): every model's geometry through its geometric, local and parent
    transforms and the file's axes and unit, then x mirrored for Unity. Polygons are fanned into triangles.
    -> {'v','n','uv' (welded corners), 't' (triangles, the game's winding)} or None when the file has something this reader does not know."""
    top = {n.name: n for n in _fbx_parse(path)}
    gs = top.get('GlobalSettings')
    gp = {}
    if gs is not None and gs.find('Properties70'):
        for q in gs.find('Properties70')[0].kids:
            if q.props and len(q.props) >= 5:
                gp[q.props[0]] = q.props[4]
    unit = float(gp.get('UnitScaleFactor', 1.0)) * 0.01
    A = np.zeros((3, 3))
    A[0, int(gp.get('CoordAxis', 0))] = int(gp.get('CoordAxisSign', 1)) * unit
    A[1, int(gp.get('UpAxis', 1))] = int(gp.get('UpAxisSign', 1)) * unit
    A[2, int(gp.get('FrontAxis', 2))] = int(gp.get('FrontAxisSign', 1)) * unit
    obj = top['Objects']
    models = {m.props[0]: m for m in obj.find('Model')}
    parent = {}
    for c in top['Connections'].find('C'):
        if len(c.props) >= 3 and c.props[0] == 'OO':
            parent[c.props[1]] = c.props[2]

    def props(m):
        return {q.props[0]: [float(x) for x in q.props[4:7]] for q in (m.find('Properties70') or N0)[0].kids if len(q.props) >= 7}

    def local(m):
        pr = props(m)
        for odd in ('RotationPivot', 'ScalingPivot', 'RotationOffset', 'ScalingOffset', 'PostRotation'):
            if any(abs(x) > 1e-9 for x in pr.get(odd, [0, 0, 0])):
                raise ValueError('pivots are not supported')
        L = np.eye(4)
        L[:3, :3] = _rot(pr.get('PreRotation', [0, 0, 0])) @ _rot(pr.get('Lcl Rotation', [0, 0, 0])) @ np.diag(pr.get('Lcl Scaling', [1, 1, 1]))
        L[:3, 3] = pr.get('Lcl Translation', [0, 0, 0])
        return L, pr

    def world(m):
        L, pr = local(m)
        par = models.get(parent.get(m.props[0]))
        return (world(par)[0] @ L if par is not None else L), pr

    V, N, UV, T = [], [], [], []
    welded = {}
    for g in obj.find('Geometry'):
        vs, pv = g.find('Vertices'), g.find('PolygonVertexIndex')
        m = models.get(parent.get(g.props[0]))
        if not vs or not pv or m is None:
            continue
        W, pr = world(m)
        G = np.eye(4)
        G[:3, :3] = _rot(pr.get('GeometricRotation', [0, 0, 0])) @ np.diag(pr.get('GeometricScaling', [1, 1, 1]))
        G[:3, 3] = pr.get('GeometricTranslation', [0, 0, 0])
        M3 = A @ (W @ G)[:3, :3]
        Mt = A @ (W @ G)[:3, 3]
        det = float(np.linalg.det(M3))
        NM = np.linalg.inv(M3).T
        if det < 0:
            NM = -NM
        vert = np.asarray(vs[0].props[0], np.float64).reshape(-1, 3)
        idx = np.asarray(pv[0].props[0], np.int64)
        def layer(name, key, ikey):
            ln = g.find(name)
            if not ln:
                return None
            ln = ln[0]
            data = ln.find(key)
            if not data:
                return None
            mp = (ln.find('MappingInformationType') or [None])[0]
            ref = (ln.find('ReferenceInformationType') or [None])[0]
            ix = ln.find(ikey)
            return (np.asarray(data[0].props[0], np.float64), mp.props[0] if mp else 'ByPolygonVertex',
                    np.asarray(ix[0].props[0], np.int64) if ix and ref is not None and ref.props[0] == 'IndexToDirect' else None)
        nl, ul = layer('LayerElementNormal', 'Normals', 'NormalsIndex'), layer('LayerElementUV', 'UV', 'UVIndex')
        def look(lay, polyvert, point, poly):
            arr, mp, ix = lay
            i = {'AllSame': 0, 'ByPolygon': poly, 'ByVertice': point, 'ByVertex': point}.get(mp, polyvert)
            return int(ix[i]) if ix is not None else i
        start, poly = 0, 0
        ends = np.nonzero(idx < 0)[0]
        for k in ends:
            ids = [int(idx[i]) if i != k else int(~idx[i]) for i in range(start, k + 1)]
            if len(ids) >= 3:
                cs = []
                for off, pt in enumerate(ids):
                    pos = M3 @ vert[pt] + Mt
                    pos = np.array([-pos[0], pos[1], pos[2]])
                    if nl is not None:
                        j = look(nl, start + off, pt, poly)
                        nn = NM @ nl[0][j * 3:j * 3 + 3]
                        ln_ = np.linalg.norm(nn)
                        nn = nn / ln_ if ln_ > 0 else nn
                        nn = np.array([-nn[0], nn[1], nn[2]])
                    else:
                        nn = None
                    if ul is not None:
                        j = look(ul, start + off, pt, poly)
                        uv = ul[0][j * 2:j * 2 + 2]
                    else:
                        uv = np.zeros(2)
                    cs.append((pos, nn, uv))
                if cs[0][1] is None:                      # no normals in the file: the face's own
                    fn = np.zeros(3)
                    for a_, b_ in zip(cs, cs[1:] + cs[:1]):
                        fn += np.cross(a_[0], b_[0])
                    ln_ = np.linalg.norm(fn)
                    fn = -fn / ln_ if ln_ > 0 else fn
                    cs = [(c[0], fn, c[2]) for c in cs]
                ids_w = []
                for pos, nn, uv in cs:
                    key = tuple(np.round(np.concatenate([pos, nn, uv]), 5))
                    if key not in welded:
                        welded[key] = len(V)
                        V.append(pos); N.append(nn); UV.append(uv)
                    ids_w.append(welded[key])
                for i in range(1, len(ids_w) - 1):
                    a_, b_, c_ = ids_w[0], ids_w[i], ids_w[i + 1]
                    T.append((a_, b_, c_) if det < 0 else (a_, c_, b_))
            start, poly = k + 1, poly + 1
    if not T:
        return None
    return {'v': np.array(V), 'n': np.array(N), 'uv': np.array(UV), 't': np.array(T, np.int64)}


def own_centre(paths):
    """Where the middle of the building is on the ground, in metres from the model's origin (x, z), from the non-LOD models; None if unknown."""
    lo = hi = None
    for f in paths:
        b = fbx_bounds(f)
        if b is None:
            return None
        lo = b[0] if lo is None else np.minimum(lo, b[0])
        hi = b[1] if hi is None else np.maximum(hi, b[1])
    if lo is None:
        return None
    return float((lo[0] + hi[0]) / 2), float((lo[2] + hi[2]) / 2)


def _own_picture_index(pictures, folders):
    """Every picture the creator gave (and the ones lying beside his models): lower-case file name without extension -> path."""
    idx = {}
    for path in list(pictures or []):
        if path and os.path.isfile(path):
            idx.setdefault(os.path.splitext(os.path.basename(path))[0].lower(), path)
    for folder in folders:
        try:
            for n in sorted(os.listdir(folder)):
                stem, ext = os.path.splitext(n)
                if ext.lower() in _IMG_EXT:
                    idx.setdefault(stem.lower(), os.path.join(folder, n))
        except OSError:
            pass
    return idx


def _own_maps(idx, stem):
    """The CS1 rule: the name before the '_' is the mesh's name, the letter after it the kind of map (_d diffuse, _a alpha, _s specular,
    _n normal, _i illumination). -> dict albedo/alpha/mask/normal/lights (the ones found for this mesh)."""
    out = {}
    for key, toks in _TOKENS.items():
        if key == 'icon':
            continue
        for tok in toks:
            if stem.lower() + tok in idx:
                out[key] = idx[stem.lower() + tok]
                break
    return out


def add_own_building(meshes, pictures, name, category, width, depth, height, tags='', icon=None, glow=(18.5, 6.0),
                     anim=(8, 60.0, 'across'), turn=False, log=print):
    """A building the creator modelled himself, in the CS1 way: written into his own mod as the files CSMzoned reads.
    meshes: {'opaque': [.fbx], 'glass': [.fbx], 'glow': [.fbx], 'anim': [.fbx]} (transparent, additive and animated meshes each get the
    effect the row says). pictures: any number of picture files, matched to the meshes by name: <mesh>_d diffuse, _a alpha, _s specular,
    _n normal, _i illumination (a mesh <name>_LOD is the far model of <name> and takes <name>_LOD_d ...).
    glow: (on, off) hours of the additive meshes. anim: (frames, cycles per minute, 'across' | 'down') of the animated meshes.
      CS1Textures\\<item>_p<k>.fbx, <item>_parts.txt + texture sets (the creator's meshes as they are), <item>_lod.fbx, <item>_zoned.txt
      Source\\<item>.json + Source\\<item>\\<item>.fbx   the prop the game places (a thin slab on the footprint), like a converted building
    -> item name."""
    if category not in CATEGORIES:
        raise ValueError('Pick what the building is (Residential, Hospital...).')
    lods, parts = [], []
    for kind in ('opaque', 'glass', 'glow', 'anim'):
        for f in (meshes or {}).get(kind) or []:
            if not f or not os.path.isfile(f) or not f.lower().endswith('.fbx'):
                raise ValueError('Not an .fbx file: ' + str(f))
            stem = os.path.splitext(os.path.basename(f))[0]
            (lods if stem.lower().endswith('_lod') else parts).append(dict(kind=kind, fbx=f, stem=stem))
    if not parts:
        raise ValueError('Pick at least one model (.fbx) for the building.')
    if not (width and depth and height):          # not given: read from the models
        got = own_size([p['fbx'] for p in parts])
        if got is None:
            raise ValueError('The size of the building could not be read from the models: enter width, depth and height (metres).')
        width, depth, height = got
        log(f'  size read from the models: {width:.1f} x {depth:.1f} m, {height:.1f} m high')
    width, depth, height = float(width), float(depth), float(height)
    if min(width, depth, height) <= 0:
        raise ValueError('Width, depth and height must be larger than 0 (metres).')
    idx = _own_picture_index(pictures, sorted({os.path.dirname(p['fbx']) for p in parts + lods}))
    for p in parts + lods:
        p['maps'] = _own_maps(idx, p['stem'])
    missing = [p['stem'] + '_d' for p in parts if p['kind'] != 'glass' and 'albedo' not in p['maps']]
    if missing:
        raise ValueError('No colour picture found for: ' + ', '.join(missing) + '. A picture is matched to its mesh by name: <mesh>_d (diffuse), '
                         '_a alpha, _s specular, _n normal, _i illumination.')
    global _OWN_NAME
    prev_name, _OWN_NAME = _OWN_NAME, ((str(name or '').strip() or None) if per_building() else None)
    try:
        with own_scope():
            return _add_own_building_body(meshes, pictures, name, category, width, depth, height, tags, icon, glow, anim, turn, log,
                                          idx, parts, lods)
    finally:
        _OWN_NAME = prev_name


def _add_own_building_body(meshes, pictures, name, category, width, depth, height, tags, icon, glow, anim, turn, log, idx, parts, lods):
    if True:
        folder = ensure_mod(log)
        item = item_name(name)
        tex = os.path.join(folder, 'CS1Textures')
        src = os.path.join(folder, 'Source', item)
        os.makedirs(tex, exist_ok=True)
        os.makedirs(src, exist_ok=True)
        _clean_item(tex, item)
        top = int(SET['max_texture'])
        sets, plines = {}, []
        first_albedo = None
        cen = own_centre([p['fbx'] for p in parts])            # the building's middle, so it stands on its lot
        if cen is not None and (turn or max(abs(cen[0]), abs(cen[1])) > 0.5):
            ok = True
            for f in [p['fbx'] for p in parts + lods]:
                try:
                    ok = ok and fbx_recentre(f, os.devnull, 0, 0, turn)
                except Exception:
                    ok = False
            if not ok:
                log('  the models could not be centred' + (' and turned' if turn else '') + ': the building may stand beside its lot' + (' or face the wrong way' if turn else ''))
                cen = None
        else:
            cen = None
        if cen:
            log(f'  centring the building on its lot (moved {-cen[0]:.1f} m across, {-cen[1]:.1f} m deep)' + ('; front turned to the other side' if turn else ''))
        # turning about the origin sends the middle to minus itself: the move back is the middle itself
        sx, sz = ((cen[0], cen[1]) if turn else (-cen[0], -cen[1])) if cen else (0, 0)
        def put(src_f, dst_f):
            if not (cen and fbx_recentre(src_f, dst_f, sx, sz, turn)):
                shutil.copyfile(src_f, dst_f)
        foot_box, lift = None, 0.0
        nk = 0                                                  # the number of the next part file (a glass mesh can become several)
        for p in parts:
            k = nk
            nk += 1
            put(p['fbx'], os.path.join(tex, f'{item}_p{k}.fbx'))
            m, kind = p['maps'], p['kind']
            mesh = f'{item}_p{k}.fbx'
            if kind == 'glass':
                r, g, b, a = 0.55, 0.7, 0.78, 0.35
                cutmask = None
                alp = m.get('alpha') if m.get('alpha') and os.path.isfile(m['alpha']) else None
                if alp:
                    # alpha picture read where the mesh lies on it.
                    al_full = _gray(alp, (256, 256))
                    dif = None
                    if 'albedo' in m:
                        dif = np.asarray(Image.open(m['albedo']).convert('RGB').resize((256, 256), Image.LANCZOS), np.float32) / 255.0
                    P = None
                    try:
                        P = fbx_world_mesh(os.path.join(tex, mesh))
                    except Exception as ex:
                        log(f'  {p["stem"]}: mesh not read for the alpha picture ({ex})')
                    if P is not None:
                        rng = np.random.RandomState(7)
                        bw = rng.dirichlet((1, 1, 1), 12)
                        tuv = np.asarray(P['uv'], np.float64)[np.asarray(P['t'], np.int64)]
                        pts = (np.einsum('sk,tkc->tsc', bw, tuv) % 1.0).reshape(-1, 2)
                        iy = ((1.0 - pts[:, 1]) * 256).astype(int) % 256
                        ix = (pts[:, 0] * 256).astype(int) % 256
                        a_s = al_full[iy, ix]
                        rgb_s = dif[iy, ix] if dif is not None else None
                    else:
                        a_s = al_full.reshape(-1)
                        rgb_s = dif.reshape(-1, 3) if dif is not None else None
                    low = a_s < 0.5
                    if P is not None and 0.03 < float(low.mean()) < 0.97:
                        # two kinds of texel: the bigger one is the pane (clear), the smaller one is the frame/clamp/lattice (solid)
                        small_low = bool(low.mean() < 0.5)
                        maj = ~low if small_low else low
                        am = float(a_s[maj].mean())
                        a = float(np.clip(min(am, 1.0 - am), 0.05, 0.95))
                        if rgb_s is not None:
                            r, g, b = (float(x) for x in rgb_s[maj].mean(0))
                        cutmask = (al_full < 0.5) if small_low else (al_full >= 0.5)
                    else:
                        a = float(np.clip(float(a_s.mean()), 0.05, 0.95))
                        if rgb_s is not None:
                            r, g, b = (float(x) for x in rgb_s.mean(0))
                elif 'albedo' in m:
                    t = glass_tint(cs1_style_maps(m['albedo'], None, None, None, None, 'opaque', top)[5])
                    r, g, b, a = t['r'], t['g'], t['b'], t['a']
                r, g, b, a = round(r, 3), round(g, 3), round(b, 3), round(a, 2)
                plines.append(['P', 'glass', mesh, '-', repr(float(r)), repr(float(g)), repr(float(b)), repr(float(a)), '-', '-'])
                note = ''
                if cutmask is not None and P is not None:
                    # the frames are the same mesh as a cut-out, a hair in front of the pane
                    # a hair in front of the pane on whichever side it is seen from: one copy each way, the far one turned round
                    nP, tP = np.asarray(P['n'], np.float64), np.asarray(P['t'], np.int64)
                    nv = len(P['v'])
                    cv, cn, cuv, ct = _compact(np.vstack([P['v'] + nP * 0.02, P['v'] - nP * 0.02]), np.vstack([nP, -nP]),
                                               np.vstack([P['uv'], P['uv']]), np.vstack([tP, tP[:, ::-1] + nv]))
                    kk = nk
                    nk += 1
                    cs2fbx.write_mesh_fbx(os.path.join(tex, f'{item}_p{kk}.fbx'), f'{item}_P{kk}', cv, ct, cn, cuv, material=False)
                    tmp = os.path.join(tex, f'_cutmask_{kk}.png')
                    Image.fromarray((cutmask * 255).astype(np.uint8)).resize(Image.open(m['albedo']).size, Image.NEAREST).save(tmp)
                    try:
                        a1, n1, m1, cut1, e1, _t = cs1_style_maps(m['albedo'], m.get('normal'), m.get('mask'), tmp, m.get('lights'), 'cut', top)
                    finally:
                        os.remove(tmp)
                    sid, names = _own_set(tex, item, (a1, n1, m1, e1), top)
                    sets[sid] = names
                    plines.append(['P', 'cut' if cut1 else 'main', f'{item}_p{kk}.fbx', sid, '0', '0', '0', '0', '-', '-'])
                    note = f', plus its opaque frames ({int(cutmask.mean() * 100)} % of the picture)'
                log(f'  {p["stem"]}: glass, tint {r:.2f} {g:.2f} {b:.2f}, opacity {a:.2f}{note}' + ('' if 'albedo' in m else ' (no colour picture: the default glass colour)') + (' (alpha picture)' if alp else ''))
                continue
            first_albedo = first_albedo or m['albedo']
            glowp, uvp = '-', '-'
            if kind == 'glow':
                im = Image.open(m['albedo'])
                im.load()
                a1, e1 = _own_glow_images(_resize(im.convert('RGBA'), top))
                n1 = m1 = None
                cut = True
                glowp = '%g:%g:%g' % (float(glow[0]), float(glow[1]), 1.0)
            else:
                a1, n1, m1, cut, e1, _t = cs1_style_maps(m['albedo'], m.get('normal'), m.get('mask'), m.get('alpha'), m.get('lights'), kind, top)
                if kind == 'anim':
                    frames, cpm, direction = int(anim[0]), float(anim[1]), anim[2]
                    if frames < 2:
                        raise ValueError('Animated meshes need at least 2 frames.')
                    step = 1.0 / frames
                    uvp = '%g:%g:%g:%g' % (step if direction == 'across' else 0.0, -step if direction == 'down' else 0.0, frames, cpm)
            sid, names = _own_set(tex, item, (a1, n1, m1, e1), top)
            sets[sid] = names
            plines.append(['P', 'cut' if cut else 'main', mesh, sid, '0', '0', '0', '0', glowp, uvp])
            log(f'  {p["stem"]}: ' + {'opaque': 'opaque', 'glow': 'additive (glows at night)', 'anim': 'animated'}[kind]
                + (', cut-out' if cut and kind != 'glow' else '') + (', night lights' if e1 is not None and kind != 'glow' else ''))
        # the ground under the building, by the converter's own rule (the Footprint layer, or the rectangle slab)
        try:
            gms = []
            for ln in plines:
                if ln[0] == 'P' and ln[1] in ('main', 'cut') and ln[2].endswith('.fbx'):
                    W = fbx_world_mesh(os.path.join(tex, ln[2]))
                    if len(W['t']):
                        gms.append((np.asarray(W['v'], np.float64), np.asarray(W['t'], np.int64)))
            if gms:
                main_v = max((g_[0] for g_ in gms), key=len)
                gm = ground_map(gms, main_v)
                foot = None
                if SET.get('footprint', False) and gm is not None:
                    try:
                        gm['g'] = close_dug(gm['g'])
                        foot = footprint_layer(gm, log)
                    except Exception as ex:
                        log(f'  footprint skipped: {ex}')
                fm = None
                if foot is not None:
                    gm, ring = _pad_gm(gm, foot[2], FOOT_RING)
                    for _ in range(FOOT_RING):
                        pad = np.pad(ring, 1, constant_values=False)
                        h_, w_ = ring.shape
                        ring = np.any(np.stack([pad[1 + dz:1 + dz + h_, 1 + dx:1 + dx + w_] for dz in (-1, 0, 1) for dx in (-1, 0, 1)]), axis=0)
                    gm['hull1'] = np.pad(foot[2], FOOT_RING, constant_values=False)
                    gm['cover'] = gm['model_cover'] | ring
                    gm['lift'] = lift = FOOT_LIFT
                    fm, fset, foot_box = foot[0], footprint_set(), foot[1]
                dug = write_ground(folder, item, gm, log)
                if foot is not None and len(foot) > 3 and foot[3] is not None:
                    with open(os.path.join(tex, item + '_outline.txt'), 'w', encoding='utf-8', newline='\n') as f:
                        for q in foot[3]:
                            f.write(f'{float(q[0]):.3f}\t{float(q[1]):.3f}\n')
                if fm is None:
                    fm = foundation_from_map(gm) if dug else foundation_mesh(main_v)
                    fset = foundation_set()
                if fm is not None:
                    fa, fn_, fmk = fset[:3]
                    sid, names = _own_set(tex, item, (fa, fn_, fmk, None), top)
                    sets[sid] = names
                    fkk = nk
                    nk += 1
                    fv, fnn, fuv, ft = _compact(fm[0], fm[1], fm[2], fm[3])
                    cs2fbx.write_mesh_fbx(os.path.join(tex, f'{item}_p{fkk}.fbx'), f'{item}_P{fkk}', fv, ft, fnn, fuv, material=False)
                    # the footprint layer is the building's own ground: the layer itself keeps its height, everything else stands on it
                    if lift:
                        for ln in plines:
                            if ln[0] == 'P' and ln[2].endswith('.fbx'):
                                fp_ = os.path.join(tex, ln[2])
                                if not fbx_recentre(fp_, fp_, 0, 0, False, lift):       # no model offset to move: the mesh is rewritten, raised
                                    W = fbx_world_mesh(fp_)
                                    rv, rn, ruv, rt = _compact(np.asarray(W['v']) + np.array([0.0, lift, 0.0]), W['n'], W['uv'], W['t'])
                                    cs2fbx.write_mesh_fbx(fp_, os.path.splitext(ln[2])[0], rv, rt, rn, ruv, material=False)
                    plines.append(['P', 'main', f'{item}_p{fkk}.fbx', sid, '0', '0', '0', '0', '-', '-'])
                    log('  ground: ' + ('footprint layer' if foot is not None else 'paved block') + ' under the building' + (' (floors dug)' if dug else ''))
        except Exception as ex:
            log(f'  ground layer skipped: {ex}')
        # the far model: the _LOD mesh of the biggest opaque mesh it belongs to
        lod = None
        if lods:
            def weight(l):
                base = l['stem'][:-4].lower()
                match = [os.path.getsize(p['fbx']) for p in parts if p['kind'] == 'opaque' and p['stem'].lower() == base]
                return max(match) if match else -1
            lod = max(lods, key=weight)
            if 'albedo' not in lod['maps']:
                log(f'  far model {lod["stem"]}: no picture {lod["stem"]}_d found, not used')
                lod = None
        if lod:
            put(lod['fbx'], os.path.join(tex, item + '_lod.fbx'))
            if lift:
                fbx_recentre(os.path.join(tex, item + '_lod.fbx'), os.path.join(tex, item + '_lod.fbx'), 0, 0, False, lift)
            lm = lod['maps']
            la, ln_, lmk, lcut, le, _t = cs1_style_maps(lm['albedo'], lm.get('normal'), lm.get('mask'), lm.get('alpha'), lm.get('lights'), 'opaque', top)
            names = {}
            for key, im in (('albedo', la), ('normal', ln_), ('mask', lmk), ('emit', le)):
                names[key] = '-' if im is None else f'{item}_lod_{key}.png'
                if im is not None:
                    im.save(os.path.join(tex, names[key]))
            plines.append(['L', item + '_lod.fbx', names['albedo'], names['normal'], names['mask'], names['emit'], '1' if lcut else '0'])
            log(f'  far model (LOD): {lod["stem"]}' + (f' ({len(lods) - 1} other _LOD mesh(es) not used: one building has one far model)' if len(lods) > 1 else ''))
        elif lods:
            pass
        with open(os.path.join(tex, item + '_parts.txt'), 'w', encoding='utf-8', newline='\n') as f:
            for ln in plines:
                f.write('\t'.join(ln) + '\n')
            for sid, n in sets.items():
                f.write('\t'.join(['S', sid, n['albedo'], n['normal'], n['mask'], n['emit']]) + '\n')
        # the prop the game places: a thin slab on the footprint (the visible building is what CSMzoned draws)
        hx, hz = width / 2.0, depth / 2.0
        corners = np.array([[x, y, z] for x in (-hx, hx) for y in (0.0, height) for z in (-hz, hz)], np.float64)
        pv, pt, pn, puv = proxy_mesh(corners, foot_box)
        _save_box(os.path.join(folder, 'Source', item), foot_box)
        sc = float(SET['fbx_scale'])
        cs2fbx.write_mesh_fbx(os.path.join(src, item + '.fbx'), item, pv * sc, pt, pn, puv)
        with open(os.path.join(folder, 'Source', item + '.json'), 'w', encoding='utf-8') as f:
            json.dump({'name': item, 'category': 'prop', 'values': [
                {'key': 'mesh', 'value': f'{item}/{item}.fbx'},
                {'key': 'size', 'value': str(size_class((width, height, depth)))},
                {'key': 'placeable', 'value': 'true'},
                {'key': 'decoration', 'value': 'false'},
            ]}, f, indent=2)
        label = re.sub(r'\s+', ' ', str(name)).strip() or item
        with open(os.path.join(tex, item + '_zoned.txt'), 'w', encoding='utf-8', newline='\n') as f:
            f.write(f'category\t{category}\nlabel\t{label}\nwidth\t{width:.1f}\ndepth\t{depth:.1f}\nheight\t{height:.1f}\ncs1class\t\n')
            tg = ' '.join(t for t in re.split(r'[\s,;]+', tags or '') if t)
            if tg:
                f.write('tags\t' + tg + '\n')
        icon = icon if icon and os.path.isfile(icon) else idx.get(item.lower() + '_icon')
        if icon:
            try:
                im = Image.open(icon).convert('RGBA')
                im.thumbnail((256, 256), Image.LANCZOS)
                canvas = Image.new('RGBA', (256, 256), (0, 0, 0, 0))
                canvas.paste(im, ((256 - im.size[0]) // 2, (256 - im.size[1]) // 2))
                canvas.save(os.path.join(tex, item + '_icon.png'))
            except Exception as ex:
                log(f'  icon: not used ({ex})')
        preview = os.path.join(folder, 'preview.png')
        if not os.path.isfile(preview):
            try:
                ic = os.path.join(tex, item + '_icon.png')
                if os.path.isfile(ic):          # the building's own picture, centred on a calm dark square
                    im = Image.open(ic).convert('RGBA')
                    sq = Image.new('RGBA', (512, 512), (13, 38, 48, 255))
                    im = im.resize((448, 448), Image.LANCZOS)
                    sq.alpha_composite(im, (32, 32))
                    sq.convert('RGB').save(preview)
                elif first_albedo:
                    Image.open(first_albedo).convert('RGB').resize((512, 512)).save(preview)
            except Exception as ex:
                log(f'  preview picture: not made ({ex})')
        log(f'  -> {category} "{label}": {width:.0f} x {depth:.0f} m, {height:.0f} m high, {len(parts)} mesh(es), in mod "{os.path.basename(folder)}"')
        return item


def _clean_item(tex, item):
    pat = re.compile('^' + re.escape(item) + r'_(p\d+\.fbx|t[0-9a-f]{8}_(albedo|normal|mask|emit|tint|emit_v\d)\.png|colors\.txt|model\.fbx|glass\.fbx|glass\.json|lod\.fbx|lod_(albedo|normal|mask|emit)\.png|'
                     r'albedo\.png|normal\.png|mask\.png|ground\.txt|icon\.png|parts\.(json|txt))$')
    for f in os.listdir(tex):
        if pat.match(f):
            os.remove(os.path.join(tex, f))


def _write_group_fbx(tex, item, k, g, scale):
    v, n, uv, t = g
    cs2fbx.write_mesh_fbx(os.path.join(tex, f'{item}_p{k}.fbx'), f'{item}_P{k}', v * scale, t, n, uv, material=False)


def _opaque_floors():
    """The opaque up-facing triangles (xz corners, plane y = a x + b z + c) with a 4 m cell index of their bounding boxes."""
    tris, planes, cells = [], [], {}
    for P in _PARTS:
        if P['kind'] in ('glass', 'cut'):      # cut-out parts (lattices, canopies, fences) are not solid ground: glass in their plane is real
            continue
        v = np.asarray(P['v'], np.float64)[np.asarray(P['t'], np.int64)]
        nrm = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
        up = (nrm[:, 1] / (np.linalg.norm(nrm, axis=1) + 1e-12) > 0.9) & (nrm[:, 1] > 1e-9)
        for tri, n in zip(v[up], nrm[up]):
            k = len(tris)
            tris.append(tri[:, [0, 2]])
            planes.append((n, tri[0]))
            lo, hi = tri[:, [0, 2]].min(0) // 4, tri[:, [0, 2]].max(0) // 4
            if (hi - lo).max() > 60:
                continue
            for i in range(int(lo[0]), int(hi[0]) + 1):
                for j in range(int(lo[1]), int(hi[1]) + 1):
                    cells.setdefault((i, j), []).append(k)
    return np.array(tris), planes, cells


def _floor_y_at(floors, x, z):
    """Heights of the opaque up-facing surfaces over the point (x, z)."""
    tris, planes, cells = floors
    out = []
    for k in cells.get((int(x // 4), int(z // 4)), ()):
        a, b, c = tris[k]
        d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(d) < 1e-12:
            continue
        l1 = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (z - c[1])) / d
        l2 = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (z - c[1])) / d
        if l1 >= -1e-6 and l2 >= -1e-6 and 1 - l1 - l2 >= -1e-6:
            n, p0 = planes[k]
            out.append(p0[1] - (n[0] * (x - p0[0]) + n[2] * (z - p0[2])) / n[1])
    return out


def _drop_glass_on_floor(P, item, log, gap=0.6):
    """A flat, up-facing glass layer lying within `gap` metres of an opaque floor is a decal-like helper (a pool or a floor
    pane): in CSM it only shows as a grey mirror on the floor. Skylights have no floor within `gap` and stay."""
    Pv, Pt = np.asarray(P['v'], np.float64), np.asarray(P['t'], np.int64)
    tv = Pv[Pt]
    nrm = np.cross(tv[:, 1] - tv[:, 0], tv[:, 2] - tv[:, 0])
    flat = (nrm[:, 1] / (np.linalg.norm(nrm, axis=1) + 1e-12) > 0.95) & (np.ptp(tv[:, :, 1], axis=1) < 0.05)
    if not flat.any():
        return P
    floors = _opaque_floors()
    drop = np.zeros(len(Pt), bool)
    for i in np.nonzero(flat)[0]:
        y = tv[i][:, 1].mean()
        pts = [tv[i].mean(0)] + [0.5 * (tv[i][j] + tv[i].mean(0)) for j in range(3)]      # centre + 3 inner points
        hit = [any(abs(f - y) <= gap for f in _floor_y_at(floors, p[0], p[2])) for p in pts]
        drop[i] = sum(hit) >= 2
    if drop.any():
        log(f'  {item}: removed {int(drop.sum())} flat glass triangles lying on a floor')
        P = dict(P, t=Pt[~drop])
    return P


_OUTER = {}


def _outer_distance():
    """Distance (m) of each 1 m cell to the outside of the model's footprint (cells with any triangle of any part): a map
    {(x0, z0): distance array} computed once per conversion."""
    if _OUTER:
        return _OUTER
    from PIL import ImageDraw
    allv = [np.asarray(P['v'], np.float64)[np.unique(np.asarray(P['t']))] for P in _PARTS]
    lo = np.min([a[:, [0, 2]].min(0) for a in allv], axis=0) - 2
    hi = np.max([a[:, [0, 2]].max(0) for a in allv], axis=0) + 2
    W, H = int(hi[0] - lo[0]) + 1, int(hi[1] - lo[1]) + 1
    im = Image.new('L', (W, H), 0)
    dr = ImageDraw.Draw(im)
    for P in _PARTS:
        tv = np.asarray(P['v'], np.float64)[np.asarray(P['t'], np.int64)]
        for tri in tv:
            dr.polygon([(float(p[0] - lo[0]), float(p[2] - lo[1])) for p in tri], fill=255)
    inside = np.array(im) > 0
    # distance to the nearest empty cell, by repeated 4-neighbour erosion (up to 12 m)
    dist = np.zeros(inside.shape, np.int16)
    cur = inside.copy()
    for d in range(1, 13):
        er = cur.copy()
        er[1:] &= cur[:-1]; er[:-1] &= cur[1:]; er[:, 1:] &= cur[:, :-1]; er[:, :-1] &= cur[:, 1:]
        er[0] = er[-1] = False; er[:, 0] = er[:, -1] = False
        dist[er] = d
        cur = er
    _OUTER['lo'], _OUTER['dist'], _OUTER['inside'] = lo, dist, inside
    return _OUTER


def _drop_outer_apron(P, albedo, item, log, dist_max=10, bright_min=75.0):
    """Plain light concrete lying at ground level in the open, along the model's outer edge, is the lot's paved apron
    (a ground-fill helper): in CSM it only hides the terrain and its grass shows through it in patches. It is dropped, so the
    terrain outside the building keeps its grass. Needs all three: open sky above, bright plain texture, near the edge."""
    Pv, Pt = np.asarray(P['v'], np.float64), np.asarray(P['t'], np.int64)
    tv = Pv[Pt]
    nrm = np.cross(tv[:, 1] - tv[:, 0], tv[:, 2] - tv[:, 0])
    ny = nrm[:, 1] / (np.linalg.norm(nrm, axis=1) + 1e-12)
    low = (ny > 0.9) & (tv[:, :, 1].max(1) < 0.25) & (tv[:, :, 1].min(1) > -0.25)
    if not low.any():
        return P
    o = _outer_distance()
    lo, dist = o['lo'], o['dist']
    # roofs: raster of everything higher than 2.5 m above the floor
    from PIL import ImageDraw
    roof = Image.new('L', (dist.shape[1], dist.shape[0]), 0)
    dr = ImageDraw.Draw(roof)
    for Q in _PARTS:
        qv = np.asarray(Q['v'], np.float64)[np.asarray(Q['t'], np.int64)]
        hi = qv[:, :, 1].min(1) > 2.5
        for tri in qv[hi]:
            dr.polygon([(float(p[0] - lo[0]), float(p[2] - lo[1])) for p in tri], fill=255)
    roof = np.array(roof) > 0
    prot = np.zeros_like(roof)
    if SET.get('footprint') and not zoned():
        # Footprint: light concrete next to a vertical wall that reaches the ground is the building's own (a ledge, a landing, a stair
        # edge), not the lot's apron: it stays. The apron proper lies out in the open, away from any ground wall.
        from PIL import ImageFilter
        wm = Image.new('L', (dist.shape[1], dist.shape[0]), 0)
        dw = ImageDraw.Draw(wm)
        for Q in _PARTS:
            qv = np.asarray(Q['v'], np.float64)[np.asarray(Q['t'], np.int64)]
            qn = np.cross(qv[:, 1] - qv[:, 0], qv[:, 2] - qv[:, 0])
            qn = np.abs(qn[:, 1]) / (np.linalg.norm(qn, axis=1) + 1e-12)
            wl = (qn < 0.3) & (qv[:, :, 1].min(1) < 0.5) & (qv[:, :, 1].max(1) > 1.0)
            for tri in qv[wl]:
                pts = [(float(q[0] - lo[0]), float(q[2] - lo[1])) for q in tri]
                dw.line(pts + [pts[0]], fill=255, width=1)
        prot = np.array(wm.filter(ImageFilter.MaxFilter(5))) > 0
    px = np.asarray(albedo.convert('RGB'), np.float64)
    h, w = px.shape[:2]
    bw = np.random.RandomState(3).dirichlet([1, 1, 1], 12)
    tuv = np.asarray(P['uv'], np.float64)[Pt]
    drop = np.zeros(len(Pt), bool)
    for i in np.nonzero(low)[0]:
        c = tv[i].mean(0)
        ix, iz = int(c[0] - lo[0]), int(c[2] - lo[1])
        if not (0 <= ix < dist.shape[1] and 0 <= iz < dist.shape[0]) or roof[iz, ix] or prot[iz, ix] or dist[iz, ix] > dist_max:
            continue
        p = np.einsum('sk,kc->sc', bw, tuv[i]) % 1.0
        smp = px[((1.0 - p[:, 1]) * h).astype(int) % h, (p[:, 0] * w).astype(int) % w]
        mean = smp.mean(0)
        if mean.mean() >= bright_min and (mean.max() - mean.min()) < 30 and smp.mean(1).std() < 25:
            drop[i] = True
    if drop.any():
        log(f'  {item}: removed {int(drop.sum())} floor triangles of the paved apron along the edge of the lot')
        P = dict(P, t=Pt[~drop])
    return P


_FOOT_BOX = [None]        # the footprint layer's extent for the proxy slab (what meets the road), set by write_parts


def _pad_gm(gm, mask, r):
    """The ground map on a grid r cells wider all round (nothing there yet); the 1 m mask comes along."""
    out = dict(gm)
    for k in ('g', 'floor', 'cover', 'model_cover', 'lot_open'):
        a = gm.get(k)
        if isinstance(a, np.ndarray) and a.shape == gm['g'].shape:
            out[k] = np.pad(a, r, constant_values=(np.nan if a.dtype.kind == 'f' and k == 'floor' else (0 if a.dtype.kind != 'b' else False)))
    for k in ('fine', 'dug_fine', 'solid_fine'):
        if isinstance(gm.get(k), np.ndarray):
            out[k] = np.pad(gm[k], r * FINE, constant_values=False)
    out['x0'] = gm['x0'] - r * gm['cell']
    out['z0'] = gm['z0'] - r * gm['cell']
    out['nx'] = gm['nx'] + 2 * r
    out['nz'] = gm['nz'] + 2 * r
    return out, np.pad(mask, r, constant_values=False)


def _colour_set(colors, cmask_img, emit, smooth):
    """The tint mask (colour mask in R) and, for a surface that glows all over, one light map per colour (the light takes the colour)."""
    m = np.asarray(cmask_img.convert('RGBA'), np.uint8)[..., 0]
    tm = np.zeros(m.shape + (4,), np.uint8)
    tm[..., 0] = m
    tm[..., 3] = 255
    emits = [None] * 4
    if emit is not None and smooth:
        em = np.asarray(emit.convert('RGB')).astype(np.float32) / 255.0
        mm = np.asarray(Image.fromarray(m).resize((em.shape[1], em.shape[0]), Image.BILINEAR)).astype(np.float32)[..., None] / 255.0
        lit = em.max(-1) > 0.15
        inside = float(((mm[..., 0] > 0.5) & lit).sum()) / max(float(lit.sum()), 1.0)
        if inside >= 0.9:                       # the glow lies inside the coloured area: it takes the colour
            lv = em.max(-1, keepdims=True)
            for k, c in enumerate(colors):
                n = np.asarray(c, np.float32) / max(max(c), 1e-3)
                out = em * (1 - mm) + lv * n[None, None, :] * mm
                emits[k] = Image.fromarray(np.clip(out * 255 + 0.5, 0, 255).astype(np.uint8), 'RGB')
    return {'colors': colors, 'mask': Image.fromarray(tm, 'RGBA'), 'emits': emits}


def write_parts(folder, item, log, main_v=None):
    """The recorded parts -> one mesh per (kind, texture set) plus the texture sets; <item>_parts.json lists them for the DLL.
    kinds: main (opaque), cut (alpha-clipped, two-sided: frames, fences), glass (the game's glass, tinted, two-sided)."""
    _FOOT_BOX[0] = None
    tex = os.path.join(folder, 'CS1Textures')
    _clean_item(tex, item)
    top = int(SET['max_texture'])
    sets, groups, order, varsets = {}, {}, [], {}
    for P in _PARTS:
        kind, texs = P['kind'], P['texs']
        if float(np.ptp(np.asarray(P['v'])[np.unique(np.asarray(P['t']))], axis=0).max()) < 0.05:
            continue                                   # a helper at the origin, nothing to see
        if kind == 'glass':
            if load_settings().get('drop_floor_glass', False):
                P = _drop_glass_on_floor(P, item, log)
            if not len(P['t']):
                continue
            # flat glass lying at ground level (a courtyard 'floor' of glass) only shows up as a dark mirror plane: drop it
            Pv, Pt = np.asarray(P['v'], np.float64), np.asarray(P['t'], np.int64)
            tv = Pv[Pt]
            flat = (tv[:, :, 1].max(1) < 1.0) & (np.ptp(tv[:, :, 1], axis=1) < 0.05)
            if flat.any():
                log(f'  {item}: removed {int(flat.sum())} flat ground-level glass triangles')
                P = dict(P, t=Pt[~flat])
                if not len(P['t']):
                    continue
            for tint, tsub in glass_clusters(P, texs):
                key = ('glass', json.dumps(tint, sort_keys=True))
                if key not in groups:
                    groups[key] = {'kind': 'glass', 'set': None, 'tint': tint, 'meshes': []}
                    order.append(key)
                groups[key]['meshes'].append(_compact(P['v'], P['n'], P['uv'], tsub))
            continue
        else:
            if 'BaseColor' in texs:
                if not SET.get('footprint'):                 # with the Footprint option nothing of the original model is ever deleted
                    P = _drop_outer_apron(P, texs['BaseColor'], item, log)
                if not len(P['t']):
                    continue
            if kind != 'cut' and _samples_hole(P, texs):
                kind = 'cut'                      # a few triangles (a sign plate, a grille) sample transparent texels of a big atlas: CS1 cuts them out
            albedo, normal, mask, cut, emit = finish_set(texs, kind, 'additive' in str(P.get('shader', '')).lower())
            kind = 'cut' if cut else 'main'
            sid = hashlib.md5(albedo.tobytes() + (mask.tobytes() if mask is not None else b'')).hexdigest()[:8]
            if P.get('vcolors') and kind == 'main' and sid not in varsets and 'ControlMask' in texs:
                try:
                    varsets[sid] = _colour_set(P['vcolors'], texs['ControlMask'], emit, P.get('smooth'))
                except Exception as ex:
                    log(f'  colour variations skipped: {ex}')
            if sid not in sets:
                sets[sid] = (albedo, normal, mask, emit)
            elif emit is not None and (len(sets[sid]) < 4 or sets[sid][3] is None):
                sets[sid] = (albedo, normal, mask, emit)
            glowp = _glow_params(P) if 'additive' in str(P.get('shader', '')).lower() else None
            uva = P.get('uvanim')
            key, tint = (kind, sid) + ((glowp,) if glowp else ()) + (('uv', uva) if uva else ()), None
        if key not in groups:
            groups[key] = {'kind': kind, 'set': sid, 'tint': tint, 'meshes': [], 'glow': glowp, 'uvanim': key[-1] if len(key) > 2 and len(key) > 1 and key[-2] == 'uv' else None}
            order.append(key)
        t_out = P['t']
        if groups[key].get('glow'):
            # CS1's additive shader draws both faces (Cull Off): a flat light plane (a logo, a sign) is seen from either side. The game's
            # materials cull back faces, so a plane facing the wrong way vanished: every triangle is added once more, reversed.
            ta = np.asarray(t_out)
            t_out = np.vstack([ta, ta[:, ::-1]])
        groups[key]['meshes'].append(_compact(P['v'], P['n'], P['uv'], t_out))
    gm = None
    if main_v is not None and len(main_v):
        try:
            gm = ground_map([(m[0], m[3]) for gp in groups.values() for m in gp['meshes']], main_v)
        except Exception as ex:                       # never lose a conversion over the ground map
            log(f'  ground map skipped: {ex}')
        foot = None
        if SET.get('footprint', False) and not zoned() and gm is not None:
            try:
                gm['g'] = close_dug(gm['g'])               # no terrain left standing inside an underground level
                foot = footprint_layer(gm, log)
            except Exception as ex:                   # never lose a conversion over the layer
                log(f'  footprint skipped: {ex}')
        if foot is not None:
            gm, ring = _pad_gm(gm, foot[2], FOOT_RING)      # the game feathers the levelled terrain at its border over several metres: the border
            for _ in range(FOOT_RING):                      # lies this far outside the envelope, so the ground never sinks under a grass slope there
                pad = np.pad(ring, 1, constant_values=False)
                h_, w_ = ring.shape
                ring = np.any(np.stack([pad[1 + dz:1 + dz + h_, 1 + dx:1 + dx + w_] for dz in (-1, 0, 1) for dx in (-1, 0, 1)]), axis=0)
            gm['hull1'] = np.pad(foot[2], FOOT_RING, constant_values=False)
            gm['cover'] = gm['model_cover'] | ring
            gm['lift'] = FOOT_LIFT
        dug = write_ground(folder, item, gm, log)
        if testmode():                                    # the footprint's outline: the lot under the building follows it, not its bounding box
            try:
                out_p = os.path.join(folder, 'CS1Textures', item + '_outline.txt')
                if foot is not None and len(foot) > 3 and foot[3] is not None:
                    with open(out_p, 'w', encoding='utf-8', newline='\n') as f:
                        for q in foot[3]:
                            f.write(f'{float(q[0]):.3f}\t{float(q[1]):.3f}\n')
                elif os.path.isfile(out_p):
                    os.remove(out_p)
            except Exception as ex:
                log(f'  outline not written: {ex}')
        if foot is not None and foot[0] is not None:
            sets[FOOTPRINT_SET] = footprint_set()
            key = ('main', FOOTPRINT_SET)
            groups[key] = {'kind': 'main', 'set': FOOTPRINT_SET, 'tint': None, 'meshes': [foot[0]], 'lift': FOOT_LIFT}
            order.append(key)
            for k2, g2 in groups.items():
                if k2 != key:
                    g2['lift'] = FOOT_LIFT
            _FOOT_BOX[0] = foot[1]
        elif SET.get('slab', False):
            fm = foundation_from_map(gm) if (dug or (gm is not None and _LOT.get('paved') is not None and _LOT['paved'].any())) else None
            sets[FOUNDATION_SET] = foundation_set()
            key = ('main', FOUNDATION_SET)
            groups[key] = {'kind': 'main', 'set': FOUNDATION_SET, 'tint': None, 'meshes': [fm if fm is not None else foundation_mesh(main_v)]}
            order.append(key)
        else:
            log('  slab: off (no concrete under the building)')
    files = {}
    for sid, st in sets.items():
        albedo, normal, mask = st[0], st[1], st[2]
        emit = st[3] if len(st) > 3 else None
        f = {'albedo': f'{item}_t{sid}_albedo.png'}
        _resize(albedo, top).save(os.path.join(tex, f['albedo']))
        if normal is not None:
            f['normal'] = f'{item}_t{sid}_normal.png'
            _resize(normal, top).save(os.path.join(tex, f['normal']))
        if mask is not None:
            f['mask'] = f'{item}_t{sid}_mask.png'
            _resize(mask, top).save(os.path.join(tex, f['mask']))
        if emit is not None:
            f['emit'] = f'{item}_t{sid}_emit.png'
            _resize(emit, top).save(os.path.join(tex, f['emit']))
        files[sid] = f
    colour_lines = []
    for sid, vs_ in varsets.items():
        if sid not in files:
            continue
        tm = f'{item}_t{sid}_tint.png'
        _resize(vs_['mask'], top).save(os.path.join(tex, tm))
        ems = []
        for k, em in enumerate(vs_['emits']):
            if em is None:
                ems.append('-')
                continue
            fn = f'{item}_t{sid}_emit_v{k}.png'
            _resize(em, top).save(os.path.join(tex, fn))
            ems.append(fn)
        colour_lines.append('\t'.join(['V', sid, tm, *ems]))
        for c in vs_['colors']:
            colour_lines.append('\t'.join(['C', sid, *(repr(float(x)) for x in c)]))
    if colour_lines:
        with open(os.path.join(tex, item + '_colors.txt'), 'w', encoding='utf-8', newline='\n') as f:
            f.write('\n'.join(colour_lines) + '\n')
        log(f'  colour variations: {len(varsets)} texture set(s) take one of 4 CS1 colours per placed copy')
    parts, arrays, allv = [], {}, []
    for k, key in enumerate(order):
        gp = groups[key]
        vs, ns, us, ts, off = [], [], [], [], 0
        for v, n, uv, t in gp['meshes']:
            vs.append(v); ns.append(n if n is not None else np.zeros_like(v)); us.append(uv); ts.append(t + off)
            off += len(v)
        v, n, uv, t = np.concatenate(vs), np.concatenate(ns), np.concatenate(us), np.concatenate(ts)
        if gp.get('lift') and gp['set'] != FOOTPRINT_SET:   # Footprint: the building stands on its own ground layer, a little above the terrain
            v = v + np.array([0.0, float(gp['lift']), 0.0])
        if gp['kind'] != 'main':      # seen from both sides: a flipped copy
            t = np.concatenate([t, t[:, ::-1] + len(v)])
            v, n, uv = np.concatenate([v, v]), np.concatenate([n, -n]), np.concatenate([uv, uv])
            t = t.astype(np.int64)
        arrays[f'v{k}'], arrays[f'n{k}'], arrays[f'uv{k}'], arrays[f't{k}'] = v, n, uv, t
        allv.append(v)
        parts.append({'mesh': f'{item}_p{k}.fbx', 'kind': gp['kind'], 'set': gp['set'] or '', 'tint': gp['tint'] or {'r': 0, 'g': 0, 'b': 0, 'a': 0}, 'glow': gp.get('glow'), 'uvanim': gp.get('uvanim')})
    # plain text, tab separated (the DLL reads it without a JSON parser): P kind mesh set r g b a / S id albedo normal mask
    with open(os.path.join(tex, item + '_parts.txt'), 'w', encoding='utf-8', newline='\n') as f:
        for p in parts:
            t = p['tint']
            f.write('\t'.join(['P', p['kind'], p['mesh'], p['set'] or '-', *(repr(float(t[c])) for c in 'rgba'), p.get('glow') or '-', p.get('uvanim') or '-']) + '\n')
        for sid, fl in files.items():
            f.write('\t'.join(['S', sid, fl['albedo'], fl.get('normal', '-'), fl.get('mask', '-'), fl.get('emit', '-')]) + '\n')
    src = os.path.join(folder, 'Source', item)
    with open(os.path.join(src, 'parts.npz'), 'wb') as f:      # kept so a scale fix needs no reconversion
        np.savez_compressed(f, **arrays)
    return parts, arrays, sets


def emit_parts(folder, item, parts, arrays, scale):
    tex = os.path.join(folder, 'CS1Textures')
    for k in range(len(parts)):
        _write_group_fbx(tex, item, k, (arrays[f'v{k}'], arrays[f'n{k}'], arrays[f'uv{k}'], arrays[f't{k}']), scale)


def _save_box(src, box):
    p = os.path.join(src, 'foot_box.txt')
    if box is None:
        if os.path.isfile(p):
            os.remove(p)
        return
    with open(p, 'w', encoding='utf-8') as f:
        f.write(' '.join(repr(float(x)) for x in box))


def _load_box(src):
    p = os.path.join(src, 'foot_box.txt')
    try:
        return tuple(float(x) for x in open(p, encoding='utf-8').read().split())[:4] if os.path.isfile(p) else None
    except Exception:
        return None


def write_item(folder, item, main_v, parts, arrays, scale, log):
    src = os.path.join(folder, 'Source', item)
    os.makedirs(src, exist_ok=True)
    pv, pt, pn, puv = proxy_mesh(main_v, _FOOT_BOX[0])
    _save_box(os.path.join(folder, 'Source', item), _FOOT_BOX[0])
    cs2fbx.write_mesh_fbx(os.path.join(folder, 'Source', item, item + '.fbx'), item, pv * scale, pt, pn, puv)
    emit_parts(folder, item, parts, arrays, scale)
    allv = np.concatenate([arrays[f'v{k}'] for k in range(len(parts))] + [main_v])
    size = allv.max(0) - allv.min(0)
    prop_json = os.path.join(folder, 'Source', item + '.json')
    if zoned():                                   # not a prop: the CS1 Zoned mod reads CS1Textures itself
        if os.path.isfile(prop_json):
            os.remove(prop_json)
    else:
      with open(prop_json, 'w', encoding='utf-8') as f:
        json.dump({'name': item, 'category': 'prop', 'values': [
            {'key': 'mesh', 'value': f'{item}/{item}.fbx'},
            {'key': 'size', 'value': str(size_class(size))},
            {'key': 'placeable', 'value': 'true'},
            {'key': 'decoration', 'value': 'false'},
        ]}, f, indent=2)
    with open(os.path.join(src, 'mesh.npz'), 'wb') as f:      # footprint source (the main mesh's vertices)
        np.savez_compressed(f, v=main_v)
    kinds = ', '.join(f'{sum(1 for p in parts if p["kind"] == k)} {k}' for k in ('main', 'cut', 'glass') if any(p['kind'] == k for p in parts))
    log(f'  parts: {kinds} ({sum(len(arrays[f"t{k}"]) for k in range(len(parts)))} triangles)')
    return size



CATEGORIES = ('Residential', 'Commercial', 'Office', 'Industrial', 'Unique',
              'Elementary', 'HighSchool', 'University', 'Hospital', 'Police', 'Fire', 'Prison', 'Landfill', 'Recycling', 'Gas', 'Depot', 'Pump',   # the game's own services
              'Prop')   # Prop: a loose prop (no lot, no ground layer, no road snap)


def category_of(cs1_class):
    """The CS1 Zoned category of a CS1 building class ('Low Residential - Level1', 'High Commercial', 'Office - Level 2',
    'Industrial Farming', 'Monument Facility'...): monuments and landmarks are Unique; '' when CS1 gives it no zone
    (services, parks...: the player picks one in the game)."""
    c = (cs1_class or '').lower()
    if any(k in c for k in ('monument', 'landmark', 'unique', 'wonder')):
        return 'Unique'
    if 'residential' in c:
        return 'Residential'
    if 'office' in c:
        return 'Office'
    if any(k in c for k in ('commercial', 'tourist', 'leisure')):
        return 'Commercial'
    if any(k in c for k in ('industrial', 'farming', 'forestry', 'ore', 'oil')):
        return 'Industrial'
    return ''


def write_zoned(folder, item, work_folder, size, label, log, cs1_key=None):
    """<item>_zoned.txt for the CS1 Zoned mod: category, name, and the CS1 lot (metres) the building stands on."""
    info = {}
    try:
        with open(os.path.join(work_folder, 'cs2.json'), encoding='utf-8') as f:
            info = json.load(f)
    except Exception:
        pass
    pick = SET.get('zone_category', 'auto')
    cat = pick if pick in CATEGORIES else category_of(info.get('cs1_class', ''))
    lot = info.get('lot') or []
    w = float(lot[0]) * 8 if len(lot) == 2 else float(size[0])     # CS1 cells are 8 m
    d = float(lot[1]) * 8 if len(lot) == 2 else float(size[2])
    with open(os.path.join(folder, 'CS1Textures', item + '_zoned.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(f'category\t{cat or "Unsorted"}\nlabel\t{label}\nwidth\t{w:.1f}\ndepth\t{d:.1f}\nheight\t{float(size[1]):.1f}\n'
                f'cs1class\t{info.get("cs1_class", "")}\n')
        tg = findit_tags(cs1_key)
        if tg:
            f.write('tags\t' + ' '.join(tg) + '\n')               # the player's Find It tags: CS1 Zoned makes them its own tags on first load
    if tg:
        log('  tags from Find It: ' + ', '.join(tg))
    if cat == 'Prop':
        log('  prop: no ground layer, no concrete slab; the game places it as a loose prop')
    log(f'  -> {cat or "unsorted (CS1 gives it no zone: pick its category in the game)"}, lot {w:.0f} x {d:.0f} m')


_LOT = {}


def read_lot(crp_path, log):
    """The lot's painted ground, as the CS1 building states it: m_cellSurfaces (one value per 8 m lot cell: 0 none, 1 ruined,
    2/3 pavement, 4 gravel, 5 weak ruin, 6 clear, 7 field), m_fullPavement and m_fullGravel. -> dict(w, l, paved (l, w) bool) or {}."""
    import struct
    try:
        pkg = cs1crp.Package(crp_path)
        objs = [e for e in pkg.entries if e.type == cs1crp.T_OBJECT]
        main = [e for e in objs if e.name == pkg.main_name + '_Data'] or objs
        for e in main:
            rw, rl = pkg._field(e, 'm_cellWidth'), pkg._field(e, 'm_cellLength')
            if rw is None or rl is None:
                continue
            w, l = rw.i32(), rl.i32()
            if not (0 < w <= 32 and 0 < l <= 32):
                continue
            paved = np.zeros((l, w), bool)
            rf = pkg._field(e, 'm_fullPavement'); rg = pkg._field(e, 'm_fullGravel')
            full = any(r is not None and bool(pkg.data[r.p]) for r in (rf, rg))
            rs = pkg._field(e, 'm_cellSurfaces')
            if rs is not None:
                n = rs.i32()
                if n == w * l:
                    vals = np.array(struct.unpack('<%di' % n, bytes(pkg.data[rs.p:rs.p + 4 * n])), np.int64).reshape(l, w)
                    paved = np.isin(vals, (2, 3, 4))
            if full:
                paved[:] = True
            if paved.any():
                log(f'  lot: {int(paved.sum())} of {w * l} lot cells ({w} x {l}, 8 m) are paved in CS1: the whole lot gets the pavement')
            return {'w': w, 'l': l, 'paved': paved}
    except Exception as ex:
        log(f'  lot surfaces not read: {ex}')
    return {}


def write_icon(crp_path, folder, item, log):
    """The CS1 picture of the building (the .crp's Snapshot, else its SteamPreview) -> <item>_icon.png, 256 x 256 with
    transparent padding, proportions kept. The mod puts it on the building's toolbar button. A blank picture is skipped."""
    import io
    try:
        pkg = cs1crp.Package(crp_path)
    except Exception as ex:
        log(f'  icon: {ex}')
        return False
    best = None
    for suffix in ('_Snapshot', '_SteamPreview'):
        for e in pkg.entries:
            if not e.name.endswith(suffix):
                continue
            d = bytes(pkg.data[e.offset:e.offset + e.size])
            i = max(d.find(b'\x89PNG'), d.find(b'\xff\xd8'))
            if d.find(b'\x89PNG') >= 0 and d.find(b'\xff\xd8') >= 0:
                i = min(d.find(b'\x89PNG'), d.find(b'\xff\xd8'))
            if i < 0:
                continue
            try:
                im = Image.open(io.BytesIO(d[i:])).convert('RGB')
            except Exception:
                continue
            if np.asarray(im).std() < 2.0:
                continue                                  # blank (the author never made a picture)
            best = im
            break
        if best is not None:
            break
    out = os.path.join(folder, 'CS1Textures', item + '_icon.png')
    if best is None:
        log('  icon: the .crp has no picture, the game draws its own')
        if os.path.isfile(out):
            os.remove(out)
        return False
    side = 256
    w, h = best.size
    sc = side / max(w, h)
    im = best.resize((max(1, round(w * sc)), max(1, round(h * sc))), Image.LANCZOS)
    canvas = Image.new('RGBA', (side, side), (0, 0, 0, 0))
    canvas.paste(im, ((side - im.size[0]) // 2, (side - im.size[1]) // 2))
    canvas.save(out)
    log(f'  icon: the CS1 picture ({w} x {h}) is the building\'s toolbar icon')
    return True


def size_summary(folder, item, crp, since):
    """One log line: the CS1 asset's size next to what the conversion wrote for it (textures, meshes, source and text files)."""
    def mb(n):
        return f'{n / 1048576:.1f} MB'
    orig = os.path.getsize(crp)
    conv = 0
    tex = os.path.join(folder, 'CS1Textures')
    if os.path.isdir(tex):
        for f in os.listdir(tex):
            fp = os.path.join(tex, f)
            if f.startswith(item + '_') and os.path.getmtime(fp) >= since:      # only what this conversion wrote, not older files of the same name
                conv += os.path.getsize(fp)
    src = os.path.join(folder, 'Source')
    for root in (os.path.join(src, item),):
        for dp, _, fs in os.walk(root):
            conv += sum(os.path.getsize(os.path.join(dp, f)) for f in fs if os.path.getmtime(os.path.join(dp, f)) >= since)
    sj = os.path.join(src, item + '.json')
    if os.path.isfile(sj) and os.path.getmtime(sj) >= since:
        conv += os.path.getsize(sj)
    change = (conv - orig) / orig * 100 if orig else 0
    return f'size: CS1 {mb(orig)} -> CSM {mb(conv)} ({change:+.0f}%)'


def convert_crp(path, cs1_key=None, log=print):
    """Converts one .crp into the mod. -> item name, or None."""
    _OVR['dir'] = override_dir(path)
    try:
        if os.path.isdir(_OVR['dir']) and os.listdir(_OVR['dir']):
            log(f'  pictures swapped for this asset: {len(os.listdir(_OVR["dir"]))} override file(s)')
        return _convert_crp_ovr(path, cs1_key, log)
    finally:
        _OVR['dir'] = None


def _convert_crp_ovr(path, cs1_key=None, log=print):
    if SET.get('zone_category') == 'Prop' and (SET.get('footprint') or SET.get('slab')):
        # a prop stands on whatever ground it is put on: no footprint layer and no concrete slab under it
        saved = (SET.get('footprint'), SET.get('slab'))
        SET['footprint'] = SET['slab'] = False
        try:
            return _convert_crp(path, cs1_key, log)
        finally:
            SET['footprint'], SET['slab'] = saved
    return _convert_crp(path, cs1_key, log)


def write_lights(folder, item, log, crp_path=None):
    """CS1Textures\\<item>_lights.txt: one line per light, 'kind x y z' (model space, metres). The mod turns each into a lamp
    of the game's own street-lamp system, lit at night where the CS1 prop's light effect was."""
    p = os.path.join(folder, 'CS1Textures', item + '_lights.txt')
    lights = []
    try:
        pk = next((p for p in reversed(_PKGS) if crp_path is None or os.path.abspath(p._crp_path) == os.path.abspath(crp_path)), None)
        lights = pk.lights() if pk else []
    except Exception as ex:
        log(f'  lights: not read ({ex})')
    sc = float(SET['fbx_scale'])
    if not lights:
        if os.path.isfile(p):
            os.remove(p)
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fx = light_effects()
    with open(p, 'w', encoding='utf-8') as f:
        for name, x, y, z, dx, dy, dz in lights:
            f.write(f'{name}\t{x * sc:.3f}\t{y * sc:.3f}\t{z * sc:.3f}\t{dx:.4f}\t{dy:.4f}\t{dz:.4f}\n')
    try:
        import shutil
        shutil.copyfile(_FX_FILE, os.path.join(folder, 'CS1Textures', 'lightfx.txt'))     # CS1's light effects, for the mod
    except OSError as ex:
        log(f'  lights: lightfx.txt not copied ({ex})')
    kinds = {}
    for name, *_ in lights:
        kinds[name] = kinds.get(name, 0) + 1
    unknown = sorted(n for n in kinds if n not in fx)
    log(f'  lights: {len(lights)} prop lights (' + ', '.join(f'{n} {k}' for k, n in sorted(kinds.items())) + ')')
    if unknown:
        log('  lights: no CS1 data for ' + ', '.join(unknown) + ' (left out in the game)')


def write_lod(folder, item, name, work_folder, log):
    """The CS1 asset's own LOD (the far model its creator made, about 3 % of the main triangles, with its own small textures).
    CS1toCS2 already converts it (<name>_LOD2.fbx + _LOD2_*.png in its work folder); it is saved next to the building as
    <item>_lod.fbx and <item>_lod_*.png, and listed in <item>_parts.txt on an 'L' line. The mod hands it to the game as the far
    model of the building. No LOD of its own (or one that covers less than half of the building): nothing is written."""
    tex = os.path.join(folder, 'CS1Textures')
    cap = _captured.get(name + '_LOD2')
    base = os.path.join(work_folder, name + '_LOD2_BaseColor.png')
    if cap is None or not os.path.isfile(base):
        log('  LOD: none (the CS1 asset has no LOD of its own that covers the building): the full model is drawn at every distance')
        return
    v, t, n, uv = cap
    t = np.asarray(t, np.int64).reshape(-1, 3)
    if len(t) < 4:
        log('  LOD: the CS1 LOD is empty, not used')
        return
    v = np.asarray(v, np.float64); uv = np.asarray(uv, np.float64)
    if n is None or len(n) != len(v):
        n = np.zeros_like(v)
        fn = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
        for k in range(3):
            np.add.at(n, t[:, k], fn)
        ln = np.linalg.norm(n, axis=1, keepdims=True)
        n = np.where(ln > 1e-9, n / np.maximum(ln, 1e-9), np.array([0.0, 1.0, 0.0]))
    texs = {}
    for k in ('BaseColor', 'Normal', 'MaskMap', 'Emissive'):
        pth = os.path.join(work_folder, f'{name}_LOD2_{k}.png')
        if os.path.isfile(pth):
            im = Image.open(pth); im.load(); texs[k] = im
    alb, nor, msk, cut, emit = finish_set(texs, 'main')
    top = int(SET['max_texture'])
    sc = float(SET['fbx_scale'])
    cs2fbx.write_mesh_fbx(os.path.join(tex, item + '_lod.fbx'), item + '_LOD', v * sc, t, n, uv, material=False)
    _resize(alb, top).save(os.path.join(tex, item + '_lod_albedo.png'))
    fn_n = fn_m = fn_e = '-'
    if nor is not None:
        fn_n = item + '_lod_normal.png'; _resize(nor, top).save(os.path.join(tex, fn_n))
    if msk is not None:
        fn_m = item + '_lod_mask.png'; _resize(msk, top).save(os.path.join(tex, fn_m))
    if emit is not None:
        fn_e = item + '_lod_emit.png'; _resize(emit, top).save(os.path.join(tex, fn_e))
    with open(os.path.join(tex, item + '_parts.txt'), 'a', encoding='utf-8', newline='\n') as f:
        f.write('\t'.join(['L', item + '_lod.fbx', item + '_lod_albedo.png', fn_n, fn_m, fn_e, '1' if cut else '0']) + '\n')
    log(f'  LOD: the CS1 asset\'s own far model, {len(t)} triangles, own textures {alb.size[0]} x {alb.size[1]} px')



def _convert_crp(path, cs1_key=None, log=print):
    global _OWN_NAME
    prev = _OWN_NAME
    try:
        return _convert_crp_body(path, cs1_key, log)
    finally:
        _OWN_NAME = prev


def _convert_crp_body(path, cs1_key=None, log=print):
    global _OWN_NAME
    started = time.time() - 2
    folder = None if (own_mod() and per_building() and not _OWN_NAME) else ensure_mod(log)      # own mod: the building's own mod, made once its name is known
    _captured.clear()
    _PKGS.clear()
    _PARTS.clear()
    os.makedirs(WORK, exist_ok=True)
    made = cs2conv.convert_file(path, WORK, False, log=lambda s: log('  ' + s if s else s), cs1_key=cs1_key)
    if not made:
        return None
    work_folder = made[0]
    name = os.path.basename(work_folder)
    if name not in _captured or not _PARTS:
        log(f'  {name}: no main mesh came out')
        return None
    item = item_name(name)
    if folder is None:
        label0 = name
        try:
            with open(os.path.join(work_folder, 'source.json'), encoding='utf-8') as f:
                label0 = json.load(f).get('asset') or name
        except Exception:
            pass
        _OWN_NAME = (str(label0).strip() or name)
        folder = ensure_mod(log)
    _LOT.clear(); _LOT.update(read_lot(path, log))
    os.makedirs(os.path.join(folder, 'Source', item), exist_ok=True)
    parts, arrays, sets = write_parts(folder, item, log, _captured[name][0])
    try:
        write_lod(folder, item, name, work_folder, log)
    except Exception as ex:                        # never lose a conversion over the far model
        log(f'  LOD: not written ({ex})')
    size = write_item(folder, item, _captured[name][0], parts, arrays, float(SET['fbx_scale']), log)
    write_icon(path, folder, item, log)
    write_lights(folder, item, log, path)
    if zoned() or testmode():
        label = name
        try:
            with open(os.path.join(work_folder, 'source.json'), encoding='utf-8') as f:
                label = json.load(f).get('asset') or name
        except Exception:
            pass
        write_zoned(folder, item, work_folder, size, label, log, cs1_key)
    src_json = os.path.join(work_folder, 'source.json')
    if os.path.isfile(src_json):
        shutil.copy2(src_json, os.path.join(folder, 'Source', item, 'source.json'))
    preview = os.path.join(folder, 'preview.png')
    if own_mod() and not os.path.isfile(preview):
        try:                                  # the building's own picture, kept in proportion, on a calm dark square
            ic = os.path.join(folder, 'CS1Textures', item + '_icon.png')
            if os.path.isfile(ic):
                im = Image.open(ic).convert('RGBA')
                k = min(448 / im.size[0], 448 / im.size[1])
                im = im.resize((max(1, round(im.size[0] * k)), max(1, round(im.size[1] * k))), Image.LANCZOS)
                sq = Image.new('RGBA', (512, 512), (13, 38, 48, 255))
                sq.alpha_composite(im, ((512 - im.size[0]) // 2, (512 - im.size[1]) // 2))
                sq.convert('RGB').save(preview)
        except Exception as ex:
            log(f'  preview picture: not made ({ex})')
    if not os.path.isfile(preview) and sets:
        next(v for k, v in sets.items() if k not in (FOUNDATION_SET, FOOTPRINT_SET))[0].convert('RGB').resize((512, 512)).save(preview)
    log(f'  -> {"building" if zoned() else "prop"} "{item}": {size[0]:.0f} x {size[2]:.0f} m, {size[1]:.0f} m high'
        + ('' if zoned() else f', size class {size_class(size)}'))
    try:
        log('  ' + size_summary(folder, item, path, started))
    except Exception:
        pass
    return item


# ----------------------------------------------------------------------------- building in the game
def game_exe():
    return os.path.join(SET['game'], 'Citystate Metropolis.exe')


def run_build(log=print):
    """Runs the game's -modbuild on the mod. -> report dict, or None."""
    folder = mod_folder()
    exe = game_exe()
    if not os.path.isfile(exe):
        log(f'Game not found at {exe}: set "game" in settings.json, then build in the game (Mods > Create > Build).')
        return None
    report = os.path.join(folder, 'build-report.json')
    if os.path.exists(report):
        os.remove(report)
    log('Building the packages in Citystate Metropolis (the game opens for 10-60 s)...')
    subprocess.run([exe, '-modbuild', folder, '-modreport', report])
    if not os.path.isfile(report):
        log('The game wrote no build report (did it crash, or is it already running? close it and convert again).')
        return None
    with open(report, encoding='utf-8-sig') as f:
        return json.load(f)


_DIMS = re.compile(r'(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)(?:\s*[x×]\s*(\d+(?:\.\d+)?))?\s*m\b')


def reported_size(details):
    """Largest dimension (m) the build report gives for a model, or None."""
    best = None
    for m in _DIMS.finditer(details or ''):
        d = max(float(g) for g in m.groups() if g)
        best = d if best is None else max(best, d)
    return best


def expected_size(item):
    p = os.path.join(mod_folder(), 'Source', item, 'mesh.npz')
    if not os.path.isfile(p):
        return None
    pv = proxy_mesh(np.load(p)['v'], _load_box(os.path.join(mod_folder(), 'Source', item)))[0]
    return float((pv.max(0) - pv.min(0)).max())


def rewrite_all(scale):
    folder = mod_folder()
    for item_json in os.listdir(os.path.join(folder, 'Source')):
        if not item_json.endswith('.json'):
            continue
        item = item_json[:-5]
        src = os.path.join(folder, 'Source', item)
        p = os.path.join(src, 'mesh.npz')
        if not os.path.isfile(p):
            continue
        pv = proxy_mesh(np.load(p)['v'], _load_box(src))
        cs2fbx.write_mesh_fbx(os.path.join(src, item + '.fbx'), item, pv[0] * scale, pv[1], pv[2], pv[3])
        pn = os.path.join(src, 'parts.npz')
        if os.path.isfile(pn):
            d = np.load(pn)
            emit_parts(folder, item, [None] * sum(1 for k in d.files if k.startswith('uv')), {k: d[k] for k in d.files}, scale)


_TOUCHED = []          # own mods written to in this run (one mod per building): only these are built


def build(log=print):
    """Builds every item; if the game reads the models at the wrong scale, fixes it once and builds again.
    Own mods (one per building): each mod written to in this run is built on its own."""
    global _OWN_NAME
    if not own_mod():
        return _build_one(log)
    folders = [f for f in _TOUCHED if os.path.isdir(os.path.join(f, 'Source'))]
    if not folders:
        log('Nothing to build: no mod of yours was written to.')
        return False
    ok_all = True
    prev = _OWN_NAME
    try:
        for f in folders:
            _OWN_NAME = os.path.basename(f)
            log(f'Building the mod "{_OWN_NAME}"...')
            ok_all = bool(_build_one(log)) and ok_all
    finally:
        _OWN_NAME = prev
        del _TOUCHED[:]
    return ok_all


def _build_one(log=print):
    rewrite_all(float(SET['fbx_scale']))          # footprint blocks follow the current shape rules for every item
    rep = run_build(log)
    if rep is None:
        return False
    ratios = []
    for it in rep.get('items', []):
        got, want = reported_size(it.get('details')), expected_size(it.get('name', ''))
        if got and want:
            ratios.append(got / want)
    if ratios:
        r = float(np.median(ratios))
        if r > 20 or r < 0.05:
            fix = 10 ** -round(np.log10(r))
            SET['fbx_scale'] = float(SET['fbx_scale']) * fix
            save_settings(SET)
            log(f'The game read the models {r:.0f}x their size: rewriting them at scale {SET["fbx_scale"]:g} and building again.')
            rewrite_all(SET['fbx_scale'])
            rep = run_build(log)
            if rep is None:
                return False
    ok = [i for i in rep.get('items', []) if i.get('ok')]
    bad = [i for i in rep.get('items', []) if not i.get('ok')]
    log(f'Built {len(ok)} buildings' + (f', {len(bad)} failed:' if bad else '.'))
    for i in bad:
        log(f'  {i.get("name")}: {i.get("error")}')
    with open(os.path.join(HERE, 'last_build_report.txt'), 'w', encoding='utf-8') as f:
        for i in rep.get('items', []):
            f.write(f'{i.get("name")}: {"ok" if i.get("ok") else "FAILED " + str(i.get("error"))}\n')
            for line in (i.get('details') or '').splitlines():
                f.write(f'    {line}\n')
    if ok:
        log('In the game: Mods > Installed > Save and Reload City, then find them in the prop tool.')
    return not bad


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('usage: python convert_csm.py <file.crp or folder> [--nobuild]')
        sys.exit(1)
    src = sys.argv[1]
    files = [src] if src.lower().endswith('.crp') else [
        os.path.join(r, f) for r, _, fs in os.walk(src) for f in fs if f.lower().endswith('.crp')]
    for p in files:
        try:
            convert_crp(p)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f'  FAILED: {e}')
    if '--nobuild' not in sys.argv:
        build()
