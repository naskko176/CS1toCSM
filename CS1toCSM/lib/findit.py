"""Copy Find It 2 (CS1) custom tags to Find It (CS2) for the buildings that were converted.

CS1: %LOCALAPPDATA%\\Colossal Order\\Cities_Skylines\\FindItCustomTags.xml
     <TagEntry key="<package>.<asset name>" value="tag1 tag2" />
CS2: %USERPROFILE%\\AppData\\LocalLow\\Colossal Order\\Cities Skylines II\\ModsData\\FindIt\\CustomPrefabData.json
     {"<prefab name>": {"IsFavorited": false, "Tags": ["tag1", "tag2"]}}

Only buildings found in the converted folder (Project Root) get an entry, so CS2's Find It
never lists names that don't exist. Existing CS2 entries are kept (tags merged); a backup of the
CS2 file is written first.
"""
import json
import os
import shutil
import sys
import time
import xml.etree.ElementTree as ET

from convert import safe_name

CS1_XML = os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Colossal Order', 'Cities_Skylines', 'FindItCustomTags.xml')
CS2_JSON = os.path.join(os.path.expanduser('~'), 'AppData', 'LocalLow', 'Colossal Order', 'Cities Skylines II',
                        'ModsData', 'FindIt', 'CustomPrefabData.json')


def read_cs1_tags(path):
    """-> ({CS1 key 'package.asset': [tags]}, {cleaned asset name: [tags]})"""
    by_key, by_name = {}, {}
    for e in ET.parse(path).getroot():
        key, value = e.get('key') or '', e.get('value') or ''
        tags = value.split()
        by_key[key] = tags
        asset = key.split('.', 1)[1] if '.' in key else key   # drop the package (workshop id / file name)
        lst = by_name.setdefault(safe_name(asset), [])
        lst += [t for t in tags if t not in lst]
    return by_key, by_name


def converted(project_root):
    """{CS2 prefab name: CS1 key or None} for the buildings converted into the Project Root."""
    out = {}
    if not os.path.isdir(project_root):
        return out
    for d in os.listdir(project_root):
        if not os.path.isfile(os.path.join(project_root, d, d + '.fbx')):
            continue
        key = None
        try:
            with open(os.path.join(project_root, d, 'source.json'), encoding='utf-8') as f:
                key = json.load(f).get('cs1_key')
        except Exception:
            pass
        out[d] = key
    return out


def sync(project_root, cs1_xml=CS1_XML, cs2_json=CS2_JSON, only=None, log=print):
    if not os.path.isfile(cs1_xml):
        log(f'Find It 2 tags not found: {cs1_xml}')
        return 0
    by_key, by_name = read_cs1_tags(cs1_xml)
    conv = converted(project_root)
    if only:
        conv = {n: conv.get(n) for n in only}
    data = {}
    if os.path.isfile(cs2_json):
        with open(cs2_json, encoding='utf-8-sig') as f:
            data = json.load(f)
        backup = cs2_json + time.strftime('.%Y%m%d-%H%M%S.bak')
        shutil.copy2(cs2_json, backup)
        log(f'Backup of CS2 Find It data: {os.path.basename(backup)}')
    added = 0
    untagged = []
    for name in sorted(conv):
        key = conv[name]
        # exact CS1 key from the conversion; older conversions fall back to the name
        tags = by_key.get(key) if key else by_name.get(name)
        if not tags:
            untagged.append(name)
            continue
        entry = data.setdefault(name, {'IsFavorited': False, 'Tags': []})
        entry.setdefault('Tags', [])
        entry.setdefault('IsFavorited', False)
        new = [t for t in tags if t not in entry['Tags']]
        entry['Tags'] += new
        if new:
            added += 1
            log(f'  {name}: {", ".join(entry["Tags"])}')
    os.makedirs(os.path.dirname(cs2_json), exist_ok=True)
    with open(cs2_json, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    log(f'Find It tags: {added} building(s) updated, {len(untagged)} converted building(s) had no CS1 tag'
        + (f' ({", ".join(untagged[:10])}{"..." if len(untagged) > 10 else ""})' if untagged else ''))
    return added


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('usage: python findit.py <CS2 Project Root with converted buildings> [name ...]')
        sys.exit(1)
    sync(sys.argv[1], only=sys.argv[2:] or None)
