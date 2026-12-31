using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using HarmonyLib;
using UnityEngine;

// CS1 Zoned, second half: a building placed with the prop tool also becomes a real game building.
//
// The prop is what you see (placed, snapped to the road, flush terrain, footprint layer: all in Mod.cs). Right after it is placed
// this file draws a lot under it with the game's own zoning tool (manual mode, the building's outline as the corners), with the
// building's category (residential, commercial, office, industrial, unique) and a floor count that matches its height, approves it
// and builds it at once. The lot gives the building everything a game building has: the info panel, residents, jobs, wealth.
// The lot itself is invisible: no game building mesh, no lot ground, no fence, no props, no parking, never abandoned.
// The category comes from <item>_zoned.txt, written by the converter. A building without that file stays a plain prop.
namespace CS1Zoned
{
    public class TestEntry { public int lot; public string item; public int estate = -1; public int floors = -1; public Vector3 pos; public bool hasPos; public GameObject go; }

    public class LotRequest { public string id; public GameObject go; public float due; public bool forced; }

    public static class TestLots
    {
        const string SaveFile = "lots_zoned2.txt";
        public static readonly Dictionary<int, TestEntry> assigned = new Dictionary<int, TestEntry>();
        static readonly List<LotRequest> queue = new List<LotRequest>();
        static readonly HashSet<int> started = new HashSet<int>();
        static readonly HashSet<int> abandonNoted = new HashSet<int>();
        public static LotRequest creating;
        static bool busy;
        public static bool Working => busy || queue.Count > 0;
        static bool loadedEarly;
        static float nextBuildCheck;
        static LotRunner runner;
        static CS1ZonedMod M => CS1ZonedMod.Instance;

        static void Log(string s) { try { M?.Log("Lots: " + s); } catch { } }
        static void Warn(string s) { try { M?.LogWarning("Lots: " + s); } catch { } }

        public static bool Ours(LotUnit lu)
        {
            try { return lu != null && lu.data != null && assigned.ContainsKey(lu.data.lotIndex); } catch { return false; }
        }

        public static TestEntry EntryOf(LotUnit lu) => Ours(lu) ? assigned[lu.data.lotIndex] : null;

        static LotUnit GetLot(int index)
        {
            var lots = LotManager.lots;
            if (lots == null || index < 0 || index >= lots.Length) return null;
            LotUnit lu = lots[index];
            return lu != null && lu.data != null && lu.data.lotIndex == index ? lu : null;
        }

        // ------------------------------------------------------------------ life cycle (called from Mod.cs)

        public static void Setup()
        {
            SGModAPI.LotRemoved += lu => { try { if (lu?.data != null) assigned.Remove(lu.data.lotIndex); } catch { } };
        }

        public static void SceneReady()
        {
            if (!loadedEarly) assigned.Clear();
            queue.Clear(); started.Clear(); abandonNoted.Clear(); creating = null; busy = false;
            var go = new GameObject("CSMzoned lots");
            runner = go.AddComponent<LotRunner>();
        }

        public static void SceneUnloading()
        {
            assigned.Clear(); queue.Clear(); started.Clear(); abandonNoted.Clear(); creating = null; busy = false; loadedEarly = false; runner = null;
        }

        public static void LoadData(string folder)
        {
            if (!loadedEarly) Read(folder);
            loadedEarly = false;
        }

        // The game's "Loading lots" stage: our lots are known before it rebuilds them, so it never draws its own building on them.
        public static void BeforeLotsLoad(string coreFolder)
        {
            string id = M?.Mod?.manifest?.id;
            if (string.IsNullOrEmpty(id) || string.IsNullOrEmpty(coreFolder)) return;
            Read(Path.Combine(coreFolder, "mods", id));
            loadedEarly = true;
        }

        static void Read(string folder)
        {
            assigned.Clear();
            string path = Path.Combine(folder, SaveFile);
            if (!File.Exists(path)) { Log("0 lots with a CS1 building."); return; }
            try
            {
                foreach (string line in File.ReadAllLines(path))
                {
                    string[] c = line.Split('\t');           // lot, item, estate, floors
                    if (c.Length < 2 || !int.TryParse(c[0], out int lot) || string.IsNullOrEmpty(c[1])) continue;
                    var e = new TestEntry { lot = lot, item = c[1] };
                    if (c.Length > 2 && !int.TryParse(c[2], out e.estate)) e.estate = -1;
                    if (c.Length > 3 && !int.TryParse(c[3], out e.floors)) e.floors = -1;
                    if (c.Length > 6 && float.TryParse(c[4], NumberStyles.Float, CultureInfo.InvariantCulture, out float px)
                        && float.TryParse(c[5], NumberStyles.Float, CultureInfo.InvariantCulture, out float py)
                        && float.TryParse(c[6], NumberStyles.Float, CultureInfo.InvariantCulture, out float pz)) { e.pos = new Vector3(px, py, pz); e.hasPos = true; }
                    assigned[lot] = e;
                }
                Log($"{assigned.Count} lots with a CS1 building.");
            }
            catch (Exception ex) { Warn("Could not read " + path + ": " + ex.Message); }
        }

        public static void Save(string folder)
        {
            try { File.WriteAllLines(Path.Combine(folder, SaveFile), assigned.Values.Select(e => $"{e.lot}\t{e.item}\t{e.estate}\t{e.floors}\t{e.pos.x.ToString("R", CultureInfo.InvariantCulture)}\t{e.pos.y.ToString("R", CultureInfo.InvariantCulture)}\t{e.pos.z.ToString("R", CultureInfo.InvariantCulture)}")); }
            catch (Exception ex) { Warn("Could not save the lots: " + ex.Message); }
        }

        // ------------------------------------------------------------------ what the converter wrote: <item>_zoned.txt

