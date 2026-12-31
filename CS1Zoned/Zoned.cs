using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using UnityEngine;
using UnityEngine.UI;

// CS1 Zoned: the panel. Buildings by category (residential, commercial, office, industrial, unique). Picking one opens the game's
// prop tool with that building selected: it is placed like any prop (snapped to the road, flush with it, with its footprint layer),
// and then becomes a real game building of its category (Lots.cs). The buildings are not listed in the game's prop menu.
namespace CS1Zoned
{
    public enum Cat { Residential, Commercial, Office, Industrial, Unique, Elementary, HighSchool, University, Hospital, Police, Fire, Prison, Landfill, Recycling, Gas, Depot, Pump, Services, Prop, Unsorted }   // Unique: a landmark (a park lot: no residents or jobs); Prop: a loose prop (no lot)

    public class Building
    {
        public string id, label;
        public Cat cat = Cat.Unsorted;
        public float width, depth, height;     // metres
        public string[] findItTags;            // the Find It 2 tags the converter found for it
        public Sprite icon;
        public int propIndex;
        public bool foreign;                   // a prop of another mod (listed in the Workshop tab)
    }

    public partial class CS1ZonedMod
    {
        public readonly List<Building> buildings = new List<Building>();
        Sprite toolIcon;
        Panel panel;
        float nextHide;

        public SGModKey panelKey;
        public void TogglePanel() { if (panel != null) panel.Toggle(); }

        void PanelSetup()
        {
            // a key that opens the panel too (Settings > Input can change it), in case the button is hard to find
            try { panelKey = SGModAPI.RegisterKey(this, "panel", "CSMzoned panel", KeyCode.F8); } catch (Exception ex) { LogWarning("Panel key: " + ex.Message); }
            var go = new GameObject("CSMzoned panel");
            panel = go.AddComponent<Panel>();
            if (toolIcon == null)
            {
                string p = Path.Combine(Folder, "icon.png");
                if (File.Exists(p)) toolIcon = SGModAPI.LoadSprite(p);
            }
            // the Zoning bar > mods button (Early Access v2.0: the old strip above the bottom bar is gone)
            try { SGModAPI.AddMenuButton(SGToolMenu.Zoning, toolIcon, "CSMzoned", () => panel.Toggle()); }
            catch (Exception ex)
            {
                LogWarning("Zoning menu button failed (" + ex.Message + "): using the general mods panel.");
                SGModAPI.AddToolButton(toolIcon, "CSMzoned", () => panel.Toggle());
            }
        }


        // ------------------------------------------------------------------ props of other mods (Workshop items) turned into zoned buildings
        // Nothing of the other mod is touched: for a prop the player zones, a small _zoned.txt (category, size, bounds) and a picture are kept
        // under the settings folder. The engine then treats the prop like one of its own buildings, without changing how it looks.
        string ForeignRoot => Path.Combine(SettingsFolder, "Workshop");
        public readonly List<Building> foreigns = new List<Building>();
        readonly Dictionary<string, Sprite> modPics = new Dictionary<string, Sprite>();

        public bool IsForeignId(string id)
        {
            string t = TexDirOf(id);
            return t != null && string.Equals(Path.GetFullPath(Path.GetDirectoryName(Path.GetFullPath(t))), Path.GetFullPath(ForeignRoot), StringComparison.OrdinalIgnoreCase);
        }

        string ModFolderOf(string modId)
        {
            foreach (var m in SGModManager.Mods)
                if (m?.manifest != null && m.manifest.id == modId) return m.folder;
            return null;
        }

        public void RefreshForeign()
        {
            foreigns.Clear();
            var defs = PropsLibrary._?.playerProps;
            if (defs == null) return;
            for (int i = 0; i < defs.Count; i++)
            {
                string id;
                try { id = SGModManager.GetPropID(i); } catch { continue; }
                int k = id == null ? -1 : id.IndexOf('/');
                if (k <= 0 || defs[i]?.prefab == null) continue;
                string modId = id.Substring(0, k), item = id.Substring(k + 1);
                if (item.Length == 0 || item.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || modId.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0) continue;
                if (Mine(id) && !IsForeignId(id)) continue;            // one of our converted buildings
                var b = new Building { id = id, label = item, propIndex = i, foreign = true };
                if (Mine(id)) { TestLots.Info info = TestLots.ReadAny(id); if (info != null) { if (!Enum.TryParse(info.cat, out b.cat)) b.cat = Cat.Unsorted; b.width = info.width; b.depth = info.depth; b.height = info.height; } }
                if (!modPics.TryGetValue(modId, out Sprite pic))
                {
                    pic = null;
                    try { string mf = ModFolderOf(modId); string pp = mf == null ? null : Path.Combine(mf, "preview.png"); if (pp != null && File.Exists(pp)) pic = SGModAPI.LoadSprite(pp); } catch { }
                    modPics[modId] = pic;
                }
                b.icon = pic;
                foreigns.Add(b);
            }
            foreigns.Sort((a, c) => string.Compare(a.label, c.label, StringComparison.OrdinalIgnoreCase));
        }

        // the prefab's size: every mesh in it, in the prefab's own space
        static bool PrefabBounds(GameObject prefab, out Bounds b)
        {
            b = default; bool first = true;
            Matrix4x4 inv = prefab.transform.worldToLocalMatrix;
            foreach (var mf in prefab.GetComponentsInChildren<MeshFilter>(true))
            {
                Mesh mesh = mf.sharedMesh;
                if (mesh == null) continue;
                Matrix4x4 m = inv * mf.transform.localToWorldMatrix;
                Bounds mb = mesh.bounds;
                for (int c = 0; c < 8; c++)
                {
                    Vector3 p = m.MultiplyPoint3x4(mb.center + Vector3.Scale(mb.extents, new Vector3((c & 1) == 0 ? -1f : 1f, (c & 2) == 0 ? -1f : 1f, (c & 4) == 0 ? -1f : 1f)));
                    if (first) { b = new Bounds(p, Vector3.zero); first = false; } else b.Encapsulate(p);
                }
            }
            return !first;
        }

        public bool ForeignBounds(string id, out Bounds b)
        {
            b = default;
            try
            {
                string path = FileOf(id, "_zoned.txt");
                if (!File.Exists(path)) return false;
                foreach (string line in File.ReadAllLines(path))
                {
                    string[] c = line.Split('\t');
                    if (c.Length < 2 || c[0].Trim() != "bounds") continue;
                    string[] v = c[1].Trim().Split(' ');
                    if (v.Length < 6) return false;
                    var ci = System.Globalization.CultureInfo.InvariantCulture;
                    Vector3 mn = new Vector3(float.Parse(v[0], ci), float.Parse(v[1], ci), float.Parse(v[2], ci));
                    Vector3 mx = new Vector3(float.Parse(v[3], ci), float.Parse(v[4], ci), float.Parse(v[5], ci));
                    b = new Bounds((mn + mx) * 0.5f, mx - mn);
                    return true;
                }
            }
            catch { }
            return false;
        }

        // the player chose a category for a prop of another mod
        public bool RegisterForeign(Building f, Cat cat)
        {
            try
            {
                var defs = PropsLibrary._?.playerProps;
                int k = f.id.IndexOf('/');
                if (defs == null || k <= 0 || f.propIndex < 0 || f.propIndex >= defs.Count || defs[f.propIndex]?.prefab == null) return false;
                string modId = f.id.Substring(0, k), item = f.id.Substring(k + 1);
                if (!PrefabBounds(defs[f.propIndex].prefab, out Bounds b)) { SGModAPI.Notify(f.label + ": its size could not be read.", 4f); return false; }
                string dir = Path.Combine(ForeignRoot, modId);
                Directory.CreateDirectory(dir);
                var ci = System.Globalization.CultureInfo.InvariantCulture;
                string F(float x) => x.ToString("0.###", ci);
                File.WriteAllLines(Path.Combine(dir, item + "_zoned.txt"), new[]
                {
                    "category\t" + cat,
                    "label\t" + f.label,
                    "width\t" + F(b.size.x), "depth\t" + F(b.size.z), "height\t" + F(b.max.y),
                    "bounds\t" + F(b.min.x) + " " + F(b.min.y) + " " + F(b.min.z) + " " + F(b.max.x) + " " + F(b.max.y) + " " + F(b.max.z),
                    "source\tworkshop prop"
                });
                try { string mf = ModFolderOf(modId); string pp = mf == null ? null : Path.Combine(mf, "preview.png"); if (pp != null && File.Exists(pp)) File.Copy(pp, Path.Combine(dir, item + "_icon.png"), true); } catch { }
                try { var ov = ReadOverrides(); if (ov.Remove(f.id)) File.WriteAllLines(OverridesPath, ov.Select(kv => kv.Key + "\t" + kv.Value)); } catch { }
                texDirs.Remove(f.id);
                hideCount = -1;
                Log($"Workshop prop {f.id}: zoned as {cat}, {b.size.x:0.#} x {b.size.z:0.#} m, {b.max.y:0.#} m high.");
                return true;
            }
            catch (Exception ex) { LogWarning("Could not zone " + f.label + ": " + ex.Message); return false; }
        }

