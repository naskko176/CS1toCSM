# Run once:  python extract_sidewalk.py
# Reads the game's data (read-only) and saves the road/sidewalk textures as PNG into ./game_textures
# needs:  pip install UnityPy
import os, sys, UnityPy
GAME = r"C:\Program Files (x86)\Steam\steamapps\common\Citystate Metropolis\Citystate Metropolis_Data"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_textures")
WANT = {"Walk2", "LaneWalk", "Road_AtlasUltra", "Road_AtlasUltra_Tint", "6m_walkway", "12m_walkway", "4m_tree_walkway"}
os.makedirs(OUT, exist_ok=True)
env = UnityPy.load(os.path.join(GAME, "sharedassets1.assets"))
for o in env.objects:
    if o.type.name != "Texture2D":
        continue
    d = o.read()
    if d.m_Name in WANT:
        d.image.save(os.path.join(OUT, d.m_Name + ".png"))
        print("saved", d.m_Name, d.m_Width, d.m_Height)
print("done ->", OUT)