        public class Info { public string cat; public string label; public float width, depth, height; public string[] tags = new string[0]; }

        // the building with a valid category (its lot can be made); null for an unsorted one
        static Info ReadInfo(string id)
        {
            Info i = ReadAny(id);
            return i != null && i.cat != "Unsorted" ? i : null;
        }

        // what the converter wrote, with the category the player may have changed in the panel; cat "Unsorted" when it has none
        public static Info ReadAny(string id)
        {
            try
            {
                string path = M.FileOfPublic(id, "_zoned.txt");
                if (!File.Exists(path)) return null;
                var i = new Info();
                foreach (string line in File.ReadAllLines(path))
                {
                    string[] c = line.Split('\t');
                    if (c.Length < 2) continue;
                    string v = c[1].Trim();
                    switch (c[0].Trim())
                    {
                        case "category": i.cat = v; break;
                        case "label": i.label = v; break;
                        case "tags": i.tags = v.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries); break;
                        case "width": float.TryParse(v, NumberStyles.Float, CultureInfo.InvariantCulture, out i.width); break;
                        case "depth": float.TryParse(v, NumberStyles.Float, CultureInfo.InvariantCulture, out i.depth); break;
                        case "height": float.TryParse(v, NumberStyles.Float, CultureInfo.InvariantCulture, out i.height); break;
                    }
                }
                string ov = M.CategoryOverride(id);
                if (ov != null) i.cat = ov;
                if (i.cat != "Residential" && i.cat != "Commercial" && i.cat != "Office" && i.cat != "Industrial" && i.cat != "Unique" && i.cat != "Prop" && !IsService(i.cat)) i.cat = "Unsorted";
                if (string.IsNullOrEmpty(i.label)) i.label = id;
                return i;
            }
            catch { return null; }
        }

        // the game's own services: each becomes a real service lot of that type (a Unique building is the Park service)
        public static readonly string[] Services = { "Elementary", "HighSchool", "University", "Hospital", "Police", "Fire", "Prison", "Landfill", "Recycling", "Gas", "Depot", "Pump" };
        public static bool IsService(string c) => c != null && Array.IndexOf(Services, c) >= 0;
        static RCI ToRCI(string c) => c == "Residential" ? RCI.R : c == "Commercial" ? RCI.C : c == "Office" ? RCI.O : (c == "Unique" || IsService(c)) ? RCI.S : RCI.I;

        // the floor count whose height (the game's floor height for that class) is closest to the building's
        static int FloorsFor(EstateType estate, RCI rci, float height)
        {
            int best = 1; float bestDiff = float.MaxValue;
            for (int f = 1; f <= 120; f++)
            {
                float perFloor = Assets.GetBlockHeight(estate, f, rci) / Mathf.Max(1, EstateUtils.FloorsPerBlock(estate, f));
                float diff = Mathf.Abs(f * perFloor - height);
                if (diff < bestDiff) { bestDiff = diff; best = f; }
            }
            return best;
        }

        // ------------------------------------------------------------------ placing

        // Called when a prop of ours was just placed.
        // a loose prop (category Prop): no lot, no ground work, no road snap; placed like any game prop. Cached: asked every frame while placing.
        static readonly Dictionary<string, KeyValuePair<float, bool>> propCache = new Dictionary<string, KeyValuePair<float, bool>>();
        public static bool IsProp(string id)
        {
            try
            {
                if (id == null) return false;
                if (propCache.TryGetValue(id, out var e) && Time.unscaledTime - e.Key < 2f) return e.Value;
                Info i = ReadAny(id);
                bool p = i != null && i.cat == "Prop";
                propCache[id] = new KeyValuePair<float, bool>(Time.unscaledTime, p);
                return p;
            }
            catch { return false; }
        }

        public static void Placed(string id, GameObject go)
        {
            try
            {
                if (go == null || M == null || ReadInfo(id) == null || IsProp(id)) return;
                // the terrain is levelled around the prop first (that takes a moment); the lot is drawn after it
                queue.Add(new LotRequest { id = id, go = go, due = Time.unscaledTime + 2.5f, forced = CS1ZonedMod.force });
            }
            catch { }
        }

        public class LotRunner : MonoBehaviour
        {
            void Update()
            {
                try
                {
                    if (!busy && queue.Count > 0 && Time.unscaledTime >= queue[0].due)
                    {
                        LotRequest r = queue[0];
                        queue.RemoveAt(0);
                        if (r.go != null) StartCoroutine(Make(r));
                    }
                    if (!busy && uiPanels != null) HideLotUI(false);
                    BuildVacantLots();
                    M?.HidePropButtons();
                    M?.ResumePending();
                }
                catch (Exception ex) { Warn("update: " + ex.Message); }
            }
        }

        static readonly FieldInfo fFeasible = AccessTools.Field(typeof(LotTool), "feasible");
        static readonly FieldInfo fRefusal = AccessTools.Field(typeof(LotTool), "refusal");
        static readonly FieldInfo fMissing = AccessTools.Field(typeof(LotTool), "manualMissing");
        static readonly FieldInfo fPrepare = AccessTools.Field(typeof(LotTool), "prepareLots_");
        static readonly FieldInfo fApprove = AccessTools.Field(typeof(LotTool), "clearPreviewAndSetReady_");
        static readonly MethodInfo mDelimit = AccessTools.Method(typeof(LotTool), "ManualDelimitLot", new[] { typeof(bool) });