        // the prop goes back to being a plain prop of its own mod: only the files kept here go
        public void UnregisterForeign(string id)
        {
            try
            {
                if (!IsForeignId(id)) return;
                string dir = TexDirOf(id), name = BaseName(id);
                foreach (string f in Directory.GetFiles(dir, name + "_*"))
                {
                    string fn = Path.GetFileName(f);
                    if (fn == name + "_zoned.txt" || fn == name + "_icon.png" || fn == name + "_cutlot.txt") File.Delete(f);
                }
                texDirs.Remove(id);
                hideCount = -1;
            }
            catch (Exception ex) { LogWarning("Could not unzone " + id + ": " + ex.Message); }
        }

        // The buildings of every active mod that has a <item>_zoned.txt, from the game's own prop list (so the prop index is exact)
        public void RefreshBuildings()
        {
            buildings.Clear();
            var defs = PropsLibrary._?.playerProps;
            if (defs == null) return;
            for (int i = 0; i < defs.Count; i++)
            {
                string id;
                try { id = SGModManager.GetPropID(i); } catch { continue; }
                if (!Mine(id)) continue;
                TestLots.Info info = TestLots.ReadAny(id);
                if (info == null) continue;
                var b = new Building { id = id, label = info.label, width = info.width, depth = info.depth, height = info.height, propIndex = i, findItTags = info.tags };
                if (!Enum.TryParse(info.cat, out b.cat)) b.cat = Cat.Unsorted;
                string icon = FileOf(id, "_icon.png");
                if (File.Exists(icon)) { try { b.icon = SGModAPI.LoadSprite(icon); } catch { } }
                buildings.Add(b);
            }
            buildings.Sort((a, c) => string.Compare(a.label, c.label, StringComparison.OrdinalIgnoreCase));
            ImportFindItTags();
            PruneTags();
        }

        // a tag holds only buildings that exist: the ids of deleted buildings (or of a mod that is gone) leave the tags by themselves
        void PruneTags()
        {
            try
            {
                if (buildings.Count == 0) return;            // nothing loaded (yet): never empty the tags on that
                LoadTags();
                var here = new HashSet<string>(buildings.Select(x => x.id));
                bool changed = false;
                foreach (var set in tags.Values) if (set.RemoveWhere(id => !here.Contains(id)) > 0) changed = true;
                if (changed) SaveTags();
            }
            catch (Exception ex) { LogWarning("Could not clean the tags: " + ex.Message); }
        }

        // The tags the converter took from Find It 2 become this panel's tags, once per building: a tag the player later deletes or
        // removes a building from does not come back.
        string ImportedPath => Path.Combine(SettingsFolder, "tags_imported.txt");
        void ImportFindItTags()
        {
            try
            {
                LoadTags();
                var done = new HashSet<string>(File.Exists(ImportedPath) ? File.ReadAllLines(ImportedPath) : new string[0]);
                int made = 0, n = 0;
                foreach (var b in buildings)
                {
                    if (b.findItTags == null || b.findItTags.Length == 0 || done.Contains(b.id)) continue;
                    foreach (string t in b.findItTags) { if (!tags.TryGetValue(t, out var set)) { set = new HashSet<string>(); tags[t] = set; made++; } set.Add(b.id); }
                    done.Add(b.id); n++;
                }
                if (n == 0) return;
                SaveTags();
                File.WriteAllLines(ImportedPath, done.ToArray());
                Log($"Find It tags: {n} buildings tagged, {made} new tags.");
            }
            catch (Exception ex) { LogWarning("Could not import the Find It tags: " + ex.Message); }
        }

        // ---- tags: the player's own groups of buildings (like Find It's tags), kept in the settings folder
        public readonly SortedDictionary<string, HashSet<string>> tags = new SortedDictionary<string, HashSet<string>>(StringComparer.OrdinalIgnoreCase);
        bool tagsLoaded;
        string TagsPath => Path.Combine(SettingsFolder, "tags.txt");

        public void LoadTags()
        {
            if (tagsLoaded) return;
            tagsLoaded = true;
            tags.Clear();
            try
            {
                if (File.Exists(TagsPath))
                    foreach (string line in File.ReadAllLines(TagsPath))
                    {
                        string[] c = line.Split('\t');
                        if (c.Length == 0 || c[0].Trim() == "") continue;
                        var set = new HashSet<string>();
                        for (int i = 1; i < c.Length; i++) if (c[i] != "") set.Add(c[i]);
                        tags[c[0].Trim()] = set;
                    }
            }
            catch (Exception ex) { LogWarning("Could not read the tags: " + ex.Message); }
        }

        void SaveTags()
        {
            try
            {
                Directory.CreateDirectory(SettingsFolder);
                File.WriteAllLines(TagsPath, tags.Select(kv => kv.Key + (kv.Value.Count > 0 ? "\t" + string.Join("\t", kv.Value) : "")));
            }
            catch (Exception ex) { LogWarning("Could not save the tags: " + ex.Message); }
        }

        // the buildings that are really in the game now: a tag file can still hold the ids of buildings that were deleted or whose mod is gone
        public int TagCount(string tag)
        {
            if (!tags.TryGetValue(tag, out var set)) return 0;
            var here = new HashSet<string>(buildings.Select(x => x.id));
            return set.Count(id => here.Contains(id));
        }
        public void AddTag(string name) { if (!tags.ContainsKey(name)) { tags[name] = new HashSet<string>(); SaveTags(); } }
        public void DeleteTag(string name) { if (tags.Remove(name)) SaveTags(); }
        public void RenameTag(string from, string to)
        {
            if (!tags.TryGetValue(from, out var set) || string.Equals(from, to, StringComparison.Ordinal)) return;
            tags.Remove(from);
            if (tags.TryGetValue(to, out var other)) other.UnionWith(set); else tags[to] = set;      // an existing name: the two are merged
            SaveTags();
        }
        public int TagAdd(string tag, IEnumerable<string> ids)
        {
            if (!tags.TryGetValue(tag, out var set)) { set = new HashSet<string>(); tags[tag] = set; }
            int n = 0; foreach (string id in ids) if (set.Add(id)) n++;
            SaveTags(); return n;
        }
        public int TagRemove(string tag, IEnumerable<string> ids)
        {
            if (!tags.TryGetValue(tag, out var set)) return 0;
            int n = 0; foreach (string id in ids) if (set.Remove(id)) n++;
            SaveTags(); return n;
        }
        public IEnumerable<string> TagsOf(string id) => tags.Where(kv => kv.Value.Contains(id)).Select(kv => kv.Key);

        // ---- categories the player changed in the panel: kept in the settings folder (the mod folder is read-only from the Workshop)
        string OverridesPath => Path.Combine(SettingsFolder, "categories.txt");

        Dictionary<string, string> ReadOverrides()
        {
            var d = new Dictionary<string, string>();
            try
            {
                if (File.Exists(OverridesPath))
                    foreach (string line in File.ReadAllLines(OverridesPath))
                    {
                        string[] c = line.Split('\t');
                        if (c.Length == 2) d[c[0]] = c[1];
                    }
            }
            catch { }
            return d;
        }

        // Deletes the converted buildings' files from their mod folder (the package, the CS1Textures files, the Source copy) and forgets them
        // here. The game keeps what it already loaded until it is restarted; a building placed in a city shows as a missing prop afterwards.
        public int DeleteBuildings(IEnumerable<Building> list)
        {
            int n = 0;
            var gone = new HashSet<string>();
            foreach (Building b in list.ToList())
            {
                try
                {
                    if (IsForeignId(b.id)) { UnregisterForeign(b.id); gone.Add(b.id); n++; continue; }      // a prop of another mod: only our small files go
                    string tex = TexDirOf(b.id);
                    string name = BaseName(b.id);
                    if (tex == null || string.IsNullOrEmpty(name) || name.IndexOfAny(new[] { '/', '\\', ':' }) >= 0 || name.Contains("..")) continue;
                    string root = Directory.GetParent(tex).FullName;
                    string pkg = Path.Combine(root, name + ".csmpkg");
                    if (File.Exists(pkg)) File.Delete(pkg);
                    // another building whose name starts with this one's ("Foo" and "Foo_V2") must keep its files: then only the known suffixes go
                    bool shared = Directory.GetFiles(tex, "*_zoned.txt").Select(f => Path.GetFileName(f)).Any(f => f != name + "_zoned.txt" && f.StartsWith(name + "_", StringComparison.Ordinal));
                    var strict = new Regex("^" + Regex.Escape(name) + @"_(ground\.txt|icon\.png|parts\.txt|zoned\.txt|p\d+\.fbx|model\.fbx|t[0-9a-f]{8}_[a-z]+\.png)$");
                    foreach (string f in Directory.GetFiles(tex))
                    {
                        string fn = Path.GetFileName(f);
                        if (shared ? strict.IsMatch(fn) : fn.StartsWith(name + "_", StringComparison.Ordinal)) File.Delete(f);
                    }
                    string src = Path.Combine(root, "Source");
                    if (Directory.Exists(src))
                    {
                        string sj = Path.Combine(src, name + ".json"); if (File.Exists(sj)) File.Delete(sj);
                        string sd = Path.Combine(src, name); if (Directory.Exists(sd)) Directory.Delete(sd, true);
                    }
                    gone.Add(b.id); n++;
                }
                catch (Exception ex) { LogWarning("Could not delete " + b.label + ": " + ex.Message); }
            }
            if (gone.Count > 0)
            {
                buildings.RemoveAll(x => gone.Contains(x.id));
                try
                {
                    foreach (var kv in tags) foreach (string id in gone) kv.Value.Remove(id);
                    SaveTags();
                    var ov = ReadOverrides(); int before = ov.Count;
                    foreach (string id in gone) ov.Remove(id);
                    if (ov.Count != before) File.WriteAllLines(OverridesPath, ov.Select(kv => kv.Key + "\t" + kv.Value));
                    if (File.Exists(ImportedPath)) File.WriteAllLines(ImportedPath, File.ReadAllLines(ImportedPath).Where(l => !gone.Contains(l)));
                }
                catch (Exception ex) { LogWarning("Could not tidy the tags after deleting: " + ex.Message); }
            }
            return n;
        }

