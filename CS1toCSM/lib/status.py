"""Remembers which CS1 assets (Find It 2 keys) were converted, between runs of the app."""
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS_FILE = os.path.join(HERE, 'status.json')

CONVERTED, MISSING, FAILED = 'converted', 'missing', 'failed'


class Status:
    def __init__(self, path=STATUS_FILE):
        self.path = path
        self.legacy = {}   # folder name -> path, for buildings converted before source.json existed
        self.data = {}
        try:
            with open(path, encoding='utf-8') as f:
                self.data = json.load(f)
        except Exception:
            self.data = {}

    def get(self, key):
        return self.data.get(key, {})

    def set(self, key, state, folder='', error=''):
        self.data[key] = {'state': state, 'folder': folder, 'error': error,
                          'time': time.strftime('%Y-%m-%d %H:%M')}
        self.save()

    def save(self):
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self.data, f, indent=1, ensure_ascii=False)
        os.replace(tmp, self.path)

    def scan(self, project_root):
        """Mark assets converted earlier (any folder below the Project Root with a source.json)."""
        if not os.path.isdir(project_root):
            return 0
        found = 0
        for r, dirs, files in os.walk(project_root):
            name = os.path.basename(r)
            if 'source.json' not in files and name + '.fbx' in files:
                self.legacy[name] = r
                dirs[:] = []
                continue
            if 'source.json' in files:
                try:
                    with open(os.path.join(r, 'source.json'), encoding='utf-8') as f:
                        key = json.load(f).get('cs1_key')
                except Exception:
                    continue
                if key and self.data.get(key, {}).get('state') != CONVERTED:
                    self.data[key] = {'state': CONVERTED, 'folder': r, 'error': '',
                                      'time': time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(r)))}
                    found += 1
                dirs[:] = []
        if found:
            self.save()
        return found