        static IEnumerator Make(LotRequest r)
        {
            busy = true;
            float t0 = Time.realtimeSinceStartup;
            Info info = ReadInfo(r.id);
            var off = new List<Collider>();
            string prev = null, error = null;
            bool opened = false, built = false;
            if (info == null || r.go == null) { busy = false; yield break; }
            // loading a saved game puts the props back and would draw a second lot under each one: a lot the save already has is just linked
            foreach (var e in assigned.Values)
                if (e.item == r.id && e.hasPos && (e.pos - r.go.transform.position).sqrMagnitude < 4f)
                { e.go = r.go; busy = false; yield break; }

            // 1: the lot's corners (the building's outline) and the prop's own colliders out of the way: the game refuses a lot
            //    that has a prop standing on it
            List<Vector3[]> candidates = null;
            try
            {
                candidates = Corners(r.id, info, r.go.transform);
                if (r.forced)          // over other buildings: the lot may be refused whole, so smaller and smaller ones are tried too
                    foreach (float f in new[] { 0.75f, 0.55f, 0.4f, 0.28f })
                        candidates.Add(Shrink(candidates[candidates.Count - 1 - (candidates.Count > 1 ? 0 : 0)], f, candidates[0]));
                foreach (var c in r.go.GetComponentsInChildren<Collider>(true)) if (c != null && c.enabled) { c.enabled = false; off.Add(c); }
                // the other buildings' ground shapes (the thin levelling colliders, far wider than the buildings) are out of the way too: the game's
                // "is this spot free" probe counted them as occupied, so a building beside another was refused its lot
                foreach (var g in CS1ZonedMod.groundColliders) if (g != null && g.enabled) { g.enabled = false; off.Add(g); }
            }
            catch (Exception ex) { error = "corners: " + ex.Message; }

            // 2: the game's zoning tool, in its manual mode
            if (error == null)
            {
                try
                {
                    prev = ToolManager._.openMainTool;
                    if (prev != "Lot") HideLotUI(true);        // the zoning panels slide open for a moment while the lot is made: kept out of sight
                    if (prev != "Lot" || !LotTool._.enabled)
                    {
                        if (prev != "Lot")
                        {
                            // the zoning tool is switched on directly: the game's own switch would open its whole zoning toolbar
                            ToolManager._.CloseTools();
                            LotTool._.enabled = true;
                            if (!LotTool._.isActiveAndEnabled)
                            {
                                for (Transform t = LotTool._.transform; t != null; t = t.parent) if (!t.gameObject.activeSelf) t.gameObject.SetActive(true);
                                LotTool._.enabled = true;
                            }
                            if (!LotTool._.isActiveAndEnabled) ToolManager._.SwitchTool("Lot");
                        }
                        else ToolManager._.SwitchTool("Lot");
                    }
                    opened = true;
                }
                catch (Exception ex) { error = "open the zoning tool: " + ex.Message; }
            }
            if (error == null)
            {
                yield return null; yield return null;
                try { Preset(info); LotTool._.SetToolMode((int)LotTool.ToolMode.Manual); }
                catch (Exception ex) { error = "settings: " + ex.Message; }
            }
            if (error == null)
            {
                float wait = 0f;
                yield return null;
                while (LotManager.isUpdatingAnchors && wait < 5f) { wait += Time.unscaledDeltaTime; yield return null; }
                yield return null;
                try { Preset(info); }                                // SetToolMode resets some of it
                catch (Exception ex) { error = "settings: " + ex.Message; }
            }

            // 3: the corners, then the game checks the lot
            if (error == null)
            {
                try
                {
                    LotTool tool = LotTool._;
                    string why = null;
                    Func<Vector3[], bool> tryLot = pts =>
                    {
                        LotTool.userPoints.Clear();
                        foreach (Vector3 p in pts)
                        {
                            Vector3 q = p;
                            if (Raycaster._.PositionIsFreeHeight(p, out Vector3 hit)) q = hit; else q.y = SGModEdit.GroundHeight(p);
                            LotTool.userPoints.Add(new BezierPoint(q, 3, -1));
                        }
                        mDelimit.Invoke(tool, new object[] { true });
                        return (bool)fFeasible.GetValue(tool);
                    };
                    for (int ci = 0; ci < candidates.Count; ci++)
                    {
                        if (tryLot(candidates[ci])) { why = null; if (ci > 0) Log($"{info.label}: the outline lot was refused, the bounding-box lot is used."); break; }
                        why = "the game refused the lot (" + ((string)fRefusal.GetValue(tool) ?? (string)fMissing.GetValue(tool) ?? "no reason given") + ")";
                        if (ci == 0 && candidates.Count > 1) Log($"{info.label}: the footprint lot ({candidates[0].Length} corners) was refused by the game: {why}");      // diagnostic only
                    }
                    // Snapped edge to edge against another building the lot can come within the game's tolerance of that building's lot or
                    // colliders ("lot_occupied"): the lot is drawn a little further inside, only on a refusal, until the game accepts it.
                    bool wasOccupied = why != null && why.Contains("lot_occupied");
                    if (wasOccupied)
                        foreach (float extra in new[] { 0.45f, 1.15f, 2.15f })
                        {
                            if (!tryLot(InsetMore(candidates[0], extra))) continue;
                            why = null;
                            Log($"{info.label}: the lot was refused as occupied; it is accepted {LotInset + extra:0.00} m inside the building's outline.");
                            break;
                        }
                    if (why != null && wasOccupied) WhoBlocks(info.label, candidates[0]);
                    if (why != null) error = why;
                }
                catch (Exception ex) { error = "lot corners: " + (ex.InnerException ?? ex).Message; }
            }

            // 4: the lot is created; the game prepares it, then it is approved
            if (error == null)
            {
                try { creating = r; LotTool._.BuildDefinitive(); }
                catch (Exception ex) { error = "create the lot: " + (ex.InnerException ?? ex).Message; }
                creating = null;
                if (error == null && !assigned.Values.Any(e => e.item == r.id && !started.Contains(e.lot) && GetLot(e.lot) != null && GetLot(e.lot).data.state == LotState.Provisional))
                    error = "the game did not create the lot";
            }
            if (error == null)
            {
                float wait = 0f;
                yield return null;
                while (fPrepare.GetValue(LotTool._) != null && wait < 20f) { wait += Time.unscaledDeltaTime; yield return null; }
                try { LotTool._.ApproveLotsButtonClicked(); }
                catch (Exception ex) { error = "approve the lot: " + (ex.InnerException ?? ex).Message; }
                wait = 0f;
                yield return null;
                while (fApprove.GetValue(LotTool._) != null && wait < 20f) { wait += Time.unscaledDeltaTime; yield return null; }
                if (error == null)
                {
                    TestEntry made = assigned.Values.FirstOrDefault(e => e.item == r.id && GetLot(e.lot) != null && GetLot(e.lot).data.state != LotState.Provisional);
                    if (made == null) error = "the game did not keep the lot (it found no room for a building on it)";
                }
                built = error == null;
            }

            // 5: back to what the player was doing
            try
            {
                if (error != null && LotTool._ != null && LotTool._.enabled) { LotTool.userPoints.Clear(); LotTool._.CancelAndClose(); opened = false; prev = prev == "Lot" ? null : prev; }
                try { ToolManager._.OpenLandUseAccept(open: false); } catch { }
                if (opened)
                {
                    if (!string.IsNullOrEmpty(prev) && prev != "Lot") ToolManager._.SwitchTool(prev);
                    else ToolManager._.CloseTools();
                }
                else if (error != null && !string.IsNullOrEmpty(prev) && prev != "Lot") ToolManager._.SwitchTool(prev);
            }
            catch (Exception ex) { Warn("could not return to the previous tool: " + ex.Message); }
            foreach (var c in off) if (c != null) c.enabled = true;
            try { M?.ReleaseNow(); } catch { }      // whatever the step above switched back on: the prop tool is not left running

            float secs = Time.realtimeSinceStartup - t0;
            if (built) { Log($"{info.label}: real building made ({info.cat}) in {secs:0.0} s."); try { SGModAPI.Notify($"{info.label}: now a real {info.cat.ToLowerInvariant()} building (click it for its info).", 4f); } catch { } }
            else
            {
                Warn($"{info.label}: stays a plain prop - {error}.");
                try { SGModAPI.Notify($"{info.label}: placed as a prop only ({error}).", 6f); } catch { }
            }
            HideLotUI(false);
            busy = false;
        }