        public string CategoryOverride(string id)
        {
            return ReadOverrides().TryGetValue(id, out string c) && Enum.TryParse(c, out Cat cat) && cat != Cat.Unsorted ? c : null;
        }

        public void SetCategory(Building b, Cat cat)
        {
            b.cat = cat;
            var d = ReadOverrides();
            d[b.id] = cat.ToString();
            try
            {
                Directory.CreateDirectory(SettingsFolder);
                File.WriteAllLines(OverridesPath, d.Select(kv => kv.Key + "\t" + kv.Value));
            }
            catch (Exception ex) { LogWarning("Could not save the category: " + ex.Message); }
        }

        // ---- placing: the game's prop tool with this building selected
        public void StartPlacing(Building b)
        {
            if (b.cat == Cat.Unsorted) { SGModAPI.Notify(b.label + ": choose its category first (buttons under the list).", 4f); return; }
            try
            {
                RefreshBuildings();
                Building fresh = buildings.FirstOrDefault(x => x.id == b.id);
                if (fresh == null) { SGModAPI.Notify(b.label + ": its building files are missing.", 4f); return; }
                if (TestLots.Working && (pendingPick == null || Time.unscaledTime - pickedAt < 12f))
                {
                    if (pendingPick == null) pickedAt = Time.unscaledTime;
                    pendingPick = fresh.id; SGModAPI.Notify(fresh.label + ": the last building is being set up, placing starts in a moment.", 3f); return;
                }
                pendingPick = null; releaseAt = 0f;
                BeginProp(fresh);
                verifyId = fresh.id; verifyAt = Time.unscaledTime + 0.4f;
                SGModAPI.Notify(fresh.cat == Cat.Prop ? $"{fresh.label}: click to place it as many times as you like (PageUp / PageDown: height, Shift = faster, End = ground); Esc or right click stops." : $"{fresh.label}: click to place it ({fresh.cat}). It snaps to the road and to the neighbouring building; hold Alt to place it freely.", 5f);
            }
            catch (Exception ex) { LogWarning("Could not start placing: " + ex); SGModAPI.Notify("Could not start placing (see the mod console).", 4f); }
        }

        float pickedAt = -100f, verifyAt, releaseAt; string verifyId;

        // one click places one building: the prop tool is let go right after it, so nothing stays on the mouse and Esc is not needed
        public void ReleaseSoon() { releaseAt = Time.unscaledTime + 0.3f; }
        public void ReleaseNow()
        {
            releaseAt = 0f;
            force = false; curHeight = 0f;
            try { var pt = ToolManager._?.propTool; if (pt != null && pt.enabled) { pt.enabled = false; Log("Placing done: the prop tool is released."); } }
            catch (Exception ex) { LogWarning("Releasing the prop tool: " + ex.Message); }
        }

        // straight into the prop tool with this building selected: the game's prop menu is not opened at all
        void BeginProp(Building fresh)
        {
            force = false; lift = 0f; curHeight = 0f;
            try { if (SGModManager.GetPropID(fresh.propIndex) is string startId) TestLots.StartRectangle(startId); } catch { }      // a new placement always starts as a rectangle (Ctrl+L while placing changes it)
            ToolManager tm = ToolManager._;
            tm.CloseTools();
            Select(tm, fresh);
            if (!tm.propTool.isActiveAndEnabled)
            {
                // closing the tools also switches off the panel the prop tool sits under (the Recreation group, out of sight): switch it back on, the game's prop menu stays closed
                var woke = new List<string>();
                for (Transform t = tm.propTool.transform; t != null; t = t.parent)
                    if (!t.gameObject.activeSelf) { woke.Add(t.name); t.gameObject.SetActive(true); }
                tm.propTool.enabled = true;
                Log("Placing " + fresh.label + ": switched on " + string.Join(" < ", woke.ToArray()) + "; propsBox is " + (tm.propsBox.IsChildOf(tm.propTool.transform) ? "above" : tm.propTool.transform.IsChildOf(tm.propsBox) ? "above the prop tool" : "elsewhere") + ".");
            }
            Log($"Placing {fresh.label}: prop tool selected index {fresh.propIndex}, running {tm.propTool.isActiveAndEnabled}.");
        }

        void Select(ToolManager tm, Building fresh)
        {
            try { tm.propTool.SelectNewPropType(fresh.propIndex); }
            catch (Exception ex) { LogWarning("Placing " + fresh.label + ": could not select it in the prop tool: " + ex.Message); }
            tm.propTool.enabled = true;
        }

        bool menuHidden; Vector3 menuScale = Vector3.one;
        void HideMenu(ToolManager tm, bool hide)
        {
            try
            {
                Transform t = tm.propsBox;
                if (hide) { if (!menuHidden) menuScale = t.localScale; t.localScale = Vector3.zero; }
                else t.localScale = menuScale == Vector3.zero ? Vector3.one : menuScale;
                menuHidden = hide;
            }
            catch (Exception ex) { LogWarning("Prop menu: " + ex.Message); }
        }

        // a pick made while the last building's lot was still being made (that step uses the game's tools): started as soon as it is done
        string pendingPick;
        public void ResumePending()
        {
            if (releaseAt > 0f && Time.unscaledTime >= releaseAt) ReleaseNow();
            if (verifyId != null && Time.unscaledTime >= verifyAt)
            {
                var v = buildings.FirstOrDefault(x => x.id == verifyId);
                verifyId = null;
                try
                {
                    if (v != null && !ToolManager._.propTool.isActiveAndEnabled) { Log("Placing " + v.label + ": the prop tool was switched off again, starting it once more."); BeginProp(v); }
                }
                catch (Exception ex) { LogWarning("Placing check: " + ex.Message); }
            }
            if (menuHidden && Time.unscaledTime >= verifyAt && !ToolManager._.propTool.isActiveAndEnabled) HideMenu(ToolManager._, false);
            if (pendingPick == null || (TestLots.Working && Time.unscaledTime - pickedAt < 12f)) return;
            var b = buildings.FirstOrDefault(x => x.id == pendingPick);
            pendingPick = null;
            if (b != null) StartPlacing(b);
        }

        // our buildings have no button in the game's prop menu: the panel is where they are picked
        HashSet<string> hideOurs; int hideCount = -1, hideChildren = -1; float hideForce;
        public void HidePropButtons()
        {
            if (Time.unscaledTime < nextHide) return;
            nextHide = Time.unscaledTime + 2f;
            var root = ToolManager._?.propsParent;
            var defs = PropsLibrary._?.playerProps;
            if (root == null || defs == null) return;
            // the list of our props is worked out once per change of the prop count (it read a file per prop, every 2 s: a hitch)
            if (hideOurs == null || hideCount != defs.Count)
            {
                hideCount = defs.Count;
                hideOurs = new HashSet<string>();
                for (int i = 0; i < defs.Count; i++)
                {
                    string id;
                    try { id = SGModManager.GetPropID(i); } catch { continue; }
                    if (Mine(id) && TestLots.ReadAny(id) != null) hideOurs.Add("prop_" + i);
                }
            }
            if (hideOurs.Count == 0) return;
            if (root.transform.childCount == hideChildren && Time.unscaledTime < hideForce) return;
            hideChildren = root.transform.childCount; hideForce = Time.unscaledTime + 10f;
            foreach (Transform t in root.GetComponentsInChildren<Transform>(true))
                if (t != null && t.gameObject.activeSelf && hideOurs.Contains(t.name)) t.gameObject.SetActive(false);
        }
    }

    // a right click on a building's tile copies its name (and its id) to the clipboard
    public class CopyName : MonoBehaviour, UnityEngine.EventSystems.IPointerClickHandler
    {
        public string text;
        public void OnPointerClick(UnityEngine.EventSystems.PointerEventData e)
        {
            if (e.button != UnityEngine.EventSystems.PointerEventData.InputButton.Right) return;
            try { GUIUtility.systemCopyBuffer = text; SGModAPI.Notify("Copied: " + text, 3f); }
            catch (Exception ex) { SGModAPI.Notify("Could not copy: " + ex.Message, 4f); }
        }
    }

