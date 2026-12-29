"""Find the .crp of each CS1 asset listed in Find It 2, so assets can be converted per tag.

Find It 2 keys are '<package>.<asset name>':
  workshop assets: package = workshop id -> <workshop>\\<id>\\*.crp
  local assets:    package = package name inside the .crp -> Addons\\Assets (any subfolder)
"""
import os
import re
import struct
import xml.etree.ElementTree as ET

LOCAL_ASSETS = os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Colossal Order', 'Cities_Skylines', 'Addons', 'Assets')
WORKSHOP = r'C:\Program Files (x86)\Steam\steamapps\workshop\content\255710'


def crp_header(path):
    """(package name, main asset name) from the start of a .crp, without reading the rest."""
    with open(path, 'rb') as f:
        b = f.read(4096)
    if b[:4] != b'CRAP':
        return None, None
    p = 6

    def s():
        nonlocal p
        n = sh = 0
        while True:
            c = b[p]
            p += 1
            n |= (c & 0x7F) << sh
            sh += 7
            if c < 0x80:
                break
        v = b[p:p + n].decode('utf-8', 'replace')
        p += n
        return v
    pkg = s()
    s()          # author
    p += 4       # package version
    main = s()
    return pkg, main


def read_tags(xml_path):
    """-> list of (key, [tags]) in file order."""
    return [(e.get('key') or '', (e.get('value') or '').split()) for e in ET.parse(xml_path).getroot()]


class Library:
    def __init__(self, local_dir=LOCAL_ASSETS, workshop_dir=WORKSHOP):
        self.local_dir, self.workshop_dir = local_dir, workshop_dir
        self._local = None

    def _index_local(self):
        self._local = {}
        if os.path.isdir(self.local_dir):
            for r, _, fs in os.walk(self.local_dir):
                for fn in fs:
                    if fn.lower().endswith('.crp'):
                        path = os.path.join(r, fn)
                        try:
                            pkg, main = crp_header(path)
                        except Exception:
                            continue
                        if pkg is not None:
                            self._local.setdefault(f'{pkg}.{main}', path)

    def find(self, key):
        """Path of the .crp for a Find It 2 key, or None if not installed/subscribed."""
        m = re.match(r'^(\d+)\.(.*)$', key)
        if m:
            folder = os.path.join(self.workshop_dir, m.group(1))
            if not os.path.isdir(folder):
                return None
            crps = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith('.crp')]
            for c in crps:
                try:
                    if crp_header(c)[1] == m.group(2):
                        return c
                except Exception:
                    pass
            return crps[0] if len(crps) == 1 else None
        if self._local is None:
            self._index_local()
        return self._local.get(key)