        static RectTransform[] uiPanels; static Vector3[] uiScales;
        public static bool QuietUI => uiPanels != null;
        static void HideLotUI(bool hide)
        {
            try
            {
                var tm = ToolManager._;
                if (hide)
                {
                    if (uiPanels != null) return;
                    uiPanels = new[] { tm.bottomRight, tm.landUseAccept, tm.landUseEdit, tm.urbanPlannerMain }.Where(p => p != null).ToArray();
                    uiScales = uiPanels.Select(p => p.localScale).ToArray();
                    foreach (var p in uiPanels) p.localScale = Vector3.zero;
                }
                else if (uiPanels != null)
                {
                    for (int i = 0; i < uiPanels.Length; i++) if (uiPanels[i] != null) uiPanels[i].localScale = uiScales[i];
                    uiPanels = null;
                }
            }
            catch { uiPanels = null; }
        }

        // The lot follows the building's footprint outline (<item>_outline.txt, written by the converter: the same outline the ground layer
        // has), so a road can run right up to the building. Its model bounds are the second choice when the game refuses the outline.
        static List<Vector3[]> Corners(string id, Info info, Transform t)
        {
            var result = new List<Vector3[]>();
            try
            {
                string path = M.FileOfPublic(id, "_outline.txt");
                if (File.Exists(path) && CutLot(id))
                {
                    var pts = new List<Vector3>();
                    foreach (string line in File.ReadAllLines(path))
                    {
                        string[] c = line.Split('\t');
                        if (c.Length >= 2 && float.TryParse(c[0], NumberStyles.Float, CultureInfo.InvariantCulture, out float x) && float.TryParse(c[1], NumberStyles.Float, CultureInfo.InvariantCulture, out float z))
                            pts.Add(new Vector3(x, 0f, z));
                    }
                    while (pts.Count >= 3 && pts.Count < 4)          // the game needs at least four points
                    {
                        int k = 0; float best = 0f;
                        for (int i = 0; i < pts.Count; i++) { float d = (pts[(i + 1) % pts.Count] - pts[i]).sqrMagnitude; if (d > best) { best = d; k = i; } }
                        pts.Insert(k + 1, (pts[k] + pts[(k + 1) % pts.Count]) * 0.5f);
                    }
                    if (pts.Count >= 4) result.Add(pts.Select(q => t.TransformPoint(q)).ToArray());
                }
            }
            catch { }
            float x0 = -info.width / 2f, x1 = info.width / 2f, z0 = -info.depth / 2f, z1 = info.depth / 2f;
            if (M.ItemBounds(id, out Bounds bb)) { x0 = bb.min.x; x1 = bb.max.x; z0 = bb.min.z; z1 = bb.max.z; }
            Vector3[] local = { new Vector3(x0, 0f, z1), new Vector3(x1, 0f, z1), new Vector3(x1, 0f, z0), new Vector3(x0, 0f, z0) };
            result.Add(local.Select(q => t.TransformPoint(q)).ToArray());
            return result.Select(Inset).ToList();
        }