    // ---------------------------------------------------------------- the panel: buildings by category, search and tags
    public class Panel : MonoBehaviour
    {
        GameObject window;
        RectTransform content, list;
        Cat? tab = null;                         // null: every category
        bool wsMode;                             // the Workshop tab: props of other mods
        Button wsTab;
        Building selected;
        TMPro.TextMeshProUGUI selectedLabel;
        TMPro.TMP_InputField searchBox, nameBox;
        TMPro.TMP_Dropdown filterDd, targetDd;
        Button allTab;
        readonly List<KeyValuePair<Cat, Button>> tabButtons = new List<KeyValuePair<Cat, Button>>();
        string search = "";
        bool sortMode;                           // a click on a building puts it in / takes it out of the chosen tag, instead of placing it
        Button sortButton, deleteButton;
        GameObject tagWindow;                    // the small menu of one building's tags
        readonly Dictionary<string, Button> dots = new Dictionary<string, Button>();
        string deleteTag; float deleteUntil;       // Delete asks twice: the second press, within a few seconds, deletes
        RectTransform manageRow, listBox;       // the tag tools drop down under the search row; the list moves down for them
        readonly Dictionary<string, TMPro.TextMeshProUGUI> tileLabels = new Dictionary<string, TMPro.TextMeshProUGUI>();
        string filterTag;                        // null: any building; "" : untagged; else the tag
        string targetTag;                        // the tag the Add / Remove buttons work on
        float searchAt;
        List<string> filterTags = new List<string>(), targetTags = new List<string>();
        const float W = 1720f, H = 940f, Tile = 150f;
        const float Wc = W - 70f;                // the room inside the window beside its frame
        const float Hc = H - 150f;               // the room inside the window below its title
        const int MaxShown = 400;

        // a soft, quiet look for the panel's buttons: rounded, a faint wash instead of the game's raised pill, one soft accent when selected
        static Sprite roundSprite;
        static Sprite RoundSprite()
        {
            if (roundSprite != null) return roundSprite;
            const int N = 128; const float R = 32f;
            var tex = new Texture2D(N, N, TextureFormat.RGBA32, false) { filterMode = FilterMode.Bilinear, wrapMode = TextureWrapMode.Clamp };
            for (int y = 0; y < N; y++)
                for (int x = 0; x < N; x++)
                {
                    float cx = Mathf.Clamp(x + 0.5f, R, N - R), cy = Mathf.Clamp(y + 0.5f, R, N - R);
                    float d = Mathf.Sqrt((x + 0.5f - cx) * (x + 0.5f - cx) + (y + 0.5f - cy) * (y + 0.5f - cy));
                    tex.SetPixel(x, y, new Color(1f, 1f, 1f, Mathf.Clamp01(R - d + 0.5f)));
                }
            tex.Apply();
            roundSprite = Sprite.Create(tex, new Rect(0, 0, N, N), new Vector2(0.5f, 0.5f), 100f, 0, SpriteMeshType.FullRect, new Vector4(R, R, R, R));
            return roundSprite;
        }

        static readonly Color Accent = new Color(0.42f, 0.58f, 0.85f, 1f);

        // buttons: rounded, a faint wash with a hairline edge, mixed-case text; the selected one takes the accent
        static void Style(Button b, bool selected)
        {
            if (b == null) return;
            try
            {
                var img = b.targetGraphic as Image;
                if (img != null)
                {
                    img.sprite = RoundSprite(); img.type = Image.Type.Sliced;
                    img.color = selected ? new Color(Accent.r, Accent.g, Accent.b, 0.75f) : new Color(1f, 1f, 1f, 0.06f);
                }
                var ol = b.GetComponent<Outline>() ?? b.gameObject.AddComponent<Outline>();
                ol.effectColor = new Color(1f, 1f, 1f, selected ? 0f : 0.16f); ol.effectDistance = new Vector2(1.5f, 1.5f);
                var cb = b.colors;
                cb.normalColor = Color.white; cb.selectedColor = Color.white;
                cb.highlightedColor = new Color(1.5f, 1.5f, 1.5f, 1f); cb.pressedColor = new Color(1.9f, 1.9f, 1.9f, 1f);
                b.colors = cb;
                var t = b.GetComponentInChildren<TMPro.TextMeshProUGUI>(true);
                if (t != null) { t.fontStyle = TMPro.FontStyles.Normal; t.color = selected ? Color.white : new Color(1f, 1f, 1f, 0.85f); }
            }
            catch { }
        }

        // tabs: no box, plain text, a thin accent line under the one that is chosen
        static void StyleTab(Button b, bool selected)
        {
            if (b == null) return;
            try
            {
                var img = b.targetGraphic as Image;
                if (img != null) { img.sprite = null; img.type = Image.Type.Simple; img.color = new Color(1f, 1f, 1f, selected ? 0.05f : 0f); }
                var ol = b.GetComponent<Outline>();
                if (ol != null) ol.effectColor = new Color(0f, 0f, 0f, 0f);
                var cb = b.colors;
                cb.normalColor = Color.white; cb.selectedColor = Color.white;
                cb.highlightedColor = new Color(1.8f, 1.8f, 1.8f, 1f); cb.pressedColor = new Color(2f, 2f, 2f, 1f);
                b.colors = cb;
                var t = b.GetComponentInChildren<TMPro.TextMeshProUGUI>(true);
                if (t != null) { t.fontStyle = TMPro.FontStyles.Normal; t.fontSize = 28f; t.enableWordWrapping = false; t.overflowMode = TMPro.TextOverflowModes.Overflow; t.color = selected ? Color.white : new Color(1f, 1f, 1f, 0.7f); }
                var u = b.transform.Find("Underline");
                if (u == null)
                {
                    var g = new GameObject("Underline", typeof(RectTransform), typeof(Image));
                    g.transform.SetParent(b.transform, false);
                    var r = (RectTransform)g.transform;
                    r.anchorMin = new Vector2(0.08f, 0f); r.anchorMax = new Vector2(0.92f, 0f); r.pivot = new Vector2(0.5f, 0f);
                    r.sizeDelta = new Vector2(0f, 4f); r.anchoredPosition = Vector2.zero;
                    var gi = g.GetComponent<Image>(); gi.color = Accent; gi.raycastTarget = false;
                    u = g.transform;
                }
                u.gameObject.SetActive(selected);
            }
            catch { }
        }

        // the window: one calm rounded slate panel, without the game's ornament rings
        static void StyleWindow(RectTransform w)
        {
            try
            {
                var rootImg = w.GetComponent<Image>();
                if (rootImg != null) { rootImg.sprite = RoundSprite(); rootImg.type = Image.Type.Sliced; rootImg.color = new Color(0.13f, 0.19f, 0.22f, 0.97f); }
                foreach (var im in w.GetComponentsInChildren<Image>(true))
                {
                    if (im == rootImg) continue;
                    bool ours = false;
                    for (Transform t = im.transform; t != null && t != w; t = t.parent)
                        if (t.name == "Title" || t.name == "Content") { ours = true; break; }
                    if (!ours) im.gameObject.SetActive(false);
                }
            }
            catch { }
        }

        void StyleTabs()
        {
            StyleTab(allTab, tab == null && !wsMode);
            foreach (var kv in tabButtons) StyleTab(kv.Value, !wsMode && tab != null && kv.Key == tab.Value);
            StyleTab(wsTab, wsMode);
            if (svcLine != null) svcLine.SetActive(!wsMode && tab == Cat.Services);
        }

