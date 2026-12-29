"""CS1 building class -> CS2 building type (read by the CS1 Batch Importer mod from cs2.json).

Zoned CS1 buildings (growables) keep their zone: the class name says it ('High Residential',
'Low Commercial', 'Office', 'Industrial Farming', ...) and the level comes along.
CS1 'unique' buildings (monuments, landmarks, parks, services) have no zone; they become what the
player picked for the Find It tag they are converted from (tag_types.json), or stay decorative.

In CS2 the mod picks a vanilla building of that type as the import template, so the converted
building gets that type's zone, people, upkeep and so on.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
TAG_TYPES = os.path.join(HERE, 'tag_types.json')

DECORATIVE = 'Decorative (no zone)'
UNIQUE_CHOICES = [DECORATIVE,
                  'Signature residential', 'Signature commercial', 'Signature office', 'Signature industrial',
                  'Growable residential low', 'Growable residential medium', 'Growable residential high',
                  'Growable commercial low', 'Growable commercial high',
                  'Growable office low', 'Growable office high',
                  'Growable industrial',
                  'Park']
GROWABLE_LEVEL = 5        # growables made from unique buildings start at the top level


def classify(cs1_class, level=0):
    """Zoned CS1 class -> {'kind': 'growable', 'zone', 'density', 'level'}; None for unique buildings."""
    c = (cs1_class or '').lower()
    m = re.search(r'level\s*(\d)', c)            # 'High Residential - Level3'
    if m:
        level = int(m.group(1)) - 1
    if 'residential' in c:
        zone = 'residential'
    elif 'commercial' in c or 'leisure' in c or 'tourist' in c:
        zone = 'commercial'
    elif 'office' in c:
        zone = 'office'
    elif any(w in c for w in ('industr', 'farming', 'forestry', 'oil', 'ore')):
        zone = 'industrial'
    else:
        return None
    if 'wall' in c:
        density = 'medium'                      # CS1 wall-to-wall -> CS2 row houses / medium
    elif 'high' in c:
        density = 'high'
    elif 'low' in c:
        density = 'low'
    else:
        density = 'high' if zone == 'office' else 'low'
    return {'kind': 'growable', 'zone': zone, 'density': density, 'level': max(1, min(5, int(level) + 1))}


def unique_type(choice):
    """The tag's choice for unique buildings -> {'kind': 'signature', 'zone'}; None = decorative."""
    if not choice or choice == DECORATIVE:
        return None
    words = choice.lower().split()
    if words[0] == 'park':
        return {'kind': 'park'}
    if words[0] == 'growable':
        zone = words[1]
        density = words[2] if len(words) > 2 else None     # industrial: any
        return {'kind': 'growable', 'zone': zone, 'density': density, 'level': GROWABLE_LEVEL}
    return {'kind': 'signature', 'zone': words[-1]}


def _load():
    try:
        with open(TAG_TYPES, encoding='utf-8') as f:
            d = json.load(f)
    except Exception:
        d = {}
    if 'types' not in d:                       # first version stored {tag: choice}
        d = {'types': {k: v for k, v in d.items() if isinstance(v, str)}, 'floating': []}
    d.setdefault('floating', [])
    d.setdefault('lighter', [])
    return d


def _save(d):
    tmp = TAG_TYPES + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
    os.replace(tmp, TAG_TYPES)


def load_tag_types():
    """{tag: choice} for CS1 unique buildings."""
    return _load()['types']


def save_tag_type(tag, choice):
    d = _load()
    if choice == DECORATIVE:
        d['types'].pop(tag, None)
    else:
        d['types'][tag] = choice
    _save(d)


def is_floating(tag):
    """Assets of this tag are decorative objects floating on water (boats, ships, buoys)."""
    return tag in _load()['floating']


def set_floating(tag, on):
    d = _load()
    fl = [t for t in d['floating'] if t != tag]
    if on:
        fl.append(tag)
    d['floating'] = sorted(fl)
    _save(d)



def is_lighter(tag):
    """Assets of this tag can be made lighter with CS2's colour tool (not only darker)."""
    return tag in _load()['lighter']


def set_lighter(tag, on):
    d = _load()
    tags = [t for t in d['lighter'] if t != tag]
    if on:
        tags.append(tag)
    d['lighter'] = sorted(tags)
    _save(d)


def describe(t):
    if not t:
        return 'decorative (no zone)'
    if t['kind'] == 'park':
        return 'park'
    if t['kind'] == 'signature':
        return f"signature {t['zone']}"
    return f"{(t.get('density') or '') + ' ' if t.get('density') else ''}{t['zone']}, level {t['level']}"