        // A building's lot is a plain rectangle (its model's bounds) unless the player cut it to the footprint: Ctrl+L while placing the
        // building switches that for this building (an empty file <item>_cutlot.txt next to its other files remembers it).
        public static bool CutLot(string id) { try { string p = M.FileOfPublic(id, "_cutlot.txt"); return File.Exists(p) && File.ReadAllText(p).Trim() != "0"; } catch { return false; } }
        // a building you start placing begins as a plain rectangle: a footprint choice made earlier is not carried into the new placement
        public static void StartRectangle(string id) { try { string p = M.FileOfPublic(id, "_cutlot.txt"); if (File.Exists(p) && File.ReadAllText(p).Trim() != "0") File.WriteAllText(p, "0"); } catch { } }
        public static bool HasOutline(string id) { try { return File.Exists(M.FileOfPublic(id, "_outline.txt")); } catch { return false; } }
        public static bool ToggleCut(string id)
        {
            string p = M.FileOfPublic(id, "_cutlot.txt");
            bool cut = !CutLot(id);                    // "1" = cut to the footprint, "0" = plain rectangle
            File.WriteAllText(p, cut ? "1" : "0");
            return cut;
        }

        static Vector3[] Shrink(Vector3[] _, float f, Vector3[] outline)
        {
            Vector3 c = Vector3.zero;
            foreach (var p in outline) c += p;
            c /= outline.Length;
            return outline.Select(p => c + (p - c) * f).ToArray();
        }

        // The lot is drawn a little inside the building's footprint: two buildings placed edge to edge must not have lots that overlap
        // (the game refuses a lot on another lot).
        const float LotInset = 0.35f;
        // Diagnostic only: what the game's "is this spot free" probe hits along the lot's edges (a ray from high above, straight down).
        static void WhoBlocks(string label, Vector3[] outline)
        {
            try
            {
                var mLayers = AccessTools.Method(typeof(Raycaster), "LotPlacementBlockingLayers");
                int mask = Raycaster._.terrainOnly.value | (mLayers != null ? (int)mLayers.Invoke(Raycaster._, null) : Raycaster._.buildingsRoads.value);
                var seen = new Dictionary<Collider, int>();
                int samples = 0;
                for (int i = 0; i < outline.Length; i++)
                {
                    Vector3 a = outline[i], b = outline[(i + 1) % outline.Length];
                    int n = Mathf.Max(1, Mathf.CeilToInt(Vector3.Distance(a, b) / 2f));
                    for (int k = 0; k < n; k++)
                    {
                        Vector3 p = Vector3.Lerp(a, b, (k + 0.5f) / n);
                        samples++;
                        if (!Physics.Raycast(p + Vector3.up * 200f, Vector3.down, out RaycastHit h, 400f, mask, QueryTriggerInteraction.Ignore)) continue;
                        if (h.collider.gameObject.layer == 3) continue;
                        seen[h.collider] = (seen.TryGetValue(h.collider, out int c) ? c : 0) + 1;
                    }
                }
                Log($"{label}: lot refused as occupied; {seen.Count} object(s) under {samples} probe points along its edges.");
                int shown = 0;
                foreach (var kv in seen.OrderByDescending(x => x.Value))
                {
                    if (shown++ >= 8) break;
                    var col = kv.Key; if (col == null) continue;
                    string lot = ""; try { var lu = col.GetComponentInParent<LotUnit>(); if (lu != null) lot = " lot " + lu.data.lotIndex; } catch { }
                    Transform root = col.transform; while (root.parent != null && root.parent.parent != null) root = root.parent;
                    Log($"  {kv.Value}x {col.GetType().Name} '{col.name}' (root '{root.name}', layer {col.gameObject.layer}{lot}) centre {col.bounds.center:0.0} size {col.bounds.size:0.0}");
                }
            }
            catch (Exception ex) { Log("who blocks: " + ex.Message); }
        }

        // the same, by a further distance in metres (only used after the game refused a lot as occupied)
        static Vector3[] InsetMore(Vector3[] pts, float metres)
        {
            Vector3 c = Vector3.zero;
            foreach (var p in pts) c += p;
            c /= pts.Length;
            return pts.Select(p =>
            {
                Vector3 d = c - p; d.y = 0f;
                float len = d.magnitude;
                return len > 3f ? p + d / len * Mathf.Min(metres * 1.41f, len * 0.4f) : p;
            }).ToArray();
        }

        static Vector3[] Inset(Vector3[] pts)
        {
            Vector3 c = Vector3.zero;
            foreach (var p in pts) c += p;
            c /= pts.Length;
            return pts.Select(p =>
            {
                Vector3 d = c - p; d.y = 0f;
                float len = d.magnitude;
                return len > 3f ? p + d / len * (LotInset * 1.41f) : p;
            }).ToArray();
        }

        // the zoning tool set to the building's category and floors (as CS1 Zoned does it for its lots)
        static void Preset(Info info)
        {
            LotDesigner d = LotTool._.lotDesigner;
            RCI rci = ToRCI(info.cat);
            EstateType estate;
            int floors;
            if (info.cat == "Unique" || IsService(info.cat))
            {
                ServiceType svc = info.cat == "Unique" ? ServiceType.Park : (Enum.TryParse(info.cat, out ServiceType st) ? st : ServiceType.Park);
                var button = new GameObject(svc.ToString());
                try { d.ApplyServicePreset(button); } finally { UnityEngine.Object.Destroy(button); }
                estate = EstateUtils.GetEstatTypeFromServiceType(svc);
                floors = FloorsFor(estate, rci, info.height);
            }
            else
            {
                estate = EstateUtils.GetDefaultEstate(rci);
                floors = FloorsFor(estate, rci, info.height);
                d.ApplyRCIPreset((int)rci);
                d.ApplyDensityPreset(floors <= 3 ? 0 : floors <= 8 ? 1 : 2);
            }
            SetSlider(d.buildingFootprint, d.buildingFootprint.maxValue);
            SetSlider(d.parkingFootprint, d.parkingFootprint != null ? d.parkingFootprint.minValue : 0f);
            d.floorMode = (LotDesigner.FloorMode)2;
            var s = d.maxFloorsX2;
            int bestStep = (int)s.minValue, bestDiff = int.MaxValue;
            for (int step = (int)s.minValue; step <= (int)s.maxValue; step++)
            {
                int diff = Math.Abs(EstateUtils.StepToFloors(estate, step) - floors);
                if (diff < bestDiff) { bestDiff = diff; bestStep = step; }
            }
            d.minFloorsX2.SetValueWithoutNotify(bestStep);
            s.value = bestStep;
            d.SliderValueChanged();
        }

