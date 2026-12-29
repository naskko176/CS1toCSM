"""Asset browser (a panel of the main window): Find It 2 tags on the left, the assets of the picked tag (with conversion status) on the right."""
import os
import sys
import threading
import tkinter as tk
from tkinter import ttk

from library import read_tags       # from CS1toCS2
from status import CONVERTED, FAILED, MISSING

ICON = {CONVERTED: '✔ converted', MISSING: '✖ not found', FAILED: '⚠ failed', None: '○ to convert'}


class AssetBrowser(ttk.Frame):
    def __init__(self, parent, app, xml_path):
        super().__init__(parent)
        self.app = app
        self.xml_path = xml_path
        self.entries, self.also = self._one_per_item(read_tags(xml_path))
        self.lib = app.make_library()
        self._add_local_untagged()
        self._add_converted_untagged()
        self.found = {}            # key -> crp path or None (looked up once)
        self.tag = None
        self.by_tag = {}
        for key, tags in self.entries:
            for t in tags:
                self.by_tag.setdefault(t, []).append(key)

        self.tags_of = dict(self.entries)
        self.query = ''
        self.hits = {}
        self.after_id = None
        bar = ttk.Frame(self)
        bar.pack(fill='x', padx=6, pady=(6, 0))
        ttk.Label(bar, text='Find building:').pack(side='left')
        self.qvar = tk.StringVar()
        self.qbox = ttk.Entry(bar, textvariable=self.qvar)
        self.qbox.pack(side='left', fill='x', expand=True, padx=6)
        ttk.Button(bar, text='Clear', command=self.clear_search).pack(side='left')
        ttk.Button(bar, text='Scan', command=self.scan).pack(side='left', padx=(10, 0))
        self.only = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='Only converted', variable=self.only, command=self.on_filter).pack(side='left', padx=(10, 0))
        import convert_csm as _cc
        self.zone = tk.StringVar(value=self.ALLZONES)
        self.zbox = ttk.Combobox(bar, textvariable=self.zone, state='readonly', width=14,
                                 values=[self.ALLZONES] + list(_cc.CATEGORIES) + ['Unsorted'])
        self.zbox.pack(side='left', padx=(10, 0))
        self.zbox.bind('<<ComboboxSelected>>', lambda e: self.on_filter())
        self._zones = {}
        self.qvar.trace_add('write', lambda *a: self.schedule_search())
        self.qbox.bind('<Escape>', lambda e: self.clear_search())
        app.root.bind('<Control-f>', lambda e: (self.qbox.focus_set(), self.qbox.select_range(0, 'end'), 'break')[2])

        pan = ttk.PanedWindow(self, orient='horizontal')
        pan.pack(fill='both', expand=True, padx=6, pady=(6, 2))
        left = ttk.Frame(pan)
        self.tags = ttk.Treeview(left, columns=('n', 'done'), show='tree headings', selectmode='browse')
        self.tags.heading('#0', text='Tag')
        self.tags.heading('n', text='Assets')
        self.tags.heading('done', text='Converted')
        self.tags.column('#0', width=170)
        self.tags.column('n', width=55, anchor='e')
        self.tags.column('done', width=80, anchor='e')
        sb = ttk.Scrollbar(left, orient='vertical', command=self.tags.yview)
        self.tags.configure(yscrollcommand=sb.set)
        self.tags.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        pan.add(left, weight=1)

        right = ttk.Frame(pan)
        self.assets = ttk.Treeview(right, columns=('status', 'note', 'zone', 'other'), show='tree headings', selectmode='extended')
        self.sort_col, self.sort_rev = None, False        # a click on a column header sorts by it (again: reversed)
        self.head_text = {'#0': 'Asset (CS1)', 'status': 'Status', 'note': 'Note', 'zone': 'Zone', 'other': 'Other tags'}
        for c, t in self.head_text.items():
            self.assets.heading(c, text=t, command=lambda c=c: self.sort_by(c))
        self.assets.column('#0', width=280)
        self.assets.column('status', width=110)
        self.assets.column('note', width=180)
        self.assets.column('zone', width=90)
        self.assets.column('other', width=120)
        self.assets.tag_configure(CONVERTED, foreground='#1a7f37')
        self.assets.tag_configure(MISSING, foreground='#888888')
        self.assets.tag_configure(FAILED, foreground='#c0392b')
        sb2 = ttk.Scrollbar(right, orient='vertical', command=self.assets.yview)
        self.assets.configure(yscrollcommand=sb2.set)
        self.assets.pack(side='left', fill='both', expand=True)
        sb2.pack(side='right', fill='y')
        pan.add(right, weight=3)

        bottom = ttk.Frame(self)
        bottom.pack(fill='x', padx=6, pady=(0, 6))
        self.info = ttk.Label(bottom, text='Type a name above to find a building in every tag, or click a tag. Select assets with Ctrl / Shift + click.')
        self.info.pack(side='left')
        self.go = ttk.Button(bottom, text='Convert selected', command=self.convert_selected)
        self.go.pack(side='right')
        ttk.Button(bottom, text='Select all to convert', command=self.select_todo).pack(side='right', padx=6)
        self.tags.bind('<<TreeviewSelect>>', lambda e: self.show_tag())
        self.assets.bind('<Control-a>', lambda e: (self.assets.selection_set(self.assets.get_children()), 'break')[1])
        self.assets.bind('<Control-c>', lambda e: (self.copy_names(), 'break')[1])
        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_command(label='Copy name', command=self.copy_names)
        self.menu.add_command(label='Copy name and Steam ID', command=lambda: self.copy_names(True))
        self.menu.add_command(label='Search the name on the web', command=self.web_search)
        self.menu.add_command(label='Open the Steam Workshop page', command=self.open_workshop)
        self.assets.bind('<Button-3>', self.popup)
        self.assets.bind('<Button-2>', self.popup)
        self.refresh_tags()
        self.after(800, self.read_workshop)      # untagged Workshop items: found by name too (cached, only new folders are read)

    # ---- copying a name to search for it elsewhere
    @staticmethod
    def _one_per_item(entries):
        """One Workshop item is one building: its Find It rows (a second tower, a gatehouse...) collapse into one row, the one
        with the shortest name. Tags are merged; the other names stay searchable. Local assets are untouched."""
        import re
        rows = []                      # [key, tags] in the original order
        by_id = {}                     # workshop id -> row
        names = {}                     # workshop id -> every key of the item
        for key, tags in entries:
            m = re.match(r'^(\d+)\.', key)
            if not m:
                rows.append([key, list(tags)])
                continue
            pid = m.group(1)
            names.setdefault(pid, []).append(key)
            row = by_id.get(pid)
            if row is None:
                row = by_id[pid] = [key, list(tags)]
                rows.append(row)
                continue
            row[1].extend(t for t in tags if t not in row[1])
            if len(key) < len(row[0]):
                row[0] = key
        also = {}
        for pid, row in by_id.items():
            others = [k for k in names[pid] if k != row[0]]
            if others:
                also[row[0]] = others
        return [(k, t) for k, t in rows], also

    def popup(self, e):
        row = self.assets.identify_row(e.y)
        if row and row not in self.assets.selection():
            self.assets.selection_set(row)
        if self.assets.selection():
            self.menu.tk_popup(e.x_root, e.y_root)

    def _picked(self):
        out = []
        for k in self.assets.selection():
            pkg, asset = (k.split('.', 1) if '.' in k else ('', k))
            out.append((asset, pkg))
        return out

    def copy_names(self, with_id=False):
        rows = self._picked()
        if not rows:
            return
        text = '\n'.join(f'{a} [{p}]' if with_id and p else a for a, p in rows)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.info.config(text=f'Copied: {rows[0][0]}' + (f' (+{len(rows) - 1} more)' if len(rows) > 1 else ''))

    def web_search(self):
        import urllib.parse
        import webbrowser
        rows = self._picked()
        if rows:
            webbrowser.open('https://www.google.com/search?q=' + urllib.parse.quote(rows[0][0] + ' cities skylines'))

    def open_workshop(self):
        import webbrowser
        rows = [p for a, p in self._picked() if p.isdigit()]
        if rows:
            webbrowser.open('https://steamcommunity.com/sharedfiles/filedetails/?id=' + rows[0])

    def state(self, key):
        st = self.app.status.get(key)
        return (st.get('state'), st) if st else (None, {})

    ALL = '__all__'
    ALLZONES = 'All zones'

    def zone_of(self, k):
        """The category a converted asset was given (the 'category' line of its <item>_zoned.txt), '' if not converted / no file."""
        state, st = self.state(k)
        if state != CONVERTED:
            return ''
        item = os.path.basename((st.get('folder') or '').rstrip('/\\'))
        if not item:
            return ''
        if item not in self._zones:
            cat = ''
            try:
                import convert_csm as cc
                with open(os.path.join(cc.mod_folder(), 'CS1Textures', item + '_zoned.txt'), encoding='utf-8') as f:
                    for line in f:
                        if line.startswith('category\t'):
                            cat = line.split('\t', 1)[1].strip()
                            break
            except Exception:
                pass
            self._zones[item] = cat
        return self._zones[item]

    def schedule_search(self):
        if self.after_id:
            self.after_cancel(self.after_id)
        self.after_id = self.after(200, self.apply_search)

    def clear_search(self):
        self.qvar.set('')
        self.apply_search()

    def apply_search(self):
        self.after_id = None
        q = ' '.join(self.qvar.get().lower().split())
        if q == self.query:
            return
        self.query = q
        words = q.split()
        self.hits = {}                         # key -> True, for every matching asset
        for w in words:
            if w.isdigit() and len(w) >= 6:
                self.add_untagged(w)           # a Workshop id typed in: also finds an item that has no Find It tag
        if words:
            for k, tags in self.entries:
                hay = (k + ' ' + ' '.join(self.also.get(k, []))).lower()
                if all(w in hay for w in words):
                    self.hits[k] = True
        self.on_filter(force=True)

    def scan(self):
        """Look again at the disk: the Find It tags file and your Addons\\Assets folder (new, renamed or removed .crp files)."""
        try:
            self.entries, self.also = self._one_per_item(read_tags(self.xml_path))
        except Exception:
            pass                                   # tags file unreadable: keep the list we have
        try:
            self.app.sync_status()                 # converted assets deleted in the game's panel are no longer 'converted'
        except Exception:
            pass
        before = {k for k, _ in self.entries}
        self.lib = self.app.make_library()         # a fresh library: its local index is rebuilt on the next lookup
        self.found = {}
        self._zones = {}
        try:
            from library_csm import LibraryCSM
            LibraryCSM._names_cache.clear()
        except Exception:
            pass
        self._add_local_untagged()
        self._add_converted_untagged()
        self.tags_of = dict(self.entries)
        self.by_tag = {}
        for key, tags in self.entries:
            for t in tags:
                self.by_tag.setdefault(t, []).append(key)
        self.on_filter(force=True)
        new = [k for k, _ in self.entries if k not in before]
        self.info.config(text='Scan done: %d assets listed' % len(self.entries) + ('; %d untagged local asset(s) added.' % len(new) if new else '.'))
        self.read_workshop(rescan=True)

    def _add_local_untagged(self):
        """Every .crp of your own Addons\\Assets folder is listed, also the ones Find It has no entry (tag) for: under '(no Find It tag)'."""
        try:
            import convert_csm as cc
            from library import crp_header
            have = {k.split('.', 1)[0] for k, _ in self.entries}
            tag = '(no Find It tag)'
            for r, _, fs in os.walk(cc.local_assets_dir()):
                for fn in sorted(fs):
                    if not fn.lower().endswith('.crp'):
                        continue
                    path = os.path.join(r, fn)
                    try:
                        pkg, main = crp_header(path)
                    except Exception:
                        continue
                    if not pkg or pkg in have:
                        continue
                    have.add(pkg)
                    self.entries.append((f'{pkg}.{main or os.path.splitext(fn)[0]}', [tag]))
        except Exception:
            pass

    NOTAG = '(no Find It tag)'

    def _index(self, key):
        """Lists `key` (an asset Find It has no tag for) under '(no Find It tag)'."""
        self.entries.append((key, [self.NOTAG]))
        if hasattr(self, 'tags_of'):
            self.tags_of[key] = [self.NOTAG]
            self.by_tag.setdefault(self.NOTAG, []).append(key)

    def _known_keys(self):
        known = {k for k, _ in self.entries}
        for v in self.also.values():
            known.update(v)
        return known

    def _add_converted_untagged(self):
        """Every asset recorded as converted is listed, also one Find It has no tag for (it would otherwise never show under
        'Only converted' or a zone). -> how many were added."""
        n = 0
        try:
            known = self._known_keys()
            for key, st in list(self.app.status.data.items()):
                if st.get('state') == CONVERTED and key not in known:
                    known.add(key)
                    self._index(key)
                    n += 1
        except Exception:
            pass
        return n

    def read_workshop(self, rescan=False):
        """Reads the names of the Workshop items Find It does not list, in the background; they are found by name afterwards.
        The names are kept in workshop_names_csm.json: only new or changed files are read the next time."""
        if getattr(self, '_ws_busy', False):
            return
        self._ws_busy = True
        if rescan:
            self.info.config(text=self.info.cget('text') + '  Reading the Workshop folder...')
        threading.Thread(target=self._read_workshop, daemon=True).start()

    def _read_workshop(self):
        found = []
        try:
            import json
            import convert_csm as cc
            from library import crp_header
            wd = cc.SET['workshop_dir']
            cache_file = os.path.join(os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__)), 'workshop_names_csm.json')
            try:
                with open(cache_file, encoding='utf-8') as f:
                    cache = json.load(f)
            except Exception:
                cache = {}
            fresh, dirty = {}, False
            have_pids = {k.split('.', 1)[0] for k, _ in list(self.entries) if '.' in k}
            for pid in os.listdir(wd):
                folder = os.path.join(wd, pid)
                if not pid.isdigit() or pid in have_pids or not os.path.isdir(folder):
                    continue
                for fn in sorted(os.listdir(folder)):
                    if not fn.lower().endswith('.crp'):
                        continue
                    path = os.path.join(folder, fn)
                    ck = pid + '/' + fn
                    try:
                        stt = os.stat(path)
                        sig = [int(stt.st_mtime), stt.st_size]
                    except OSError:
                        continue
                    old = cache.get(ck)
                    if old and old[:2] == sig:
                        name = old[2]
                    else:
                        try:
                            name = crp_header(path)[1] or os.path.splitext(fn)[0]
                        except Exception:
                            name = os.path.splitext(fn)[0]
                        dirty = True
                    fresh[ck] = sig + [name]
                    found.append(pid + '.' + name)
            if dirty or len(fresh) != len(cache):
                with open(cache_file, 'w', encoding='utf-8') as f:
                    json.dump(fresh, f)
        except Exception:
            found = []
        try:
            self.after(0, lambda: self._apply_workshop(found))
        except Exception:
            self._ws_busy = False

    def _apply_workshop(self, keys):
        self._ws_busy = False
        known = self._known_keys()
        n = 0
        for key in keys:
            if key not in known:
                known.add(key)
                self._index(key)
                n += 1
        if n:
            self.refresh_tags()
            self.on_filter(force=True)
            self.info.config(text=f'{n} Workshop item(s) without a Find It tag added under "{self.NOTAG}": they can be found by name.')

    def add_untagged(self, pid):
        """An item of the Workshop folder that Find It does not list (no tag): added to the list so it can be found by its id."""
        try:
            if any(k.startswith(pid + '.') for k, _ in self.entries):
                return
            import convert_csm as cc
            from library import crp_header
            folder = os.path.join(cc.SET['workshop_dir'], pid)
            if not os.path.isdir(folder):
                return
            tag = '(no Find It tag)'
            for f in sorted(os.listdir(folder)):
                if not f.lower().endswith('.crp'):
                    continue
                try:
                    name = crp_header(os.path.join(folder, f))[1] or os.path.splitext(f)[0]
                except Exception:
                    name = os.path.splitext(f)[0]
                key = pid + '.' + name
                if key in self.tags_of:
                    continue
                self.entries.append([key, [tag]])
                self.tags_of[key] = [tag]
                self.by_tag.setdefault(tag, []).append(key)
        except Exception:
            pass

    def allmode(self):
        return bool(self.query) or self.only.get() or self.zone.get() != self.ALLZONES

    def keep(self, k):
        return (not self.query or k in self.hits) and (not self.only.get() or self.state(k)[0] == CONVERTED) and self.zone_ok(k)

    def zone_ok(self, k):
        z = self.zone.get()
        return z == self.ALLZONES or self.zone_of(k) == z

    def on_filter(self, force=False):
        """The search box or the 'Only converted' box changed: rebuild the tag list and the asset list."""
        self._add_converted_untagged()
        am = self.allmode()
        self.tag = self.ALL if am else None
        self.assets.heading('other', text='Tags' if am else 'Other tags')
        self.assets.column('other', width=260 if am else 120)
        self.refresh_tags()
        if am:
            self.tags.selection_set(self.ALL)
        self.assets.delete(*self.assets.get_children())
        self.show_tag()

    def view_keys(self):
        if self.tag in (None, self.ALL):
            base = [k for k, _ in self.entries] if self.allmode() else []
        else:
            base = self.by_tag.get(self.tag, [])
        return [k for k in base if self.keep(k)]

    def refresh_tags(self):
        sel = self.tags.selection()
        self.tags.delete(*self.tags.get_children())
        if self.allmode():
            allkeys = [k for k, _ in self.entries if self.keep(k)]
            self.tags.insert('', 'end', iid=self.ALL, text='(all converted)' if (self.only.get() or self.zone.get() != self.ALLZONES) and not self.query else '(all matches)',
                             values=(len(allkeys), ''))
            for t in sorted(self.by_tag):
                keys = [k for k in self.by_tag[t] if self.keep(k)]
                if keys:
                    done = sum(1 for k in keys if self.state(k)[0] == CONVERTED)
                    self.tags.insert('', 'end', iid=t, text=t, values=(len(keys), done or ''))
        else:
            for t in sorted(self.by_tag):
                keys = self.by_tag[t]
                done = sum(1 for k in keys if self.state(k)[0] == CONVERTED)
                self.tags.insert('', 'end', iid=t, text=t, values=(len(keys), done or ''))
        if sel and self.tags.exists(sel[0]):
            self.tags.selection_set(sel[0])
            self.tags.see(sel[0])

    def show_tag(self):
        sel = self.tags.selection()
        if not sel:
            if not self.allmode():
                return
            sel = (self.ALL,)
        self.tag = sel[0]
        self.fill_assets()
        keys = [k for k in self.view_keys() if k not in self.found][:400]
        if keys:
            view = (self.tag, self.query)
            threading.Thread(target=self._lookup, args=(view, keys), daemon=True).start()

    def _lookup(self, view, keys):
        for k in keys:
            if (self.tag, self.query) != view:      # the user moved on
                return
            try:
                self.found[k] = self.lib.find(k)
            except Exception:
                self.found[k] = None
        self.after(0, lambda: (self.tag, self.query) == view and self.fill_assets())

    def fill_assets(self):
        keep = set(self.assets.selection())
        self.assets.delete(*self.assets.get_children())
        keys = self.view_keys()
        tags_of = self.tags_of
        rows = []
        for k in keys:
            state, st = self.state(k)
            if state is None and k in self.found and self.found[k] is None:
                state = MISSING
            rows.append(({None: 0, FAILED: 1, CONVERTED: 2, MISSING: 3}[state], k, state, st))
        rows.sort(key=lambda r: r[0])          # to convert first, converted next, not found last
        if self.sort_col is not None:
            def cell(r):
                _, k, state, st = r
                asset = k.split('.', 1)[1] if '.' in k else k
                if self.sort_col == '#0':
                    return asset.casefold()
                if self.sort_col == 'status':
                    return (r[0], asset.casefold())
                if self.sort_col == 'note':
                    n = (st.get('folder', '') if state == CONVERTED else st.get('error', '') if state == FAILED else '')
                    return (os.path.basename(n).casefold() if state == CONVERTED else n.casefold(), asset.casefold())
                if self.sort_col == 'zone':
                    return (self.zone_of(k).casefold(), asset.casefold())
                return (' '.join(tags_of.get(k, [])).casefold(), asset.casefold())
            rows.sort(key=cell, reverse=self.sort_rev)
        for _, k, state, st in rows:
            asset = k.split('.', 1)[1] if '.' in k else k
            pkg = k.split('.', 1)[0] if '.' in k else ''
            note = (st.get('folder', '') if state == CONVERTED else
                    st.get('error', '') if state == FAILED else
                    'not installed / unsubscribed' if state == MISSING else '')
            note = os.path.basename(note) if state == CONVERTED else note
            other = ' '.join(t for t in tags_of.get(k, []) if self.allmode() or t != self.tag)
            label = asset + (f'   [{pkg}]' if pkg and pkg != asset else '')
            self.assets.insert('', 'end', iid=k, text=label, values=(ICON[state], note, self.zone_of(k), other),
                               tags=(state,) if state else ())
        for k in keep:
            if self.assets.exists(k):
                self.assets.selection_add(k)
        n = len(keys)
        done = sum(1 for k in keys if self.state(k)[0] == CONVERTED)
        miss = sum(1 for k in keys if self.state(k)[0] is None and self.found.get(k, 1) is None)
        if self.query:
            where = 'all tags' if self.tag == self.ALL else f'tag {self.tag}'
            extra = ' (converted only)' if self.only.get() else ''
            self.info.config(text=f'"{self.query}": {n} found in {where}{extra}, {done} converted, {miss} not found. '
                                  f'The "Tags" column shows where each one lives.')
        elif self.zone.get() != self.ALLZONES:
            self.info.config(text=f'Zone {self.zone.get()}: {n} converted assets' + '.')
        elif self.only.get():
            where = 'all tags' if self.tag == self.ALL else f'tag {self.tag}'
            self.info.config(text=f'Converted only: {n} assets in {where}.')
        else:
            self.info.config(text=f'{self.tag}: {n} assets, {done} converted, {miss} not found')

    def sort_by(self, col):
        if self.sort_col == col:
            self.sort_rev = not self.sort_rev
        else:
            self.sort_col, self.sort_rev = col, False
        for c, t in self.head_text.items():
            self.assets.heading(c, text=t + (('  ▼' if self.sort_rev else '  ▲') if c == self.sort_col else ''))
        self.fill_assets()

    def select_todo(self):
        todo = [k for k in self.assets.get_children() if self.state(k)[0] is None and self.found.get(k, 1) is not None]
        self.assets.selection_set(todo)

    def convert_selected(self):
        keys = list(self.assets.selection())
        if not keys:
            self.info.config(text='Select one or more assets first (Ctrl / Shift + click).')
            return
        self.go.config(state='disabled')
        self.app.start_keys(keys, on_done=self.after_convert)

    def after_convert(self):
        self._zones = {}
        self.go.config(state='normal')
        self.refresh_tags()
        self.fill_assets()