        public void Toggle()
        {
            if (window != null) { Close(); return; }
            var mod = CS1ZonedMod.Instance;
            mod.RefreshBuildings();
            mod.RefreshForeign();
            mod.LoadTags();
            var ui = SGModUIResources._;
            RectTransform w = ui.CreateWindow("CSMzoned", W, H, out content, () => { window = null; });
            window = w.gameObject;
            winRect = w;
            StyleWindow(w);
            if (haveWinPos) { try { w.anchoredPosition = winPos; } catch { } }       // the window opens where the player left it
            tabButtons.Clear();
            picked.Clear(); multiMode = false;
            // row 1: the game category of the building (what it becomes: residential, commercial ...)
            bool anyUnsorted = mod.buildings.Any(x => x.cat == Cat.Unsorted);       // the Unsorted tab shows only while a building waits for a category
            Cat[] cats = anyUnsorted ? new[] { Cat.Residential, Cat.Commercial, Cat.Office, Cat.Industrial, Cat.Unique, Cat.Services, Cat.Prop, Cat.Unsorted }
                                     : new[] { Cat.Residential, Cat.Commercial, Cat.Office, Cat.Industrial, Cat.Unique, Cat.Services, Cat.Prop };
            if (!anyUnsorted && tab == Cat.Unsorted) tab = null;   // Services: the game's service buildings (schools, hospital, police...)
            // each tab gets room for its own word (longer words, wider tab) so no label is cut short
            var tabNames = new List<string> { "ALL" }; tabNames.AddRange(cats.Select(x => x.ToString())); tabNames.Add("Workshop");
            float totalW = 0f; foreach (var s in tabNames) totalW += Mathf.Max(5, s.Length) + 3f + (s == "Services" ? SvcExtra : 0f);
            float unitW = (Wc - 40f) / totalW;
            float[] tx = new float[tabNames.Count], twd = new float[tabNames.Count]; float accX = 20f;
            for (int q = 0; q < tabNames.Count; q++) { twd[q] = (Mathf.Max(5, tabNames[q].Length) + 3f + (tabNames[q] == "Services" ? SvcExtra : 0f)) * unitW; tx[q] = accX; accX += twd[q]; }
            allTab = ui.CreateButton(content, "ALL", tx[0], 10f, twd[0] - 6f, 64f, () => { tab = null; wsMode = false; ResetSvc(); CloseCat(); Fill(); });
            for (int i = 0; i < cats.Length; i++)
            {
                Cat c = cats[i];
                if (c == Cat.Services)
                {
                    // Services is a normal tab (shows every service building); a subtle drop-down beside it narrows it to one service type
                    float ddW = SvcExtra * unitW, bw = twd[i + 1] - ddW - 6f;
                    Button sb = ui.CreateButton(content, c.ToString(), tx[i + 1], 10f, bw, 64f, () => { tab = Cat.Services; wsMode = false; svcSel = null; ResetSvc(); CloseCat(); Fill(); });
                    tabButtons.Add(new KeyValuePair<Cat, Button>(c, sb));
                    var names = new List<string> { "All" };
                    names.AddRange(SvcTypes.Select(SvcName));
                    svcTabDd = ui.CreateDropdown(content, names, 0, tx[i + 1] + bw, 10f, ddW, k =>
                    {
                        wsMode = false; tab = Cat.Services; svcSel = k <= 0 ? (Cat?)null : SvcTypes[k - 1];
                        CloseCat(); Fill();
                    });
                    try
                    {
                        var dimg = svcTabDd.GetComponent<Image>(); if (dimg != null) dimg.color = new Color(1f, 1f, 1f, 0.06f);
                        if (svcTabDd.captionText != null) { svcTabDd.captionText.fontSize = 22f; svcTabDd.captionText.enableWordWrapping = false; svcTabDd.captionText.overflowMode = TMPro.TextOverflowModes.Overflow; svcTabDd.captionText.color = new Color(1f, 1f, 1f, 0f); }
                        // the list opens wider than the small arrow button
                        var tpl = svcTabDd.template; if (tpl != null) { tpl.anchorMin = new Vector2(0f, tpl.anchorMin.y); tpl.anchorMax = new Vector2(0f, tpl.anchorMax.y); tpl.pivot = new Vector2(0f, tpl.pivot.y); tpl.sizeDelta = new Vector2(320f, tpl.sizeDelta.y); tpl.anchoredPosition = new Vector2(0f, tpl.anchoredPosition.y); }
                        if (svcTabDd.itemText != null) { svcTabDd.itemText.enableWordWrapping = false; svcTabDd.itemText.overflowMode = TMPro.TextOverflowModes.Overflow; svcTabDd.itemText.fontSize = 24f; }
                    } catch { }
                    continue;
                }
                Button b = ui.CreateButton(content, c.ToString(), tx[i + 1], 10f, twd[i + 1] - 6f, 64f, () => { tab = c; wsMode = false; ResetSvc(); CloseCat(); Fill(); });
                tabButtons.Add(new KeyValuePair<Cat, Button>(c, b));
            }
            wsTab = ui.CreateButton(content, "Workshop", tx[cats.Length + 1], 10f, twd[cats.Length + 1] - 6f, 64f, () => { tab = null; wsMode = true; selected = null; ResetSvc(); CloseCat(); Fill(); });
            // row 2: search and the tag to look at
            ui.CreateLabel(content, "Search", 20f, 86f, 130f, 64f);
            searchBox = ui.CreateInput(content, search, 150f, 86f, 420f, 64f, TMPro.TMP_InputField.ContentType.Standard, s => { search = s ?? ""; searchAt = 0f; Fill(); });
            searchBox.onValueChanged.AddListener(s => { search = s ?? ""; searchAt = Time.unscaledTime + 0.4f; });
            ui.CreateButton(content, "Clear", 580f, 86f, 120f, 64f, () => { search = ""; searchBox.SetTextWithoutNotify(""); searchAt = 0f; Fill(); });
            ui.CreateLabel(content, "Tag", 720f, 86f, 70f, 64f);
            sortButton = ui.CreateButton(content, "Manage tags", Wc - 380f, 86f, 360f, 64f, () => SetSort(!sortMode), 28f);
            // the list, then the bottom block
            var sr = ui.CreateScrollList(content, 20f, 166f, Wc - 40f, Hc - 318f, out list, 8f);
            listBox = (RectTransform)sr.transform;
            scroll = sr;
            if (scrollY > 0f) restoreAt = Time.unscaledTime + 0.15f;       // the list goes back to where it was when the panel was closed
            selectedLabel = ui.CreateLabel(content, "", 20f, Hc - 140f, Wc - 640f, 64f, 26f, TMPro.TextAlignmentOptions.MidlineLeft, true);
            deleteBtn = ui.CreateButton(content, "Delete", Wc - 240f, Hc - 72f, 220f, 64f, () => SetMulti(true), 28f);
            confirmBtn = ui.CreateButton(content, "Confirm", Wc - 470f, Hc - 72f, 220f, 64f, ConfirmDelete, 28f);
            cancelBtn = ui.CreateButton(content, "Cancel", Wc - 240f, Hc - 72f, 220f, 64f, () => SetMulti(false), 28f);
            confirmBtn.gameObject.SetActive(false); cancelBtn.gameObject.SetActive(false);
            removeBtn = ui.CreateButton(content, "Remove from CSMzoned", 20f, Hc - 72f, 520f, 64f, RemoveForeign, 28f);
            removeBtn.gameObject.SetActive(false);
            delSelUntil = delAllUntil = 0f;
            // the tag tools: they drop down under the search row when "Manage tags" is pressed
            manageRow = SGModUIResources.CreateContainer(content, "Tag tools", 20f, 166f, Wc - 40f, 64f);
            nameBox = ui.CreateInput(manageRow, "", 500f, 0f, 290f, 64f, TMPro.TMP_InputField.ContentType.Standard, null);
            ui.CreateButton(manageRow, "New tag", 800f, 0f, 160f, 64f, () => Manage(0), 28f);
            ui.CreateButton(manageRow, "Rename", 970f, 0f, 160f, 64f, () => Manage(1), 28f);
            deleteButton = ui.CreateButton(manageRow, "Delete", 1140f, 0f, 140f, 64f, () => Manage(2), 28f);
            ui.CreateButton(manageRow, "Tag all shown", 1290f, 0f, 330f, 64f, () => Assign(true, true), 26f);
            manageRow.gameObject.SetActive(false);
            // the game category (Residential, Commercial...) of the selected building: hidden until "Change category" is pressed
            catButton = ui.CreateButton(content, "Change category", 20f, Hc - 72f, 400f, 64f, () => SetCat(!catOpen), 28f);
            catRow = SGModUIResources.CreateContainer(content, "Category", 440f, Hc - 72f, Wc - 480f, 64f);
            float bx = 0f;
            foreach (Cat c in new[] { Cat.Residential, Cat.Commercial, Cat.Office, Cat.Industrial, Cat.Unique, Cat.Prop })
            {
                Cat cc = c;
                ui.CreateButton(catRow, c.ToString(), bx, 0f, 156f, 64f, () =>
                {
                    ApplyCat(cc);
                }, 24f);
                bx += 160f;
            }
            // the services: one drop-down (it goes back to its first line after each pick)
            Cat[] svcs = { Cat.Elementary, Cat.HighSchool, Cat.University, Cat.Hospital, Cat.Police, Cat.Fire, Cat.Prison, Cat.Landfill, Cat.Recycling, Cat.Gas, Cat.Depot, Cat.Pump };
            var svcNames = new List<string> { "Service...", "Elementary school", "High school", "University", "Hospital", "Police station", "Fire station", "Prison", "Landfill", "Recycling center", "Gas power plant", "Depot", "Water pump" };
            TMPro.TMP_Dropdown svcDd = null;
            svcDd = ui.CreateDropdown(catRow, svcNames, 0, bx + 8f, 0f, Mathf.Max(200f, Wc - 480f - bx - 8f), i =>
            {
                if (i <= 0 || i > svcs.Length) return;
                try { svcDd.SetValueWithoutNotify(0); } catch { }
                ApplyCat(svcs[i - 1]);
            });
            catRow.gameObject.SetActive(catOpen);
            BuildDropdowns();
            Fill();
            foreach (var bt in content.GetComponentsInChildren<Button>(true)) { if (tiles.ContainsValue(bt)) continue; Style(bt, false); }       // the building tiles keep their own picture
            StyleTabs();
            SetSort(sortMode);
        }

        ScrollRect scroll;
        float scrollY, restoreAt;
        RectTransform winRect;
        Vector2 winPos; bool haveWinPos;

        void Close()
        {
            CloseTagMenu();
            if (window != null) { GameObject w = window; window = null; SGModUIResources.CloseWindow(w); }
        }