        static void SetSlider(UnityEngine.UI.Slider s, float v)
        {
            if (s == null) return;
            s.value = Mathf.Clamp(v, s.minValue, s.maxValue);
        }

        // A lot the game just created (BuildDefinitive) while we are making one
        public static void LotAdded(LotUnit lu)
        {
            if (lu?.data == null) return;
            int idx = lu.data.lotIndex;
            assigned.Remove(idx);                          // a reused index: whatever was here before is gone
            started.Remove(idx);
            if (creating == null) return;
            assigned[idx] = new TestEntry { lot = idx, item = creating.id, go = creating.go, pos = creating.go != null ? creating.go.transform.position : Vector3.zero, hasPos = creating.go != null };
        }

        // ---- the building and its lot go together: bulldoze one and the other goes too
        static bool removing;

        // the building's prop (found again by its saved position after a load)
        static GameObject PropOf(TestEntry e)
        {
            if (e.go != null) return e.go;
            try
            {
                if (!e.hasPos || DataManager._?.allProps == null) return null;
                foreach (var pe in DataManager._.allProps)
                    if (pe.go != null && pe.data.contentID == e.item && (pe.go.transform.position - e.pos).sqrMagnitude < 1f) { e.go = pe.go; return e.go; }
            }
            catch { }
            return null;
        }

        // the prop was bulldozed (or removed): its lot is demolished
        public static void PropGone(GameObject go)
        {
            if (removing || go == null) return;
            foreach (TestEntry e in assigned.Values.ToList())
            {
                if (PropOf(e) != go) continue;
                LotUnit lu = GetLot(e.lot);
                if (lu == null) { assigned.Remove(e.lot); continue; }
                removing = true;
                try
                {
                    VPIGBuildingManager.DemolishLot(lu);
                    LotManager._.StartCoroutine(LotManager._.DestroyLot(lu));
                    Log($"{e.item}: prop removed, lot {e.lot} demolished with it.");
                }
                catch (Exception ex) { Warn("could not demolish the lot: " + ex.Message); }
                finally { removing = false; }
                return;
            }
        }

        // the lot was bulldozed: its prop goes too
        public static void LotGone(LotUnit lu)
        {
            if (removing || !Ours(lu)) return;
            TestEntry e = EntryOf(lu);
            GameObject go = PropOf(e);
            if (go == null) return;
            removing = true;
            try
            {
                DataManager._.UnregisterProp(go);
                UnityEngine.Object.Destroy(go);
                Log($"{e.item}: lot {e.lot} demolished, its prop removed with it.");
            }
            catch (Exception ex) { Warn("could not remove the prop: " + ex.Message); }
            finally { removing = false; }
        }

        // Our lots don't wait for demand: once approved (vacant) each is built right away, as the game builds service lots.
        static void BuildVacantLots()
        {
            if (Time.unscaledTime < nextBuildCheck) return;
            nextBuildCheck = Time.unscaledTime + 1f;
            foreach (TestEntry e in assigned.Values.ToList())
            {
                LotUnit lu = GetLot(e.lot);
                if (lu == null) continue;
                if (lu.data.state >= LotState.AbandonedPower)
                {
                    lu.data.state = LotState.Built;
                    lu.ClearLotProps(true);
                    TerrainMaskMap._?.WriteLotState(lu);
                    continue;
                }
                if (lu.data.state != LotState.Vacant) { started.Remove(e.lot); continue; }
                if (started.Contains(e.lot) || lu.lostRoadAccess) continue;
                EstateType estate = e.estate >= 0 ? (EstateType)e.estate : lu.estate;
                int floors = e.floors;
                if (floors <= 0)
                {
                    EstateUtils.ZoningFloors(lu.data, estate, out int min, out int max);
                    floors = Mathf.Max(1, max);
                }
                started.Add(e.lot);
                lu.StartCoroutine(lu.ConstructBuilding(estate, (byte)Mathf.Clamp(floors, 1, 255), false));
                Log($"{e.item}: built on lot {e.lot} ({estate}, {floors} floors), without waiting for demand.");
            }
        }

        // Called by the ConstructBuilding patch. false: the lot keeps what it has (no upgrade, no new building).
        public static bool AllowConstruction(LotUnit lu, ref EstateType estate, ref byte floors, bool loadData)
        {
            TestEntry e = EntryOf(lu);
            if (e == null) return true;
            lu.data.houseRise = 0f;                         // flush with the road
            if (loadData) return true;
            LotState st = lu.data.state;
            if (st == LotState.Built || st == LotState.Upgrading) return false;
            if (e.estate < 0) { e.estate = (int)estate; e.floors = floors; }
            else { estate = (EstateType)e.estate; floors = (byte)e.floors; }
            return true;
        }

