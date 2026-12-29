using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using HarmonyLib;
using UnityEngine;

namespace CS1Zoned
{
    // Prop lights of the converted buildings. The converter writes <item>_lights.txt (one light per line, tab separated:
    // CS1 effect name, x, y, z, direction x, y, z; model space) and lightfx.txt (CS1's own light effects: name, type, colour,
    // intensity, range, spot angle, leak, read from the game). Each light becomes a lamp of the game's own street-lamp system
    // (StreetLamps) with the settings of its CS1 effect, lit in the evening like the game's lamps.
    public partial class CS1ZonedMod
    {
        class LampPoint { public string name; public Vector3 pos; public Vector3 dir; }
        class LampFx { public bool spot; public Color color; public float intensity, range, spotAngle, leak; }
        readonly Dictionary<string, List<LampPoint>> lampFiles = new Dictionary<string, List<LampPoint>>();
        readonly Dictionary<string, LampFx> lampFx = new Dictionary<string, LampFx>();
        readonly Dictionary<string, GameObject> lampPrefabs = new Dictionary<string, GameObject>();   // 'effect|tilt' -> its lamp type's prefab
        readonly Dictionary<object, object> lampKeys = new Dictionary<object, object>();   // placed building -> the key its lamps are registered under
        StreetLamps lampSl;
        readonly List<object> lampGone = new List<object>();
        bool lampsLogged;
        string lampFxFile;

        // CS1's light intensity (a Unity light, range-limited) -> candela of the game's lamps: stronger for a longer range.
        static float LampCandelaOf(LampFx f) => f.intensity * (50f + 5f * f.range);

        void LoadLampFx(string item)
        {
            try
            {
                string path = Path.Combine(TexDirOf(item) ?? "", "lightfx.txt");
                if (path == lampFxFile && lampFx.Count > 0) return;
                if (!File.Exists(path)) return;
                lampFx.Clear();
                foreach (string line in File.ReadAllLines(path))
                {
                    var p = line.Split('\t');
                    if (p.Length < 9) continue;
                    float F(string s) => float.Parse(s, CultureInfo.InvariantCulture);
                    lampFx[p[0]] = new LampFx { spot = p[1] == "Spot", color = new Color(F(p[2]), F(p[3]), F(p[4])), intensity = F(p[5]), range = F(p[6]), spotAngle = F(p[7]), leak = F(p[8]) };
                }
                lampFxFile = path;
            }
            catch (Exception ex) { LogWarning("Prop lights: lightfx.txt not read: " + ex.Message); }
        }

        List<LampPoint> LampsOf(string item)
        {
            if (lampFiles.TryGetValue(item, out var l)) return l;
            l = null;
            try
            {
                string path = FileOf(item, "_lights.txt");
                if (File.Exists(path))
                {
                    l = new List<LampPoint>();
                    float F(string s) => float.Parse(s, CultureInfo.InvariantCulture);
                    foreach (string line in File.ReadAllLines(path))
                    {
                        var p = line.Split('\t');
                        if (p.Length < 7) continue;
                        l.Add(new LampPoint { name = p[0], pos = new Vector3(F(p[1]), F(p[2]), F(p[3])), dir = new Vector3(F(p[4]), F(p[5]), F(p[6])) });
                    }
                    if (l.Count == 0) l = null;
                }
            }
            catch (Exception ex) { LogWarning($"{item}: lights not read: {ex.Message}"); l = null; }
            lampFiles[item] = l;
            return l;
        }

        // A new city has a new StreetLamps: our lamp types start again there.
        bool EnsureLampTypes()
        {
            var sl = StreetLamps._;
            if (sl == null || sl.types == null) return false;
            if (sl != lampSl)
            {
                lampSl = sl;
                lampPrefabs.Clear();
                lampKeys.Clear();
            }
            return true;
        }

        // The lamp type of one CS1 effect shining at one tilt (degrees below the horizon: 0 = along the ground, 90 = straight down; the tilt belongs to the type).
        GameObject LampPrefabFor(string name, LampFx fx, int tilt)
        {
            string key = name + "|" + tilt;
            if (lampPrefabs.TryGetValue(key, out var go)) return go;
            var sl = StreetLamps._;
            go = new GameObject("CS1 light " + key) { hideFlags = HideFlags.HideAndDontSave };
            float outer = fx.spot ? Mathf.Clamp(fx.spotAngle * 0.5f, 5f, 89.9f) : 180f;
            float inner = fx.spot ? outer * 0.3f : 100f;   // a soft edge, as a CS1 spot light has
            var lt = new StreetLamps.LampType
            {
                prefab = go, bulb = Vector3.zero, color = fx.color, intensity = LampCandelaOf(fx), reach = fx.range,
                innerAngle = inner, outerAngle = outer, tilt = fx.spot ? tilt : 0f
            };
            int oldLen = sl.types.Length;
            var all = new List<StreetLamps.LampType>(sl.types) { lt };
            sl.types = all.ToArray();
            // the lamps registered so far whose type number is past the old list (the shop fronts) move up by one
            try
            {
                var owned = AccessTools.Field(typeof(StreetLamps), "ownerLamps")?.GetValue(sl) as IDictionary;
                if (owned != null)
                    foreach (var v in owned.Values)
                    {
                        var list = v as IList;
                        if (list == null) continue;
                        for (int i = 0; i < list.Count; i++)
                        {
                            object lamp = list[i];
                            var f = lamp.GetType().GetField("type");
                            int t = (int)f.GetValue(lamp);
                            if ((t & 0xFF) >= oldLen) { f.SetValue(lamp, t + 1); list[i] = lamp; }
                        }
                    }
            }
            catch (Exception ex) { LogWarning("Prop lights: shop-front lamps not renumbered: " + ex.Message); }
            // the game's lamp-type buffer was sized for its own list: a larger one (SetData past its size fails every frame)
            var buf = UnityEngine.Rendering.HighDefinition.HDRenderPipeline.sgLampTypes;
            if (buf != null && buf.count < sl.types.Length + 1)
            {
                buf.Dispose();
                UnityEngine.Rendering.HighDefinition.HDRenderPipeline.sgLampTypes = new GraphicsBuffer(GraphicsBuffer.Target.Structured, sl.types.Length + 1, 32);
            }
            AccessTools.Field(typeof(StreetLamps), "dirty")?.SetValue(sl, true);
            lampPrefabs[key] = go;
            return go;
        }

