"""Asset lookup for the Find It keys. Same as CS1toCS2's, plus a fallback for your own (local) assets.

A Find It key is '<package>.<asset display name>' (e.g. 'm101v2.Marina 101 V2'), but a local .crp's header only holds the
package name and its own file-style main name ('m101v2'), so the display name never matches. When the exact lookup fails,
the package name alone is used: if exactly one local .crp has that package name, that is the asset.
"""
import os
import re

from library import Library, crp_header     # from CS1toCS2


class LibraryCSM(Library):
    def _index_packages(self):
        self._by_pkg = {}
        if self._local is None:
            self._index_local()
        if os.path.isdir(self.local_dir):
            for r, _, fs in os.walk(self.local_dir):
                for fn in fs:
                    if fn.lower().endswith('.crp'):
                        path = os.path.join(r, fn)
                        try:
                            pkg, _main = crp_header(path)
                        except Exception:
                            continue
                        if pkg:
                            self._by_pkg.setdefault(pkg, []).append(path)

    _names_cache = {}

    @classmethod
    def _display_names(cls, path):
        """The names a .crp carries for itself in its table of contents ('<name>_Snapshot', '_SteamPreview', '_Locale', '_Data'):
        Find It lists a building by that name, which can differ from the file's own name. Reads only the header."""
        if path in cls._names_cache:
            return cls._names_cache[path]
        names = set()
        try:
            from crp import Reader
            for size in (1 << 18, 1 << 20, 1 << 22):
                with open(path, 'rb') as f:
                    data = f.read(size)
                try:
                    r = Reader(data)
                    r.p = 6
                    r.string(); r.string(); r.u32(); r.string()
                    n = r.i32()
                    r.i64()
                    for _ in range(n):
                        nm = r.string(); r.string(); r.i32(); r.i64(); r.i64()
                        for suf in ('_Snapshot', '_SteamPreview', '_Locale', '_Data'):
                            if nm.endswith(suf):
                                names.add(nm[:-len(suf)])
                    break
                except Exception:
                    names = set()
                    continue
        except Exception:
            pass
        cls._names_cache[path] = names
        return names

    def _workshop_guess(self, key):
        """A workshop package with several .crp files whose display name (Find It) is not the file's own name, e.g. '...C座'
        for the file '...C塔'. The package is installed; pick the file whose name is clearly the closest, else None."""
        import difflib
        pid, name = key.split('.', 1)
        folder = os.path.join(self.workshop_dir, pid)
        if not os.path.isdir(folder):
            return None
        norm = lambda t: re.sub(r'[\s_\-.]+', '', t).lower()
        want = norm(name)
        scored = []
        for f in os.listdir(folder):
            if not f.lower().endswith('.crp'):
                continue
            path = os.path.join(folder, f)
            names = [norm(os.path.splitext(f)[0])] + [norm(x) for x in self._display_names(path)]
            try:
                names.append(norm(crp_header(path)[1] or ''))
            except Exception:
                pass
            names = [n for n in names if n]
            if want in names:
                return path
            scored.append((max(difflib.SequenceMatcher(None, want, n).ratio() for n in names), path))
        scored.sort(reverse=True)
        if scored and scored[0][0] >= 0.8 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.1):
            return scored[0][1]
        return None

    def _main_of_package(self, pid):
        """One Workshop item, one building: the item's biggest .crp is the building (the others are extras the author put in the
        same item, such as a second tower, a gatehouse or a wall). None if the item has no .crp."""
        folder = os.path.join(self.workshop_dir, pid)
        if not os.path.isdir(folder):
            return None
        crps = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith('.crp')]
        return max(crps, key=os.path.getsize) if crps else None

    def find(self, key):
        m = re.match(r'^(\d+)\.', key)
        if m:
            main = self._main_of_package(m.group(1))
            if main:
                return main
        path = Library.find(self, key)
        if path:
            return path
        if re.match(r'^\d+\.', key):                    # a workshop key: the base class found nothing
            return self._workshop_guess(key)
        if getattr(self, '_by_pkg', None) is None:
            self._index_packages()
        hits = self._by_pkg.get(key.split('.', 1)[0], [])
        return hits[0] if len(hits) == 1 else None
