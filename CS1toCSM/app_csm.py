"""CS1 -> Citystate Metropolis converter: pick Find It tags (or .crp files), press Convert."""
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import convert_csm as cc
from library_csm import LibraryCSM
from status import Status, CONVERTED, MISSING, FAILED   # from CS1toCS2

HERE = os.path.dirname(os.path.abspath(__file__))


class App:
    """One window: settings on top, the CS1 assets by Find It tag in the middle, the log at the bottom."""
    def __init__(self, root):
        self.root = root
        root.title('CS1 → Citystate Metropolis converter')
        root.geometry('1250x850')
        self.q = queue.Queue()
        self.browser = None
        self.on_done = None
        self.status = Status(os.path.join(HERE, 'status_csm.json'))     # its own file: CS1toCS2's stays untouched

        top = ttk.Frame(root)
        top.pack(fill='x', padx=8, pady=(6, 2))
        ttk.Button(top, text='Folders…', command=self.folders_dialog).pack(side='left')
        ttk.Button(top, text='Convert .crp files…', command=self.pick_files).pack(side='left', padx=6)
        ttk.Button(top, text='Pictures…', command=self.pictures_dialog).pack(side='left')
        ttk.Button(top, text='Meshes…', command=self.meshes_dialog).pack(side='left', padx=6)
        ttk.Button(top, text='New building…', command=self.new_building_dialog).pack(side='left')
        # what the buildings become: zoned buildings (CSMzoned mod, or your own mod that CSMzoned draws) or props (CS1 Buildings mod), and their category
        self.kinds = {'Zoned building (CSMzoned)': 'one', 'To be shared on the Workshop': 'own'}
        if cc.SET.get('import_as') in ('test', 'prop'):          # the Test and Prop choices are gone: a saved choice of them becomes Zoned
            cc.SET['import_as'] = 'zoned'
        self.kind = ttk.Combobox(top, state='readonly', width=28, values=list(self.kinds))
        self.kind.set('To be shared on the Workshop' if not cc.SET.get('one_folder', True) else 'Zoned building (CSMzoned)')
        self.kind.bind('<<ComboboxSelected>>', lambda e: self.save_kind())
        ttk.Label(top, text='Import as').pack(side='left', padx=(14, 0))
        self.kind.pack(side='left', padx=(4, 14))      # either way the buildings go into a mod of yours, never into CSMzoned
        ttk.Label(top, text='Category').pack(side='left')
        self.cats = ['From CS1'] + list(cc.CATEGORIES)
        self.cat = ttk.Combobox(top, state='readonly', width=14, values=self.cats)
        z = cc.SET.get('zone_category', 'auto')
        self.cat.set(z if z in cc.CATEGORIES else 'From CS1')
        self.cat.bind('<<ComboboxSelected>>', lambda e: self.save_kind())
        self.cat.pack(side='left', padx=4)
        self.slab = tk.BooleanVar(value=bool(cc.SET.get('slab', False)))
        cc.SET['footprint'] = True          # no control any more: the footprint ground layer is always on
        self.footprint = tk.BooleanVar(value=True)
        self.contrast = tk.StringVar(value=f"{float(cc.SET.get('night_contrast', 2.0)):g}")      # no control any more: the setting stays as saved (2 by default)

        body = ttk.Panedwindow(root, orient='vertical')
        body.pack(fill='both', expand=True, padx=8, pady=4)
        self.browser_box = ttk.Frame(body)
        body.add(self.browser_box, weight=4)
        logf = ttk.Labelframe(body, text='Log')
        self.log_box = tk.Text(logf, wrap='word', height=8)
        lsb = ttk.Scrollbar(logf, orient='vertical', command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=lsb.set)
        self.log_box.pack(side='left', fill='both', expand=True)
        lsb.pack(side='right', fill='y')
        body.add(logf, weight=1)
        self.out_label = ttk.Label(root, text=f'Output mod: {cc.mod_folder()}')
        self.out_label.pack(anchor='w', padx=8, pady=(0, 6))
        self.cat.config(state='readonly' if cc.testmode() else 'disabled')
        self.show_browser()
        root.after(100, self.poll)

    def show_browser(self):
        """The Find It browser in the middle of the window (rebuilt when the folders change)."""
        for w in self.browser_box.winfo_children():
            w.destroy()
        self.browser = None
        if not os.path.isfile(cc.findit_xml()):
            ttk.Label(self.browser_box, wraplength=900, justify='left',
                      text='Find It 2 tags not found: ' + cc.findit_xml() +
                           '\nUse "Folders…" to set the AppData folder or the tags file, or convert .crp files directly.'
                      ).pack(anchor='nw', padx=10, pady=10)
            return
        try:
            from browser_csm import AssetBrowser
            self.sync_status()
            self.browser = AssetBrowser(self.browser_box, self, cc.findit_xml())
            self.browser.pack(fill='both', expand=True)
        except Exception as e:
            ttk.Label(self.browser_box, text=f'Could not read the Find It tags: {e}').pack(anchor='nw', padx=10, pady=10)

    # ------------------------------------------------------------------ folders
    def sync_status(self):
        """Converted / not converted follows what is on disk: an asset deleted in the game's panel (its Source copy is gone) is
        no longer 'converted' here; one converted earlier is found again."""
        src = os.path.join(cc.mod_folder(), 'Source')
        d = self.status.data
        gone = []
        for key, st in d.items():
            if st.get('state') != CONVERTED:
                continue
            f = st.get('folder') or ''
            if not f:
                continue
            p = f if os.path.isabs(f) else os.path.join(src, f)
            if not os.path.isdir(p) and not (cc.own_mod() and not os.path.isabs(f) and any(os.path.isdir(os.path.join(sp, f)) for sp in cc.own_sources())):
                gone.append(key)
        for key in gone:
            del d[key]
        if gone:
            self.status.save()
        self.status.scan(src)
        if cc.own_mod():
            for sp in cc.own_sources():
                if os.path.abspath(sp) != os.path.abspath(src):
                    self.status.scan(sp)
        return len(gone)

    def make_library(self):
        return LibraryCSM(local_dir=cc.local_assets_dir(), workshop_dir=cc.SET['workshop_dir'])

    def save_kind(self):
        k = self.kinds[self.kind.get()]
        cc.SET['import_as'] = 'zoned'
        cc.SET['own_mod'] = True
        cc.SET['one_folder'] = (k == 'one')
        c = self.cat.get()
        cc.SET['zone_category'] = c if c in cc.CATEGORIES else 'auto'
        cc.save_settings(cc.SET)
        self.cat.config(state='readonly' if cc.testmode() else 'disabled')
        self.out_label.config(text=f'Output mod: {cc.mod_folder()}')
        self.sync_status()   # converted / not converted is per output mod
        if self.browser is not None:            # refreshed in place: the picked tag and the search stay
            self.browser.refresh_tags()
            self.browser.fill_assets()

    def save_contrast(self):
        try:
            v = min(4.0, max(0.5, float(self.contrast.get())))
        except ValueError:
            return
        cc.SET['night_contrast'] = v
        cc.save_settings(cc.SET)

    def save_footprint(self):
        cc.SET['footprint'] = bool(self.footprint.get())
        cc.save_settings(cc.SET)

    def save_slab(self):
        cc.SET['slab'] = bool(self.slab.get())
        cc.save_settings(cc.SET)

    def folders_dialog(self):
        win = tk.Toplevel(self.root)
        win.title('Folders')
        win.transient(self.root)
        win.resizable(True, False)
        rows = [
            ('workshop_dir', 'Steam Workshop folder',
             'CS1 workshop items: …\\steamapps\\workshop\\content\\255710 (it holds one numbered folder per item)'),
            ('appdata_dir', 'AppData folder',
             'The Windows AppData folder (it holds Local and LocalLow): Find It tags, your own CS1 assets, and the game mod folder'),
            ('findit_xml', 'Find It 2 tags file (FindItCustomTags.xml)',
             'Leave empty to use the one in the AppData folder (Local\\Colossal Order\\Cities_Skylines); pick it here if yours is elsewhere'),
            ('game', 'Citystate Metropolis folder',
             'The game\'s install folder (the one with Citystate Metropolis.exe): needed to build the mod packages'),
        ]
        vars_, notes = {}, {}
        win.columnconfigure(1, weight=1)
        for i, (key, title, hint) in enumerate(rows):
            ttk.Label(win, text=title, font=('', 9, 'bold')).grid(row=i * 3, column=0, columnspan=3, sticky='w', padx=10, pady=(10, 0))
            ttk.Label(win, text=hint, foreground='#666666', wraplength=640).grid(row=i * 3 + 1, column=0, columnspan=3, sticky='w', padx=10)
            v = tk.StringVar(value=cc.SET.get(key, ''))
            vars_[key] = v
            e = ttk.Entry(win, textvariable=v, width=70)
            e.grid(row=i * 3 + 2, column=0, columnspan=2, sticky='ew', padx=(10, 4), pady=(2, 0))
            ttk.Button(win, text='Browse…', command=lambda k=key, v=v: self.browse_folder(k, v)).grid(row=i * 3 + 2, column=2, padx=(0, 10), pady=(2, 0))
            notes[key] = ttk.Label(win, text='')
            notes[key].grid(row=len(rows) * 3 + i, column=0, columnspan=3, sticky='w', padx=10)
            v.trace_add('write', lambda *a: self.check_folders(vars_, notes))
        self.check_folders(vars_, notes)

        # your own mod: where "To be shared on the Workshop" writes the buildings you want to publish
        base = len(rows) * 6
        ttk.Label(win, text='Your own mod (to share your buildings on the Workshop)', font=('', 9, 'bold')).grid(row=base, column=0, columnspan=3, sticky='w', padx=10, pady=(14, 0))
        ttk.Label(win, text='Used by "Zoned building (CSMzoned)": the one mod folder of your own that holds all the buildings you convert (never the CSMzoned mod itself); the CSMzoned mod draws them. '
                            'Players subscribe to CSMzoned separately.',
                  foreground='#666666', wraplength=640).grid(row=base + 1, column=0, columnspan=3, sticky='w', padx=10)
        own_name = tk.StringVar(value=str(cc.SET.get('own_mod_name') or ''))
        ttk.Label(win, text='Name of your mod').grid(row=base + 2, column=0, sticky='w', padx=10, pady=(4, 0))
        ttk.Entry(win, textvariable=own_name, width=40).grid(row=base + 2, column=1, columnspan=2, sticky='ew', padx=(0, 10), pady=(4, 0))

        btns = ttk.Frame(win)
        btns.grid(row=base + 3, column=0, columnspan=3, sticky='e', padx=10, pady=10)

        def save():
            for key, v in vars_.items():
                cc.SET[key] = self.fix_folder(key, v.get().strip())
            cc.SET['own_mod_name'] = own_name.get().strip() or 'My CS1 Buildings'
            cc.save_settings(cc.SET)
            self.apply_folders()
            self.sync_status()
            win.destroy()

        def reset():
            for key, v in vars_.items():
                v.set(cc.DEFAULTS[key])

        ttk.Button(btns, text='Defaults', command=reset).pack(side='left', padx=4)
        ttk.Button(btns, text='Cancel', command=win.destroy).pack(side='left', padx=4)
        ttk.Button(btns, text='Save', command=save).pack(side='left', padx=4)

    def browse_folder(self, key, var):
        cur = var.get()
        start = cur if os.path.isdir(cur) else (os.path.dirname(cur) if os.path.isdir(os.path.dirname(cur)) else os.path.expanduser('~'))
        if key == 'findit_xml':
            d = filedialog.askopenfilename(initialdir=start, title='Pick FindItCustomTags.xml',
                                           filetypes=[('Find It tags', '*.xml'), ('All files', '*.*')])
        else:
            d = filedialog.askdirectory(initialdir=start, title='Pick the folder')
        if d:
            var.set(os.path.normpath(d))

    @staticmethod
    def fix_folder(key, path):
        """Forgive a folder picked one level off."""
        if not path:
            return cc.DEFAULTS[key]
        p = os.path.normpath(path)
        if key == 'findit_xml':
            if os.path.isdir(p):                                    # picked the folder that holds it
                q = os.path.join(p, 'FindItCustomTags.xml')
                return q if os.path.isfile(q) else p
            return p
        if key == 'appdata_dir':
            if os.path.basename(p).lower() in ('local', 'locallow', 'roaming'):
                p = os.path.dirname(p)                              # picked Local / LocalLow / Roaming
            elif not os.path.isdir(os.path.join(p, 'LocalLow')) and os.path.isdir(os.path.join(p, 'AppData', 'LocalLow')):
                p = os.path.join(p, 'AppData')                      # picked the user's home folder
        elif key == 'workshop_dir':
            for sub in (('content', '255710'), ('255710',), ('workshop', 'content', '255710'), ('steamapps', 'workshop', 'content', '255710')):
                q = os.path.join(p, *sub)
                if os.path.isdir(q):
                    return q                                        # picked Steam, steamapps, workshop or content
        return p

    def check_folders(self, vars_, notes):
        for key, v in vars_.items():
            p = self.fix_folder(key, v.get().strip())
            ok, msg = False, 'folder not found'
            if key == 'findit_xml':
                if not p:      # empty: the one in the AppData folder
                    base = self.fix_folder('appdata_dir', vars_['appdata_dir'].get().strip())
                    p = os.path.join(base, 'Local', 'Colossal Order', 'Cities_Skylines', 'FindItCustomTags.xml')
                    ok = os.path.isfile(p)
                    msg = 'using the AppData folder\'s file' if ok else 'not found in the AppData folder: pick the file here'
                else:
                    ok = os.path.isfile(p)
                    msg = 'found' if ok else 'file not found'
                notes[key].config(text=('✔ ' if ok else '✖ ') + msg, foreground='#1a7f37' if ok else '#c0392b')
                continue
            if os.path.isdir(p):
                if key == 'workshop_dir':
                    n = sum(1 for d in os.listdir(p) if d.isdigit())
                    ok, msg = n > 0, (f'found {n} workshop items' if n else 'no numbered item folders in it: pick …\\workshop\\content\\255710')
                elif key == 'appdata_dir':
                    ok = os.path.isdir(os.path.join(p, 'Local')) and os.path.isdir(os.path.join(p, 'LocalLow'))
                    tags = os.path.isfile(os.path.join(p, 'Local', 'Colossal Order', 'Cities_Skylines', 'FindItCustomTags.xml'))
                    msg = ('found Local and LocalLow' + ('' if tags else '; Find It tags file not found (Find It 2 must have saved tags)')) if ok else 'no Local / LocalLow folders in it'
                else:
                    ok = os.path.isfile(os.path.join(p, 'Citystate Metropolis.exe'))
                    msg = 'game found' if ok else 'Citystate Metropolis.exe is not in this folder'
            notes[key].config(text=('✔ ' if ok else '✖ ') + msg + (f'   (using {p})' if ok and p != os.path.normpath(v.get().strip()) else ''),
                              foreground='#1a7f37' if ok else '#c0392b')

    def apply_folders(self):
        """The folders changed: reload the Find It browser and the output path."""
        self.out_label.config(text=f'Output mod: {cc.mod_folder()}')
        self.show_browser()

    def meshes_dialog(self):
        """List the .fbx files of the selected, already converted building (parts, far model, whole model) with what each one is."""
        sel = list(self.browser.assets.selection()) if self.browser is not None else []
        if len(sel) != 1:
            what = 'No building is selected.' if not sel else f'{len(sel)} buildings are selected.'
            messagebox.showinfo('Meshes', f'{what} Select one converted building in the list first.')
            return
        key = sel[0]
        name = key.split('.', 1)[-1]
        st = self.status.data.get(key) or {}
        item = st.get('folder') or ''
        mod = cc.item_mod_folder(item) if item else cc.mod_folder()
        tex, src = os.path.join(mod, 'CS1Textures'), os.path.join(mod, 'Source', item)
        files = []                              # (path, what)
        if st.get('state') == CONVERTED and item:
            roles = {}
            try:
                with open(os.path.join(tex, item + '_parts.txt'), encoding='utf-8') as f:
                    for ln in f:
                        c = ln.rstrip('\n').split('\t')
                        if c[0] == 'P' and len(c) > 3:
                            roles[c[2]] = f'part: {c[1]}, texture set {c[3]}' + ('  (footprint slab)' if c[3] == 'f00dd002' else '')
                        elif c[0] == 'L' and len(c) > 1:
                            roles[c[1]] = 'far model (shown from a distance)'
            except OSError:
                pass
            try:
                for fn in sorted(os.listdir(tex)):
                    if fn.startswith(item + '_') and fn.lower().endswith('.fbx'):
                        files.append((os.path.join(tex, fn), roles.get(fn, '')))
            except OSError:
                pass
            try:
                for fn in sorted(os.listdir(src)):
                    if fn.lower().endswith('.fbx'):
                        files.append((os.path.join(src, fn), 'whole model'))
            except OSError:
                pass
        if not files:
            messagebox.showinfo('Meshes', f'"{name}" has not been converted yet, so it has no meshes to list.\n\nConvert it first, then press Meshes again.')
            return
        win = tk.Toplevel(self.root)
        win.title('Meshes of ' + name)
        ttk.Label(win, text=f'{name}  ({len(files)} files)\nDouble-click a file to open it in your 3D program.', justify='left').pack(anchor='w', padx=10, pady=8)
        tv = ttk.Treeview(win, columns=('size', 'what', 'folder'), height=min(14, len(files) + 1))
        tv.heading('#0', text='File'); tv.heading('size', text='Size'); tv.heading('what', text='What'); tv.heading('folder', text='Folder')
        tv.column('#0', width=300); tv.column('size', width=80, anchor='e'); tv.column('what', width=300); tv.column('folder', width=420)
        for pth, what in files:
            tv.insert('', 'end', iid=pth, text=os.path.basename(pth), values=(f'{os.path.getsize(pth) / 1024:.0f} KB', what, os.path.dirname(pth)))
        tv.pack(fill='both', expand=True, padx=10)

        prog = tk.StringVar(value=str(cc.SET.get('mesh_program') or ''))
        prow = ttk.Frame(win); prow.pack(fill='x', padx=10, pady=(8, 0))
        ttk.Label(prow, text='3D program:').pack(side='left')
        ttk.Label(prow, textvariable=prog).pack(side='left', padx=6)

        def pick_prog():
            f = filedialog.askopenfilename(parent=win, title='Pick your 3D program (Blender, 3ds Max, Maya...)',
                                           filetypes=[('Programs', '*.exe'), ('All files', '*.*')])
            if f:
                f = os.path.normpath(f)
                cc.SET['mesh_program'] = f
                try:
                    cc.save_settings(cc.SET)
                except Exception as ex:
                    messagebox.showwarning('Meshes', f'Could not save the choice: {ex}', parent=win)
                prog.set(f)

        def open_in_program(_e=None):
            cur = tv.selection()
            if not cur:
                return
            if not prog.get() or not os.path.isfile(prog.get()):
                pick_prog()
                if not prog.get() or not os.path.isfile(prog.get()):
                    return
            try:
                fbx = os.path.normpath(cur[0])
                if 'blender' in os.path.basename(prog.get()).lower():
                    # Blender treats a file on its command line as a .blend: it must be told to import the FBX instead
                    code = ('import bpy\n'
                            'f = ' + repr(fbx) + '\n'
                            'op = getattr(bpy.ops.wm, "fbx_import", None)\n'
                            'try:\n'
                            '    op(filepath=f)\n'
                            'except Exception:\n'
                            '    bpy.ops.import_scene.fbx(filepath=f)\n')
                    subprocess.Popen([prog.get(), '--python-expr', code])
                else:
                    subprocess.Popen([prog.get(), fbx])
            except Exception as ex:
                messagebox.showerror('Meshes', f'Cannot start the program: {ex}', parent=win)

        def reveal(_e=None):
            cur = tv.selection()
            if not cur:
                return
            try:
                if sys.platform.startswith('win'):
                    subprocess.Popen(['explorer', '/select,', os.path.normpath(cur[0])])
                else:
                    os.startfile(os.path.dirname(cur[0]))
            except Exception as ex:
                messagebox.showerror('Meshes', str(ex), parent=win)
        tv.bind('<Double-1>', open_in_program)
        bar = ttk.Frame(win); bar.pack(fill='x', padx=10, pady=8)
        ttk.Button(bar, text='Open in 3D program', command=open_in_program).pack(side='left')
        ttk.Button(bar, text='Choose 3D program…', command=pick_prog).pack(side='left', padx=6)
        ttk.Button(bar, text='Show in folder', command=reveal).pack(side='left')
        ttk.Button(bar, text='Close', command=win.destroy).pack(side='right')

    def pictures_dialog(self):
        """Extract or swap a picture (diffuse, normal, illumination...) of one asset. The swap applies to that asset only, from its next
        conversion; a picture of a different size is refused (the model points into it by position)."""
        path, key = None, None
        ask_file = True                       # browse for a .crp only when there is no building list, or the person says so
        if self.browser is not None:
            sel = list(self.browser.assets.selection())
            if len(sel) == 1:
                reason = ''
                try:
                    path, key = self.make_library().find(sel[0]), sel[0]
                except Exception as ex:
                    path, reason = None, f'\n\n{ex}'
                if not path:
                    ask_file = messagebox.askyesno('Pictures', f'The file of "{sel[0].split(".", 1)[-1]}" was not found (not installed or unsubscribed?).{reason}\n\nBrowse for its .crp file yourself?', default='no')
            else:
                what = 'No building is selected.' if not sel else f'{len(sel)} buildings are selected.'
                ask_file = messagebox.askyesno('Pictures', f'{what} Select one building in the list first.\n\nOr browse for a .crp file yourself?', default='no')
        if not path and ask_file:
            path = filedialog.askopenfilename(title='Pick the asset (.crp)', filetypes=[('CS1 assets', '*.crp')])
            key = None
        if not path:
            return
        try:
            maps = cc.asset_maps(path)
        except Exception as ex:
            messagebox.showerror('Pictures', f'Cannot read this asset: {ex}')
            return
        if not maps:
            messagebox.showinfo('Pictures', 'This asset has no pictures to extract.')
            return
        win = tk.Toplevel(self.root)
        win.title('Pictures of ' + os.path.basename(path))
        ttk.Label(win, text=os.path.basename(path) + '\nA swapped picture is used for this asset only, from its next conversion. It must have exactly the same size.',
                  justify='left').grid(row=0, column=0, columnspan=5, sticky='w', padx=10, pady=8)
        names = {'_MainTex': 'Diffuse', '_XYSMap': 'Normal / specular', '_ACIMap': 'Alpha / colour mask / illumination', '_XYCAMap': 'Tree normal / alpha'}
        rows = []

        def add_row(r, label, mid, size, tex, illum, spec=False):
            ttk.Label(win, text=f'{label}  ({size[0]} x {size[1]})').grid(row=r, column=0, sticky='w', padx=10, pady=2)
            st = ttk.Label(win, width=10)
            st.grid(row=r, column=1)

            def refresh():
                st.config(text='SWAPPED' if cc.has_override(path, mid, illum, spec) else '')

            def extract():
                f = filedialog.asksaveasfilename(parent=win, defaultextension='.png', initialfile=mid + ('_specular' if spec else '_illumination' if illum else '') + '.png', filetypes=[('PNG', '*.png')])
                if f:
                    cc.extract_map(tex, f, illum, spec)

            def replace():
                f = filedialog.askopenfilename(parent=win, title='Pick the new picture', filetypes=[('Pictures', '*.png *.jpg *.jpeg *.tga *.bmp'), ('All files', '*.*')])
                if not f:
                    return
                ok, msg = cc.replace_map(path, mid, size, f, illum, spec)
                (messagebox.showinfo if ok else messagebox.showwarning)('Pictures', msg, parent=win)
                refresh()

            def remove():
                cc.remove_override(path, mid, illum, spec)
                refresh()

            ttk.Button(win, text='Extract…', command=extract).grid(row=r, column=2, padx=3)
            ttk.Button(win, text='Replace…', command=replace).grid(row=r, column=3, padx=3)
            ttk.Button(win, text='Back to original', command=remove).grid(row=r, column=4, padx=(3, 10))
            refresh()

        r = 1
        for mid, name, size, tex in maps:
            add_row(r, names.get(name, name), mid, size, tex, False)
            r += 1
            if name == '_XYSMap':
                add_row(r, '   specular only (reflection, grey picture: white reflects)', mid, size, tex, False, True)
                r += 1
            if name == '_ACIMap':
                add_row(r, '   illumination only (grey picture)', mid, size, tex, True)
                r += 1

        def reconvert():
            self.on_done = self.after_convert
            threading.Thread(target=self.work, args=([(path, key)],), daemon=True).start()
            win.destroy()

        ttk.Button(win, text='Convert this asset now', command=reconvert).grid(row=r, column=0, sticky='w', padx=10, pady=10)
        ttk.Button(win, text='Close', command=win.destroy).grid(row=r, column=4, padx=10, pady=10)

    def new_building_dialog(self):
        """A building the creator modelled himself (not converted from CS1): written into his own mod, to be a real zoned building.
        The CS1 rule: a picture is matched to its mesh by name (<mesh>_d diffuse, _a alpha, _s specular, _n normal, _i illumination)."""
        win = tk.Toplevel(self.root)
        win.title('New building from my own model')
        win.transient(self.root)
        lists = {k: [] for k in ('pictures', 'opaque', 'glass', 'glow', 'anim')}
        shown = {k: tk.StringVar() for k in lists}
        text = {k: tk.StringVar() for k in ('name', 'tags', 'icon')}
        size = {k: tk.StringVar() for k in ('width', 'depth', 'height')}
        glowv = {'on': tk.StringVar(value='18.5'), 'off': tk.StringVar(value='6')}
        animv = {'frames': tk.StringVar(value='8'), 'cpm': tk.StringVar(value='60'), 'dir': tk.StringVar(value='across')}
        kind = tk.StringVar(value='Residential')
        ttk.Label(win, text='Your own model becomes a real zoned building of the type you choose (residents, jobs, a lot on the road).\n'
                            'It gets its own mod, named after the building (one Workshop page per building).',
                  justify='left').grid(row=0, column=0, columnspan=4, sticky='w', padx=10, pady=(10, 6))
        r = 1

        def refresh(key):
            files = lists[key]
            shown[key].set('' if not files else (os.path.basename(files[0]) if len(files) == 1 else f'{len(files)} files: ' + ', '.join(os.path.basename(f) for f in files[:4]) + (' …' if len(files) > 4 else '')))

        def add_many(key, title, types):
            fs = filedialog.askopenfilenames(parent=win, title=title, filetypes=types)
            if not fs:
                return
            lists[key] = list(fs)
            refresh(key)
            if key != 'pictures':
                got = cc.own_size([f for k in ('opaque', 'glass', 'glow', 'anim') for f in lists[k]])
                if got:
                    for k, val in zip(('width', 'depth', 'height'), got):
                        size[k].set('%.1f' % val)
            if key in ('opaque', 'glass', 'glow', 'anim') and not text['name'].get():
                stem = os.path.splitext(os.path.basename(fs[0]))[0]
                text['name'].set(stem[:-4] if stem.lower().endswith('_lod') else stem)

        def clear(key):
            lists[key] = []
            refresh(key)

        pics = [('Pictures', '*.png *.jpg *.jpeg *.tga *.bmp'), ('All files', '*.*')]
        fbx = [('FBX models', '*.fbx')]

        def row(label, key, types, title):
            nonlocal r
            ttk.Label(win, text=label).grid(row=r, column=0, sticky='w', padx=10, pady=3)
            ttk.Entry(win, textvariable=shown[key], width=62, state='readonly').grid(row=r, column=1, padx=4)
            ttk.Button(win, text='Browse…', command=lambda: add_many(key, title, types)).grid(row=r, column=2, padx=2)
            ttk.Button(win, text='Clear', command=lambda: clear(key)).grid(row=r, column=3, padx=(0, 10))
            r += 1

        row('Pictures (all of them)', 'pictures', pics, 'Pick all the pictures: _d diffuse, _a alpha, _s specular, _n normal, _i illumination')
        row('Opaque models', 'opaque', fbx, 'Pick the opaque models (.fbx), as many as you want')
        row('Transparent models (glass)', 'glass', fbx, 'Pick the transparent models (.fbx)')
        row('Additive shader models (glow)', 'glow', fbx, 'Pick the additive shader models (.fbx): signs, neon, lights')
        row('Animated models', 'anim', fbx, 'Pick the animated models (.fbx): their picture holds all the frames')
        o = ttk.Frame(win)
        o.grid(row=r, column=1, columnspan=3, sticky='w', padx=4, pady=(0, 4))
        ttk.Label(o, text='Glow: on at').pack(side='left')
        ttk.Entry(o, textvariable=glowv['on'], width=5).pack(side='left', padx=2)
        ttk.Label(o, text='off at').pack(side='left')
        ttk.Entry(o, textvariable=glowv['off'], width=5).pack(side='left', padx=2)
        ttk.Label(o, text='hours       Animated: frames').pack(side='left')
        ttk.Entry(o, textvariable=animv['frames'], width=4).pack(side='left', padx=2)
        ttk.Label(o, text='cycles per minute').pack(side='left')
        ttk.Entry(o, textvariable=animv['cpm'], width=5).pack(side='left', padx=2)
        ttk.Combobox(o, state='readonly', values=['across', 'down'], textvariable=animv['dir'], width=7).pack(side='left', padx=4)
        r += 1
        ttk.Label(win, text='A picture belongs to the mesh with the same name before the "_": 23.fbx takes 23_d, 23_a, 23_s, 23_n, 23_i. '
                            'A model named 23_LOD is the far model of 23.\nPictures lying beside the models are found by themselves.',
                  justify='left').grid(row=r, column=0, columnspan=4, sticky='w', padx=10, pady=(2, 8))
        r += 1
        for lab, key in (('Name', 'name'), ('Tags (optional, separated by spaces)', 'tags')):
            ttk.Label(win, text=lab).grid(row=r, column=0, sticky='w', padx=10, pady=2)
            ttk.Entry(win, textvariable=text[key], width=62).grid(row=r, column=1, padx=4)
            r += 1
        ttk.Label(win, text='What it is').grid(row=r, column=0, sticky='w', padx=10, pady=2)
        ttk.Combobox(win, state='readonly', values=[c for c in cc.CATEGORIES if c != 'Prop'] + ['Prop'], textvariable=kind, width=20).grid(row=r, column=1, sticky='w', padx=4)
        r += 1
        ttk.Label(win, text='Size in metres (read from the models)').grid(row=r, column=0, sticky='w', padx=10, pady=2)
        sz = ttk.Frame(win)
        sz.grid(row=r, column=1, sticky='w', padx=4)
        for k in ('width', 'depth', 'height'):
            ttk.Label(sz, text=k).pack(side='left')
            ttk.Entry(sz, textvariable=size[k], width=6).pack(side='left', padx=(2, 10))
        r += 1
        ttk.Label(win, text='Toolbar picture (optional)').grid(row=r, column=0, sticky='w', padx=10, pady=2)
        ttk.Entry(win, textvariable=text['icon'], width=62).grid(row=r, column=1, padx=4)
        ttk.Button(win, text='Browse…', command=lambda: text['icon'].set(filedialog.askopenfilename(parent=win, filetypes=pics) or text['icon'].get())).grid(row=r, column=2, padx=2)
        r += 1
        turn = tk.BooleanVar(value=False)
        ttk.Checkbutton(win, text='Turn the front to the other side (180°)', variable=turn).grid(row=r, column=1, sticky='w', padx=4, pady=(4, 0))
        r += 1
        ttk.Label(win, text='Export the models from your 3D program the way the game wants its own props (front toward +Z, the ground at height 0).\n'
                            'Glass, cut-out and glowing meshes are seen from the side they face: model both sides if you need both.',
                  justify='left').grid(row=r, column=0, columnspan=4, sticky='w', padx=10, pady=(4, 0))
        r += 1

        def go():
            try:
                args = dict(meshes={k: list(lists[k]) for k in ('opaque', 'glass', 'glow', 'anim')}, pictures=list(lists['pictures']),
                            name=text['name'].get().strip(), category=kind.get(), tags=text['tags'].get(), icon=text['icon'].get().strip() or None,
                            width=float(size['width'].get().replace(',', '.') or 0), depth=float(size['depth'].get().replace(',', '.') or 0),
                            height=float(size['height'].get().replace(',', '.') or 0),
                            glow=(float(glowv['on'].get().replace(',', '.')), float(glowv['off'].get().replace(',', '.'))),
                            anim=(int(animv['frames'].get()), float(animv['cpm'].get().replace(',', '.')), animv['dir'].get()), turn=bool(turn.get()))
            except ValueError:
                messagebox.showwarning('New building', 'Size, hours, frames and speed must be numbers.', parent=win)
                return
            if not args['name']:
                messagebox.showwarning('New building', 'Give the building a name.', parent=win)
                return
            if not any(args['meshes'].values()):
                messagebox.showwarning('New building', 'Pick at least one model (.fbx).', parent=win)
                return
            win.destroy()
            threading.Thread(target=self.work_own, args=(args,), daemon=True).start()

        ttk.Button(win, text='Add to my mod', command=go).grid(row=r, column=1, sticky='e', padx=4, pady=10)
        ttk.Button(win, text='Cancel', command=win.destroy).grid(row=r, column=2, columnspan=2, padx=(0, 10), pady=10)

    def work_own(self, args):
        try:
            item = cc.add_own_building(log=self.write, **args)
            if item:
                with cc.own_scope():
                    cc.build(log=self.write)
                self.write(f'\nAdded "{item}" to your own mod. In the game: Save and Reload City, then open the building panel (its toolbar button).')
        except Exception as e:
            self.write(f'  FAILED: {e}')
        self.q.put(None)

    def pick_files(self):
        fs = filedialog.askopenfilenames(filetypes=[('CS1 assets', '*.crp')])
        if not fs:
            return
        self.on_done = self.after_convert
        threading.Thread(target=self.work, args=([(p, None) for p in fs],), daemon=True).start()

    def after_convert(self):
        if self.browser is not None:
            self.browser.after_convert()

    def start_keys(self, keys, on_done=None):
        """Convert the picked Find It keys (called by the asset browser)."""
        self.on_done = on_done
        threading.Thread(target=self.work, args=([(self.make_library().find(k), k) for k in keys],), daemon=True).start()

    def write(self, s):
        self.q.put(s)

    def work(self, jobs):
        done, missing, failed = 0, 0, 0
        did = {}                       # path -> item: one Workshop item is one building, converted once however many rows point at it
        for path, key in jobs:
            if path and path in did:
                if key:
                    self.status.set(key, CONVERTED, folder=did[path])
                self.write(f'{key}: same Workshop item as {os.path.basename(path)}, already converted.')
                continue
            if not path:
                missing += 1
                if key:
                    self.status.set(key, MISSING)
                self.write(f'Not installed or not subscribed: {key}')
                continue
            try:
                item = cc.convert_crp(path, cs1_key=key, log=self.write)
                if item:
                    done += 1
                    did[path] = item
                    if key:
                        self.status.set(key, CONVERTED, folder=item)
                elif key:
                    self.status.set(key, FAILED, error='nothing convertible in the package')
            except Exception as e:
                failed += 1
                if key:
                    self.status.set(key, FAILED, error=str(e)[:200])
                self.write(f'  FAILED: {e}')
        self.write(f'\nConverted {done}' + (f', {missing} not found' if missing else '') + (f', {failed} failed' if failed else '') + '.')
        if done and cc.zoned():
            self.write('In the game: Save and Reload City, then open the CS1 buildings panel (its toolbar button).')
        elif done:
            try:
                cc.build(log=self.write)
            except Exception as e:
                self.write(f'Build failed: {e}')
        self.q.put(None)
        if self.on_done:
            cb, self.on_done = self.on_done, None
            self.root.after(0, cb)

    def poll(self):
        try:
            while True:
                s = self.q.get_nowait()
                if s is not None:
                    self.log_box.insert('end', s + '\n')
                    self.log_box.see('end')
        except queue.Empty:
            pass
        self.root.after(100, self.poll)


if __name__ == '__main__':
    root = tk.Tk()
    App(root)
    root.mainloop()
