"""CS1 building textures -> CS2 building texture set.

CS1 (inside .crp, after the asset editor packs them):
  _MainTex : RGB diffuse
  _XYSMap  : R,G = normal X,Y   B = 1 - specular
  _ACIMap  : R = 1 - alpha      G = 1 - colour mask   B = illumination
             (B sits on a flat grey baseline; lit windows differ from it, brighter in some
              assets and darker in others, so either direction counts: see night_lights())
  (missing _ACIMap = opaque, whole building tinted by _Color, no lights)
  _XYCAMap (trees): R,G = normal X,Y   B = 1 - colour mask   A = 1 - alpha

CS2 (Asset Pipeline: Buildings, wiki):
  _BaseColor   : RGB diffuse, A opacity (clips at 50%)
  _Normal      : RGB normal, OpenGL convention (same as CS1/Unity)
  _MaskMap     : R metallic, G coat, B black, A glossiness
  _ControlMask : R,G,B colour masks 1-3, A snow remove
  _Emissive    : RGB emissive
All PNG, same power-of-two size per set (512-4096).
"""
import io

import numpy as np
from PIL import Image

WARM_LIGHT = np.array([255, 214, 160], np.float32)
# True: CS1's night-window map becomes the CS2 _Emissive map (warm light where the windows are lit,
# black elsewhere). CS2 never switches building emissive off by day, so the glow is kept faint
# enough to vanish in daylight (intensity set on the imported asset), like lit windows in real life.
NIGHT_EMISSIVE = True


def load(tex):
    if tex is None:
        return None
    im = Image.open(io.BytesIO(tex.data))
    im.load()
    fmt = im.format
    im = im.convert('RGBA')
    if fmt == 'DDS':
        # CS1 stores Unity's raw texture data (bottom row first) behind a DDS header
        im = im.transpose(Image.FLIP_TOP_BOTTOM)
    return im


def pow2_size(w, h, lo, hi):
    s = max(w, h)
    p = 1
    while p < s:
        p *= 2
    if p > s * 1.25 and p // 2 >= lo:  # round down if we'd mostly be upscaling
        p //= 2
    return int(min(max(p, lo), hi))


def night_lights(b):
    """CS1 illumination channel (0..1) -> night light 0..1.

    The channel is a flat baseline (most of the texture) with the lit windows painted away from it.
    Some assets paint them brighter than the baseline (23 Marina), others darker (Opera Grand), so the
    distance from the baseline counts, scaled so the strongest window is fully lit. A map whose
    strongest window is barely off the baseline (compression noise) has no lights.
    """
    base = float(np.median(b))
    dev = np.abs(b - base)
    top = float(np.percentile(dev, 99.9))
    if top < 0.08:                      # about 20 levels on 255: nothing really painted
        return np.zeros_like(b)
    return np.clip(dev / top, 0.0, 1.0)