        // called when a building is placed: its prop lights
        void LampsPlaced(object owner, string item, Matrix4x4 matrix)
        {
            var pts = LampsOf(item);
            if (pts == null || !EnsureLampTypes()) return;
            LoadLampFx(item);
            if (lampKeys.TryGetValue(owner, out var old)) StreetLamps.Unregister(old);
            var key = new object();
            lampKeys[owner] = key;
            int missing = 0;
            var ownerLamps = AccessTools.Field(typeof(StreetLamps), "ownerLamps")?.GetValue(StreetLamps._) as IDictionary;
            foreach (var p in pts)
            {
                if (!lampFx.TryGetValue(p.name, out var fx)) { missing++; if (warned.Add("lampfx/" + p.name)) LogWarning($"Prop lights: the CS1 light effect '{p.name}' is not in lightfx.txt: left out."); continue; }
                Vector3 d = matrix.MultiplyVector(p.dir);
                if (d.sqrMagnitude < 1e-8f) d = Vector3.down;
                d.Normalize();
                int tilt = Mathf.Clamp(Mathf.RoundToInt(Mathf.Asin(Mathf.Clamp(-d.y, -1f, 1f)) * Mathf.Rad2Deg / 5f) * 5, -90, 90);   // the game's tilt (negative = shining up): 0 = along the ground, 90 = straight down (seen in game)
                var prefab = LampPrefabFor(p.name, fx, tilt);
                StreetLamps.Register(key, prefab, Matrix4x4.TRS(matrix.MultiplyPoint3x4(p.pos), Quaternion.identity, Vector3.one));
                // the beam's compass direction (the game keeps it in the upper bits of the lamp's type: 256 steps round the circle, as for the shop fronts)
                try
                {
                    var h = new Vector3(d.x, 0f, d.z);   // the compass angle of the shining direction (the shop fronts' opposite was seen a half turn off in game)
                    if (fx.spot && Mathf.Abs(tilt) < 85 && h.sqrMagnitude > 1e-6f && ownerLamps != null && ownerLamps[key] is IList ll && ll.Count > 0)
                    {
                        int bits = Mathf.RoundToInt(Mathf.Atan2(h.x, h.z) / (Mathf.PI * 2f) * 256f) & 0xFF;
                        object lamp = ll[ll.Count - 1];
                        var f = lamp.GetType().GetField("type");
                        f.SetValue(lamp, (int)f.GetValue(lamp) | (bits << 8));
                        ll[ll.Count - 1] = lamp;
                    }
                }
                catch (Exception ex) { if (warned.Add("lampdir")) LogWarning("Prop lights: direction not set: " + ex.Message); }
                // CS1's spot light leaks part of its light outside the cone (m_spotLeaking): a faint wide glow around the fixture lights the surroundings diffusely
                if (fx.spot && fx.leak > 0.01f)
                {
                    var glow = new LampFx { spot = false, color = fx.color, intensity = fx.intensity * fx.leak * 0.3f, range = fx.range };
                    StreetLamps.Register(key, LampPrefabFor(p.name + "#leak", glow, 0), Matrix4x4.TRS(matrix.MultiplyPoint3x4(p.pos), Quaternion.identity, Vector3.one));
                }
            }
            if (!lampsLogged) { lampsLogged = true; Log($"Prop lights: {pts.Count} lights of {item} registered ({missing} left out), first at {matrix.MultiplyPoint3x4(pts[0].pos)}, building at {matrix.GetColumn(3)}."); }
            lampDiagUntil = Time.unscaledTime + 60f;
        }

        // once a second: the lamps of buildings the game has removed
        float lampDiagUntil, lampDiagNext;
        public void LampTick()
        {
            EnsureLampTypes();
            if (lampSl != null && Time.unscaledTime < lampDiagUntil && Time.unscaledTime >= lampDiagNext)
            {
                lampDiagNext = Time.unscaledTime + 10f;
                var ol = AccessTools.Field(typeof(StreetLamps), "ownerLamps")?.GetValue(lampSl) as IDictionary;
                int mine = 0, all = 0;
                if (ol != null) foreach (DictionaryEntry kv in ol) { int n = (kv.Value as IList)?.Count ?? 0; all += n; if (lampKeys.ContainsValue(kv.Key)) mine += n; }
                Log($"Prop lights check: {mine} of our lamps in the game's {all}, {lampSl.litLamps} lit now, {lampKeys.Count} buildings, types {lampSl.types.Length}, buffer {UnityEngine.Rendering.HighDefinition.HDRenderPipeline.sgLampTypes?.count}, hour {Sun._?.hour:F1}.");
            }
            if (lampKeys.Count == 0) return;
            var mgr = VPIGPropManager._;
            if (mgr == null || fOwners == null) return;
            var owners = (Dictionary<object, List<int>>)fOwners.GetValue(mgr);
            lampGone.Clear();
            foreach (var kv in lampKeys) if (!owners.ContainsKey(kv.Key)) lampGone.Add(kv.Key);
            foreach (var o in lampGone) { StreetLamps.Unregister(lampKeys[o]); lampKeys.Remove(o); }
        }
    }
}
