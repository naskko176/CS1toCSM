using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Reflection;
using HarmonyLib;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.HighDefinition;

// CS1 Zoned: draws the Cities: Skylines 1 buildings converted by CS1toCSM.
// The game draws every prop itself (a GPU prop manager, one shared atlas), so a prop cannot wear its own textures.
// The converter therefore builds each building as a prop whose mesh is only a thin footprint slab (placement, collision,
// bulldozer, saving all work as for any prop), and this mod attaches the real building to it as a child mesh with the
// building's own textures, plus a second child for the transparent parts (glass) with the game's glass material.
// Files, next to this DLL in CS1Textures\: <item>_model.fbx, _albedo.png, _normal.png, _mask.png, _glass.fbx, _glass.json
namespace CS1Zoned
{
    public partial class CS1ZonedMod : SGCodeMod
    {
        public static CS1ZonedMod Instance;
        const string ChildPrefix = "CS1 ";

        class PartLook { public Mesh mesh; public Material mat; public string kind; public float glowOn = float.NaN, glowOff, glowInt = 1f; public bool uvAnim; public Mesh[] vMesh; public Material[] vMat; public bool rectFill; public bool Ordinary { get { return kind == "glass" || !float.IsNaN(glowOn) || uvAnim; } } }   // kind: main, cut (alpha-clipped), glass
        class Look
        {
            public readonly List<PartLook> parts = new List<PartLook>();
            public int slabSrc = -1; public float slabXa, slabZf;      // the footprint slab part and its texture origin: the front strip in the cut mode continues it
            public PartLook far; public int farOwner = -1;       // the CS1 asset's own LOD, and the one part that hands it over as the far model
            public bool Alive { get { if (parts.Count == 0) return false; foreach (var p in parts) if (p.mesh == null) return false; return true; } }
        }
        readonly Dictionary<string, Look> looks = new Dictionary<string, Look>();
        string curTex;                      // the CS1Textures folder of the building being loaded
        int lastPropCount = -1;
        bool logged;

        // Only one copy of this mod may run: a creator's item may bundle its own CS1Zoned.dll next to the shared mod's.
        // The first copy loaded owns the patches; any other copy stays idle (two copies would patch the game twice).
        bool duplicate;
        const string OwnerKey = "CS1Zoned.owner";

        public override void OnLoad()
        {
            string version = typeof(CS1ZonedMod).Assembly.GetName().Version.ToString();
            object owner = AppDomain.CurrentDomain.GetData(OwnerKey);
            if (owner != null)
            {
                duplicate = true;
                Log($"Another copy of CSMzoned is already running ({owner}); this copy ({version}, {Folder}) stays idle.");
                return;
            }
            AppDomain.CurrentDomain.SetData(OwnerKey, version + " in " + Folder);
            Instance = this;
            GroundSetup();
            VpigSetup();
            SnapSetup();
            try { PatchLots(); TestLots.Setup(); } catch (Exception ex) { LogWarning("Real buildings are off: " + ex); }
        }

        // the real-building half (Lots.cs): its [HarmonyPatch] classes, and the helpers it needs from here
        void PatchLots() { Harmony.PatchAll(typeof(TestLots).Assembly); }
        public string FileOfPublic(string id, string suffix) => FileOf(id, suffix);

        // the building's model bounds in prop space (footprint layer included), for the lot drawn under the prop
        public bool ItemBounds(string id, out Bounds b)
        {
            b = default;
            try
            {
                Look look = LookFor(id);
                if (look == null || look.parts.Count == 0) return ForeignBounds(id, out b);
                bool first = true;
                foreach (var p in look.parts)
                {
                    if (p.mesh == null) continue;
                    if (first) { b = p.mesh.bounds; first = false; } else b.Encapsulate(p.mesh.bounds);
                }
                return !first;
            }
            catch { return false; }
        }

        public override void OnSave(string folder) { if (!duplicate) TestLots.Save(folder); }
        public override void OnLoadData(string folder) { if (!duplicate) TestLots.LoadData(folder); }

        public override void OnSceneReady()
        {
            if (duplicate) return;
            lastPropCount = -1;
            texDirs.Clear();
            Apply();
            new GameObject("CSMzoned watcher").AddComponent<Watcher>();
            try { TestLots.SceneReady(); } catch (Exception ex) { LogWarning("Real buildings: " + ex.Message); }
            try { PanelSetup(); } catch (Exception ex) { LogWarning("Panel: " + ex.Message); }
        }

        public override void OnCityReady(bool loadedFromSave)
        {
            if (duplicate) return;
            texDirs.Clear();
            Apply();
            Log($"{looks.Count} CS1 buildings set up.");
        }

        public override void OnSceneUnloading()
        {
            if (duplicate) return;
            lastPropCount = -1;
            try { TestLots.SceneUnloading(); } catch { }
            // a new city brings new prefabs, meshes and a new prop renderer: forget everything tied to the old ones
            texDirs.Clear(); prefabItem.Clear(); notOurs.Clear(); vps.Clear(); ghosted.Clear(); slabMeshes.Clear(); repairLogged.Clear(); mapCount = -1;
        }

        bool Ready()
        {
            return PropsLibrary._ != null;
        }

        // ---- Whose buildings: any installed mod's, not only this mod's own.
        // A prop id is "<mod id>/<item>". It is a CS1 building when that mod has CS1Textures\<item>_parts.txt (or _model.fbx) in its
        // folder. So the converted buildings can live in their own Workshop items (just .csmpkg + CS1Textures) and be drawn by
        // the one shared copy of this mod. The id itself is the key everywhere (unique across mods); its file name is after the '/'.
        readonly Dictionary<string, string> texDirs = new Dictionary<string, string>();

        string TexDirOf(string id)
        {
            if (string.IsNullOrEmpty(id)) return null;
            if (texDirs.TryGetValue(id, out string d)) return d;
            d = null;
            int k = id.IndexOf('/');
            if (k > 0)
            {
                string modId = id.Substring(0, k), item = id.Substring(k + 1);
                foreach (var m in SGModManager.Mods)
                {
                    if (m?.manifest == null || m.manifest.id != modId || !m.Active) continue;
                    string t = Path.Combine(m.folder, "CS1Textures");
                    if (File.Exists(Path.Combine(t, item + "_parts.txt")) || File.Exists(Path.Combine(t, item + "_model.fbx"))) d = t;
                    break;
                }
            }
            if (d == null && k > 0)
            {
                // a prop of another mod that the player has zoned: its own small folder under the settings (only a _zoned.txt and a picture)
                string fd = Path.Combine(ForeignRoot, id.Substring(0, k));
                if (File.Exists(Path.Combine(fd, id.Substring(k + 1) + "_zoned.txt"))) d = fd;
            }
            texDirs[id] = d;
            return d;
        }

        public bool Mine(string id) => TexDirOf(id) != null;
        static string BaseName(string id) => id.Substring(id.IndexOf('/') + 1);
        string FileOf(string id, string suffix) => Path.Combine(TexDirOf(id) ?? "", BaseName(id) + suffix);

        // The prefab (so the placement ghost and every new copy carry the building), then copies already placed
        public void Apply()
        {
            if (!Ready()) return;
            var defs = PropsLibrary._.playerProps;
            if (defs != null)
                for (int i = 0; i < defs.Count; i++)
                {
                    string id;
                    try { id = SGModManager.GetPropID(i); } catch { continue; }
                    if (!Mine(id) || IsForeignId(id)) continue;
                    if (defs[i]?.prefab == null) continue;
                    if (vpig) prefabItem[defs[i].prefab] = id;
                    else Attach(defs[i].prefab, id);
                }
            lastPropCount = -1;
            ApplyPlaced();
        }

        public void ApplyPlaced()
        {
            if (!Ready() || DataManager._ == null) return;
            if (vpig) { VpGhosts(); return; }
            var props = DataManager._.allProps;
            if (props == null || props.Count == lastPropCount) return;
            lastPropCount = props.Count;
            for (int i = 0; i < props.Count; i++)
            {
                PropEntry e = props[i];
                string id = e.data.contentID;
                if (e.go == null || !Mine(id)) continue;
                Attach(e.go, id);
            }
        }



        // ---- Road snap: a building follows the nearest road while it is being placed.
        // The game's prop tool only snaps to path fences. For one of our buildings the cursor is moved to the nearest road,
        // on the side of the road the cursor is on, far enough out that the building's front edge meets the road edge, and
        // the building is turned to face the road (the game's own snap turns a prop's +Z toward what it snaps to; the converter
        // puts a building's front on +Z). Hold Alt to place it freely instead.
        const float SnapRange = 58f;        // metres from the cursor in which roads are looked for
        const float SnapGap = 0.3f;           // metres between the road's edge and the building's front
        static readonly Collider[] snapHits = new Collider[256];