        // the two tag lists (to look at, and to add to) follow the tags that exist
        void BuildDropdowns()
        {
            var ui = SGModUIResources._;
            var mod = CS1ZonedMod.Instance;
            if (filterDd != null) Destroy(filterDd.gameObject);
            if (targetDd != null) Destroy(targetDd.gameObject);
            var names = mod.tags.Keys.ToList();
            if (filterTag != null && filterTag != "" && !mod.tags.ContainsKey(filterTag)) filterTag = null;
            if (targetTag != null && !mod.tags.ContainsKey(targetTag)) targetTag = null;
            if (targetTag == null && names.Count > 0) targetTag = names[0];
            filterTags = names;
            var f = new List<string> { "Any tag", "Untagged" };
            f.AddRange(names.Select(n => $"{n} ({mod.TagCount(n)})"));
            int fv = filterTag == null ? 0 : filterTag == "" ? 1 : names.IndexOf(filterTag) + 2;
            filterDd = ui.CreateDropdown(content, f, fv, 790f, 86f, 460f, i => { filterTag = i == 0 ? null : i == 1 ? "" : filterTags[i - 2]; Fill(); });
            targetTags = names;
            var t = names.Count == 0 ? new List<string> { "(no tag yet)" } : names.Select(n => $"{n} ({mod.TagCount(n)})").ToList();
            targetDd = ui.CreateDropdown(manageRow, t, Mathf.Max(0, names.IndexOf(targetTag)), 0f, 0f, 490f, i => { if (i >= 0 && i < targetTags.Count) { targetTag = targetTags[i]; deleteTag = null; SetDeleteLabel("Delete"); Show(); } });
        }

        bool catOpen;
        TMPro.TMP_Dropdown svcTabDd; GameObject svcLine; Cat? svcSel;     // the Services drop-down in the tab row and the service type chosen in it (null: all services)
        static readonly Cat[] SvcTypes = { Cat.Elementary, Cat.HighSchool, Cat.University, Cat.Hospital, Cat.Police, Cat.Fire, Cat.Prison, Cat.Landfill, Cat.Recycling, Cat.Gas, Cat.Depot, Cat.Pump };
        static string SvcName(Cat c)
        {
            switch (c)
            {
                case Cat.Elementary: return "Elementary school";
                case Cat.HighSchool: return "High school";
                case Cat.University: return "University";
                case Cat.Hospital: return "Hospital";
                case Cat.Police: return "Police station";
                case Cat.Fire: return "Fire station";
                case Cat.Prison: return "Prison";
                case Cat.Landfill: return "Landfill";
                case Cat.Recycling: return "Recycling center";
                case Cat.Gas: return "Gas power plant";
                case Cat.Depot: return "Depot";
                default: return "Water pump";
            }
        }
        const float SvcExtra = 3.5f;   // room, in tab-width units, for the drop-down beside the Services tab
        void ResetSvc() { svcSel = null; try { if (svcTabDd != null) svcTabDd.SetValueWithoutNotify(0); } catch { } }
        Button removeBtn;
        void CloseCat() { if (catOpen) SetCat(false); }       // the category buttons go away when another tab is opened
        Button catButton;
        RectTransform catRow;
        void SetCat(bool on)
        {
            catOpen = on;
            Style(catButton, on);
            var t = catButton.GetComponentInChildren<TMPro.TextMeshProUGUI>();
            if (t != null) t.text = on ? "Close category" : "Change category";
            if (catRow != null) catRow.gameObject.SetActive(on);
            if (on && selected == null) Say("Click a building, then press its new category.");
        }

        // Delete: every building gets a small square to tick; Confirm deletes the ticked ones, Cancel leaves everything as it was
        void SetMulti(bool on)
        {
            if (on && sortMode) SetSort(false);
            multiMode = on;
            picked.Clear();
            if (deleteBtn != null) deleteBtn.gameObject.SetActive(!on);
            if (confirmBtn != null) confirmBtn.gameObject.SetActive(on);
            if (cancelBtn != null) cancelBtn.gameObject.SetActive(on);
            foreach (var kv in boxes) { if (kv.Value != null) { kv.Value.gameObject.SetActive(on); Style(kv.Value, false); } }
            foreach (var kv in tiles) TintTile(kv.Key);
            RefreshMarks();
            Show();
        }

        void ConfirmDelete()
        {
            var mod = CS1ZonedMod.Instance;
            var items = mod.buildings.Where(x => picked.Contains(x.id)).ToList();
            if (items.Count == 0) { Say("Tick one or more buildings first, or press Cancel."); return; }
            int n = mod.DeleteBuildings(items);
            selected = null;
            Say($"{n} building(s) deleted. Convert them again to get them back.");
            SetMulti(false);
            Fill(); Show();
        }

        void TintTile(string id)
        {
            if (tiles.TryGetValue(id, out var t) && t != null && t.targetGraphic != null)
                t.targetGraphic.color = multiMode && picked.Contains(id) ? new Color(0.62f, 0.66f, 1f, 1f) : wsMode && CS1ZonedMod.Instance.Mine(id) ? new Color(0.42f, 0.42f, 0.42f, 1f) : Color.white;       // Workshop tab: a prop that is already zoned is grey
        }

        void SetSort(bool on)
        {
            if (on && multiMode) SetMulti(false);
            sortMode = on;
            Style(sortButton, on);
            var t = sortButton.GetComponentInChildren<TMPro.TextMeshProUGUI>();
            if (t != null) t.text = on ? "Close tag manager" : "Manage tags";
            if (manageRow != null) manageRow.gameObject.SetActive(on);
            if (listBox != null)                       // the tag tools drop down above the list: it moves down and gets shorter
            {
                float top = on ? 242f : 166f;
                listBox.anchoredPosition = new Vector2(20f, -top);
                listBox.sizeDelta = new Vector2(Wc - 40f, Hc - top - 152f);
            }
            RefreshMarks();
            Show();
        }

        // a green + in front of the buildings that are in the tag being sorted into
        string Marked(Building b)
        {
            if (multiMode) return picked.Contains(b.id) ? "<color=#9AA3FF>● </color>" + b.label : b.label;
            if (wsMode && !sortMode)
            {
                var done = CS1ZonedMod.Instance.buildings.FirstOrDefault(x => x.id == b.id);
                return done == null ? b.label : b.label + "  <color=#9AA3FF>[" + done.cat + "]</color>";
            }
            if (!sortMode || targetTag == null) return b.label;
            return CS1ZonedMod.Instance.tags.TryGetValue(targetTag, out var s) && s.Contains(b.id) ? "<color=#6BFF7A>+ </color>" + b.label : b.label;
        }

        void RefreshMarks()
        {
            foreach (var b in CS1ZonedMod.Instance.buildings)
                { if (tileLabels.TryGetValue(b.id, out var l) && l != null) l.text = Marked(b); ColorDot(b); }
        }

        Button delSelButton, delAllButton, selectButton, deleteBtn, confirmBtn, cancelBtn;
        readonly Dictionary<string, Button> boxes = new Dictionary<string, Button>();
        bool multiMode;                          // Select: a click marks a building (one or more) for deleting instead of placing it
        readonly HashSet<string> picked = new HashSet<string>();
        readonly Dictionary<string, Button> tiles = new Dictionary<string, Button>();
        string SelLabel() { return multiMode ? $"Delete selected ({picked.Count})" : "Delete this"; }
        float delSelUntil, delAllUntil;

        static void SetLabel(Button b, string s)
        {
            if (b == null) return;
            var t = b.GetComponentInChildren<TMPro.TextMeshProUGUI>();
            if (t != null) t.text = s;
        }

        // delete the converted files of one building, or of every building the list matches (two presses: the second one confirms)
        void DeleteAsk(bool all)
        {
            var mod = CS1ZonedMod.Instance;
            List<Building> items;
            if (all)
            {
                if (tab == null && filterTag == null && (search ?? "").Trim() == "") { Say("Choose a category tab, a tag or a search first: Delete all shown only deletes what the list shows."); return; }
                items = Matching();
            }
            else if (multiMode) items = mod.buildings.Where(x => picked.Contains(x.id)).ToList();
            else items = selected == null ? new List<Building>() : new List<Building> { selected };
            if (items.Count == 0) { Say(all ? "Nothing is shown." : multiMode ? "Click one or more buildings first." : "Pick a building first."); return; }
            float until = all ? delAllUntil : delSelUntil;
            if (Time.unscaledTime > until)
            {
                if (all) { delAllUntil = Time.unscaledTime + 6f; SetLabel(delAllButton, $"Sure? ({items.Count})"); }
                else { delSelUntil = Time.unscaledTime + 6f; SetLabel(delSelButton, multiMode ? $"Sure? ({items.Count})" : "Sure?"); }
                Say($"Delete {(items.Count == 1 ? items[0].label : items.Count + " buildings")} from the mod folder for good? Press the button again within 6 seconds to confirm. Buildings already placed in a city become missing props after a restart.");
                return;
            }
            delSelUntil = delAllUntil = 0f; SetLabel(delAllButton, "Delete all shown");
            int n = mod.DeleteBuildings(items);
            selected = null; picked.Clear(); SetLabel(delSelButton, SelLabel());
            Say($"{n} building(s) deleted. Convert them again to get them back.");
            Fill(); Show();
        }

