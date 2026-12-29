# CSMzoned

CS1toCSM (the converter) and CS1 Zoned (the in-game mod).

Turn Cities: Skylines 1 buildings into real, zoned buildings in **Citystate Metropolis** (CSM).

- **CS1toCSM** is a Windows app (Python). It reads CS1 asset files (`.crp`), converts the model, textures, glass,
  night lights and prop lights, and writes them into a CSM mod folder.
- **CS1 Zoned** is the code mod that runs in the game. It draws those buildings, places them on a road from an in-game
  panel (sorted by category and Find It 2 tags), builds their lots, and keeps them from changing or being abandoned.

Only convert and publish buildings you made yourself or have the creator's permission to share. This repository
contains no CS1 assets. The code is under the MIT license (see `LICENSE`); that license does not cover any building you convert.

## Download the program (no Python needed)

Windows users who don't want to install Python can download `CS1toCSM-windows.zip` from the Releases page, unzip it
anywhere and start `CS1toCSM.exe`. Windows may show a SmartScreen warning because the program is not signed: choose
**More info > Run anyway**. The zip is built by the workflow in `.github/workflows/build-exe.yml` when a release is published.

## What you need (to run from source)

- Windows, Cities: Skylines 1 (the Workshop items you want to convert, subscribed) and Citystate Metropolis
- Python 3 with `pillow`, `numpy` and `scipy` (`CS1toCSM.bat` installs them on first run)
- To build the mod yourself: the .NET SDK

## Convert buildings

1. Keep the `lib` folder inside `CS1toCSM` (it holds the `.crp` reader and the texture code the converter needs).
2. Close Citystate Metropolis. Start `CS1toCSM\CS1toCSM.bat`.
3. Press **Folders...** and check the Cities: Skylines Workshop folder, the CSM game folder and the AppData folder.
4. Pick buildings in the list (the Find It 2 tags are read, and buildings without a tag are listed too) or use
   **Convert .crp files...**, then press Convert.
5. At the end the converter runs the game's own package build (`-modbuild`) on the mod folder.
   The buildings are written to `AppData\LocalLow\Andy Sztark\Citystate Metropolis\Mods\CS1 Zoned`.
6. In the game, open Mods > Installed, save and reload the city, and use the CS1 Zoned panel.

Extra tools in the app: **Pictures...** extracts and swaps the diffuse, normal, specular and illumination pictures of one
building; **Meshes...** lists the converted FBX files and opens them in your 3D program.

## Build CS1 Zoned

```
cd CS1Zoned
dotnet build -c Release -p:GameDir="C:\Program Files (x86)\Steam\steamapps\common\Citystate Metropolis"
```

The result is `bin\Release\netstandard2.1\CS1Zoned.dll`. Put it in a mod folder named `CS1 Zoned` together with a
`mod.json`. Buildings can live in their own mods: the engine draws any active mod's `CS1Textures` buildings.

## Optional: the road's sidewalk texture

The ground layer under a building uses the game's own sidewalk texture when `CS1toCSM\game_textures\Road_AtlasUltra.png`
exists. Make it once with `pip install UnityPy`, then `python extract_sidewalk.py` (it only reads the game's files). Without it the
converter uses a generated paving texture instead. The downloaded program does not make this file for you.

## Status

- The converter writes the buildings into the mod folder named `CS1 Zoned`, next to the engine. Writing them into a
  separate mod of your own (so a creator can publish only their buildings and depend on the CS1 Zoned engine) is planned,
  not done yet.
- Tested only on the author's computer. Expect rough edges and please open an issue.

## Notes

- `CS1toCSM\cs1_light_effects.txt` and `cs1_prop_effects.txt` are light data read from CS1 with ModTools (names, colours,
  positions). They are used to turn CS1 prop lights into CSM lights.
- Your settings (`settings.json`), the conversion status, picture swaps and caches stay on your computer and are not part of the repository.