        void SnapSetup()
        {
            try
            {
                Harmony.Patch(AccessTools.Method(typeof(PropTool), "SnapToPaths"), prefix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(SnapPrefix))));
                Harmony.Patch(AccessTools.Method(typeof(PropTool), nameof(PropTool.PropOverlapsBlocker)), postfix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(OverlapPostfix))));
                Harmony.Patch(AccessTools.Method(typeof(Surfaces), nameof(Surfaces.GroundAt)), postfix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(GroundAtPostfix))));
            }
            catch (Exception ex) { LogWarning("Road snapping unavailable: " + ex.Message); }
        }

        // The game puts a placed prop at Surfaces.GroundAt(its position): the terrain's height, whatever height the snap chose. While the
        // building is snapped to a road, its spot keeps the road's level instead, so the game levels the terrain up or down to the sidewalk.
        static bool snapHeld; static Vector3 snapSpot;
        public static void GroundAtPostfix(Vector3 position, ref float __result)
        {
            if (snapHeld && Mathf.Abs(position.x - snapSpot.x) < 0.001f && Mathf.Abs(position.z - snapSpot.z) < 0.001f) __result = snapSpot.y;
        }
        static float Flat2(Vector3 d) => d.x * d.x + d.z * d.z;

        // Nearest point of a road to the cursor (on the ground plane) and which side of the road the cursor is on.
        static void SnapOffer(SGModEdit.Road r, Vector3 cursor, float front, ref float best, ref Vector3 target, ref Vector3 outward)
        {
            if (r.bridge || r.tunnel || r.length < 1f || r.width < 1) return;
            Bounds box = new Bounds(r.start, Vector3.zero);
            box.Encapsulate(r.startHandle); box.Encapsulate(r.endHandle); box.Encapsulate(r.end);
            if (Flat2(box.ClosestPoint(cursor) - cursor) > best) return;
            int steps = Mathf.Clamp(Mathf.CeilToInt(r.length / 15f), 8, 96);
            float lo = 0f, hi = 1f, near = float.PositiveInfinity, at = 0f, dt = 1f / steps;
            for (int i = 0; i <= steps; i++)
            {
                float d = Flat2(SGModEdit.PointOn(r, i * dt) - cursor);
                if (d < near) { near = d; at = i * dt; }
            }
            lo = Mathf.Max(0f, at - dt); hi = Mathf.Min(1f, at + dt);
            for (int k = 0; k < 19; k++)               // ternary search between the two samples around the nearest one
            {
                float a = (lo * 2f + hi) / 3f, b = (lo + 2f * hi) / 3f;
                if (Flat2(SGModEdit.PointOn(r, a) - cursor) < Flat2(SGModEdit.PointOn(r, b) - cursor)) hi = b; else lo = a;
            }
            at = (lo + hi) * 0.5f;
            Vector3 p = SGModEdit.PointOn(r, at);
            float dist = Flat2(p - cursor);
            if (dist >= best || Mathf.Abs(p.y - cursor.y) > 18f) return;
            Vector3 along = SGModEdit.PointOn(r, Mathf.Min(1f, at + 0.002f)) - SGModEdit.PointOn(r, Mathf.Max(0f, at - 0.002f));
            along.y = 0f; along.Normalize();
            // a straight road: use its true line, so the building lines up with it exactly
            Vector3 line = r.end - r.start; line.y = 0f; line.Normalize();
            Vector3 side = new Vector3(line.z, 0f, -line.x);
            if (Mathf.Abs(Vector3.Dot(side, r.startHandle - r.start)) < 0.015f && Mathf.Abs(Vector3.Dot(side, r.endHandle - r.start)) < 0.015f)
            {
                along = line;
                p = r.start + line * Mathf.Clamp(Vector3.Dot(cursor - r.start, line), 0f, Vector3.Dot(r.end - r.start, line));
            }
            if (along.sqrMagnitude < 0.5f || Mathf.Abs(Vector3.Dot(cursor - p, along)) > 8f) return;   // beyond the road's end
            Vector3 n = Vector3.Cross(along, Vector3.up);
            if (Vector3.Dot(cursor - p, n) < 0f) n = -n;
            best = dist;
            outward = n;
            target = p + n * (r.width * 0.5f + SnapGap + front);
            target.y = RoadLevel(p, n, r.width, SGModEdit.GroundHeight(target));
        }

        // The height the building is placed at: the road's own sidewalk, not the terrain beside it. The game levels the ground
        // to a placed prop (raising or lowering it, with a smooth slope at the lot's edge), so a building put at road level
        // gets terrain that meets the sidewalk flush, as a CS1 Zoned lot does, wherever the road lies above or below the land.
        const float RoadLevelRange = 12f;   // metres: a road level further from the terrain than this is not trusted
        // The highest road or sidewalk surface under a point. The ground pieces of our own buildings are skipped: a ray must never read
        // a building's floor (or its apron) as if it were the sidewalk.
        static readonly RaycastHit[] roadHits = new RaycastHit[32];
        static bool RoadSurface(Vector3 from, float dist, int mask, out float y)
        {
            y = 0f; bool found = false;
            int c = Physics.RaycastNonAlloc(from, Vector3.down, roadHits, dist, mask, QueryTriggerInteraction.Ignore);
            for (int i = 0; i < c; i++)
            {
                var col = roadHits[i].collider;
                if (col == null || (col is MeshCollider mc && groundColliders.Contains(mc))) continue;
                if (!found || roadHits[i].point.y > y) { y = roadHits[i].point.y; found = true; }
            }
            return found;
        }

        static float RoadLevel(Vector3 p, Vector3 n, float width, float terrainY)
        {
            float y = p.y;
            try
            {
                Raycaster rc = Raycaster._;
                int mask = rc.roadsOnly.value | rc.sidewalksOnly.value;
                float inset = Mathf.Max(0.3f, width * 0.5f - 0.35f);          // just inside the road's outer (sidewalk) edge
                Vector3 o = p + n * inset; o.y = p.y + 3f;
                if (RoadSurface(o, 12f, mask, out float hy) && Mathf.Abs(hy - p.y) < 3f) y = hy;
            }
            catch { }
            return Mathf.Abs(y - terrainY) > RoadLevelRange ? terrainY : y;
        }

        // ---- Edge snap: next to a building of ours (a lot of ours: the lot is drawn on the building's footprint) the new
        // building slides until the two footprints touch, turned square to the neighbour: no gap is left between them.
        // Hold Alt to place freely.
        const float EdgeRange = 6f;        // metres from touching in which the snap pulls
        const float EdgeGap = 0.05f;       // left between the two footprints so the game does not read them as overlapping
        const float EdgeTolerance = 0.3f;  // metres two of our buildings may overlap before the game's "area occupied" applies
        static readonly Dictionary<Mesh, Bounds> edgeBounds = new Dictionary<Mesh, Bounds>();
        static readonly Collider[] occHits = new Collider[64];
        static readonly FieldInfo fPropType = AccessTools.Field(typeof(PropTool), "propTypeIndex");

        // the whole building (the lot is drawn on it), not just its lowest floor: a tower with floors below ground has a small "footprint"
        static readonly Dictionary<int, Bounds> ghostBounds = new Dictionary<int, Bounds>();
        static bool GhostBounds(int idx, out Bounds b)
        {
            if (ghostBounds.TryGetValue(idx, out b)) return true;
            try
            {
                var mesh = PropsLibrary._.playerProps[idx].prefab.GetComponent<MeshFilter>().sharedMesh;
                if (mesh == null) return false;
                b = mesh.bounds; ghostBounds[idx] = b; return true;
            }
            catch { return false; }
        }

        // two oriented boxes on the ground plane overlap? (the first shrunk by `shrink` on each side)
        static bool BoxesOverlap(Transform ta, Bounds a, float shrink, Transform tb, Bounds b)
        {
            Vector3 ca = ta.TransformPoint(a.center), cb = tb.TransformPoint(b.center);
            Vector3[] ax = { Flat(ta.right), Flat(ta.forward) }, bx = { Flat(tb.right), Flat(tb.forward) };
            float[] ea = { Mathf.Max(0.05f, a.extents.x - shrink), Mathf.Max(0.05f, a.extents.z - shrink) };
            float[] eb = { b.extents.x, b.extents.z };
            Vector3 d = cb - ca; d.y = 0f;
            Vector3[] axes = { ax[0], ax[1], bx[0], bx[1] };
            foreach (Vector3 n in axes)
            {
                float ra = Mathf.Abs(Vector3.Dot(n, ax[0])) * ea[0] + Mathf.Abs(Vector3.Dot(n, ax[1])) * ea[1];
                float rb = Mathf.Abs(Vector3.Dot(n, bx[0])) * eb[0] + Mathf.Abs(Vector3.Dot(n, bx[1])) * eb[1];
                if (Mathf.Abs(Vector3.Dot(n, d)) > ra + rb) return false;
            }
            return true;
        }
        static Vector3 Flat(Vector3 v) { v.y = 0f; return v.normalized; }

        static void EdgeSnap(ref Vector3 cursor, float rot, ref float snapTurn, Bounds fp)
        {
            try
            {
                if (foots.Count == 0) return;
                foots.RemoveAll(f => f.t == null);
                float gr = rot + snapTurn;
                Vector3 gOff = new Vector3(fp.center.x, 0f, fp.center.z);
                Vector3 gc = cursor + Quaternion.Euler(0f, gr, 0f) * gOff;
                float bestAbs = EdgeRange; bool found = false; Vector3 bestCursor = cursor; float bestRot = gr;
                foreach (var f in foots)
                {
                    var mf = f.t.GetComponent<MeshFilter>();
                    if (mf == null || mf.sharedMesh == null) continue;
                    float reachAll = new Vector2(f.b.extents.x, f.b.extents.z).magnitude + new Vector2(fp.extents.x, fp.extents.z).magnitude + EdgeRange + 5f;   // big buildings are far from each other's centres
                    if (Flat2(f.t.TransformPoint(f.b.center) - gc) > reachAll * reachAll) continue;
                    float nrot = f.t.eulerAngles.y;
                    float diff = Mathf.DeltaAngle(nrot, gr);
                    int k = Mathf.RoundToInt(diff / 90f);
                    if (Mathf.Abs(diff - 90f * k) > 6f) continue;               // not square to it: not snapped
                    float newRot = nrot + 90f * k;
                    Bounds nb = f.b;
                    Quaternion q = Quaternion.Euler(0f, nrot, 0f);
                    Vector3 gc2 = cursor + Quaternion.Euler(0f, newRot, 0f) * gOff;
                    Vector3 lg = Quaternion.Inverse(q) * (gc2 - f.t.position);
                    bool swap = (((k % 2) + 2) % 2) == 1;
                    float ex = swap ? fp.extents.z : fp.extents.x, ez = swap ? fp.extents.x : fp.extents.z;
                    float dx = lg.x - nb.center.x, dz = lg.z - nb.center.z;
                    float nx = nb.extents.x, nz = nb.extents.z;
                    for (int axis = 0; axis < 2; axis++)
                    {
                        float d = axis == 0 ? dx : dz, reach = axis == 0 ? nx + ex : nz + ez;
                        float otherGap = axis == 0 ? Mathf.Abs(dz) - (nz + ez) : Mathf.Abs(dx) - (nx + ex);
                        if (otherGap > -0.5f || Mathf.Abs(d) < 0.1f) continue;   // side by side only: the two must face each other along the other axis
                        float sh = Mathf.Sign(d) * (reach + EdgeGap) - d;
                        if (Mathf.Abs(sh) >= bestAbs) continue;
                        bestAbs = Mathf.Abs(sh); found = true;
                        Vector3 shift = q * (axis == 0 ? new Vector3(sh, 0f, 0f) : new Vector3(0f, 0f, sh));
                        bestCursor = gc2 + shift - Quaternion.Euler(0f, newRot, 0f) * gOff; bestCursor.y = cursor.y;
                        bestRot = newRot;
                    }
                }
                if (found) { cursor = bestCursor; snapTurn = bestRot - rot; }
            }
            catch (Exception ex) { Debug.LogWarning("CSMzoned: edge snapping failed: " + ex.Message); }
        }

        static bool IsOursCollider(Collider c)
        {
            if (c == null) return false;
            foreach (var f in foots) if (f.t != null && (c.transform == f.t || c.transform.IsChildOf(f.t))) return true;
            try { var lu = c.GetComponentInParent<LotUnit>(); if (lu != null && TestLots.Ours(lu)) return true; } catch { }
            return false;
        }

        // The game's "area occupied": a building of ours may touch another of ours (and its lot); anything else still blocks.
        // Ctrl+X while placing a building: it is put down wherever the cursor is, over other buildings too (dense neighbourhoods).
        // Lasts for this one building.
        public static bool force;

        // ---- Height of one placed building's visible parts (Ctrl+X, then PageUp / PageDown): for the odd building that stands too high or too low.
        // Only what is drawn moves. The height the building is placed at, the terrain levelling and the ground layer are not touched.
        // Every selection starts at 0. The height set while placing is kept for that one placed building (by its position) in the
        // settings folder (height.txt), and applied again when the city is loaded.
        public static float curHeight;                  // the height of the building being placed now; 0 at every new selection
        static float ghostSeen = -10f; static Vector3 ghostPos;
        static readonly Dictionary<string, float> heightOff = new Dictionary<string, float>();
        static bool heightLoaded;
        static float heightHeld = -1f, heightNext;
        static string HeightPath { get { return Path.Combine(Instance.SettingsFolder, "height.txt"); } }
        static string HeightKey(string item, Matrix4x4 m)
        {
            Vector4 p = m.GetColumn(3);
            return item + "|" + Mathf.RoundToInt(p.x * 10f) + "|" + Mathf.RoundToInt(p.z * 10f);
        }
        static void LoadHeights()
        {
            if (heightLoaded || Instance == null) return;
            heightLoaded = true;
            try
            {
                if (File.Exists(HeightPath))
                    foreach (string line in File.ReadAllLines(HeightPath))
                    {
                        string[] c = line.Split('\t');
                        if (c.Length == 2 && c[0].Contains("|") && float.TryParse(c[1], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out float v)) heightOff[c[0]] = v;
                    }
            }
            catch (Exception ex) { Instance.LogWarning("Could not read the building heights: " + ex.Message); }
        }
        static void SaveHeights()
        {
            try
            {
                Directory.CreateDirectory(Instance.SettingsFolder);
                File.WriteAllLines(HeightPath, heightOff.Select(kv => kv.Key + "\t" + kv.Value.ToString("0.00", System.Globalization.CultureInfo.InvariantCulture)));
            }
            catch (Exception ex) { Instance.LogWarning("Could not save the building heights: " + ex.Message); }
        }
        // the height of the building registered with this matrix; a building just placed under the ghost takes (and keeps) the ghost's height
        public static float HeightFor(string item, Matrix4x4 m)
        {
            LoadHeights();
            string key = HeightKey(item, m);
            Vector4 p = m.GetColumn(3);
            bool fresh = Time.unscaledTime - ghostSeen < 1.5f && (new Vector2(p.x - ghostPos.x, p.z - ghostPos.z)).sqrMagnitude < 9f;
            if (fresh)
            {
                bool had = heightOff.TryGetValue(key, out float old);
                if (Mathf.Abs(curHeight) < 0.005f) { if (had) { heightOff.Remove(key); SaveHeights(); } return 0f; }
                if (!had || Mathf.Abs(old - curHeight) > 0.001f) { heightOff[key] = curHeight; SaveHeights(); Instance.Log($"Height: {item} placed with {curHeight:0.00} m."); }
                return curHeight;
            }
            return heightOff.TryGetValue(key, out float v) ? v : 0f;
        }
        // the pavement of the lot (the footprint slab, and the slab of the whole rectangle) is the building's ground: a lowered building keeps it
        static bool IsPavement(Look look, int i)
        {
            return look != null && i >= 0 && i < look.parts.Count && (i == look.slabSrc || look.parts[i].rectFill);
        }
        // the placement ghost is a clone of the prefab: its child meshes move by the saved height, so the change shows while placing
        static FieldInfo fGhosts;
        static void GhostHeight(PropTool tool, string item, float off)
        {
            try
            {
                if (fGhosts == null) fGhosts = typeof(PropTool).GetField("ghosts", BindingFlags.NonPublic | BindingFlags.Instance);
                var list = fGhosts != null ? fGhosts.GetValue(tool) as List<GameObject> : null;
                if (list == null) return;
                Look look = Instance.LookFor(item);
                foreach (var g in list)
                {
                    if (g == null) continue;
                    Transform t = g.transform;
                    if (g.activeSelf) { ghostPos = t.position; ghostSeen = Time.unscaledTime; }
                    for (int c = 0; c < t.childCount; c++)
                    {
                        Transform ch = t.GetChild(c);
                        if (!ch.name.StartsWith(ChildPrefix, StringComparison.Ordinal)) continue;
                        int pi; bool pave = int.TryParse(ch.name.Substring(ChildPrefix.Length + 5), out pi) && IsPavement(look, pi);    // "CS1 Part <i>"
                        float want = pave ? 0f : off;
                        Vector3 lp = ch.localPosition;
                        if (Mathf.Abs(lp.y - want) > 0.001f) { lp.y = want; ch.localPosition = lp; }
                    }
                }
            }
            catch { }
        }
        static void HeightKeys(string item)
        {
            bool up = Input.GetKey(KeyCode.PageUp), down = Input.GetKey(KeyCode.PageDown);
            int dir = (Input.GetKeyDown(KeyCode.PageUp) ? 1 : 0) - (Input.GetKeyDown(KeyCode.PageDown) ? 1 : 0);
            if (!up && !down) heightHeld = -1f;
            else if (heightHeld < 0f) { heightHeld = Time.unscaledTime; heightNext = Time.unscaledTime + 0.5f; }
            else if (dir == 0 && Time.unscaledTime >= heightNext) { dir = up ? 1 : -1; heightNext = Time.unscaledTime + 0.1f; }
            if (dir != 0)
            {
                curHeight = Mathf.Round((curHeight + dir * 0.1f) * 100f) / 100f;
                SGModAPI.Notify($"Height {curHeight:+0.00;-0.00;0.00} m (End = back to 0). It applies to this building only.", 1.5f);
            }
            if (Input.GetKeyDown(KeyCode.End) && curHeight != 0f) { curHeight = 0f; SGModAPI.Notify("Height back to 0.", 1.5f); }
        }
        public static float lift, liftNote;       // a loose prop: metres above the ground (PageUp / PageDown), kept while it is being placed

        public static void OverlapPostfix(Transform prop, Bounds placement, ref bool __result)
        {
            if (!__result) return;
            try
            {
                var m = Instance;
                if (m == null || PropTool._ == null) return;
                int idx = (int)fPropType.GetValue(PropTool._);
                if (idx < 0 || !(SGModManager.GetPropID(idx) is string pid) || !m.Mine(pid)) return;
                bool loose = TestLots.IsProp(pid);
                if (loose) { __result = false; return; }          // a loose prop goes anywhere, on the water too
                if (foots.Count == 0 && !force) return;
                Vector3 c = prop.TransformPoint(placement.center);
                if (TerrainMaskMap._.UnderWater(c)) return;
                if (force) { __result = false; return; }       // forced (or a loose prop): nothing blocks it
                int mask = Raycaster._.terraformingBlockers.value;
                int n = Physics.OverlapBoxNonAlloc(c, placement.extents, occHits, prop.rotation, mask, QueryTriggerInteraction.Ignore);
                if (n == 0 || n >= occHits.Length) return;
                for (int i = 0; i < n; i++) if (!IsOursCollider(occHits[i])) return;       // something else is in the way
                if (!GhostBounds(idx, out Bounds gb)) return;
                foreach (var f in foots)
                {
                    if (f.t == null) continue;
                    float reachAll = new Vector2(f.b.extents.x, f.b.extents.z).magnitude + new Vector2(gb.extents.x, gb.extents.z).magnitude + 2f;
                    if (Flat2(f.t.TransformPoint(f.b.center) - prop.TransformPoint(gb.center)) > reachAll * reachAll) continue;
                    if (BoxesOverlap(prop, gb, EdgeTolerance, f.t, f.b)) return;           // on another of our buildings: still blocked
                }
                __result = false;
            }
            catch { }
        }

        public static bool SnapPrefix(PropTool __instance, ref Vector3 cursor, int ___propTypeIndex, float ___rotation, ref float ___snapTurn, Bounds ___ghostFootprint)
        {
            try
            {
                var m = Instance;
                if (m == null || !m.Ready() || ___propTypeIndex < 0) return true;
                if (!(SGModManager.GetPropID(___propTypeIndex) is string pid) || !m.Mine(pid)) return true;
                if (TestLots.IsProp(pid))           // a loose prop goes exactly where the cursor is: no road or neighbour snap; PageUp / PageDown raise and lower it
                {
                    float dy = (Input.GetKey(KeyCode.PageUp) ? 1f : 0f) - (Input.GetKey(KeyCode.PageDown) ? 1f : 0f);
                    bool fast = Input.GetKey(KeyCode.LeftShift) || Input.GetKey(KeyCode.RightShift);
                    if (dy != 0f)
                    {
                        lift += dy * Time.unscaledDeltaTime * (fast ? 4f : 1f);
                        if (Time.unscaledTime - liftNote > 0.4f) { liftNote = Time.unscaledTime; SGModAPI.Notify($"Height {lift:+0.00;-0.00;0.00} m (End = back to the ground)", 1.2f); }
                    }
                    if (Input.GetKeyDown(KeyCode.End)) { lift = 0f; SGModAPI.Notify("Height back to the ground.", 1.5f); }
                    cursor.y += lift;
                    return false;
                }
                ToolManager._.HideRings(0);
                snapHeld = false;
                if ((Input.GetKey(KeyCode.LeftControl) || Input.GetKey(KeyCode.RightControl)) && Input.GetKeyDown(KeyCode.X))
                {
                    force = !force;
                    SGModAPI.Notify(force ? "Force place ON: this building can overlap others. Press Ctrl+X again to switch it off." : "Force place off.", 3f);
                }
                if ((Input.GetKey(KeyCode.LeftControl) || Input.GetKey(KeyCode.RightControl)) && Input.GetKeyDown(KeyCode.L))
                {
                    if (!TestLots.HasOutline(pid)) SGModAPI.Notify("This building has no footprint outline: its lot is always a rectangle.", 3f);
                    else SGModAPI.Notify(TestLots.ToggleCut(pid) ? "Lot cut to the building's footprint (for this building). Press Ctrl+L again for a plain rectangle." : "Lot is a plain rectangle again (for this building).", 3.5f);
                }
                if (force) HeightKeys(pid);
                GhostHeight(__instance, pid, curHeight);
                if (Input.GetKey(KeyCode.LeftAlt) || Input.GetKey(KeyCode.RightAlt)) return false;
                float front = Mathf.Max(0f, ___ghostFootprint.max.z);      // from the building's origin to its front edge
                Vector3 target = cursor, outward = Vector3.zero;
                float best = SnapRange * SnapRange;
                SGModEdit.Road r = default;
                int n = Physics.OverlapSphereNonAlloc(cursor, SnapRange, snapHits, Raycaster._.roadsOnly, QueryTriggerInteraction.Ignore);
                for (int i = 0; i < n; i++)
                {
                    var spline = snapHits[i].GetComponentInParent<SplineComputer>();
                    if (spline != null && SGModEdit.TryGetRoad(spline.allRoadsIndex, out r)) SnapOffer(r, cursor, front, ref best, ref target, ref outward);
                    snapHits[i] = null;
                }
                if (outward.sqrMagnitude < 0.5f)                            // nothing found by collider: look at every road
                {
                    int slots = SGModEdit.RoadSlots;
                    for (int j = 0; j < slots; j++)
                        if (SGModEdit.TryGetRoad(j, out r)) SnapOffer(r, cursor, front, ref best, ref target, ref outward);
                }
                if (outward.sqrMagnitude > 0.5f)
                {
                    cursor = target; snapSpot = target; snapHeld = true;
                    ___snapTurn = Mathf.Atan2(-outward.x, -outward.z) * Mathf.Rad2Deg - ___rotation;   // +Z toward the road
                }
                if (!force && GhostBounds(___propTypeIndex, out Bounds gbb)) EdgeSnap(ref cursor, ___rotation, ref ___snapTurn, gbb);
                if (snapHeld) snapSpot = cursor;          // the spot after any edge snap, at the road's level
                return false;
            }
            catch (Exception ex) { Debug.LogWarning("CSMzoned: road snapping failed: " + ex.Message); return true; }
        }

        // ---- Ground: a building with floors below ground level digs the terrain down to them.
        // When a prop is placed the game levels the terrain to the prop's collision shape (a flat box). For a building
        // that has a <item>_ground.txt the box is replaced by a collider that follows the building's own low floors.
        readonly Dictionary<string, Mesh> grounds = new Dictionary<string, Mesh>();
        bool groundFailed;

        bool paintPatched; int paintTries;
        public void TryPatchPaint()
        {
            if (paintPatched || paintTries > 120) return;
            paintTries++;
            try
            {
                var painter = TerrainManager._ == null ? null : typeof(TerrainManager).GetField("terrainPainter", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance)?.GetValue(TerrainManager._);
                if (painter == null) return;                       // the terrain is not set up yet: tried again every second
                var wg = painter.GetType().GetMethod("WriteGround", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                paintPatched = true;
                if (wg != null) Harmony.Patch(wg, prefix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(PaintPrefix))));
                else LogWarning("Ground paint hook not found: the gravel verge beside buildings stays as the game paints it.");
            }
            catch (Exception ex) { paintPatched = true; LogWarning("Ground paint hook unavailable: " + ex.Message); }
        }

        void GroundSetup()
        {
            try
            {
                Harmony.Patch(AccessTools.Method(typeof(PropTool), "SpawnProp"), postfix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(SpawnPostfix))));
                Harmony.Patch(AccessTools.Method(typeof(PropTool), "LevelGround"),
                    prefix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(LevelPrefix))),
                    postfix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(LevelPostfix))));
                Harmony.Patch(AccessTools.Method(typeof(FloraMatrix), "RegrowCell"), prefix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(RegrowPrefix))));
                TryPatchPaint();
            }
            catch (Exception ex) { LogWarning("Ground digging unavailable: " + ex.Message); }
        }

        // The game levels the ground under a placed prop with a blur of 1 cell: a sheer wall where the lot meets a hill (the
        // steep-slope rocks grow there). A building gets the gentle blend a lot gets.
        static readonly HashSet<GameObject> placedOurs = new HashSet<GameObject>();
        static int savedBlur = -1;
        const int BuildingBlur = 7;
        const float HoleDepth = -0.35f;   // floors lower than this (metres under the ground) become a hole in the terrain
        class HoleInfo { public float x0, z0, cell; public int nx, nz; public bool[,] cells; public bool[,] env; }
        readonly Dictionary<string, HoleInfo> holeInfo = new Dictionary<string, HoleInfo>();
        const float FloorSink = 0.12f;   // the levelled terrain lies this far under the model's floors, so grass never breaks through them

        static readonly HashSet<GameObject> looseProps = new HashSet<GameObject>();

        public static bool LevelPrefix(PropTool __instance, List<GameObject> placed)
        {
            try
            {
                savedBlur = -1;
                if (placed == null) return true;
                bool allLoose = placed.Count > 0;
                foreach (var g in placed) if (g == null || !looseProps.Contains(g)) { allLoose = false; break; }
                if (allLoose) { foreach (var g in placed) looseProps.Remove(g); return false; }      // a loose prop leaves the terrain alone
                bool ours = false;
                foreach (var g in placed) if (g != null && placedOurs.Contains(g)) { ours = true; break; }
                if (!ours) return true;
                foreach (var g in placed) if (g != null && placedOurs.Contains(g)) { AddFoot(g); ClearFootFlora(g); RepaveSoon(g); }
                savedBlur = __instance.flattenBlur;
                __instance.flattenBlur = Mathf.Max(savedBlur, BuildingBlur);
                placedOurs.Clear();
            }
            catch { }
            return true;
        }

        // After digging, the game regrows flora (trees, rocks) on every changed cell its blocker test does not see; the thin ground
        // shape is not one, so rocks used to appear on the building's floors. No regrowth over a building's ground.
        internal static readonly List<MeshCollider> groundColliders = new List<MeshCollider>();
        // Footprints of our buildings (the prop's own thin slab). Flora inside is cleared when a building is placed, and the game's
        // regrowth after the terraforming is refused there: its blocker test does not see the slab, so trees came back (or stayed)
        // in the courtyards and on the edges.
        class Foot { public Transform t; public Bounds b; public string item; public List<Vector4> apron; public float apronAt; public Vector4? lot; public bool lotDone; }
        static readonly List<Foot> foots = new List<Foot>();
        const float FootPad = 4f;
        // The game repaints the terrain's ground paint when a lot is made, but not while it is still levelling the terrain for the
        // placement (which is the moment a building's lot is made). So the repaint is asked for again once the levelling is done.
        static readonly List<KeyValuePair<float, Bounds>> repaveLater = new List<KeyValuePair<float, Bounds>>();
        static void RepaveSoon(GameObject g)
        {
            var mf = g != null ? g.GetComponent<MeshFilter>() : null;
            if (mf == null || mf.sharedMesh == null) return;
            var b = mf.sharedMesh.bounds;
            repaveLater.Add(new KeyValuePair<float, Bounds>(Time.unscaledTime + 5f, new Bounds(g.transform.TransformPoint(b.center), new Vector3(b.size.x, 4f, b.size.z))));
        }
        public void RepaveTick()
        {
            if (repaveLater.Count == 0) return;
            for (int i = repaveLater.Count - 1; i >= 0; i--)
            {
                if (Time.unscaledTime < repaveLater[i].Key) continue;
                var bd = repaveLater[i].Value; repaveLater.RemoveAt(i);
                try { if (TerrainBlend._ != null) { TerrainBlend._.Repave(bd); if (repaveLogged < 5) { repaveLogged++; Log("Ground paint: asked the game to repaint the terrain around a new building."); } } } catch (Exception ex) { LogWarning("Repaint request: " + ex.Message); }
            }
        }
        static int repaveLogged;

        static void AddFoot(GameObject g, string item = null)
        {
            var mf = g != null ? g.GetComponent<MeshFilter>() : null;
            if (mf == null || mf.sharedMesh == null) return;
            foreach (var f in foots) if (f.t == g.transform) { if (f.item == null) f.item = item; return; }
            foots.Add(new Foot { t = g.transform, b = mf.sharedMesh.bounds, item = item });
        }
        static bool InFoot(float x, float z, float pad)
        {
            if (foots.Count == 0) return false;
            foots.RemoveAll(f => f.t == null);
            foreach (var f in foots)
            {
                Vector3 l = f.t.InverseTransformPoint(new Vector3(x, f.t.position.y, z));
                if (Mathf.Abs(l.x - f.b.center.x) <= f.b.extents.x + pad && Mathf.Abs(l.z - f.b.center.z) <= f.b.extents.z + pad) return true;
            }
            return false;
        }
        static void ClearFootFlora(GameObject g)
        {
            var mf = g != null ? g.GetComponent<MeshFilter>() : null;
            if (mf == null || mf.sharedMesh == null) return;
            Bounds b = mf.sharedMesh.bounds; var t = g.transform;
            for (float lx = -b.extents.x - FootPad; lx <= b.extents.x + FootPad + 1.9f; lx += 2f)
                for (float lz = -b.extents.z - FootPad; lz <= b.extents.z + FootPad + 1.9f; lz += 2f)
                {
                    Vector3 w = t.TransformPoint(new Vector3(b.center.x + Mathf.Min(lx, b.extents.x + FootPad), b.center.y, b.center.z + Mathf.Min(lz, b.extents.z + FootPad)));
                    try { FloraMatrix._.ClearFloraAtWorldPosition(w); } catch { }
                }
        }

        public static bool RegrowPrefix(byte x, byte z, Vector3 terrainPos)
        {
            try
            {
                float cx = terrainPos.x + (x + 0.5f) * 4f, cz = terrainPos.z + (z + 0.5f) * 4f;
                if (InFoot(cx, cz, FootPad)) return false;     // trees and rocks never regrow inside a building's footprint
                if (groundColliders.Count == 0) return true;
                groundColliders.RemoveAll(c => c == null);
                foreach (var c in groundColliders)
                {
                    var b = c.bounds;
                    if (cx < b.min.x - 3f || cx > b.max.x + 3f || cz < b.min.z - 3f || cz > b.max.z + 3f) continue;
                    for (int i = 0; i < 5; i++)
                    {
                        float ox = i == 1 ? -2f : i == 2 ? 2f : 0f, oz = i == 3 ? -2f : i == 4 ? 2f : 0f;
                        var ray = new Ray(new Vector3(cx + ox, b.max.y + 50f, cz + oz), Vector3.down);
                        if (c.Raycast(ray, out RaycastHit _, b.size.y + 100f)) return false;
                    }
                }
            }
            catch { }
            return true;
        }

        // ---- Apron: the strip between a building's own ground and the road's sidewalk.
        // A building's ground layer ends at its model's edge; wherever the road's sidewalk lies further out, the terrain between them was
        // left to the game's blend: lower than the sidewalk, steep, painted gravel with rocks. A game lot covers that strip with its own
        // flat ground. Here the strip becomes part of the building's ground: it is levelled flat at the sidewalk's height (a flat piece
        // added to the ground collider) and painted as the game's paved lot ground.
        static readonly Dictionary<string, Vector4> groundBox = new Dictionary<string, Vector4>();
        class GroundOut { public float x0, z0, cell; public int nx, nz; public bool[,] outside; }
        static readonly Dictionary<string, GroundOut> groundOut = new Dictionary<string, GroundOut>();
        const float ApronSlice = 2f, ApronReach = 16f;
        // A plain rectangle lot covers its whole rectangle like a game lot: the parts of the rectangle outside the building's own ground
        // (a cut corner, a recess) are levelled flat at the building's floor and get the lot ground paint.
        static readonly HashSet<string> fillLogged = new HashSet<string>();
        static bool GroundOutFor(string item, out GroundOut go)
        {
            if (groundOut.TryGetValue(item, out go)) return true;
            go = new GroundOut { x0 = 0f, z0 = 0f, cell = 1f, nx = 0, nz = 0, outside = new bool[0, 0] };      // no ground data: the outline alone decides
            return Instance != null && File.Exists(Instance.FileOfPublic(item, "_outline.txt"));
        }
        static void FillRectangle(List<Vector4> rects, Bounds b, string item)
        {
            if (item == null || TestLots.CutLot(item) || !GroundOutFor(item, out var go)) { if (item != null && fillLogged.Add(item)) Instance?.Log($"Ground: {item}: no rectangle fill (lot cut to the footprint: {TestLots.CutLot(item)}, ground data: {groundOut.ContainsKey(item)})."); return; }
            if (Instance != null && Instance.ItemBounds(item, out Bounds ib)) b = ib;       // the same rectangle the lot uses
            int before = rects.Count;
            float c = go.cell;
            // the building's footprint outline, when it has one: everything in the rectangle outside that polygon is filled
            List<Vector2> poly = null;
            try
            {
                string op = Instance?.FileOfPublic(item, "_outline.txt");
                if (op != null && File.Exists(op))
                {
                    poly = new List<Vector2>();
                    foreach (string line in File.ReadAllLines(op))
                    {
                        string[] cc = line.Split('\t');
                        if (cc.Length >= 2 && float.TryParse(cc[0], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out float px) && float.TryParse(cc[1], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out float pz)) poly.Add(new Vector2(px, pz));
                    }
                    if (poly.Count < 3) poly = null;
                }
            }
            catch { poly = null; }
            if (poly != null)
            {
                float area = 0f;
                for (int i = 0, j = poly.Count - 1; i < poly.Count; j = i++) area += (poly[j].x + poly[i].x) * (poly[j].y - poly[i].y);
                if (Mathf.Abs(area) * 0.5f > 0.97f * b.size.x * b.size.z) return;      // already (nearly) a rectangle: nothing to fill
            }
            bool Inside(float px, float pz)
            {
                bool inside = false;
                for (int i = 0, j = poly.Count - 1; i < poly.Count; j = i++)
                    if ((poly[i].y > pz) != (poly[j].y > pz) && px < (poly[j].x - poly[i].x) * (pz - poly[i].y) / (poly[j].y - poly[i].y) + poly[i].x) inside = !inside;
                return inside;
            }
            for (float z = b.min.z; z < b.max.z - 0.01f; z += c)
            {
                float zc = z + c * 0.5f, xs = float.NaN;
                for (float x = b.min.x; x < b.max.x + c; x += c)
                {
                    bool fill = false;
                    if (x < b.max.x - 0.01f)
                    {
                        int ix = Mathf.FloorToInt((x + c * 0.5f - go.x0) / c), iz = Mathf.FloorToInt((zc - go.z0) / c);
                        fill = poly != null ? !Inside(x + c * 0.5f, zc) : (ix < 0 || iz < 0 || ix >= go.nx || iz >= go.nz || go.outside[iz, ix]);
                    }
                    if (fill && float.IsNaN(xs)) xs = x;
                    else if (!fill && !float.IsNaN(xs)) { rects.Add(new Vector4(xs, z, Mathf.Min(x, b.max.x), Mathf.Min(z + c, b.max.z))); xs = float.NaN; }
                }
            }
            if (fillLogged.Add(item)) Instance?.Log($"Ground: {item}: {rects.Count - before} strips fill the lot rectangle outside the building (rectangle {b.size.x:F1} x {b.size.z:F1} m, ground grid {go.nx} x {go.nz} cells of {c:F2} m).");
        }
        // ramps (optional): one entry per rect, (side, footprint edge, rise of the sidewalk above the building's floor); side -1 = flat
        static List<Vector4> ApronRects(Transform t, Bounds b, string item, List<Vector3> ramps = null)
        {
            var rects = new List<Vector4>();
            try
            {
                Raycaster rc = Raycaster._;
                int mask = rc.roadsOnly.value | rc.sidewalksOnly.value;
                Vector4 bx = (item != null && groundBox.TryGetValue(item, out var gb)) ? gb : new Vector4(b.min.x, b.min.z, b.max.x, b.max.z);
                float y0 = t.position.y;
                for (int side = 0; side < 4; side++)
                {
                    bool alongZ = side < 2;                         // sides 0/1 are the -x/+x edges, 2/3 the -z/+z edges
                    float a0 = alongZ ? bx.y : bx.x, a1 = alongZ ? bx.w : bx.z;
                    float edge = side == 0 ? bx.x : side == 1 ? bx.z : side == 2 ? bx.y : bx.w;
                    float dir = (side == 0 || side == 2) ? -1f : 1f;
                    for (float a = a0; a < a1 - 0.01f; a += ApronSlice)
                    {
                        float ae = Mathf.Min(a + ApronSlice, a1), ac = (a + ae) * 0.5f;
                        float d = -1f, rise = 0f;
                        // the sidewalk within 1.2 m of the building's height first (as always); on a sloping road, one up to 3.5 m away
                        for (int pass = 0; pass < 2 && d < 0f; pass++)
                            for (float o = 0f; o <= ApronReach; o += 0.5f)
                            {
                                float e = edge + dir * o;
                                Vector3 w = t.TransformPoint(alongZ ? new Vector3(e, 0f, ac) : new Vector3(ac, 0f, e));
                                if (RoadSurface(new Vector3(w.x, y0 + 4f, w.z), 9f, mask, out float hy) && Mathf.Abs(hy - y0) < (pass == 0 ? 1.2f : 3.5f)) { d = o; rise = hy - y0; break; }
                            }
                        if (d < 0.6f) continue;                      // no road in reach, or the sidewalk already touches the building
                        float from = edge - dir * 1f, to = edge + dir * (d + 0.3f);
                        float lo = Mathf.Min(from, to), hi = Mathf.Max(from, to);
                        while (ramps != null && ramps.Count < rects.Count) ramps.Add(new Vector3(-1f, 0f, 0f));
                        rects.Add(alongZ ? new Vector4(lo, a, hi, ae) : new Vector4(a, lo, ae, hi));
                        ramps?.Add(Mathf.Abs(rise) > 0.05f ? new Vector3(side, edge, rise) : new Vector3(-1f, 0f, 0f));
                    }
                }
            }
            catch (Exception ex) { Instance?.Log("Ground: strips beside the building failed: " + ex.Message); }
            while (ramps != null && ramps.Count < rects.Count) ramps.Add(new Vector3(-1f, 0f, 0f));
            try { FillRectangle(rects, b, item); } catch (Exception ex) { Instance?.Log("Ground: fill of the lot rectangle failed: " + ex.Message); }
            return rects;
        }

        static Mesh WithApron(Mesh ground, List<Vector4> rects, List<Vector3> ramps = null)
        {
            var v = new List<Vector3>(); var t = new List<int>();
            ground.GetVertices(v); t.AddRange(ground.GetTriangles(0));
            float y = -FloorSink;
            void Quad(float x0, float z0, float x1, float z1, float ya, float yb, bool alongX)
            {
                // heights ya at the low end of the axis, yb at the high end
                int i = v.Count;
                float h00 = alongX ? ya : ya, h01 = alongX ? ya : yb, h11 = alongX ? yb : yb, h10 = alongX ? yb : ya;
                v.Add(new Vector3(x0, h00, z0)); v.Add(new Vector3(x0, h01, z1)); v.Add(new Vector3(x1, h11, z1)); v.Add(new Vector3(x1, h10, z0));
                t.AddRange(new[] { i, i + 1, i + 2, i, i + 2, i + 3, i, i + 2, i + 1, i, i + 3, i + 2 });
            }
            for (int n = 0; n < rects.Count; n++)
            {
                var r = rects[n];
                Vector3 rp = ramps != null && n < ramps.Count ? ramps[n] : new Vector3(-1f, 0f, 0f);
                if (rp.x < 0f) { Quad(r.x, r.y, r.z, r.w, y, y, true); continue; }
                int side = (int)rp.x; float e = rp.y, top = y + rp.z;
                // the part under and up to the building's edge stays flat at its floor; from the edge to the sidewalk it climbs (or falls) to the sidewalk
                if (side == 0) { Quad(e, r.y, r.z, r.w, y, y, true); Quad(r.x, r.y, e, r.w, top, y, true); }
                else if (side == 1) { Quad(r.x, r.y, e, r.w, y, y, true); Quad(e, r.y, r.z, r.w, y, top, true); }
                else if (side == 2) { Quad(r.x, e, r.z, r.w, y, y, false); Quad(r.x, r.y, r.z, e, top, y, false); }
                else { Quad(r.x, r.y, r.z, e, y, y, false); Quad(r.x, e, r.z, r.w, y, top, false); }
            }
            var m = new Mesh { name = ground.name + " + apron", indexFormat = IndexFormat.UInt32 };
            m.SetVertices(v); m.SetTriangles(t, 0); m.RecalculateBounds();
            return m;
        }

        // The game repaints the terrain's ground paint now and then (after roads or lots change). The apron cells get the game's paved lot
        // ground (lots = 128) wherever nothing is painted, so the strip looks like the ground of a game lot.
        static bool paintLogged;
        public static void PaintPrefix(object[] __args)
        {
            try
            {
                if (__args == null || __args.Length < 3 || !(__args[1] is byte[] paved) || !(__args[2] is byte[] lots) || paved.Length != 512 * 512 || lots.Length != 512 * 512 || foots.Count == 0 || !HoleSetup()) return;
                object terrain = __args[0]; if (Gone(terrain)) return;
                var tp = (Vector3)mGetPos.Invoke(terrain, null);
                foots.RemoveAll(f => f.t == null);
                int changed = 0, near = 0, rectN = 0;
                foreach (var f in foots)
                {
                    Vector3 c = f.t.position;
                    if (c.x < tp.x - 80f || c.x > tp.x + 592f || c.z < tp.z - 80f || c.z > tp.z + 592f) continue;
                    near++;
                    continue;      // no terrain paint at all (it shows as gravel): the building's own slab is the only paved ground
                    if (f.apron == null || (f.apron.Count == 0 && Time.unscaledTime > f.apronAt + 20f)) { f.apron = ApronRects(f.t, f.b, f.item); f.apronAt = Time.unscaledTime; }
                    if (!f.lotDone && f.item != null)
                    {
                        f.lotDone = true;                                      // a plain rectangle lot: its whole rectangle is paved
                        if (false && !TestLots.CutLot(f.item) && Instance != null && Instance.ItemBounds(f.item, out Bounds lb) && lb.size.x > 1f && lb.size.z > 1f) f.lot = new Vector4(lb.min.x, lb.min.z, lb.max.x, lb.max.z);
                    }
                    var paintRects = new List<Vector4>(f.apron); if (f.lot.HasValue) paintRects.Add(f.lot.Value);
                    rectN += paintRects.Count;
                    bool newest = ReferenceEquals(f, foots[foots.Count - 1]); int cTot = 0, cZero = 0, cHigh = 0, cMid = 0, cDone = 0, fillRects = 0;
                    foreach (var r in paintRects)
                    {
                        Vector3 p0 = f.t.TransformPoint(new Vector3(r.x, 0f, r.y)), p1 = f.t.TransformPoint(new Vector3(r.x, 0f, r.w)), p2 = f.t.TransformPoint(new Vector3(r.z, 0f, r.w)), p3 = f.t.TransformPoint(new Vector3(r.z, 0f, r.y));
                        int x0 = Mathf.Max(0, Mathf.FloorToInt(Mathf.Min(p0.x, p1.x, p2.x, p3.x) - tp.x)), x1 = Mathf.Min(511, Mathf.CeilToInt(Mathf.Max(p0.x, p1.x, p2.x, p3.x) - tp.x));
                        int z0 = Mathf.Max(0, Mathf.FloorToInt(Mathf.Min(p0.z, p1.z, p2.z, p3.z) - tp.z)), z1 = Mathf.Min(511, Mathf.CeilToInt(Mathf.Max(p0.z, p1.z, p2.z, p3.z) - tp.z));
                        for (int z = z0; z <= z1; z++)
                            for (int x = x0; x <= x1; x++)
                            {
                                Vector3 l = f.t.InverseTransformPoint(new Vector3(tp.x + x + 0.5f, f.t.position.y, tp.z + z + 0.5f));
                                if (l.x < r.x || l.x > r.z || l.z < r.y || l.z > r.w) continue;
                                int k = z * 512 + x;
                                if (newest) { cTot++; if (lots[k] == 0) cZero++; else if (lots[k] >= 128) cHigh++; else cMid++; if (paved[k] == 254 && lots[k] == 0) cDone++; }
                                if (lots[k] != 0 && lots[k] < 128) continue;      // untouched ground, or the lot's own lawn (128..255), becomes paved lot ground
                                lots[k] = 0; paved[k] = 254; changed++;                  // the sidewalk's own paint, so the filled ground matches it
                            }
                    }
                }
                if (changed > 0 && !paintLogged) { paintLogged = true; Instance?.Log($"Ground paint: {changed} cells between buildings and sidewalks painted as paved lot ground (logged once)."); }
            }
            catch { }
        }


        public static void LevelPostfix(PropTool __instance)
        {
            try { if (savedBlur >= 0) { __instance.flattenBlur = savedBlur; savedBlur = -1; } } catch { }
        }

        public static void SpawnPostfix(int propIndex, GameObject __result)
        {
            var m = Instance;
            if (m == null || m.groundFailed || __result == null) return;
            try
            {
                if (propIndex >= 0 && SGModManager.GetPropID(propIndex) is string pid && m.Mine(pid)) { if (TestLots.IsProp(pid)) looseProps.Add(__result); else { placedOurs.Add(__result); AddFoot(__result, pid); TestLots.Placed(pid, __result); m.ReleaseSoon(); } }
            }
            catch { }
            try { m.ShapeGround(propIndex, __result); }
            catch (Exception ex) { m.groundFailed = true; m.LogWarning("Ground digging stopped: " + ex); }
        }

        void ShapeGround(int propIndex, GameObject go)
        {
            if (!Ready() || propIndex < 0) return;
            string id;
            try { id = SGModManager.GetPropID(propIndex); } catch { return; }
            if (!Mine(id) || TestLots.IsProp(id)) return;       // a loose prop does not dig the terrain
            string item = id;
            if (!grounds.TryGetValue(item, out Mesh mesh))
            {
                mesh = BuildGround(item);
                grounds[item] = mesh;
            }
            if (mesh == null) return;
            var box = go.GetComponent<BoxCollider>();
            if (box != null) UnityEngine.Object.DestroyImmediate(box);
            var mc = go.AddComponent<MeshCollider>();
            mc.sharedMesh = mesh;
            try
            {
                var mfg = go.GetComponent<MeshFilter>();
                var ramps = new List<Vector3>();
                var ap = ApronRects(go.transform, mfg.sharedMesh.bounds, item, ramps);
                if (ap.Count > 0) { mc.sharedMesh = WithApron(mesh, ap, ramps); Log($"Ground: {item}: {ap.Count} strips between the building and the sidewalk are levelled flat with it."); }
            }
            catch (Exception ex) { LogWarning("Apron: " + ex.Message); }
            groundColliders.Add(mc);
            PunchHoles(go, item);
            if (warned.Add(item + "/ground")) Log($"Ground: {item} digs the terrain to its own floors.");
        }

        // The terrain classes live in a Unity module this mod is not built against: reached through reflection.
        static MethodInfo mTerrainAt, mGetPos, mGetHoles, mSetHoles;
        static PropertyInfo pTerrainData, pHoleRes, pSize;
        static bool holeReflect;
        static bool HoleSetup()
        {
            if (holeReflect) return mSetHoles != null;
            holeReflect = true;
            try
            {
                mTerrainAt = typeof(TerrainManager).GetMethod("GetTerrainFromWorldPosition", new[] { typeof(Vector3) });
                var tt = mTerrainAt.ReturnType;
                pTerrainData = tt.GetProperty("terrainData");
                mGetPos = tt.GetMethod("GetPosition", Type.EmptyTypes);
                var dt = pTerrainData.PropertyType;
                pHoleRes = dt.GetProperty("holesResolution"); pSize = dt.GetProperty("size");
                mGetHoles = dt.GetMethod("GetHoles"); mSetHoles = dt.GetMethod("SetHoles");
            }
            catch (Exception ex) { mSetHoles = null; Instance?.LogWarning("Terrain holes unavailable (underground floors will not cut the terrain): " + ex.Message); }
            return mSetHoles != null;
        }
        static bool Gone(object o) => o == null || (o is UnityEngine.Object u && u == null);

        static void SetHoleCells(object terrain, HashSet<long> cells, bool solid)
        {
            var td = pTerrainData.GetValue(terrain, null);
            if (Gone(td)) return;
            int minx = int.MaxValue, minz = int.MaxValue, maxx = -1, maxz = -1;
            foreach (long key in cells) { int x = (int)(key >> 20), z = (int)(key & 0xFFFFF); minx = Math.Min(minx, x); maxx = Math.Max(maxx, x); minz = Math.Min(minz, z); maxz = Math.Max(maxz, z); }
            if (maxx < 0) return;
            var arr = (bool[,])mGetHoles.Invoke(td, new object[] { minx, minz, maxx - minx + 1, maxz - minz + 1 });
            foreach (long key in cells) arr[(int)(key & 0xFFFFF) - minz, (int)(key >> 20) - minx] = solid;
            mSetHoles.Invoke(td, new object[] { minx, minz, arr });
        }

        public class HoleKeeper : MonoBehaviour
        {
            public readonly List<KeyValuePair<object, HashSet<long>>> holes = new List<KeyValuePair<object, HashSet<long>>>();
            void OnDestroy()
            {
                try { foreach (var kv in holes) if (!Gone(kv.Key)) SetHoleCells(kv.Key, kv.Value, true); } catch { }
                holes.Clear();
            }
        }

        void PunchHoles(GameObject go, string item)
        {
            if (!holeInfo.TryGetValue(item, out HoleInfo hi) || !HoleSetup()) return;
            var per = new Dictionary<object, HashSet<long>>();
            for (int iz = 0; iz < hi.nz; iz++)
                for (int ix = 0; ix < hi.nx; ix++)
                {
                    if (!hi.cells[iz, ix]) continue;
                    for (int a = 0; a < 3; a++)
                        for (int b = 0; b < 3; b++)
                        {
                            var wp = go.transform.TransformPoint(new Vector3(hi.x0 + (ix + (a + 0.5f) / 3f) * hi.cell, 0f, hi.z0 + (iz + (b + 0.5f) / 3f) * hi.cell));
                            object t = mTerrainAt.Invoke(TerrainManager._, new object[] { wp });
                            if (Gone(t)) continue;
                            var td = pTerrainData.GetValue(t, null);
                            var tp = (Vector3)mGetPos.Invoke(t, null);
                            int res = (int)pHoleRes.GetValue(td, null); var size = (Vector3)pSize.GetValue(td, null);
                            int hx = (int)Mathf.Floor((wp.x - tp.x) / size.x * res), hz = (int)Mathf.Floor((wp.z - tp.z) / size.z * res);
                            if (hx < 0 || hz < 0 || hx >= res || hz >= res) continue;
                            if (!per.TryGetValue(t, out var set)) per[t] = set = new HashSet<long>();
                            set.Add(((long)hx << 20) | (long)hz);
                        }
                }
            if (hi.env != null)
            {
                // The game's hole grid is coarser than our cells and a touched hole cell opens whole, which used to push the opening out past
                // the footprint in steps (a sawtooth). A hole cell is only opened when all of it lies inside the footprint envelope.
                foreach (var kv in per)
                {
                    var td = pTerrainData.GetValue(kv.Key, null);
                    var tp = (Vector3)mGetPos.Invoke(kv.Key, null);
                    int res = (int)pHoleRes.GetValue(td, null); var size = (Vector3)pSize.GetValue(td, null);
                    kv.Value.RemoveWhere(key =>
                    {
                        int hx = (int)(key >> 20), hz = (int)(key & 0xFFFFF);
                        for (int a = 0; a < 3; a++)
                            for (int b = 0; b < 3; b++)
                            {
                                float u = 0.08f + 0.84f * a / 2f, w = 0.08f + 0.84f * b / 2f;
                                var lp = go.transform.InverseTransformPoint(new Vector3(tp.x + (hx + u) / res * size.x, go.transform.position.y, tp.z + (hz + w) / res * size.z));
                                int ix = Mathf.FloorToInt((lp.x - hi.x0) / hi.cell), iz = Mathf.FloorToInt((lp.z - hi.z0) / hi.cell);
                                if (ix < 0 || iz < 0 || ix >= hi.nx || iz >= hi.nz || !hi.env[iz, ix]) return true;
                            }
                        return false;
                    });
                }
            }
            if (per.Count == 0) return;
            var keeper = go.AddComponent<HoleKeeper>();
            foreach (var kv in per)
            {
                SetHoleCells(kv.Key, kv.Value, false);
                keeper.holes.Add(new KeyValuePair<object, HashSet<long>>(kv.Key, kv.Value));
            }
        }

        static void SlopeCell(float[,] g, bool[,] present, int nz, int nx, int iz, int ix, float run, float rund)
        {
            if (present != null && !present[iz, ix]) return;
            float best = g[iz, ix];
            for (int dz = -1; dz <= 1; dz++)
                for (int dx = -1; dx <= 1; dx++)
                {
                    if (dz == 0 && dx == 0) continue;
                    int jz = iz + dz, jx = ix + dx;
                    if (jz < 0 || jz >= nz || jx < 0 || jx >= nx || (present != null && !present[jz, jx])) continue;
                    float c = g[jz, jx] + ((dz != 0 && dx != 0) ? rund : run);
                    if (c < best) best = c;
                }
            g[iz, ix] = best;
        }

        static void RelaxCell(float[,] h, int mz, int mx, int iz, int ix, float run, float rund, int dir)
        {
            float best = h[iz, ix];
            for (int dz = -1; dz <= 1; dz++)
                for (int dx = -1; dx <= 1; dx++)
                {
                    if (dz == 0 && dx == 0) continue;
                    int jz = iz + dz, jx = ix + dx;
                    if (jz < 0 || jz >= mz || jx < 0 || jx >= mx) continue;
                    float c = h[jz, jx] + ((dz != 0 && dx != 0) ? rund : run);
                    if (c < best) best = c;
                }
            h[iz, ix] = Mathf.Min(best, 0f);
        }

        Mesh BuildGround(string item)
        {
            string path = FileOf(item, "_ground.txt");
            if (!File.Exists(path)) return null;
            string[] lines = File.ReadAllLines(path);
            string[] h = lines[0].Split('\t');
            var ci = System.Globalization.CultureInfo.InvariantCulture;
            float x0 = float.Parse(h[1], ci), z0 = float.Parse(h[2], ci), cell = float.Parse(h[3], ci);
            int nx = int.Parse(h[4], ci), nz = int.Parse(h[5], ci);
            var g = new float[nz, nx];
            bool[,] present = null;
            float lowest = 0f;
            for (int iz = 0; iz < nz; iz++)
            {
                string[] r = lines[1 + iz].Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                for (int ix = 0; ix < nx; ix++)
                {
                    int cm = int.Parse(r[ix], ci);
                    if (cm >= 30000) { if (present == null) present = new bool[nz, nx]; g[iz, ix] = 0f; continue; }      // not part of the model: terrain stays
                    g[iz, ix] = cm / 100f - FloorSink; lowest = Mathf.Min(lowest, g[iz, ix]);
                }
            }
            bool[,] envCells = null;
            if (h.Length > 6 && h[6] == "E" && lines.Length >= 1 + 2 * nz)
            {
                envCells = new bool[nz, nx];
                for (int iz = 0; iz < nz; iz++)
                {
                    string e = lines[1 + nz + iz].Trim();
                    for (int ix = 0; ix < nx && ix < e.Length; ix++) envCells[iz, ix] = e[ix] == '1';
                }
            }
            if (present != null)
            {
                for (int iz = 0; iz < nz; iz++)
                {
                    string[] r = lines[1 + iz].Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                    for (int ix = 0; ix < nx; ix++) present[iz, ix] = int.Parse(r[ix], ci) < 30000;
                }
            }
            if (present != null) { var oc = new bool[nz, nx]; for (int iz = 0; iz < nz; iz++) for (int ix = 0; ix < nx; ix++) oc[iz, ix] = !present[iz, ix]; groundOut[item] = new GroundOut { x0 = x0, z0 = z0, cell = cell, nx = nx, nz = nz, outside = oc }; }
            // Floors well below the ground are not dug into the terrain (steep walls, rocks, a pit that stays after demolition):
            // the terrain over them gets a hole (like a tunnel), which closes again when the building is removed.
            {
                var hc = new bool[nz, nx]; int count = 0;
                for (int iz = 0; iz < nz; iz++)
                    for (int ix = 0; ix < nx; ix++)
                        if ((present == null || present[iz, ix]) && g[iz, ix] + FloorSink < HoleDepth) { hc[iz, ix] = true; count++; }
                if (count > 0)
                {
                    if (present == null) { present = new bool[nz, nx]; for (int iz = 0; iz < nz; iz++) for (int ix = 0; ix < nx; ix++) present[iz, ix] = true; }
                    lowest = 0f;
                    for (int iz = 0; iz < nz; iz++)
                        for (int ix = 0; ix < nx; ix++)
                        {
                            if (hc[iz, ix]) present[iz, ix] = false;
                            else if (present[iz, ix]) lowest = Mathf.Min(lowest, g[iz, ix]);
                        }
                    holeInfo[item] = new HoleInfo { x0 = x0, z0 = z0, cell = cell, nx = nx, nz = nz, cells = hc, env = envCells };
                    Log($"Ground: {item}: {count} cells of the terrain get a hole over the building's underground floors.");
                }
            }
            if (false && lowest < -0.3f)
            {
                // (old: a gentle ramp around the dug cells)
                // Inside the footprint the floors step down by metres between neighbouring cells; the terrain would copy a sheer
                // wall (and grow rocks on it) once the building is gone. Terrain only goes lower, never higher than a floor, so
                // it climbs from the deepest spots at 35 degrees at most.
                {
                    float sr = 0.40f * cell, sd = sr * 1.4142f;
                    for (int pass = 0; pass < 3; pass++)
                    {
                        for (int iz = 0; iz < nz; iz++)
                            for (int ix = 0; ix < nx; ix++)
                                SlopeCell(g, present, nz, nx, iz, ix, sr, sd);
                        for (int iz = nz - 1; iz >= 0; iz--)
                            for (int ix = nx - 1; ix >= 0; ix--)
                                SlopeCell(g, present, nz, nx, iz, ix, sr, sd);
                    }
                }
                int pad = Mathf.Min(30, Mathf.CeilToInt(-lowest / 0.18f) + 1);
                int mx = nx + 2 * pad, mz = nz + 2 * pad;
                var big = new float[mz, mx]; var inGrid = new bool[mz, mx];
                for (int iz = 0; iz < mz; iz++)
                    for (int ix = 0; ix < mx; ix++)
                    {
                        int jz = iz - pad, jx = ix - pad;
                        bool ok = jz >= 0 && jz < nz && jx >= 0 && jx < nx && (present == null || present[jz, jx]);
                        inGrid[iz, ix] = ok; big[iz, ix] = ok ? g[jz, jx] : 0f;
                    }
                float run = 0.18f * cell, rund = run * 1.4142f;          // 10 degrees
                for (int pass = 0; pass < 2; pass++)
                {
                    for (int iz = 0; iz < mz; iz++)
                        for (int ix = 0; ix < mx; ix++)
                            { if (!inGrid[iz, ix]) RelaxCell(big, mz, mx, iz, ix, run, rund, -1); }
                    for (int iz = mz - 1; iz >= 0; iz--)
                        for (int ix = mx - 1; ix >= 0; ix--)
                            { if (!inGrid[iz, ix]) RelaxCell(big, mz, mx, iz, ix, run, rund, 1); }
                }
                var keep = new bool[mz, mx];
                for (int iz = 0; iz < mz; iz++)
                    for (int ix = 0; ix < mx; ix++) { keep[iz, ix] = inGrid[iz, ix] || big[iz, ix] < -0.02f; if (big[iz, ix] > -0.02f) big[iz, ix] = 0f; }
                g = big; present = keep; nx = mx; nz = mz; x0 -= pad * cell; z0 -= pad * cell;
            }
            {
                float bx0 = float.MaxValue, bx1 = float.MinValue, bz0 = float.MaxValue, bz1 = float.MinValue;
                for (int iz = 0; iz < nz; iz++)
                    for (int ix = 0; ix < nx; ix++)
                        if (present == null || present[iz, ix]) { bx0 = Mathf.Min(bx0, x0 + ix * cell); bx1 = Mathf.Max(bx1, x0 + (ix + 1) * cell); bz0 = Mathf.Min(bz0, z0 + iz * cell); bz1 = Mathf.Max(bz1, z0 + (iz + 1) * cell); }
                if (bx1 > bx0 && bz1 > bz0) groundBox[item] = new Vector4(bx0, bz0, bx1, bz1);
            }
            var v = new List<Vector3>(); var t = new List<int>();
            // a quad, both sides (the collider is a thin surface; the game's terrain rays come from above)
            void Quad(Vector3 a, Vector3 b, Vector3 c, Vector3 d)
            {
                int i = v.Count; v.Add(a); v.Add(b); v.Add(c); v.Add(d);
                t.AddRange(new[] { i, i + 1, i + 2, i, i + 2, i + 3, i, i + 2, i + 1, i, i + 3, i + 2 });
            }
            bool P(int iz, int ix) => iz >= 0 && iz < nz && ix >= 0 && ix < nx && (present == null || present[iz, ix]);
            float bottom = lowest - 0.1f;
            for (int iz = 0; iz < nz; iz++)
                for (int ix = 0; ix < nx; ix++)
                {
                    if (!P(iz, ix)) continue;
                    float xa = x0 + ix * cell, xb = xa + cell, za = z0 + iz * cell, zb = za + cell, y = g[iz, ix];
                    if (!P(iz, ix - 1) || g[iz, ix - 1] != y)            // one top quad for a run of cells at the same height
                    {
                        int j = ix;
                        while (P(iz, j + 1) && g[iz, j + 1] == y) j++;
                        float xe = x0 + (j + 1) * cell;
                        Quad(new Vector3(xa, y, za), new Vector3(xa, y, zb), new Vector3(xe, y, zb), new Vector3(xe, y, za));
                    }
                    if (P(iz, ix + 1)) {
                        float y2 = g[iz, ix + 1];
                        if (y2 < y) Quad(new Vector3(xb, y, za), new Vector3(xb, y, zb), new Vector3(xb, y2, zb), new Vector3(xb, y2, za));
                        if (y2 > y) Quad(new Vector3(xb, y2, za), new Vector3(xb, y2, zb), new Vector3(xb, y, zb), new Vector3(xb, y, za));
                    } else Quad(new Vector3(xb, y, za), new Vector3(xb, y, zb), new Vector3(xb, bottom, zb), new Vector3(xb, bottom, za));
                    if (P(iz + 1, ix)) {
                        float y2 = g[iz + 1, ix];
                        if (y2 < y) Quad(new Vector3(xa, y, zb), new Vector3(xb, y, zb), new Vector3(xb, y2, zb), new Vector3(xa, y2, zb));
                        if (y2 > y) Quad(new Vector3(xa, y2, zb), new Vector3(xb, y2, zb), new Vector3(xb, y, zb), new Vector3(xa, y, zb));
                    } else Quad(new Vector3(xa, bottom, zb), new Vector3(xb, bottom, zb), new Vector3(xb, y, zb), new Vector3(xa, y, zb));
                    if (!P(iz, ix - 1)) Quad(new Vector3(xa, bottom, za), new Vector3(xa, bottom, zb), new Vector3(xa, y, zb), new Vector3(xa, y, za));
                    if (!P(iz - 1, ix)) Quad(new Vector3(xa, y, za), new Vector3(xb, y, za), new Vector3(xb, bottom, za), new Vector3(xa, bottom, za));
                }
            float ex = x0 + nx * cell, ez = z0 + nz * cell;
            // (no floor plane under the whole grid: rays from above would hit it wherever the model has no ground and dig a pit there)
            var mesh = new Mesh { name = "CS1 ground " + item, indexFormat = IndexFormat.UInt32 };
            mesh.SetVertices(v);
            mesh.SetTriangles(t, 0);
            mesh.RecalculateBounds();
            return mesh;
        }

        // ---- VPIG mode (experimental): the building is drawn by the game's own prop renderer, like its buildings
        // Switch: an empty file "vpig.txt" in the mod folder. Remove it to go back to the child-mesh mode above.
        bool vpig, vpigFailed;
        readonly Dictionary<GameObject, string> prefabItem = new Dictionary<GameObject, string>();
        class Vp { public object mgr; public List<int> mats = new List<int>(); public List<Mesh> meshes = new List<Mesh>(); public Dictionary<int, int[]> vmats = new Dictionary<int, int[]>(); }
        readonly HashSet<GameObject> notOurs = new HashSet<GameObject>();
        readonly HashSet<string> warned = new HashSet<string>();
        float lastForce = -100f;
        readonly HashSet<GameObject> ghosted = new HashSet<GameObject>();

        // The placement ghost is the prop prefab itself, so it gets the building as child meshes (as in the child-mesh mode).
        // The game refuses a prefab with child meshes the first time it registers it, so its footprint mesh is registered
        // in the prop renderer first; then the game skips that check. Placed copies are drawn by the prop renderer, so any
        // child they inherit is removed.
        void VpGhosts()
        {
            var mgr = VPIGPropManager._;
            if (mgr == null || vpigFailed || mAddGeo == null) return;
            RefreshPrefabMap();
            foreach (var kv in prefabItem)
            {
                var prefab = kv.Key;
                if (prefab == null || ghosted.Contains(prefab)) continue;
                var mf = prefab.GetComponent<MeshFilter>();
                if (mf == null || mf.sharedMesh == null) continue;
                mAddGeo.Invoke(mgr, new object[] { mf.sharedMesh, 0 });
                Attach(prefab, kv.Value);
                ghosted.Add(prefab);
            }
            var props = DataManager._.allProps;
            if (props == null || props.Count == lastPropCount) return;
            lastPropCount = props.Count;
            for (int i = 0; i < props.Count; i++)
            {
                PropEntry e = props[i];
                string id = e.data.contentID;
                if (e.go == null || !Mine(id)) continue;
                for (int c = e.go.transform.childCount - 1; c >= 0; c--)
                {
                    var ch = e.go.transform.GetChild(c);
                    if (ch.name.StartsWith(ChildPrefix, StringComparison.Ordinal)) UnityEngine.Object.Destroy(ch.gameObject);
                }
            }
        }
        FieldInfo fLookup, fGeoMats, fDraw;
        readonly HashSet<Mesh> slabMeshes = new HashSet<Mesh>();
        readonly HashSet<string> repairLogged = new HashSet<string>();

        // The renderer fixes a geometry's material when it first draws it (the draw command), and a building may be registered
        // before or after that moment (during a game load or after it). Every second, each of our meshes (and the hidden footprint
        // slab) is checked: its material in the geometry list AND in the already created draw command must be ours; if not it is
        // put right and the shaders get the catalogue buffers again. Whatever the load order, the result is the same.
        public void VpRepair()
        {
            if (!vpig || vpigFailed || fDraw == null || fLookup == null || fGeoMats == null || vps.Count == 0) return;
            var mgr = VPIGPropManager._;
            if (mgr == null) return;
            try
            {
                var lookup = (Dictionary<Mesh, int>)fLookup.GetValue(mgr);
                var gm = (List<int>)fGeoMats.GetValue(mgr);
                var ids = (BatchMaterialID[])fIds.GetValue(mgr);
                var cmds = (Unity.Collections.NativeList<BatchDrawCommand>)fDraw.GetValue(mgr);
                int changed = 0; string what = "";
                void Fix(Mesh m, int mat, string name)
                {
                    if (m == null || mat < 0 || mat >= ids.Length || !lookup.TryGetValue(m, out int g) || g >= gm.Count) return;
                    if (gm[g] != mat) { gm[g] = mat; changed++; what += name + " (list) "; }
                    if (g < cmds.Length)
                    {
                        var c = cmds[g];
                        if (c.materialID.value != ids[mat].value) { c.materialID = ids[mat]; cmds[g] = c; changed++; what += name + " (draw) "; }
                    }
                }
                foreach (var kv in vps)
                {
                    var vp = kv.Value;
                    if (vp == null || !ReferenceEquals(vp.mgr, mgr)) continue;
                    for (int i = 0; i < vp.mats.Count && i < vp.meshes.Count; i++) Fix(vp.meshes[i], vp.mats[i], "part " + i);
                }
                if (hideMat >= 0 && ReferenceEquals(hideMgr, mgr))
                    foreach (var m in slabMeshes) Fix(m, hideMat, "slab");
                if (changed > 0)
                {
                    mgr.BindCatalogs();
                    if (repairLogged.Add("fix" + changed)) Log($"VPIG repair: {changed} material link(s) were wrong and are set right: {what}");
                }
            }
            catch (Exception ex) { if (warned.Add("repair/fail")) LogWarning("VPIG repair failed: " + ex.Message); }
        }

        readonly Dictionary<string, Vp> vps = new Dictionary<string, Vp>();
        FieldInfo fMats, fIds, fGroup, fOwners;
        MethodInfo mAddGeo, mRegInst;
        int mapCount = -1, vpLogged;

        void VpigSetup()
        {
            try
            {
                if (!File.Exists(Path.Combine(Folder, "vpig.txt"))) return;
                var t = typeof(VPIGPropManager);
                fMats = AccessTools.Field(t, "runtimeMaterials");
                fIds = AccessTools.Field(t, "materialIds");
                fGroup = AccessTools.Field(t, "rendererGroup");
                fOwners = AccessTools.Field(t, "ownerInstances");
                mAddGeo = AccessTools.Method(t, "GetOrAddGeometry");
                mRegInst = AccessTools.Method(t, "RegisterInstance");
                fLookup = AccessTools.Field(t, "meshGeometryLookup");
                fCull = AccessTools.Field(t, "geometryCulling");
                fGeoMats = AccessTools.Field(t, "geometryMaterials");
                fDraw = AccessTools.Field(t, "drawCommands");
                if (fMats == null || fIds == null || fGroup == null || fOwners == null || mAddGeo == null || mRegInst == null)
                    throw new Exception("the game's prop renderer has changed (members not found)");
                Harmony.Patch(AccessTools.Method(t, "Register"), postfix: new HarmonyMethod(typeof(CS1ZonedMod).GetMethod(nameof(RegisterPostfix))));
                vpig = true;
                Log("VPIG mode on: buildings are drawn by the game's prop renderer.");
            }
            catch (Exception ex) { vpig = false; LogWarning("VPIG mode unavailable, using child meshes: " + ex.Message); }
        }

        void RefreshPrefabMap(bool force = false)
        {
            var defs = PropsLibrary._?.playerProps;
            if (!Ready() || defs == null || (!force && defs.Count == mapCount)) return;
            mapCount = defs.Count;
            for (int i = 0; i < defs.Count; i++)
            {
                string id;
                try { id = SGModManager.GetPropID(i); } catch { continue; }
                if (Mine(id) && defs[i]?.prefab != null && !IsForeignId(id))        // a prop of another mod keeps its own drawing
                    prefabItem[defs[i].prefab] = id;
            }
        }

        public static void RegisterPostfix(object owner, GameObject prefab, Matrix4x4 matrix, int propSize)
        {
            var m = Instance;
            if (m == null || !m.vpig || m.vpigFailed) return;
            try { m.VpRegister(owner, prefab, matrix, propSize); }
            catch (Exception ex) { m.vpigFailed = true; m.LogWarning("VPIG mode stopped: " + ex); }
        }

        void VpRegister(object owner, GameObject prefab, Matrix4x4 matrix, int propSize)
        {
            if (prefab == null) return;
            if (notOurs.Contains(prefab)) return;
            if (!prefabItem.TryGetValue(prefab, out string item))
            {
                // the count check alone misses a reloaded city (same count, new prefabs): refresh at most every 2 s
                bool force = Time.realtimeSinceStartup - lastForce > 2f;
                if (force) lastForce = Time.realtimeSinceStartup;
                RefreshPrefabMap(force);
                if (!prefabItem.TryGetValue(prefab, out item)) { if (force) notOurs.Add(prefab); return; }
            }
            float ho = HeightFor(item, matrix);                                              // this asset's own height (Ctrl+X, PageUp / PageDown): only what is drawn moves
            Matrix4x4 flat = matrix;                                                // the pavement (the footprint slab) always stays at the placed height
            if (ho != 0f) matrix = Matrix4x4.Translate(new Vector3(0f, ho, 0f)) * matrix;
            var mgr = VPIGPropManager._;
            if (mgr == null) return;
            if (!vps.TryGetValue(item, out Vp vp) || (vp != null && !ReferenceEquals(vp.mgr, mgr)))
            {
                vp = VpBuild(mgr, item);
                vps[item] = vp;
            }
            Look look = LookFor(item);
            if (vp == null || look == null || !look.Alive || vp.mats.Count != look.parts.Count)
            {
                vps.Remove(item);                // try again at the next placement
                if (warned.Add(item + "/skip")) LogWarning($"VPIG: {item} not drawn: its building mesh is not available.");
                return;
            }
            var owners = (Dictionary<object, List<int>>)fOwners.GetValue(mgr);
            RaiseDistance(mgr);
            bool anyGlass = false;
            for (int i = 0; i < look.parts.Count; i++)
            {
                // Glass is drawn as ordinary meshes (like the preview): through the batch renderer the game's glass shader
                // turns see-through at some angles and shows the structure, which the preview never does.
                if (look.parts[i].rectFill && TestLots.CutLot(item)) continue;    // the slab of the whole lot rectangle: only in the rectangle mode (Ctrl+L)
                if (look.parts[i].Ordinary) { anyGlass = true; continue; }   // light meshes too: their own emission level needs an ordinary material
                Mesh rm = look.parts[i].mesh; int rmat = vp.mats[i];
                if (vp.vmats.TryGetValue(i, out int[] vi) && look.parts[i].vMesh != null) { int k = VariantOf(matrix); rm = look.parts[i].vMesh[k]; rmat = vi[k]; }
                mRegInst.Invoke(mgr, new object[] { owner, rm, IsPavement(look, i) ? flat : matrix, Math.Max(propSize, 5), owners });   // size class 5+ = the longest draw distance
                EnsureMaterial(mgr, rm, rmat, $"{item} part {i} ({look.parts[i].kind})");
                LimitRange(mgr, look, rm);
            }
            if (anyGlass)
            {
                var gl = new List<KeyValuePair<string, Matrix4x4>> { new KeyValuePair<string, Matrix4x4>(item, matrix) };
                glassInst[owner] = gl;   // one registration per owner: a moved or re-placed building replaces its old glass
            }
            if (look.far != null) lodInst[owner] = new KeyValuePair<string, Matrix4x4>(item, matrix);      // the far model: drawn by DrawGlass beyond LodStart
            if (TestLots.CutLot(item) && look.slabSrc >= 0 && look.slabSrc < vp.mats.Count)
            {
                // Cut to the footprint (Ctrl+L): where the slab's front edge stops short of the sidewalk, the same slab continues to it.
                // Only the front, only the gap, no terrain paint. The rectangle mode is not touched.
                try
                {
                    var fr = FrontStripQuads(flat, item);
                    if (fr.Count > 0)
                    {
                        Mesh fm = FrontStripMesh(item, fr, look.slabXa, look.slabZf);
                        mRegInst.Invoke(mgr, new object[] { owner, fm, flat, Math.Max(propSize, 5), owners });
                        EnsureMaterial(mgr, fm, vp.mats[look.slabSrc], $"{item} front strip");
                        if (warned.Add(item + "/frontstrip")) Log($"Ground: {item}: {fr.Count} front strips continue the footprint slab to the sidewalk (lot cut to the footprint).");
                    }
                }
                catch (Exception ex) { if (warned.Add(item + "/frontstrip/fail")) LogWarning($"{item}: front strip not built: {ex.Message}"); }
            }
            HideSlab(mgr, prefab);
            try { LampsPlaced(owner, item, matrix); } catch (Exception ex) { if (warned.Add("lamps")) LogWarning("Prop lights: " + ex); }
            if (warned.Add(item + "/placed")) Log($"VPIG: {item} placed at {matrix.GetColumn(3)} (propSize {propSize}, {look.parts.Count} parts, height {ho:0.00} m).");
        }

        // The toolbar button of each building: the game renders the stand-in box; the CS1 picture (<item>_icon.png) replaces it.
        readonly Dictionary<string, Sprite> iconSprites = new Dictionary<string, Sprite>();
        bool iconsLogged;

        float nextIcons;
        Dictionary<int, string> iconIndex; int iconCount = -1, iconPrefabs = -1;

        public void ApplyIcons()
        {
            if (Time.unscaledTime < nextIcons) return;
            nextIcons = Time.unscaledTime + 3f;
            var defs = PropsLibrary._?.playerProps;
            if (!Ready() || defs == null || prefabItem.Count == 0) return;
            if (iconIndex == null || iconCount != defs.Count || iconPrefabs != prefabItem.Count)
            {
                iconCount = defs.Count; iconPrefabs = prefabItem.Count; iconIndex = null;
                for (int i = 0; i < defs.Count; i++)
                {
                    var pf = defs[i]?.prefab;
                    if (pf == null || !prefabItem.TryGetValue(pf, out string item)) continue;
                    if (iconIndex == null) iconIndex = new Dictionary<int, string>();
                    iconIndex[i] = item;
                }
            }
            var byIndex = iconIndex;
            if (byIndex == null) return;
            int set = 0;
            // only the prop menu's own buttons (a scan of every image in the game was a hitch every 3 s)
            var menuRoot = ToolManager._?.propsParent;
            var imgs = menuRoot != null ? menuRoot.GetComponentsInChildren<UnityEngine.UI.Image>(true) : Resources.FindObjectsOfTypeAll<UnityEngine.UI.Image>();
            foreach (var img in imgs)
            {
                string n = img.gameObject.name;
                if (n == null || !n.StartsWith("prop_", StringComparison.Ordinal)) continue;
                if (!int.TryParse(n.Substring(5), out int idx) || !byIndex.TryGetValue(idx, out string it)) continue;
                if (!iconSprites.TryGetValue(it, out Sprite sp))
                {
                    sp = null;
                    string path = FileOf(it, "_icon.png");
                    if (File.Exists(path))
                    {
                        var t = new Texture2D(2, 2, TextureFormat.RGBA32, false) { filterMode = FilterMode.Bilinear, wrapMode = TextureWrapMode.Clamp };
                        if (ImageConversion.LoadImage(t, File.ReadAllBytes(path))) sp = Sprite.Create(t, new Rect(0, 0, t.width, t.height), new Vector2(0.5f, 0.5f));
                    }
                    iconSprites[it] = sp;
                }
                if (sp != null && img.sprite != sp) { img.sprite = sp; img.preserveAspect = true; set++; }
            }
            if (set > 0 && !iconsLogged) { iconsLogged = true; Log($"Icons: {set} toolbar buttons show the CS1 picture."); }
        }

        readonly Dictionary<object, List<KeyValuePair<string, Matrix4x4>>> glassInst = new Dictionary<object, List<KeyValuePair<string, Matrix4x4>>>();
        List<object> glassGone = new List<object>();

        // Draws the glass of every placed building, every frame; a building that the game removed loses its glass too.
        public void DrawGlass()
        {
            try { DrawFar(); } catch (Exception ex) { if (warned.Add("drawfar")) LogWarning("Far model draw: " + ex.Message); }
            if (glassInst.Count == 0) return;
            var mgr = VPIGPropManager._;
            if (mgr == null || fOwners == null) { glassInst.Clear(); return; }
            var owners = (Dictionary<object, List<int>>)fOwners.GetValue(mgr);
            glassGone.Clear();
            foreach (var kv in glassInst)
            {
                if (!owners.ContainsKey(kv.Key)) { glassGone.Add(kv.Key); continue; }
                foreach (var g in kv.Value)
                {
                    Look look = LookFor(g.Key);
                    if (look == null || !look.Alive) continue;
                    for (int i = 0; i < look.parts.Count; i++)
                        if (look.parts[i].Ordinary)
                            Graphics.DrawMesh(look.parts[i].mesh, g.Value, look.parts[i].mat, 0, null, 0, null, UnityEngine.Rendering.ShadowCastingMode.Off, true);
                }
            }
            foreach (var o in glassGone) glassInst.Remove(o);
        }

        // The geometry must use this building's material (not the game's prop atlas, material 0): put it right before the next draw update.
        void EnsureMaterial(VPIGPropManager mgr, Mesh mesh, int mat, string what)
        {
            if (fLookup == null || fGeoMats == null) return;
            var lookup = (Dictionary<Mesh, int>)fLookup.GetValue(mgr);
            var mats = (List<int>)fGeoMats.GetValue(mgr);
            if (!lookup.TryGetValue(mesh, out int g) || g >= mats.Count) return;
            if (mats[g] != mat)
            {
                if (warned.Add(what + "/fix")) LogWarning($"VPIG: {what} had material {mats[g]}, set to {mat}.");
                mats[g] = mat;
            }
        }


        // ---- Far model and draw distance ---------------------------------------------------------------------------------------------
        // The game's prop renderer ties the distance where a far model takes over to the distance where the prop is dropped, so it cannot
        // give a building a far model AND keep it in view. Big props are therefore drawn out to 100 km (the game's value is 1 km): a
        // building without a far model is never dropped. A building with the CS1 asset's own LOD is dropped by the prop renderer at
        // LodDrop (its solid parts fade out between 80 % of that and LodDrop), and the mod itself draws the LOD, like the glass, from
        // LodStart on and at any distance: it takes over before the full model is gone, never before 5 km.
        FieldInfo fCull, fSpace5;
        readonly HashSet<Mesh> farLinked = new HashSet<Mesh>();
        object farMgr; bool farFail;
        const float NoVanish = 100000f, LodStart = 5000f, LodDrop = 6000f;
        readonly Dictionary<object, KeyValuePair<string, Matrix4x4>> lodInst = new Dictionary<object, KeyValuePair<string, Matrix4x4>>();
        readonly List<object> lodGone = new List<object>();
        bool lodLogged;

        void RaiseDistance(VPIGPropManager mgr)
        {
            try
            {
                if (fSpace5 == null) fSpace5 = AccessTools.Field(typeof(VPIGPropManager), "space5PlusDistance");
                if (fSpace5 == null) return;
                float cur = (float)fSpace5.GetValue(mgr);
                if (cur < NoVanish)
                {
                    fSpace5.SetValue(mgr, NoVanish);
                    if (warned.Add("dist5")) Log($"Prop distance: big props are drawn out to {NoVanish:F0} m (the game's value was {cur:F0} m). A building with a far model keeps its full model to {LodDrop:F0} m and shows the far model from {LodStart:F0} m on, at any distance.");
                }
            }
            catch (Exception ex) { if (warned.Add("dist5/fail")) LogWarning("Prop distance not raised: " + ex.Message); }
        }

        // A building with a far model: its solid parts are dropped by the prop renderer at LodDrop (the game's per-prop maximum distance).
        void LimitRange(VPIGPropManager mgr, Look look, Mesh rm)
        {
            if (fCull == null || farFail || rm == null || look.far == null) return;
            try
            {
                if (!ReferenceEquals(farMgr, mgr)) { farMgr = mgr; farLinked.Clear(); }
                if (!farLinked.Add(rm)) return;
                int g = (int)mAddGeo.Invoke(mgr, new object[] { rm, 0 });
                object list = fCull.GetValue(mgr);
                var pi = list.GetType().GetProperty("Item");
                if (pi == null || !pi.CanRead || !pi.CanWrite) { farFail = true; LogWarning("Far model: the game's culling table cannot be written, buildings stay in full detail."); return; }
                object entry = pi.GetValue(list, new object[] { g });
                var fm = entry.GetType().GetField("maxDistance", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
                if (fm == null) { farFail = true; LogWarning("Far model: the game's culling entry has no maxDistance field, buildings stay in full detail."); return; }
                fm.SetValue(entry, LodDrop);
                pi.SetValue(list, entry, new object[] { g });
            }
            catch (Exception ex) { farFail = true; LogWarning("Far model failed, buildings stay in full detail: " + ex.Message); }
        }

        // Called every frame with the glass: the far model of every placed building that is farther than LodStart from the camera.
        void DrawFar()
        {
            if (lodInst.Count == 0 || farFail) return;
            var mgr = VPIGPropManager._;
            if (mgr == null || fOwners == null) { lodInst.Clear(); return; }
            var cam = Metropolis_Camera.cam != null ? Metropolis_Camera.cam : Camera.main;
            if (cam == null) return;
            Vector3 cp = cam.transform.position;
            var owners = (Dictionary<object, List<int>>)fOwners.GetValue(mgr);
            lodGone.Clear();
            float lim = LodStart * LodStart; int drawn = 0;
            foreach (var kv in lodInst)
            {
                if (!owners.ContainsKey(kv.Key)) { lodGone.Add(kv.Key); continue; }
                Vector3 bp = kv.Value.Value.GetColumn(3);
                if ((bp - cp).sqrMagnitude < lim) continue;
                Look look = LookFor(kv.Value.Key);
                if (look == null || !look.Alive || look.far == null || look.far.mesh == null) continue;
                Graphics.DrawMesh(look.far.mesh, kv.Value.Value, look.far.mat, 0, null, 0, null, UnityEngine.Rendering.ShadowCastingMode.Off, true);
                drawn++;
            }
            foreach (var o in lodGone) lodInst.Remove(o);
            if (drawn > 0 && !lodLogged) { lodLogged = true; Log($"Far model: {drawn} building(s) are drawn with the CS1 asset's own LOD (farther than {LodStart:F0} m from the camera)."); }
        }

        // The game also draws the prop's own mesh, the thin footprint slab (placement and collision need it), with its atlas
        // material: a grey sheet over the lot that the terrain breaks through. It is switched to a material that draws nothing.
        int hideMat = -1; VPIGPropManager hideMgr;
        void HideSlab(VPIGPropManager mgr, GameObject prefab)
        {
            try
            {
                var pm = prefab.GetComponent<MeshFilter>()?.sharedMesh;
                if (pm == null || fLookup == null || fGeoMats == null) return;
                if (hideMat < 0 || !ReferenceEquals(hideMgr, mgr))
                {
                    var tex = new Texture2D(4, 4, TextureFormat.RGBA32, false);
                    var clear = new Color32[16];
                    tex.SetPixels32(clear); tex.Apply();
                    var m = new Material(Assets._.Props0) { name = "CS1 hidden slab", color = Color.white };
                    m.mainTexture = tex;
                    foreach (string n in new[] { "_AlbedoMap", "_AlbedoMap_P1", "_AlbedoMap_P2" })
                        if (m.HasProperty(n)) m.SetTexture(n, tex);
                    m.EnableKeyword("_ALPHACUT");
                    if (m.HasProperty("_AlphaThreshold")) m.SetFloat("_AlphaThreshold", 0.5f);
                    if (m.HasProperty("_AlphaClip")) m.SetFloat("_AlphaClip", 1f);
                    Material b = VPIG.CreateStaticMaterial(m, "VPIG CS1 hidden slab");
                    if (b.HasProperty("_AlphaClipThreshold")) { b.SetFloat("_AlphaClipThreshold", 0.5f); b.EnableKeyword("_VPIG_ALPHACLIP"); }
                    hideMat = VpAddMaterial(mgr, b); hideMgr = mgr;
                }
                var lookup = (Dictionary<Mesh, int>)fLookup.GetValue(mgr);
                var mats = (List<int>)fGeoMats.GetValue(mgr);
                slabMeshes.Add(pm);
                if (lookup.TryGetValue(pm, out int g) && g < mats.Count && mats[g] != hideMat)
                {
                    mats[g] = hideMat;
                    if (warned.Add("hideslab")) Log("VPIG: the footprint slab is hidden.");
                }
            }
            catch (Exception ex) { if (warned.Add("hideslab/fail")) LogWarning("Could not hide the footprint slab: " + ex.Message); }
        }

        Vp VpBuild(VPIGPropManager mgr, string item)
        {
            Look look = LookFor(item);
            if (look == null || !look.Alive) return null;
            var vp = new Vp { mgr = mgr };
            for (int i = 0; i < look.parts.Count; i++)
            {
                var part = look.parts[i];
                Material b = VPIG.CreateStaticMaterial(part.mat, $"VPIG CS1 {item} {i}");
                if (part.kind == "glass")
                {
                    // the preview draws glass without shadows; the batch copy must do the same (the copy may not keep the flag)
                    bool before = true;
                    try { before = b.GetShaderPassEnabled("ShadowCaster"); b.SetShaderPassEnabled("ShadowCaster", false); b.SetShaderPassEnabled("ShadowCasterAlpha", false); } catch { }
                    if (warned.Add("glasscmp"))
                    {
                        try
                        {
                            string D(Material x) => $"{x.shader.name} queue {x.renderQueue} color {x.GetColor("_BaseColor")} smooth {(x.HasProperty("_Smoothness") ? x.GetFloat("_Smoothness") : -1f)} metal {(x.HasProperty("_Metallic") ? x.GetFloat("_Metallic") : -1f)} blend {(x.HasProperty("_BlendMode") ? x.GetFloat("_BlendMode") : -1f)} keywords [{string.Join(",", x.shaderKeywords)}]";
                            Log("VPIG glass compare, preview material: " + D(part.mat));
                            Log("VPIG glass compare, placed (batch) material: " + D(b));
                        }
                        catch (System.Exception e) { Log("VPIG glass compare failed: " + e.Message); }
                    }
                    if (warned.Add("glassshadow")) Log($"VPIG: glass shadow pass on the batch material: was {(before ? "on" : "off")}, now {(b.GetShaderPassEnabled("ShadowCaster") ? "on" : "off")}.");
                }
                else
                {
                    if (b.HasProperty("_GlassMetallicThreshold")) b.SetFloat("_GlassMetallicThreshold", 0.9f);
                    if (b.HasProperty("_GlassMaskSoftness")) b.SetFloat("_GlassMaskSoftness", 0.05f);
                }
                if (part.kind == "cut" && b.HasProperty("_AlphaClipThreshold"))
                {
                    b.SetFloat("_AlphaClipThreshold", 0.5f);
                    b.EnableKeyword("_VPIG_ALPHACLIP");
                }
                if (!float.IsNaN(part.glowOn)) RegisterGlow(part.mat, part.glowOn, part.glowOff, part.glowInt);
                int bi = VpAddMaterial(mgr, b);
                mAddGeo.Invoke(mgr, new object[] { part.mesh, bi });
                vp.mats.Add(bi); vp.meshes.Add(part.mesh);
                if (part.vMat != null && part.vMesh != null)
                {
                    // CS1's colour variations: one mesh and one material per colour; each placed copy draws with one of them
                    var vi = new int[4]; vi[0] = bi;
                    for (int k = 1; k < 4; k++)
                    {
                        Material bk = VPIG.CreateStaticMaterial(part.vMat[k], $"VPIG CS1 {item} {i} v{k}");
                        if (bk.HasProperty("_GlassMetallicThreshold")) bk.SetFloat("_GlassMetallicThreshold", 0.9f);
                        if (bk.HasProperty("_GlassMaskSoftness")) bk.SetFloat("_GlassMaskSoftness", 0.05f);
                        if (part.kind == "cut" && bk.HasProperty("_AlphaClipThreshold")) { bk.SetFloat("_AlphaClipThreshold", 0.5f); bk.EnableKeyword("_VPIG_ALPHACLIP"); }
                        int bj = VpAddMaterial(mgr, bk);
                        mAddGeo.Invoke(mgr, new object[] { part.vMesh[k], bj });
                        vi[k] = bj;
                    }
                    vp.vmats[i] = vi;
                    if (warned.Add(item + "/variants")) Log($"VPIG: {item} part {i} draws one of 4 CS1 colours per placed copy (tint properties on the batch material: _TintMask {b.HasProperty("_TintMask")}, _RColor {b.HasProperty("_RColor")}, keywords [{string.Join(",", b.shaderKeywords)}]).");
                }
                Log($"VPIG: {item} part {i} ({part.kind}) added with material {bi}: {part.mesh.vertexCount} vertices, bounds {part.mesh.bounds.size}.");
            }
            return vp;
        }

        int VpAddMaterial(VPIGPropManager mgr, Material runtime)
        {
            var mats = (Material[])fMats.GetValue(mgr);
            var ids = (BatchMaterialID[])fIds.GetValue(mgr);
            var group = (BatchRendererGroup)fGroup.GetValue(mgr);
            int n = mats.Length;
            Array.Resize(ref mats, n + 1);
            Array.Resize(ref ids, n + 1);
            mats[n] = runtime;
            ids[n] = group.RegisterMaterial(runtime);
            fMats.SetValue(mgr, mats);
            fIds.SetValue(mgr, ids);
            mgr.BindCatalogs();
            return n;
        }

        void Attach(GameObject go, string item)
        {
            for (int c = 0; c < go.transform.childCount; c++)
                if (go.transform.GetChild(c).name.StartsWith(ChildPrefix, StringComparison.Ordinal)) return;
            Look look = LookFor(item);
            if (look == null) return;
            for (int i = 0; i < look.parts.Count; i++)
                if (!(look.parts[i].rectFill && TestLots.CutLot(item)))
                Child(go, ChildPrefix + "Part " + i, look.parts[i].mesh, look.parts[i].mat, look.parts[i].kind != "glass");
        }

        static void Child(GameObject go, string name, Mesh mesh, Material mat, bool shadows)
        {
            var child = new GameObject(name) { layer = go.layer };
            child.transform.SetParent(go.transform, false);
            child.AddComponent<MeshFilter>().sharedMesh = mesh;
            var r = child.AddComponent<MeshRenderer>();
            r.sharedMaterial = mat;
            r.shadowCastingMode = shadows ? UnityEngine.Rendering.ShadowCastingMode.On : UnityEngine.Rendering.ShadowCastingMode.Off;
        }

        // which of the four CS1 colours a copy takes: from where it stands, so it keeps its colour when the city is reloaded
        static int VariantOf(Matrix4x4 m)
        {
            Vector4 p = m.GetColumn(3);
            unchecked
            {
                uint h = (uint)(Mathf.RoundToInt(p.x * 2f) * 73856093) ^ (uint)(Mathf.RoundToInt(p.z * 2f) * 19349663);
                h ^= h >> 13; h *= 0x5bd1e995u; h ^= h >> 15;
                return (int)(h % 4u);
            }
        }

        static Mesh CloneMesh(Mesh src)
        {
            if (!src.isReadable) return UnityEngine.Object.Instantiate(src);
            var m = new Mesh { name = src.name + " variant", indexFormat = src.indexFormat };
            m.vertices = src.vertices; m.normals = src.normals; m.tangents = src.tangents; m.uv = src.uv; m.colors32 = src.colors32;
            m.subMeshCount = src.subMeshCount;
            for (int s = 0; s < src.subMeshCount; s++) m.SetTriangles(src.GetTriangles(s), s);
            m.RecalculateBounds();
            return m;
        }

        // <item>_colors.txt: the four colours CS1 picks from (V = a texture set's tint mask and one light map per colour, C = a colour)
        void BuildVariants(string item, Look look, List<string[]> defs, string path)
        {
            var ci = System.Globalization.CultureInfo.InvariantCulture;
            var masks = new Dictionary<string, string>(); var emits = new Dictionary<string, string[]>(); var cols = new Dictionary<string, List<Color>>();
            foreach (string line in File.ReadAllLines(path, System.Text.Encoding.UTF8))
            {
                string[] f = line.Split('\t');
                if (f[0] == "V" && f.Length >= 7) { masks[f[1]] = f[2]; emits[f[1]] = new[] { f[3], f[4], f[5], f[6] }; }
                else if (f[0] == "C" && f.Length >= 5)
                {
                    if (!cols.TryGetValue(f[1], out var l)) cols[f[1]] = l = new List<Color>();
                    l.Add(new Color(float.Parse(f[2], ci), float.Parse(f[3], ci), float.Parse(f[4], ci), 1f));
                }
            }
            var made = new Dictionary<Material, Material[]>();
            Texture2D tintTex = null;
            for (int i = 0; i < look.parts.Count && i < defs.Count; i++)
            {
                var part = look.parts[i]; string sid = defs[i][3];
                if (part.kind == "glass" || !masks.ContainsKey(sid) || !cols.TryGetValue(sid, out var cl) || cl.Count < 4) continue;
                if (!made.TryGetValue(part.mat, out Material[] ms))
                {
                    var tm = Load(Path.Combine(curTex, masks[sid]), true);
                    ms = new Material[4];
                    for (int k = 0; k < 4; k++)
                    {
                        Material m = k == 0 ? part.mat : new Material(part.mat) { name = part.mat.name + " v" + k };
                        if (k > 0 && litNew.Contains(part.mat)) litNew.Add(m);
                        if (m.HasProperty("_TintMask")) m.SetTexture("_TintMask", tm);
                        foreach (string n in new[] { "_GColor", "_BColor", "_AColor" }) if (m.HasProperty(n)) m.SetColor(n, Color.white);
                        if (m.HasProperty("_RColor")) m.SetColor("_RColor", cl[k]);
                        string ef = emits[sid][k];
                        if (ef != "-")
                        {
                            Texture2D et = Load(Path.Combine(curTex, ef), false);
                            if (et != null) foreach (string n in new[] { "_EmissionMap", "_EmissionMap_P1", "_EmissionMap_P2" }) if (m.HasProperty(n)) m.SetTexture(n, et);
                        }
                        ms[k] = m;
                    }
                    made[part.mat] = ms;
                }
                part.mat = ms[0];
                part.vMat = ms;
                part.vMesh = new Mesh[4];
                part.vMesh[0] = part.mesh;
                for (int k = 1; k < 4; k++) part.vMesh[k] = CloneMesh(part.mesh);
            }
            if (made.Count > 0) Log($"{item}: {made.Count} material set(s) with 4 CS1 colours.");
        }

        Look LookFor(string item)
        {
            if (looks.TryGetValue(item, out Look cached))
            {
                if (cached == null || cached.Alive) return cached;   // a destroyed mesh (city reloaded): load it again
                looks.Remove(item);
            }
            looks[item] = null;
            curTex = TexDirOf(item);
            if (curTex == null) return null;
            string partsPath = FileOf(item, "_parts.txt");
            string modelPath = FileOf(item, "_model.fbx");
            try
            {
                var look = new Look();
                if (File.Exists(partsPath))
                {
                    var sets = new Dictionary<string, string[]>();
                    var defs = new List<string[]>();
                    string[] lodLine = null;
                    foreach (string line in File.ReadAllLines(partsPath, System.Text.Encoding.UTF8))
                    {
                        string[] f = line.Split('\t');
                        if (f[0] == "S" && f.Length >= 5) sets[f[1]] = f;
                        else if (f[0] == "P" && f.Length >= 8) defs.Add(f);
                        else if (f[0] == "L" && f.Length >= 6) lodLine = f;
                    }
                    var mats = new Dictionary<string, Material>();
                    foreach (var f in defs)
                    {
                        string kind = f[1];
                        Mesh mesh = SGModAPI.LoadMesh(Path.Combine(curTex, f[2]));
                        if (mesh == null) throw new Exception("cannot load " + f[2]);
                        string glowS = f.Length > 8 && f[8] != "-" ? f[8] : null;
                        string uvS = f.Length > 9 && f[9] != "-" ? f[9] : null;          // animated UV: x step : y step : frames : frames per second
                        string key = kind == "glass" ? "glass/" + f[4] + "/" + f[5] + "/" + f[6] + "/" + f[7] : kind + "/" + f[3] + (glowS != null ? "/" + glowS : "") + (uvS != null ? "/uv" + uvS : "");
                        if (!mats.TryGetValue(key, out Material mat))
                        {
                            if (kind == "glass")
                            {
                                var ci = System.Globalization.CultureInfo.InvariantCulture;
                                mat = GlassMaterial(item, new Tint { r = float.Parse(f[4], ci), g = float.Parse(f[5], ci), b = float.Parse(f[6], ci), a = float.Parse(f[7], ci) });
                            }
                            else
                            {
                                if (!sets.TryGetValue(f[3], out string[] sd)) throw new Exception("texture set " + f[3] + " is missing");
                                mat = MainMaterial(item + " " + f[3], sd[2], sd[3] == "-" ? null : sd[3], sd[4] == "-" ? null : sd[4], kind == "cut", sd.Length > 5 && sd[5] != "-" ? sd[5] : null);
                            }
                            mats[key] = mat;
                        }
                        var pl = new PartLook { mesh = mesh, mat = mat, kind = kind };
                        if (glowS != null)
                        {
                            // a CS1 light mesh (neon sign, logo): it shows between its on and off hour, glows at night, invisible otherwise
                            string[] gp = glowS.Split(':');
                            var ci2 = System.Globalization.CultureInfo.InvariantCulture;
                            if (gp.Length >= 2 && float.TryParse(gp[0], System.Globalization.NumberStyles.Float, ci2, out float gon) && float.TryParse(gp[1], System.Globalization.NumberStyles.Float, ci2, out float goff))
                            { pl.glowOn = gon; pl.glowOff = goff; if (gp.Length >= 3 && float.TryParse(gp[2], System.Globalization.NumberStyles.Float, ci2, out float gi) && gi > 0f) pl.glowInt = gi; }
                        }
                        if (uvS != null)
                        {
                            string[] up = uvS.Split(':');
                            var ci3 = System.Globalization.CultureInfo.InvariantCulture;
                            if (up.Length >= 4 && float.TryParse(up[0], System.Globalization.NumberStyles.Float, ci3, out float ux) && float.TryParse(up[1], System.Globalization.NumberStyles.Float, ci3, out float uy)
                                && float.TryParse(up[2], System.Globalization.NumberStyles.Float, ci3, out float uf) && float.TryParse(up[3], System.Globalization.NumberStyles.Float, ci3, out float ufp) && uf >= 2 && ufp > 0)
                            { pl.uvAnim = true; RegisterUvAnim(mat, ux, uy, (int)uf, ufp); }
                        }
                        if (!float.IsNaN(pl.glowOn)) { litNew.Remove(mat); mat.EnableKeyword("_EMISSION"); }      // not the game's lamp level: GlowTick sets this material's own, stronger one
                        look.parts.Add(pl);
                    }
                    string colPath = FileOf(item, "_colors.txt");
                    if (File.Exists(colPath)) { try { BuildVariants(item, look, defs, colPath); } catch (Exception ex) { LogWarning($"{item}: colour variations not loaded: {ex.Message}"); } }
                    try { BuildRectFill(item, look, defs); } catch (Exception ex) { LogWarning($"{item}: rectangle slab not built: {ex.Message}"); }
                    if (lodLine != null)
                    {
                        try
                        {
                            Mesh lm = SGModAPI.LoadMesh(Path.Combine(curTex, lodLine[1]));
                            if (lm != null)
                            {
                                bool cutLod = lodLine.Length > 6 && lodLine[6] == "1";
                                look.far = new PartLook { mesh = lm, kind = "main", mat = MainMaterial(item + " lod", lodLine[2], lodLine[3] == "-" ? null : lodLine[3], lodLine[4] == "-" ? null : lodLine[4], cutLod, lodLine[5] == "-" ? null : lodLine[5]) };
                                for (int i = 0; i < look.parts.Count; i++) if (!look.parts[i].Ordinary && !look.parts[i].rectFill) { look.farOwner = i; break; }
                                if (look.farOwner < 0) look.far = null;
                            }
                        }
                        catch (Exception ex) { LogWarning($"{item}: far model not loaded: {ex.Message}"); look.far = null; }
                    }
                    Log($"{item}: {look.parts.Count} parts loaded ({defs.Count} listed, {sets.Count} texture sets).");
                }
                else if (File.Exists(modelPath))        // converted by an older version: one building mesh and one glass mesh
                {
                    look.parts.Add(new PartLook { mesh = SGModAPI.LoadMesh(modelPath), kind = "main",
                        mat = MainMaterial(item, item + "_albedo.png", item + "_normal.png", item + "_mask.png", false) });
                    string glassPath = FileOf(item, "_glass.fbx");
                    if (File.Exists(glassPath))
                    {
                        var t = new Tint();
                        string js = FileOf(item, "_glass.json");
                        if (File.Exists(js)) { try { t = JsonUtility.FromJson<Tint>(File.ReadAllText(js)); } catch { } }
                        look.parts.Add(new PartLook { mesh = SGModAPI.LoadMesh(glassPath), kind = "glass", mat = GlassMaterial(item, t) });
                    }
                }
                else { LogWarning($"{item}: no parts list ({partsPath}) and no model file."); return null; }
                if (look.parts.Count == 0) { LogWarning($"{item}: the parts list is empty."); return null; }
                looks[item] = look;
                return look;
            }
            catch (Exception ex) { LogWarning($"{item}: {ex.Message}"); return null; }
        }


        // Rectangle mode (Ctrl+L): the building's own paved slab (the footprint layer, same material and uvs) is carried over the rest of the
        // lot rectangle, so a square/rectangular lot looks exactly like the footprint one, just bigger. It is one more part, drawn only
        // when the building is not cut to its footprint.
        // The front is +z (the road side). Every outline edge that faces the road is cut into pieces of at most 2 m. At each cut point the distance
        // to the sidewalk is measured toward +z; the strip is one quad per piece, its back edge ON the footprint's own edge (pushed 0.3 m into
        // the slab to overlap it) and its front edge at the sidewalk. Neighbouring pieces share their corner points, so there are no gaps,
        // however the edge runs.
        static List<Vector3[]> FrontStripQuads(Matrix4x4 mtx, string item)
        {
            var quads = new List<Vector3[]>();
            Raycaster rc = Raycaster._; if (rc == null || Instance == null) return quads;
            string op = Instance.FileOfPublic(item, "_outline.txt");
            if (op == null || !File.Exists(op)) return quads;
            var poly = new List<Vector2>();
            foreach (string line in File.ReadAllLines(op))
            {
                string[] cc = line.Split('\t');
                if (cc.Length >= 2 && float.TryParse(cc[0], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out float px) && float.TryParse(cc[1], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out float pz)) poly.Add(new Vector2(px, pz));
            }
            if (poly.Count < 3) return quads;
            float area = 0f;
            for (int i = 0, j = poly.Count - 1; i < poly.Count; j = i++) area += (poly[j].x * poly[i].y - poly[i].x * poly[j].y);
            float sgn = area >= 0f ? 1f : -1f;                               // outward normal of edge a->b is (dz,-dx) for a counter-clockwise outline
            int mask = rc.roadsOnly.value | rc.sidewalksOnly.value;
            float y0 = mtx.m13;
            for (int i = 0; i < poly.Count; i++)
            {
                Vector2 pa = poly[i], pb = poly[(i + 1) % poly.Count];
                Vector2 e = pb - pa; float len = e.magnitude; if (len < 0.5f) continue;
                Vector2 nrm = new Vector2(e.y, -e.x) / len * sgn;
                if (nrm.y < 0.3f) continue;                                  // not facing the road
                int n = Mathf.Max(1, Mathf.CeilToInt(len / ApronSlice));
                var bot = new Vector3[n + 1]; var top = new Vector3[n + 1]; var dd = new float[n + 1];
                for (int k = 0; k <= n; k++)
                {
                    Vector2 q = pa + e * (k / (float)n);
                    float d = -1f, rise = 0f;
                    // within 1.2 m of the building's height first (as always); on a sloping road the sidewalk up to 3.5 m away, and the strip climbs to it
                    for (int pass = 0; pass < 2 && d < 0f; pass++)
                        for (float o = 0f; o <= ApronReach; o += 0.5f)
                        {
                            Vector3 w = mtx.MultiplyPoint3x4(new Vector3(q.x, 0f, q.y + o));
                            if (RoadSurface(new Vector3(w.x, y0 + 4f, w.z), 9f, mask, out float hy) && Mathf.Abs(hy - y0) < (pass == 0 ? 1.2f : 3.5f)) { d = o; rise = hy - y0; break; }
                        }
                    dd[k] = d;
                    bot[k] = new Vector3(q.x - nrm.x * 0.3f, 0f, q.y - nrm.y * 0.3f);
                    top[k] = new Vector3(q.x, Mathf.Abs(rise) > 0.05f ? rise : 0f, q.y + Mathf.Max(d, 0f) + 0.3f);
                }
                for (int k = 0; k < n; k++)
                {
                    if (dd[k] < 0.6f && dd[k + 1] < 0.6f) continue;          // no road in reach, or the slab already touches the sidewalk
                    quads.Add(new[] { bot[k], bot[k + 1], top[k + 1], top[k] });
                }
            }
            return quads;
        }

        static Mesh FrontStripMesh(string item, List<Vector3[]> quads, float xa, float zf)
        {
            const float topY = 0.065f, tile = 5.2f;
            var V = new List<Vector3>(); var N = new List<Vector3>(); var U = new List<Vector2>(); var T = new List<int>();
            foreach (var qd in quads)
            {
                int i = V.Count;
                foreach (var q0 in qd)
                { var q = new Vector3(q0.x, topY + q0.y, q0.z); V.Add(q); N.Add(Vector3.up); U.Add(new Vector2((q.x - xa) / tile, (zf - q.z) / tile)); }
                T.AddRange(new[] { i, i + 1, i + 2, i, i + 2, i + 3, i, i + 2, i + 1, i, i + 3, i + 2 });
            }
            var m = new Mesh { name = item + " front strip", indexFormat = IndexFormat.UInt32 };
            m.SetVertices(V); m.SetNormals(N); m.SetUVs(0, U); m.SetTriangles(T, 0);
            m.RecalculateBounds(); m.RecalculateTangents();
            return m;
        }

        void BuildRectFill(string item, Look look, List<string[]> defs)
        {
            int src = -1;
            for (int i = 0; i < defs.Count && i < look.parts.Count; i++) if (defs[i][1] == "main" && defs[i][3] == "f00dd002") { src = i; break; }
            string op = FileOf(item, "_outline.txt");
            if (src < 0 || !File.Exists(op)) return;
            var ci = System.Globalization.CultureInfo.InvariantCulture;
            var poly = new List<Vector2>();
            foreach (string line in File.ReadAllLines(op))
            {
                string[] cc = line.Split('\t');
                if (cc.Length >= 2 && float.TryParse(cc[0], System.Globalization.NumberStyles.Float, ci, out float px) && float.TryParse(cc[1], System.Globalization.NumberStyles.Float, ci, out float pz)) poly.Add(new Vector2(px, pz));
            }
            if (poly.Count < 3) return;
            Bounds b = default; bool first = true;
            foreach (var p in look.parts) { if (p.mesh == null) continue; if (first) { b = p.mesh.bounds; first = false; } else b.Encapsulate(p.mesh.bounds); }
            if (first) return;
            float area = 0f, xa = float.MaxValue, zf = float.MinValue;
            for (int i = 0, j = poly.Count - 1; i < poly.Count; j = i++) { area += (poly[j].x + poly[i].x) * (poly[j].y - poly[i].y); xa = Mathf.Min(xa, poly[i].x); zf = Mathf.Max(zf, poly[i].y); }
            look.slabSrc = src; look.slabXa = xa; look.slabZf = zf;
            if (Mathf.Abs(area) * 0.5f > 0.97f * b.size.x * b.size.z) return;       // the footprint already is the rectangle
            bool Inside(float px, float pz)
            {
                bool inside = false;
                for (int i = 0, j = poly.Count - 1; i < poly.Count; j = i++)
                    if ((poly[i].y > pz) != (poly[j].y > pz) && px < (poly[j].x - poly[i].x) * (pz - poly[i].y) / (poly[j].y - poly[i].y) + poly[i].x) inside = !inside;
                return inside;
            }
            const float cell = 0.5f, top = 0.065f, bot = -1.0f, tile = 5.2f;       // top: a hair under the footprint slab, which covers the overlap
            var V = new List<Vector3>(); var N = new List<Vector3>(); var U = new List<Vector2>();
            void Quad(Vector3 p0, Vector3 p1, Vector3 p2, Vector3 p3, Vector3 n)
            {
                foreach (var q in new[] { p0, p1, p2, p0, p2, p3 })
                {
                    V.Add(q); N.Add(n);
                    Vector2 uv;
                    if (Mathf.Abs(n.x) > 0.5f) uv = new Vector2((zf - q.z) / tile, q.y / tile);
                    else if (Mathf.Abs(n.z) > 0.5f) uv = new Vector2((q.x - xa) / tile, q.y / tile);
                    else uv = new Vector2((q.x - xa) / tile, (zf - q.z) / tile);
                    U.Add(uv);
                }
            }
            for (float z = b.min.z; z < b.max.z - 0.01f; z += cell)
            {
                float z1 = Mathf.Min(z + cell, b.max.z), xs = float.NaN;
                for (float x = b.min.x; x < b.max.x + cell; x += cell)
                {
                    bool fill = false;
                    if (x < b.max.x - 0.01f)
                    {
                        float x1 = Mathf.Min(x + cell, b.max.x);
                        fill = !(Inside(x, z) && Inside(x1, z) && Inside(x, z1) && Inside(x1, z1) && Inside((x + x1) * 0.5f, (z + z1) * 0.5f));   // a cell touching the outline is filled: the slab covers the overlap
                    }
                    if (fill && float.IsNaN(xs)) xs = x;
                    else if (!fill && !float.IsNaN(xs)) { Quad(new Vector3(xs, top, z), new Vector3(xs, top, z1), new Vector3(Mathf.Min(x, b.max.x), top, z1), new Vector3(Mathf.Min(x, b.max.x), top, z), Vector3.up); xs = float.NaN; }
                }
            }
            if (V.Count == 0) return;
            // sides down along the rectangle's edges, so uneven ground never shows a gap under the slab
            Quad(new Vector3(b.min.x, bot, b.min.z), new Vector3(b.min.x, top, b.min.z), new Vector3(b.min.x, top, b.max.z), new Vector3(b.min.x, bot, b.max.z), Vector3.left);
            Quad(new Vector3(b.max.x, bot, b.min.z), new Vector3(b.max.x, top, b.min.z), new Vector3(b.max.x, top, b.max.z), new Vector3(b.max.x, bot, b.max.z), Vector3.right);
            Quad(new Vector3(b.min.x, bot, b.min.z), new Vector3(b.min.x, top, b.min.z), new Vector3(b.max.x, top, b.min.z), new Vector3(b.max.x, bot, b.min.z), Vector3.back);
            Quad(new Vector3(b.min.x, bot, b.max.z), new Vector3(b.min.x, top, b.max.z), new Vector3(b.max.x, top, b.max.z), new Vector3(b.max.x, bot, b.max.z), Vector3.forward);
            int n0 = V.Count;                                       // drawn from both sides: a second copy with the winding reversed and the same normals
            var tri = new List<int>(n0 * 2);
            for (int i = 0; i < n0; i += 3) { tri.Add(i); tri.Add(i + 1); tri.Add(i + 2); }
            for (int i = 0; i < n0; i += 3) { V.Add(V[i]); V.Add(V[i + 2]); V.Add(V[i + 1]); N.Add(N[i]); N.Add(N[i + 2]); N.Add(N[i + 1]); U.Add(U[i]); U.Add(U[i + 2]); U.Add(U[i + 1]); tri.Add(n0 + i); tri.Add(n0 + i + 1); tri.Add(n0 + i + 2); }
            var m = new Mesh { name = item + " lot slab", indexFormat = IndexFormat.UInt32 };
            m.SetVertices(V); m.SetNormals(N); m.SetUVs(0, U); m.SetTriangles(tri, 0);
            m.RecalculateBounds(); m.RecalculateTangents();
            look.parts.Add(new PartLook { mesh = m, mat = look.parts[src].mat, kind = "main", rectFill = true });
            Log($"{item}: lot slab for the rectangle mode built ({n0 / 6} quads, polygon {poly.Count} corners).");
        }

        // The building: a clone of the game's prop material (what the mod preview draws props with), with the part's own maps
        Material MainMaterial(string name, string albedo, string normal, string mask, bool cut, string emit = null)
        {
            var m = new Material(Assets._.Props0) { name = "CS1 " + name, color = Color.white };
            Texture2D alb = Load(Path.Combine(curTex, albedo), false);
            // Better Lit/Lit reads _AlbedoMap (not _MainTex); the layer, snow and variant slots stay as they are
            m.mainTexture = alb;
            foreach (string n in new[] { "_AlbedoMap", "_AlbedoMap_P1", "_AlbedoMap_P2" })
                if (m.HasProperty(n)) m.SetTexture(n, alb);
            if (!string.IsNullOrEmpty(normal))
                foreach (string n in new[] { "_NormalMap", "_NormalMap_P1", "_NormalMap_P2", "_BumpMap" })
                    if (m.HasProperty(n)) SetMap(m, n, normal, true);
            if (!string.IsNullOrEmpty(mask))
                foreach (string n in new[] { "_MaskMap", "_MaskMap_P1", "_MaskMap_P2" })
                    if (m.HasProperty(n)) SetMap(m, n, mask, true);
            // no atlas tint, emission, detail or clear-coat leftovers
            foreach (string n in new[] { "_TintMask", "_EmissionMap", "_EmissionMap_P1", "_EmissionMap_P2", "_DetailMap", "_DetailMap_P1", "_DetailMap_P2", "_ClearCoatMap", "_ClearCoatMap_P1", "_ClearCoatMap_P2" })
                if (m.HasProperty(n)) m.SetTexture(n, Texture2D.blackTexture);
            // night: the lit windows of CS1's illumination map. The game lights the emissive maps of its lit materials
            // (StreetLamps.litMaterials: _EmissiveColor and _EmissionMultiplier) while the lamps are on, so this material joins them.
            if (!string.IsNullOrEmpty(emit))
            {
                Texture2D et = Load(Path.Combine(curTex, emit), false);
                if (et != null && m.HasProperty("_EmissionMap"))
                {
                    m.SetTexture("_EmissionMap", et);
                    foreach (string n in new[] { "_EmissionMap_P1", "_EmissionMap_P2" }) if (m.HasProperty(n)) m.SetTexture(n, et);
                    m.SetColor("_EmissiveColor", Color.black);
                    m.SetFloat("_EmissionMultiplier", 0f);
                    litNew.Add(m);
                    if (!litLogged) { litLogged = true; Log("Night lights: emissive maps joined to the game's lit materials (shader " + m.shader.name + ")."); }
                }
            }
            // the game's window rule: mask metallic above this is glass (kept clean, mirrored by the city reflections)
            if (m.HasProperty("_GlassMetallicThreshold")) m.SetFloat("_GlassMetallicThreshold", 0.9f);
            if (m.HasProperty("_GlassMaskSoftness")) m.SetFloat("_GlassMaskSoftness", 0.05f);
            if (cut)
            {
                m.EnableKeyword("_ALPHACUT");
                if (m.HasProperty("_AlphaThreshold")) m.SetFloat("_AlphaThreshold", 0.5f);
                if (m.HasProperty("_AlphaClip")) m.SetFloat("_AlphaClip", 1f);
            }
            if (!logged)
            {
                logged = true;
                try
                {
                    var sb = new System.Text.StringBuilder();
                    var sh = m.shader;
                    for (int i = 0; i < sh.GetPropertyCount(); i++)
                    {
                        var t = sh.GetPropertyType(i);
                        string pn = sh.GetPropertyName(i);
                        if (t == UnityEngine.Rendering.ShaderPropertyType.Color || t == UnityEngine.Rendering.ShaderPropertyType.Vector || pn.IndexOf("tint", StringComparison.OrdinalIgnoreCase) >= 0 || pn.IndexOf("color", StringComparison.OrdinalIgnoreCase) >= 0 || pn.IndexOf("variant", StringComparison.OrdinalIgnoreCase) >= 0)
                            sb.Append(pn).Append(':').Append(t).Append(t == UnityEngine.Rendering.ShaderPropertyType.Color ? "=" + m.GetColor(pn) : "").Append("; ");
                    }
                    Log("Prop shader colour/tint properties: " + sb);
                }
                catch (Exception ex) { LogWarning("shader property list: " + ex.Message); }
                Log("Building material: " + m.shader.name + ", maps: " + string.Join(", ", m.GetTexturePropertyNames()));
            }
            return m;
        }

        // materials with a night-light map: handed to the game's lamp system (it switches their glow on in the evening)
        readonly List<Material> litNew = new List<Material>();
        readonly HashSet<Material> litDone = new HashSet<Material>();
        bool litLogged, litChecked;
        StreetLamps litOwner;

        // light meshes: visible only between their on and off hour (CS1's Additive Shader mod did the same); the glow itself comes from the game's evening lamps
        class GlowMat { public Material m; public float on, off, inten = 1f; public int state = -1; }
        readonly List<GlowMat> glows = new List<GlowMat>();
        float glowNext;

        void RegisterGlow(Material m, float on, float off, float inten) { glows.Add(new GlowMat { m = m, on = on, off = off, inten = inten }); glowNext = 0f; }

        // light meshes (neon signs, logos): drawn all day in their own CS1 colours, and lit much stronger than windows at night
        // CS1 animated UV (the AnimUV shader): the picture holds every frame, the mesh shows one; the offset moves one step per frame
        class UvAnim { public Material m; public float x, y, fps; public int frames, last = -1; }
        const float UvSpeed = 1f;      // 1 = the asset's own rate (cycles per minute); lower is slower but, with only 16 frames, steppy
        static readonly string[] UvProps = { "_AlbedoMap", "_AlbedoMap_P1", "_AlbedoMap_P2", "_EmissionMap", "_EmissionMap_P1", "_EmissionMap_P2", "_BaseColorMap", "_MainTex" };
        readonly List<UvAnim> uvAnims = new List<UvAnim>();
        void RegisterUvAnim(Material m, float x, float y, int frames, float fps)
        {
            foreach (var u in uvAnims) if (u.m == m) return;
            uvAnims.Add(new UvAnim { m = m, x = x, y = y, frames = frames, fps = fps });
            // the screen is a light source: its own picture is its emission (day and night), and the frames wrap around
            Texture alb = m.HasProperty("_AlbedoMap") ? m.GetTexture("_AlbedoMap") : m.mainTexture;
            if (alb is Texture2D) alb.wrapMode = TextureWrapMode.Repeat;
            if (alb != null)
                foreach (string n in new[] { "_EmissionMap", "_EmissionMap_P1", "_EmissionMap_P2" })
                    if (m.HasProperty(n)) m.SetTexture(n, alb);
            m.EnableKeyword("_EMISSION");
            if (m.HasProperty("_EmissiveColor")) m.SetColor("_EmissiveColor", Color.white);
            if (m.HasProperty("_EmissionMultiplier")) m.SetFloat("_EmissionMultiplier", 150f);
            litNew.Remove(m);
        }
        void UvTick()
        {
            if (uvAnims.Count == 0) return;
            float t = Time.unscaledTime;
            for (int i = uvAnims.Count - 1; i >= 0; i--)
            {
                var u = uvAnims[i];
                if (u.m == null) { uvAnims.RemoveAt(i); continue; }
                int f = (int)Mathf.Floor(t * u.fps * u.frames / 60f * UvSpeed) % u.frames;      // 4th value = animation cycles per MINUTE (the AnimUV building script)
                if (f == u.last) continue;
                u.last = f;
                var off = new Vector2(u.x * f, u.y * f);
                foreach (string pn in UvProps)
                    if (u.m.HasProperty(pn)) u.m.SetTextureOffset(pn, off);
            }
        }

        const float NeonBloomGain = 1.8f;      // 1 = as before; higher = more bloom around neon and signs
        public void GlowTick()
        {
            UvTick();
            if (glows.Count == 0 || Time.unscaledTime < glowNext) return;
            glowNext = Time.unscaledTime + 0.25f;
            var sl = StreetLamps._; var sun = Sun._;
            if (sl == null || sun == null) return;
            bool evening = Mathf.Abs(sun.hour - 12f) >= sl.lightingHour - 12f;
            float lvl = evening ? sl.propGlow * 3f : 0f;
            for (int i = glows.Count - 1; i >= 0; i--)
            {
                var g = glows[i];
                if (g.m == null) { glows.RemoveAt(i); continue; }
                if (g.state != 1) { g.state = 1; if (g.m.HasProperty("_AlphaClipThreshold")) g.m.SetFloat("_AlphaClipThreshold", 0.5f); }
                // every additive light mesh gets the same push past full brightness, so the game's own bloom picks up neon and signs (no per-part strength)
                float gl = lvl * NeonBloomGain;
                g.m.SetColor("_EmissiveColor", Color.white * gl);
                g.m.SetFloat("_EmissionMultiplier", gl);
            }
        }

        public void RegisterLit()
        {
            if (litNew.Count == 0) return;
            var sl = StreetLamps._;
            if (sl == null) return;
            if (sl != litOwner) { litOwner = sl; litDone.Clear(); litChecked = false; }      // a new city: the game's lamp system starts again
            var all = new List<Material>(sl.litMaterials ?? new Material[0]);
            int before = all.Count;
            for (int i = litNew.Count - 1; i >= 0; i--)
            {
                var m = litNew[i];
                if (m == null) { litNew.RemoveAt(i); continue; }
                if (litDone.Add(m)) all.Add(m);
            }
            if (all.Count == before) return;
            // the materials the game lights: their keywords tell what its shader needs for the emissive map to show
            if (!litChecked && sl.litMaterials != null)
            {
                litChecked = true;
                foreach (var g in sl.litMaterials)
                    if (g != null && litNew.Count > 0 && g.shader == litNew[0].shader)
                    {
                        foreach (string k in g.shaderKeywords) foreach (var m in litNew) if (m != null) m.EnableKeyword(k);
                        Log("Night lights: keywords of the game's lit material '" + g.name + "': " + string.Join(" ", g.shaderKeywords));
                        break;
                    }
            }
            sl.litMaterials = all.ToArray();
        }

        [Serializable] class Tint { public float r = 0.55f, g = 0.7f, b = 0.8f, a = 0.35f; }

        // The game's own glass material, forced transparent and tinted with the CS1 pane colour
        bool glassLogged;
        const float GlassOpacityScale = 0.6f;

        Material GlassMaterial(string item, Tint t)
        {
            var m = new Material(Assets._.modGlass) { name = "CS1 glass " + item };
            // The game's own glass, untouched: that is what its buildings' windows use, so it reflects the same way.
            // (Only the pane colour of the CS1 building is mixed in, lightly, so dark and green glass stay different.)
            if (m.HasProperty("_BaseColor"))
            {
                Color g = m.GetColor("_BaseColor");
                // The CS1 pane colour and opacity, as the converter measured them from the part's texture. CS1 glass is dark,
                // mostly clear and a little green; make the colour a bit richer so it still reads as green once lit.
                Color.RGBToHSV(new Color(t.r, t.g, t.b), out float hh, out float ss, out float vv);
                ss = Mathf.Min(1f, ss * 2f);
                vv = Mathf.Max(vv, 0.26f);
                Color c = Color.HSVToRGB(hh, ss, vv);
                c = Color.Lerp(new Color(g.r, g.g, g.b), c, 0.85f);
                c.a = Mathf.Clamp(t.a * GlassOpacityScale, 0.03f, 0.6f);   // one control for all glass: lower = more see-through (very clear CS1 glass stays that clear; its tint keeps the CS1 hue)
                m.SetColor("_BaseColor", c);
                Log($"Glass colour [{item}]: game {g} -> {c} (CS1 tint {t.r},{t.g},{t.b} a {t.a})");
            }
            if (!glassLogged)
            {
                glassLogged = true;
                int cnt = m.shader.GetPropertyCount();
                var names = new System.Collections.Generic.List<string>();
                for (int i = 0; i < cnt; i++) names.Add(m.shader.GetPropertyName(i) + (m.shader.GetPropertyType(i) == UnityEngine.Rendering.ShaderPropertyType.Texture ? "(tex)" : ""));
                Log("Glass material: " + m.shader.name + ", props: " + string.Join(", ", names));
            }
            // The game draws every part with shadows on, so a glass roof throws a solid shadow over what is under it.
            // Glass lets the light through: no shadow pass for the glass material.
            try { m.SetShaderPassEnabled("ShadowCaster", false); m.SetShaderPassEnabled("ShadowCasterAlpha", false); } catch { }
            if (m.renderQueue < 3000) m.renderQueue = 3000;
            return m;
        }

        void SetMap(Material m, string prop, string file, bool linear)
        {
            string path = Path.Combine(curTex, file);
            if (File.Exists(path)) m.SetTexture(prop, Load(path, linear));
        }

        static Texture2D Load(string path, bool linear)
        {
            Texture2D t = SGModAPI.LoadTexture(path, linear);
            if (t != null)
            {
                t.wrapMode = TextureWrapMode.Repeat;      // CS1 textures repeat across big walls
                t.filterMode = FilterMode.Trilinear;
                t.anisoLevel = 16;                       // CS1 reads these with anisotropic filtering: long thin UV strips (lawns, roads) stay sharp instead of blurring into the next atlas island
            }
            if (t != null && t.isReadable)
            {
                try { t.Compress(true); t.Apply(false, true); } catch { } // GPU-compressed, CPU copy freed: hundreds of buildings fit
            }
            return t;
        }
    }

    // Copies placed while playing (prop tool, undo, Move It) get their building within a second
    public class Watcher : MonoBehaviour
    {
        float next;
        void Update()
        {
            try { CS1ZonedMod.Instance?.DrawGlass(); } catch (Exception ex) { Debug.LogWarning("CSMzoned glass: " + ex.Message); }
            try { var k = CS1ZonedMod.Instance?.panelKey; if (k != null && k.Down) CS1ZonedMod.Instance.TogglePanel(); } catch { }
            try { CS1ZonedMod.Instance?.GlowTick(); } catch (Exception ex) { Debug.LogWarning("CSMzoned glow: " + ex.Message); }
            if (Time.unscaledTime < next) return;
            next = Time.unscaledTime + 1f;
            try { CS1ZonedMod.Instance?.TryPatchPaint(); } catch { }
            try { CS1ZonedMod.Instance?.RepaveTick(); } catch { }
            try { CS1ZonedMod.Instance?.ApplyIcons(); } catch (Exception ex) { Debug.LogWarning("CSMzoned icons: " + ex.Message); }
            try { CS1ZonedMod.Instance?.RegisterLit(); } catch (Exception ex) { Debug.LogWarning("CSMzoned night lights: " + ex.Message); }
            try { CS1ZonedMod.Instance?.LampTick(); } catch (Exception ex) { Debug.LogWarning("CSMzoned prop lights: " + ex.Message); }
            try { CS1ZonedMod.Instance?.VpRepair(); } catch (Exception ex) { Debug.LogWarning("CSMzoned repair: " + ex.Message); }
            try { CS1ZonedMod.Instance?.ApplyPlaced(); } catch (Exception ex) { Debug.LogWarning("CSMzoned: " + ex.Message); enabled = false; }
        }
    }
}