def convert_set(part, size_lo=512, size_hi=4096, mode=None, frame=None):
    """Return dict suffix -> PIL image (all the same size), plus a list of notes."""
    notes = []
    main = load(part.textures.get('_MainTex'))
    xys = load(part.textures.get('_XYSMap'))
    aci = load(part.textures.get('_ACIMap'))
    xyca = load(part.textures.get('_XYCAMap'))
    if main is None:
        notes.append('no diffuse texture: using flat grey')
        main = Image.new('RGBA', (512, 512), (160, 160, 160, 255))
    w, h = main.size
    s = pow2_size(w, h, size_lo, size_hi)
    if (w, h) != (s, s):
        notes.append(f'textures resized {w}x{h} -> {s}x{s} (CS2 needs square power-of-two {size_lo}-{size_hi})')

    def arr(im, default):
        if im is None:
            return np.full((s, s, 4), default, np.float32) / 255.0
        if im.size != (s, s):
            im = im.resize((s, s), Image.LANCZOS)
        return np.asarray(im, np.float32) / 255.0

    d4 = arr(main, 128)
    d = d4[..., :3]
    x = arr(xys, (128, 128, 255, 255))
    if aci is not None:
        a = arr(aci, 0)
        alpha = 1.0 - a[..., 0]
        cmask = 1.0 - a[..., 1]
        if cmask.max() < 0.02:
            # CS1 marked nothing colourable (e.g. HMAS Vampire): let CS2's colour tool reach all of it
            cmask = np.ones((s, s), np.float32)
        b = a[..., 2]
        illum = night_lights(b)
    else:
        # trees and some props keep their cut-out in the diffuse alpha instead
        alpha = d4[..., 3] if d4[..., 3].min() < 0.5 else np.ones((s, s), np.float32)
        cmask = np.ones((s, s), np.float32)
        illum = np.zeros((s, s), np.float32)

    if mode is not None:
        if frame is None:
            fr = alpha > 0.9
        else:
            fr = np.asarray(Image.fromarray((frame * 255).astype(np.uint8)).resize((s, s), Image.NEAREST)) > 127
        if mode == 'solid':
            # solid triangles of a transparency part, in the main mesh: fully opaque
            alpha = np.ones_like(alpha)
        elif mode == 'glass':
            # glass sub-mesh: panes keep CS1's opacity; frames are drawn by the _Clt sub-mesh
            alpha = np.where(fr, 0.0, alpha).astype(np.float32)
        elif mode == 'frames':
            # _Clt sub-mesh: only the frames (posts, rails, grid lines), solid; panes cut away
            alpha = fr.astype(np.float32)

    # bake CS1's default building colour (applied through the colour mask)
    tint = np.array(part.material.color(), np.float32)
    base = d * (1.0 - cmask[..., None] + cmask[..., None] * tint)

    if xyca is not None:
        xc = arr(xyca, 0)
        x = np.dstack([xc[..., 0], xc[..., 1], np.ones((s, s), np.float32), np.ones((s, s), np.float32)])
        alpha = 1.0 - xc[..., 3]
        cmask = 1.0 - xc[..., 2]
        base = d * (1.0 - cmask[..., None] + cmask[..., None] * tint)
    nx = x[..., 0] * 2 - 1
    ny = x[..., 1] * 2 - 1
    nz = np.sqrt(np.clip(1 - nx * nx - ny * ny, 0, 1))
    spec = 1.0 - x[..., 2] if (xys is not None and xyca is None) else np.zeros((s, s), np.float32)

    out = {}
    out['BaseColor'] = _img(np.dstack([base, alpha]))
    out['Normal'] = _img(np.dstack([nx * 0.5 + 0.5, ny * 0.5 + 0.5, nz * 0.5 + 0.5]))
    gloss = 0.12 + 0.8 * spec
    z = np.zeros((s, s), np.float32)
    out['MaskMap'] = _img(np.dstack([z, z, z, gloss]))
    # CS2 colour mask 1 = CS1's colour mask (the whole asset when CS1 had no ACI map: CS1 tinted all
    # of it). CS1's colour is already baked into BaseColor and the mod gives the mesh a white colour
    # variation, so by default nothing changes; the Recolor tool can then recolour those areas.
    # Glass and frame sub-meshes are never recoloured.
    cm = cmask if mode in (None, 'solid') else z
    out['ControlMask'] = _img(np.dstack([cm, z, z, z]))
    if NIGHT_EMISSIVE and mode in (None, 'solid'):
        out['Emissive'] = _img(illum[..., None] * (WARM_LIGHT / 255.0))
    else:
        out['Emissive'] = _img(np.zeros((s, s, 3), np.float32))
    if aci is None and xyca is None:
        notes.append('no ACI map in CS1 asset: opaque, no colour mask')
    if (alpha < 0.5).any():
        notes.append('has transparent parts (alpha clip)')
    return out, notes


def _img(a):
    a = np.clip(a * 255.0 + 0.5, 0, 255).astype(np.uint8)
    return Image.fromarray(a, 'RGBA' if a.shape[2] == 4 else 'RGB')