        public static IEnumerator Empty() { yield break; }
    }

    // ---------------------------------------------------------------- patches

    [HarmonyPatch(typeof(DataManager), "SetLoadStage")]
    static class TReadBeforeLots
    {
        static readonly MethodInfo core = AccessTools.Method(typeof(DataManager), "GetCoreFolder");
        static void Prefix(DataManager __instance, string stage)
        {
            if (stage != "Loading lots") return;
            try { TestLots.BeforeLotsLoad((string)core?.Invoke(__instance, null)); }
            catch (Exception ex) { Debug.LogWarning("CSMzoned: " + ex); }
        }
    }

    [HarmonyPatch(typeof(LotManager), nameof(LotManager.AddLot))]
    static class TLotAdded
    {
        static void Postfix(LotUnit lu) { try { TestLots.LotAdded(lu); } catch (Exception ex) { Debug.LogWarning("CSMzoned: " + ex); } }
    }

    [HarmonyPatch(typeof(LotManager), nameof(LotManager.RemoveProvisionalLot))]
    static class TLotForget
    {
        static void Postfix(LotUnit lu) { try { if (lu?.data != null) TestLots.assigned.Remove(lu.data.lotIndex); } catch { } }
    }

    [HarmonyPatch(typeof(DataManager), nameof(DataManager.UnregisterProp))]
    static class TPropRemoved
    {
        static void Postfix(GameObject go) { try { TestLots.PropGone(go); } catch { } }
    }

    [HarmonyPatch(typeof(LotManager), nameof(LotManager.DestroyLot))]
    static class TLotDestroyed
    {
        static void Prefix(LotUnit lu, bool keepForRedesign) { try { if (!keepForRedesign) TestLots.LotGone(lu); } catch { } }
    }

    [HarmonyPatch(typeof(LotUnit), nameof(LotUnit.ConstructBuilding))]
    static class TFixedBuilding
    {
        static bool Prefix(LotUnit __instance, ref EstateType estateToBuild, ref byte floorsToBuildReal, bool loadData, ref IEnumerator __result)
        {
            try
            {
                if (TestLots.AllowConstruction(__instance, ref estateToBuild, ref floorsToBuildReal, loadData)) return true;
                __result = TestLots.Empty();
                return false;
            }
            catch { return true; }
        }

        // the game's own pauses inside the build (a wait of one second and more) run on game time and stop while the game is paused:
        // on our lots they are skipped, so the lot is finished at once whether the game runs or not
        static void Postfix(LotUnit __instance, ref IEnumerator __result)
        {
            try { if (__result != null && TestLots.Ours(__instance)) __result = TQuickConstruction.NoWaiting(__result); }
            catch { }
        }
    }

    // the building is the prop: the game draws no building of its own, no ground, no fence on these lots
    [HarmonyPatch(typeof(VPIGBuildingManager), "RegisterOrUpdateLot")]
    static class TSkipGameBuilding { static bool Prefix(LotUnit lu) => !TestLots.Ours(lu); }

    [HarmonyPatch(typeof(VPIGGroundManager), nameof(VPIGGroundManager.RegisterLot))]
    static class TNoLotGround { static bool Prefix(LotUnit lot) => !TestLots.Ours(lot); }

    // no ground texture painted under the lot, and the lot does not reshape the terrain (the prop already levelled it)
    [HarmonyPatch(typeof(TerrainMaskMap), nameof(TerrainMaskMap.PaintLotsGround))]
    static class TNoGroundPaint
    {
        static void Prefix(ref IReadOnlyList<LotUnit> lots)
        {
            try { if (lots != null && lots.Any(TestLots.Ours)) lots = lots.Where(l => !TestLots.Ours(l)).ToList(); } catch { }
        }
    }

    // the lot paints a ground decal over its whole area (gravel while vacant or building, then its own pavement): none on our lots,
    // the corners of the lot outside the building stay as they were
    [HarmonyPatch(typeof(TerrainMaskMap), "SetLotState")]
    static class TNoLotDecal { static bool Prefix(LotUnit lot) => !TestLots.Ours(lot); }

    [HarmonyPatch(typeof(LotTool), "TerraformLots")]
    static class TNoTerraform
    {
        static void Prefix(ref List<LotUnit> lots)
        {
            try { if (lots != null && lots.Any(TestLots.Ours)) lots = lots.Where(l => !TestLots.Ours(l)).ToList(); } catch { }
        }
    }

    [HarmonyPatch(typeof(Economy), nameof(Economy.LotTooLargeForPopulation))]
    static class TNotTooLarge
    {
        static void Postfix(LotUnit lu, ref bool __result) { try { if (TestLots.creating != null || TestLots.Ours(lu)) __result = false; } catch { } }
    }

    [HarmonyPatch(typeof(LotProping), nameof(LotProping.GatherPropsOnBuildingBlocks))]
    static class TSkipBlockProps
    {
        // Early Access v2.0: a plain method now (it fills lu.pus), no longer a coroutine
        static bool Prefix(LotUnit lu) => !TestLots.Ours(lu);
    }

    [HarmonyPatch(typeof(LotProping), nameof(LotProping.GatherAndCreateSigns))]
    static class TSkipSigns
    {
        // also a plain method in v2.0; it makes lu.signsParent, so our lot gets the same empty parent and nothing else touches a null
        static bool Prefix(LotUnit lu)
        {
            if (!TestLots.Ours(lu)) return true;
            lu.signsParent = new GameObject("Signs") { layer = 11 };
            lu.signsParent.transform.parent = lu.transform;
            return false;
        }
    }

    [HarmonyPatch(typeof(LotUnit), nameof(LotUnit.DesignParking))]
    static class TNoParkingDesign { static bool Prefix(LotUnit __instance) => !TestLots.Ours(__instance); }

    [HarmonyPatch(typeof(LotUnit), nameof(LotUnit.FitParking))]
    static class TNoParkingFit { static bool Prefix(LotUnit __instance) => !TestLots.Ours(__instance); }

    [HarmonyPatch(typeof(LotUnit), nameof(LotUnit.RequireUndergroundParking))]
    static class TNoGarage { static void Postfix(LotUnit __instance, ref bool __result) { if (TestLots.Ours(__instance)) __result = false; } }

    [HarmonyPatch(typeof(LotUnit), nameof(LotUnit.GarageRequired))]
    static class TNoGarageBlock { static void Postfix(LotUnit __instance, ref bool __result) { if (TestLots.Ours(__instance)) __result = false; } }

    [HarmonyPatch(typeof(LotProping), "PlaceProp")]
    static class TNoLotProps { static bool Prefix(LotUnit lu, Matrix4x4 matrix) => !TestLots.Ours(lu); }

    [HarmonyPatch(typeof(LotProping), nameof(LotProping.CreateGroundProps))]
    static class TNoGroundProps
    {
        static bool Prefix(LotUnit lu, ref IEnumerator __result)
        {
            if (!TestLots.Ours(lu)) return true;
            __result = TestLots.Empty();
            return false;
        }
    }

    // after the parking step the game digs under the (empty) parking and paints its lot ground mask over the WHOLE lot, in
    // terrain cells: those are the light blocks that showed up around the building. Nothing of it on our lots.
    [HarmonyPatch(typeof(LotUnit), "TerraformUnderParkingLot")]
    static class TNoParkingTerraform
    {
        static bool Prefix(LotUnit __instance, ref IEnumerator __result)
        {
            if (!TestLots.Ours(__instance)) return true;
            __result = TestLots.Empty();
            return false;
        }
    }

    // the zoning panels (the lot designer) slide open and shut around the lot made for a placed building: not shown at all
    [HarmonyPatch(typeof(Utils), nameof(Utils.SlidePanelY))]
    static class TQuietPanels
    {
        static bool Prefix(RectTransform panel)
        {
            try
            {
                if (!TestLots.QuietUI || panel == null) return true;
                var tm = ToolManager._;
                return !(panel == tm.urbanPlannerMain || panel == tm.bottomRight);
            }
            catch { return true; }
        }
    }

    [HarmonyPatch(typeof(LotProping), nameof(LotProping.GatherPropsOnParkingGrid))]
    static class TNoParkingProps { static bool Prefix(LotUnit lu) => !TestLots.Ours(lu); }

    [HarmonyPatch(typeof(LotParking), "HouseRise")]
    static class TNoPlinth { static void Postfix(LotUnit lu, ref float __result) { try { if (TestLots.Ours(lu)) __result = 0f; } catch { } } }

    [HarmonyPatch(typeof(LotBuilding), nameof(LotBuilding.BuildLotFence))]
    static class TNoLotFence { static bool Prefix(LotUnit lu) => !TestLots.Ours(lu); }

    [HarmonyPatch(typeof(LotBuilding), nameof(LotBuilding.BuildParkingFence))]
    static class TNoParkingFence { static bool Prefix(LotUnit lu) => !TestLots.Ours(lu); }

    // never abandoned: the lot stays built (no weeds, no empty shell), even with low demand
    [HarmonyPatch(typeof(LotManager), nameof(LotManager.AbandonLot))]
    static class TNeverAbandoned
    {
        static bool Prefix(LotUnit lu, ref IEnumerator __result)
        {
            if (!TestLots.Ours(lu)) return true;
            __result = TestLots.Empty();
            return false;
        }
    }

    [HarmonyPatch(typeof(LotProping), nameof(LotProping.CreateAbandonedFlora))]
    static class TNoAbandonedFlora { static bool Prefix(LotUnit lu) => !TestLots.Ours(lu); }

    // no construction site: the blocks are never shown and no crane is put up
    [HarmonyPatch(typeof(ConstructionBlock), nameof(ConstructionBlock.StartBuild))]
    static class TNoBlockAnimation
    {
        static bool Prefix(ConstructionBlock __instance, LotUnit owner)
        {
            try
            {
                if (!TestLots.Ours(owner)) return true;
                foreach (var r in __instance.GetComponentsInChildren<Renderer>(true)) r.enabled = false;
                __instance.constructionComplete = true;
                return false;
            }
            catch { return true; }
        }
    }

    [HarmonyPatch(typeof(LotBuilding), nameof(LotBuilding.InstantiateBlocks))]
    static class TQuickConstruction
    {
        static void Postfix(LotUnit lu, ref IEnumerator __result)
        {
            try { if (TestLots.Ours(lu) && __result != null) __result = NoWaiting(__result); }
            catch { }
        }

        internal static IEnumerator NoWaiting(IEnumerator inner)
        {
            var clock = System.Diagnostics.Stopwatch.StartNew();
            while (inner.MoveNext())
            {
                object c = inner.Current;
                if (c is WaitForSeconds)
                {
                    if (clock.ElapsedMilliseconds > 6) { yield return null; clock.Restart(); }
                    continue;
                }
                if (c is IEnumerator sub) c = NoWaiting(sub);      // the steps inside have their own waits
                yield return c;
                clock.Restart();
            }
        }
    }

    [HarmonyPatch(typeof(LotBuilding), "InitializeCrane")]
    static class TNoCrane
    {
        static bool Prefix(LotUnit lu, CraneAnimator crane, ref bool __result)
        {
            try
            {
                if (!TestLots.Ours(lu)) return true;
                if (crane != null) UnityEngine.Object.Destroy(crane.gameObject);
                __result = false;
                return false;
            }
            catch { return true; }
        }
    }

    // A lot whose combined mesh can't be built must not stop a whole save from loading: guarded and logged.
    [HarmonyPatch(typeof(LotUnit), "Combine", new Type[] { typeof(CombineInstance[]), typeof(GameObject), typeof(Material), typeof(bool), typeof(bool) })]
    static class TGuardCombine
    {
        static Exception Finalizer(Exception __exception, LotUnit __instance)
        {
            if (__exception == null) return null;
            try
            {
                if (!TestLots.Ours(__instance)) return __exception;   // a game lot: the game's own behaviour
                CS1ZonedMod.Instance?.LogWarning($"Lot {__instance?.data?.lotIndex}: its combined mesh was skipped ({__exception.GetType().Name}: {__exception.Message}).");
            }
            catch { }
            return null;
        }
    }
}
