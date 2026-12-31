# CSMzoned

CS1toCSM (the converter) and CSMzoned (the in-game engine).

Turn Cities: Skylines 1 buildings,or your own 3ds Max/Blender models, into real, zoned buildings in **Citystate Metropolis** (CSM).

- **CS1toCSM** is a Windows app (Python). It reads CS1 asset files (`.crp`), converts the model, textures, glass,
  night lights and prop lights, and writes them into a CSM mod folder of your own.
- **CSMzoned** is the code mod that runs in the game (source in `CS1Zoned`, the file is `CS1Zoned.dll`). It draws those
  buildings, places them on a road from an in-game panel (sorted by category and Find It 2 tags), builds their lots, and
  keeps them from changing or being abandoned. It can also place props from other Workshop mods as zoned buildings.

CSMzoned is only the method. It never holds a building: every converted building lives in a mod of its creator, so the
engine can be updated or released again without touching anyone's buildings.

**New here? Read the [tutorial with pictures](docs/TUTORIAL.md).**

Only convert and publish buildings you made yourself or have the creator's permission to share. This repository
contains no CS1 assets. The code is under the MIT license (see `LICENSE`); that license does not cover any building you convert.

## Download the program (no Python needed)

Windows users who don't want to install Python can download `CS1toCSM-windows.zip` from the Releases page, unzip it
anywhere and start `CS1toCSM.exe`. Windows may show a SmartScreen warning because the program is not signed: choose
**More info > Run anyway**. The zip is built by the workflow in `.github/workflows/build-exe.yml` when a release is published.

## What you need (to run from source)

- Windows, Cities: Skylines 1 (the Workshop items you want to convert, subscribed) and Citystate Metropolis
- Python 3 with `pillow`, `numpy` and `scipy` (`CS1toCSM.bat` installs them on first run)
- To build the engine yourself: the .NET SDK

## Convert buildings

1. Keep the `lib` folder inside `CS1toCSM` (it holds the `.crp` reader and the texture code the converter needs).
2. Close Citystate Metropolis. Start `CS1toCSM\CS1toCSM.bat`.
3. Press **Folders...** and check the Cities: Skylines Workshop folder, the CSM game folder and the AppData folder.
   There you also name your mod (the default is "My CS1 Buildings").
4. Choose **Import as**:
   - **Zoned building (CSMzoned)**: every building you convert goes into the one mod folder of your own.
   - **To be shared on the Workshop**: one mod folder per building, named after the asset, to publish each one separately.
5. Pick buildings in the list (the Find It 2 tags are read, and buildings without a tag are listed too) or use
   **Convert .crp files...**, then press Convert.
6. The buildings are written to `AppData\LocalLow\Andy Sztark\Citystate Metropolis\Mods\<your mod>`. Nothing is ever
   written into the CSMzoned engine folder.
7. In the game, open Mods > Installed, save and reload the city, and use the CSMzoned panel.

Extra tools in the app: **New building...** makes a zoned building from your own 3ds Max model; **Pictures...** extracts
and swaps the diffuse, normal, specular and illumination pictures of one building; **Meshes...** lists the converted FBX
files and opens them in your 3D program.

## In the game

Pick a building in the CSMzoned panel, then click a road. While placing:

- **Ctrl+X** switches Force place on or off (the building may overlap others; no snap to neighbouring buildings).
- With Force place on, **Page Up / Page Down** raise or lower the building's own meshes in 10 cm steps (**End** resets).
  Our pavement slab stays at the placed height. Every selection starts at 0; the height is kept for that placed building.
- **Ctrl+L** cuts the lot to the building's footprint instead of a plain rectangle (for this building).

The **Workshop** tab lists props from other mods and zones them as buildings. The **Services** tab shows all service
buildings, with a drop-down to pick one service type.

## Build CSMzoned

```
cd CS1Zoned
dotnet build -c Release -p:GameDir="C:\Program Files (x86)\Steam\steamapps\common\Citystate Metropolis"
```

The result is `bin\Release\netstandard2.1\CS1Zoned.dll`. Put it in a mod folder named `CSMzoned` together with a
`mod.json`. The engine draws the buildings of every active mod that has a `CS1Textures` folder, so publish each building
mod with its `CS1Textures` folder.

## Optional: the road's sidewalk texture

The ground layer under a building uses the game's own sidewalk texture when `CS1toCSM\game_textures\Road_AtlasUltra.png`
exists. Make it once with `pip install UnityPy`, then `python extract_sidewalk.py` (it only reads the game's files). Without it the
converter uses a generated paving texture instead. The downloaded program does not make this file for you.

## Status

- Tested only on the author's computer. Expect rough edges and please open an issue.

## Notes

- `CS1toCSM\cs1_light_effects.txt` and `cs1_prop_effects.txt` are light data read from CS1 with ModTools (names, colours,
  positions). They are used to turn CS1 prop lights into CSM lights.
- Your settings (`settings.json`), the conversion status, picture swaps and caches stay on your computer and are not part of the repository.