        void SetDeleteLabel(string s)
        {
            if (deleteButton == null) return;
            var t = deleteButton.GetComponentInChildren<TMPro.TextMeshProUGUI>();
            if (t != null) t.text = s;
        }

        void Say(string s) { try { SGModAPI.Notify(s, 4f); } catch { } }

        // 0 New, 1 Rename the chosen tag to the typed name, 2 Delete the chosen tag (its buildings stay)
        void Manage(int what)
        {
            var mod = CS1ZonedMod.Instance;
            string name = (nameBox != null ? nameBox.text : "").Replace('\t', ' ').Trim();
            if (what == 0)
            {
                if (name == "") { Say("Type the new tag's name in the box first."); return; }
                mod.AddTag(name);
                targetTag = mod.tags.Keys.FirstOrDefault(k => string.Equals(k, name, StringComparison.OrdinalIgnoreCase)) ?? name;
                nameBox.SetTextWithoutNotify("");
                Say($"Tag \"{targetTag}\" made. Click buildings to put them in it.");
                SetSort(true);
            }
            else if (targetTag == null) { Say("There is no tag to change yet."); return; }
            else if (what == 1)
            {
                if (name == "") { Say("Type the new name in the box first."); return; }
                bool merged = mod.tags.Keys.Any(k => string.Equals(k, name, StringComparison.OrdinalIgnoreCase) && !string.Equals(k, targetTag, StringComparison.OrdinalIgnoreCase));
                if (filterTag == targetTag) filterTag = name;
                mod.RenameTag(targetTag, name);
                targetTag = mod.tags.Keys.FirstOrDefault(k => string.Equals(k, name, StringComparison.OrdinalIgnoreCase)) ?? name;
                nameBox.SetTextWithoutNotify("");
                Say(merged ? $"Merged into \"{targetTag}\"." : $"Renamed to \"{targetTag}\".");
            }
            else
            {
                string gone = targetTag;
                if (deleteTag != gone || Time.unscaledTime > deleteUntil)
                {
                    deleteTag = gone; deleteUntil = Time.unscaledTime + 6f;
                    SetDeleteLabel("Sure?");
                    Say($"Delete the tag \"{gone}\" ({mod.TagCount(gone)} buildings in it)? Press Delete again within 6 seconds to confirm. The buildings themselves are kept.");
                    return;
                }
                deleteTag = null; SetDeleteLabel("Delete");
                if (filterTag == gone) filterTag = null;
                mod.DeleteTag(gone); targetTag = null;
                Say($"Tag \"{gone}\" deleted. Its buildings are kept.");
            }
            BuildDropdowns();
            Fill();
        }

        List<Building> Matching()
        {
            var mod = CS1ZonedMod.Instance;
            string[] words = (search ?? "").Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
            IEnumerable<Building> q = wsMode ? mod.foreigns : mod.buildings;
            if (wsMode) { }
            else if (tab == Cat.Services) q = svcSel != null ? q.Where(b => b.cat == svcSel.Value) : q.Where(b => TestLots.IsService(b.cat.ToString()));
            else if (tab != null) q = q.Where(b => b.cat == tab.Value);
            if (filterTag == "") q = q.Where(b => !mod.tags.Values.Any(s => s.Contains(b.id)));
            else if (filterTag != null) q = q.Where(b => mod.tags.TryGetValue(filterTag, out var s) && s.Contains(b.id));
            if (words.Length > 0)
                q = q.Where(b => words.All(wd => b.label.IndexOf(wd, StringComparison.OrdinalIgnoreCase) >= 0 || b.id.IndexOf(wd, StringComparison.OrdinalIgnoreCase) >= 0
                                                 || mod.TagsOf(b.id).Any(t => t.IndexOf(wd, StringComparison.OrdinalIgnoreCase) >= 0)));
            return q.ToList();
        }

        // every building the list shows now goes into the tag being sorted into
        void Assign(bool allShown, bool add)
        {
            var mod = CS1ZonedMod.Instance;
            if (targetTag == null) { Say("Make a tag first: type a name and press New tag."); return; }
            var items = Matching();
            if (items.Count == 0) { Say("Nothing is shown."); return; }
            int n = mod.TagAdd(targetTag, items.Select(b => b.id));
            Say($"{n} building(s) added to \"{targetTag}\" ({items.Count} shown).");
            BuildDropdowns();
            RefreshMarks();
        }

        // the small light on a building: red until it is in a tag, green once it is
        static readonly Color Red = new Color(0.92f, 0.25f, 0.25f), Green = new Color(0.25f, 0.85f, 0.4f);
        void ColorDot(Building b)
        {
            if (!dots.TryGetValue(b.id, out var d) || d == null) return;
            var names = CS1ZonedMod.Instance.TagsOf(b.id).ToList();
            if (d.image != null) d.image.color = names.Count > 0 ? Green : Red;
            try { var cb = d.colors; cb.normalColor = Color.white; cb.selectedColor = Color.white; d.colors = cb; } catch { }
            try { SGModUIResources.SetTooltip(d, names.Count > 0 ? "Tags: " + string.Join(", ", names) + ". Click to change." : "Not in any tag yet. Click to add it to one."); } catch { }
        }

        void CloseTagMenu()
        {
            if (tagWindow != null) { GameObject w = tagWindow; tagWindow = null; SGModUIResources.CloseWindow(w); }
        }

        void AfterTagChange(Building b)
        {
            ColorDot(b);
            RefreshMarks();
            BuildDropdowns();
            Show();
        }

        // the menu of a building's tags: tick the tags it belongs to, or make a new one for it
        void OpenTagMenu(Building b)
        {
            CloseTagMenu();
            var ui = SGModUIResources._;
            var mod = CS1ZonedMod.Instance;
            const float mw = 800f, mh = 740f;
            RectTransform w = ui.CreateWindow("Tags: " + b.label, mw, mh, out RectTransform mc, () => { tagWindow = null; });
            tagWindow = w.gameObject;
            ui.CreateScrollList(mc, 20f, 10f, mw - 40f, mh - 150f - 190f, out RectTransform ml, 8f);
            if (mod.tags.Count == 0)
                ui.CreateLabel(SGModUIResources.AddRow(ml, 64f), "No tag yet: type a name below.", 0f, 0f, mw - 120f, 64f, 26f);
            foreach (var kv in mod.tags.ToList())
            {
                string tg = kv.Key;
                RectTransform row = SGModUIResources.AddRow(ml, 64f);
                ui.CreateToggle(row, $"{tg} ({mod.TagCount(tg)})", kv.Value.Contains(b.id), 0f, 0f, mw - 120f, on =>
                {
                    if (on) mod.TagAdd(tg, new[] { b.id }); else mod.TagRemove(tg, new[] { b.id });
                    AfterTagChange(b);
                });
            }
            float y = mh - 150f - 160f;
            ui.CreateLabel(mc, "New tag", 20f, y, 170f, 64f);
            var box = ui.CreateInput(mc, "", 190f, y, 340f, 64f, TMPro.TMP_InputField.ContentType.Standard, null);
            ui.CreateButton(mc, "Create + add", 540f, y, 240f, 64f, () =>
            {
                string name = (box.text ?? "").Replace('\t', ' ').Trim();
                if (name == "") { Say("Type a name for the new tag first."); return; }
                mod.AddTag(name);
                string key = mod.tags.Keys.FirstOrDefault(k => string.Equals(k, name, StringComparison.OrdinalIgnoreCase)) ?? name;
                mod.TagAdd(key, new[] { b.id });
                AfterTagChange(b);
                OpenTagMenu(b);
            }, 28f);
        }

        void Fill()
        {
            var ui = SGModUIResources._;
            StyleTabs();
            for (int i = list.childCount - 1; i >= 0; i--) Destroy(list.GetChild(i).gameObject);
            tileLabels.Clear(); dots.Clear(); tiles.Clear(); boxes.Clear(); cards.Clear();
            var all = Matching();
            var shown = all.Take(MaxShown).ToList();
            int perRow = Mathf.Max(1, (int)((Wc - 60f) / (Tile + 20f)));
            for (int i = 0; i < shown.Count; i += perRow)
            {
                RectTransform row = SGModUIResources.AddRow(list, Tile + 74f);
                for (int j = 0; j < perRow && i + j < shown.Count; j++)
                {
                    Building b = shown[i + j];
                    float x = 10f + j * (Tile + 20f);        // room left of the first card and above the first row, so nothing is cut at the edge of the list
                    const float oy = 6f;
                    var card = SGModUIResources.CreateContainer(row, "Card", x - 8f, 0f, Tile + 16f, Tile + 64f);
                    var cimg = card.gameObject.AddComponent<Image>(); cimg.sprite = RoundSprite(); cimg.type = Image.Type.Sliced; cimg.color = new Color(1f, 1f, 1f, 0.05f); cimg.raycastTarget = false;
                    cards[b.id] = MakeRing(card);
                    Button tile = b.icon != null ? ui.CreateIconButton(row, b.icon, x, oy, Tile, () => Pick(b), b.label)
                                                 : ui.CreateButton(row, b.label, x, oy, Tile, Tile, () => Pick(b));
                    if (tile != null) { tiles[b.id] = tile; TintTile(b.id); }
                    if (tile != null) tile.gameObject.AddComponent<CopyName>().text = b.label == b.id ? b.label : b.label + "  [" + b.id + "]";
                    tileLabels[b.id] = ui.CreateLabel(row, Marked(b), x, Tile + oy + 4f, Tile, 56f, 18f);
                    dots[b.id] = ui.CreateButton(row, "", x + Tile - 42f, oy + 8f, 34f, 34f, () => OpenTagMenu(b));
                    if (wsMode) dots[b.id].gameObject.SetActive(false);
                    var box = ui.CreateButton(row, "", x + Tile - 40f, Tile + oy + 14f, 34f, 34f, () => Pick(b));
                    boxes[b.id] = box; Style(box, picked.Contains(b.id)); box.gameObject.SetActive(multiMode);
                    ColorDot(b);
                }
            }
            if (all.Count > MaxShown)
                ui.CreateLabel(SGModUIResources.AddRow(list, 60f), $"Showing the first {MaxShown} of {all.Count}: type in the search box to narrow it down.", 0f, 0f, Wc - 80f, 60f, 26f);
            if (shown.Count == 0)
                ui.CreateLabel(SGModUIResources.AddRow(list, 80f), "Nothing matches.", 0f, 0f, Wc - 80f, 80f);
            Show();
        }

