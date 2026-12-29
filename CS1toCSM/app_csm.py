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

HERE = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__)))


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
        # what the buildings become: zoned buildings (CS1 Zoned mod) or props (CS1 Buildings mod), and their category
        ttk.Label(top, text='Import as').pack(side='left', padx=(14, 0))
        self.kinds = {'Zoned building (CS1 Zoned)': 'zoned', 'Prop (CS1 Buildings)': 'prop'}
        if cc.SET.get('import_as') == 'test':          # the Test mode is gone: a saved choice of it becomes Zoned
            cc.SET['import_as'] = 'zoned'
        self.kind = ttk.Combobox(top, state='readonly', width=28, values=list(self.kinds))
        self.kind.set(next(k for k, v in self.kinds.items() if v == cc.SET.get('import_as', 'zoned')))
        self.kind.bind('<<ComboboxSelected>>', lambda e: self.save_kind())
        self.kind.pack(side='left', padx=(4, 14))
        ttk.Label(top, text='Category').pack(side='left')
        self.cats = ['From CS1'] + list(cc.CATEGORIES)
        self.cat = ttk.Combobox(top, state='readonly', width=14, values=self.cats)
        z = cc.SET.get('zone_category', 'auto')
        self.cat.set(z if z in cc.CATEGORIES else 'From CS1')
        self.cat.bind('<<ComboboxSelected>>', lambda e: self.save_kind())
        self.cat.pack(side='left', padx=4)
        self.slab = tk.BooleanVar(value=bool(cc.SET.get('slab', False)))
        ttk.Checkbutton(top, text='Concrete slab', variable=self.slab, command=self.save_slab).pack(side='left', padx=14)
        self.footprint = tk.BooleanVar(value=bool(cc.SET.get('footprint', False)))
        ttk.Checkbutton(top, text='Footprint', variable=self.footprint, command=self.save_footprint).pack(side='left', padx=14)
        ttk.Label(top, text='Night contrast').pack(side='left', padx=(14, 2))
        self.contrast = tk.StringVar(value=f"{float(cc.SET.get('night_contrast', 2.0)):g}")
        sp = ttk.Spinbox(top, from_=0.5, to=4.0, increment=0.25, width=5, textvariable=self.contrast, command=self.save_contrast)
        sp.bind('<FocusOut>', lambda e: self.save_contrast())
        sp.bind('<Return>', lambda e: self.save_contrast())
        sp.pack(side='left')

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
            if not os.path.isdir(p):
                gone.append(key)
        for key in gone:
            del d[key]
        if gone:
            self.status.save()
        self.status.scan(src)
        return len(gone)

    def make_library(self):
        return LibraryCSM(local_dir=cc.local_assets_dir(), workshop_dir=cc.SET['workshop_dir'])

    def save_kind(self):
        cc.SET['import_as'] = self.kinds[self.kind.get()]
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

        btns = ttk.Frame(win)
        btns.grid(row=len(rows) * 6, column=0, columnspan=3, sticky='e', padx=10, pady=10)

        def save():
            for key, v in vars_.items():
                cc.SET[key] = self.fix_folder(key, v.get().strip())
            cc.save_settings(cc.SET)
            self.apply_folders()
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
        mod = cc.mod_folder()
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