        // Workshop tab, a prop that already has CSMzoned applied: the bottom shows only "Remove from CSMzoned"
        bool RemoveState() => wsMode && !multiMode && selected != null && selected.foreign && CS1ZonedMod.Instance.buildings.Any(x => x.id == selected.id);

        void UpdateBottom()
        {
            bool rm = RemoveState();
            if (rm && catOpen) SetCat(false);
            if (removeBtn != null) removeBtn.gameObject.SetActive(rm);
            if (catButton != null) catButton.gameObject.SetActive(!rm);
            if (deleteBtn != null) deleteBtn.gameObject.SetActive(!rm && !multiMode);
        }

        void RemoveForeign()
        {
            var mod = CS1ZonedMod.Instance;
            if (selected == null) return;
            var b = mod.buildings.FirstOrDefault(x => x.id == selected.id);
            string nm = selected.label;
            if (b != null) mod.DeleteBuildings(new List<Building> { b });
            mod.RefreshBuildings(); mod.RefreshForeign();
            selected = null;
            Say(nm + " is a plain prop again.");
            Fill();
        }

        // the category buttons: a building changes category; a prop of another mod (Workshop tab) becomes a zoned building of it
        void ApplyCat(Cat c)
        {
            var mod = CS1ZonedMod.Instance;
            if (selected == null) { Say("Pick a building first."); return; }
            if (selected.foreign)
            {
                string nm = selected.label;
                if (mod.RegisterForeign(selected, c)) { mod.RefreshBuildings(); mod.RefreshForeign(); selected = null; Say($"{nm} is now {c}: find it in the {c} tab."); }
                else Say("Could not zone " + nm + ".");
                Fill();
                return;
            }
            mod.SetCategory(selected, c);
            Fill();
        }

        void Pick(Building b)
        {
            if (multiMode)
            {
                if (!picked.Add(b.id)) picked.Remove(b.id);
                selected = b;
                if (tileLabels.TryGetValue(b.id, out var ml) && ml != null) ml.text = Marked(b);
                TintTile(b.id);
                if (boxes.TryGetValue(b.id, out var bx) && bx != null) Style(bx, picked.Contains(b.id));
                Show();
                return;
            }
            selected = b;
            if (wsMode)
            {
                if (CS1ZonedMod.Instance.buildings.Any(x => x.id == b.id)) { Show(); return; }        // CSMzoned already applied: only "Remove from CSMzoned" shows
                if (!catOpen) SetCat(true);
                Say($"{b.label}: press the category it should become.");
                Show();
                return;
            }
            if (sortMode)
            {
                var mod = CS1ZonedMod.Instance;
                if (targetTag == null) { Say("Make a tag first: type a name, then press New tag."); Show(); return; }
                bool has = mod.tags.TryGetValue(targetTag, out var s) && s.Contains(b.id);
                if (has) mod.TagRemove(targetTag, new[] { b.id }); else mod.TagAdd(targetTag, new[] { b.id });
                if (tileLabels.TryGetValue(b.id, out var l) && l != null) l.text = Marked(b);
                ColorDot(b);
                BuildDropdowns();
                Show();
                return;
            }
            Show();
            CS1ZonedMod.Instance.StartPlacing(b);
        }

        // the chosen building's card gets a green outline
        readonly Dictionary<string, GameObject> cards = new Dictionary<string, GameObject>();
        static GameObject MakeRing(RectTransform card)
        {
            var ring = new GameObject("Selected", typeof(RectTransform));
            ring.transform.SetParent(card, false);
            var rr = (RectTransform)ring.transform;
            rr.anchorMin = Vector2.zero; rr.anchorMax = Vector2.one; rr.offsetMin = rr.offsetMax = Vector2.zero;
            const float T = 4f;
            for (int s = 0; s < 4; s++)       // four thin green bars along the card's edges
            {
                var g = new GameObject("Bar" + s, typeof(RectTransform), typeof(Image));
                g.transform.SetParent(ring.transform, false);
                var r = (RectTransform)g.transform;
                if (s < 2) { r.anchorMin = new Vector2(0f, s == 0 ? 1f : 0f); r.anchorMax = new Vector2(1f, s == 0 ? 1f : 0f); r.pivot = new Vector2(0.5f, s == 0 ? 1f : 0f); r.sizeDelta = new Vector2(0f, T); }
                else { r.anchorMin = new Vector2(s == 2 ? 0f : 1f, 0f); r.anchorMax = new Vector2(s == 2 ? 0f : 1f, 1f); r.pivot = new Vector2(s == 2 ? 0f : 1f, 0.5f); r.sizeDelta = new Vector2(T, 0f); }
                r.anchoredPosition = Vector2.zero;
                var im = g.GetComponent<Image>(); im.color = new Color(0.30f, 0.90f, 0.45f, 1f); im.raycastTarget = false;
            }
            ring.SetActive(false);
            return ring;
        }
        void MarkSelected()
        {
            foreach (var kv in cards)
                if (kv.Value != null) kv.Value.SetActive(selected != null && !multiMode && kv.Key == selected.id);
        }

        void Show()
        {
            MarkSelected();
            UpdateBottom();
            if (selectedLabel == null) return;
            if (multiMode)
            {
                selectedLabel.text = picked.Count == 0 ? "Tick the buildings to delete, then press Confirm (or Cancel)." : $"{picked.Count} ticked. Press Confirm to delete them, or Cancel.";
                return;
            }
            if (sortMode)
            {
                selectedLabel.text = targetTag == null
                    ? "SORTING: make a tag first. Type a name in the box and press New tag."
                    : $"SORTING into \"{targetTag}\": click a building to put it in the tag (green +) or take it out. Press Close tag manager to place buildings again.";
                return;
            }
            if (wsMode)
            {
                selectedLabel.text = selected == null ? "Workshop: props of your other mods. Pick one, then press the category it becomes."
                    : RemoveState() ? $"{selected.label}: CSMzoned is applied. Press Remove from CSMzoned to take it out."
                    : $"{selected.label}: press Residential, Commercial, Office... to make it a zoned building.";
                return;
            }
            if (selected == null) { selectedLabel.text = "Pick a building, then click a road. To group buildings into tags, press Manage tags."; return; }
            string tg = string.Join(", ", CS1ZonedMod.Instance.TagsOf(selected.id));
            selectedLabel.text = $"{selected.label}: {selected.cat}, {selected.width:0} x {selected.depth:0} m, {selected.height:0} m high" + (tg == "" ? "" : "   Tags: " + tg);
        }

        void Update()
        {
            if (window != null && deleteTag != null && Time.unscaledTime > deleteUntil) { deleteTag = null; SetDeleteLabel("Delete"); }
            if (window != null && delSelUntil > 0f && Time.unscaledTime > delSelUntil) { delSelUntil = 0f; SetLabel(delSelButton, SelLabel()); }
            if (window != null && delAllUntil > 0f && Time.unscaledTime > delAllUntil) { delAllUntil = 0f; SetLabel(delAllButton, "Delete all shown"); }
            if (window != null)
            {
                // remembered all the time, not only at closing: the window's own close button never calls Close()
                try
                {
                    if (restoreAt <= 0f && scroll != null && scroll.content != null) scrollY = scroll.content.anchoredPosition.y;
                    if (winRect != null) { winPos = winRect.anchoredPosition; haveWinPos = true; }
                }
                catch { }
            }
            if (window != null && restoreAt > 0f && Time.unscaledTime >= restoreAt)
            {
                restoreAt = 0f;
                try
                {
                    var c = scroll.content;
                    float max = Mathf.Max(0f, c.rect.height - ((RectTransform)scroll.transform).rect.height);
                    c.anchoredPosition = new Vector2(c.anchoredPosition.x, Mathf.Min(scrollY, max));
                }
                catch { }
            }
            if (window != null && searchAt > 0f && Time.unscaledTime >= searchAt) { searchAt = 0f; Fill(); }
        }

        void OnDestroy() => Close();
    }
}
