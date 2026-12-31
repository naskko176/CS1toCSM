# CSMzoned tutorial

How to turn a Cities: Skylines 1 building, or a model of your own, into a real, zoned building in Citystate Metropolis (CSM), change its textures and meshes, place it on a road, and share it on the Workshop.

There are two separate parts, and it helps to keep them apart:

- **CSMzoned** is the engine, a code mod that runs in the game. It draws the buildings and places them. It never holds a building.
- **Your buildings** live in a mod folder of your own. The converter (**CS1toCSM**) writes them there.

Because of this, the engine can be updated at any time without touching your buildings.

---

## 1. Get the converter

1. Open the **Releases** page of this repository and download `CS1toCSM-windows.zip`.
2. Unzip it anywhere and start `CS1toCSM.exe`. Windows may show a SmartScreen warning because the program is not signed: choose **More info**, then **Run anyway**.

![The release page with the zip](images/01-download-release.png)

You need Cities: Skylines 1 assets subscribed to on the Workshop that you want to convert, along with Citystate Metropolis or your own creations that you want to convert. The converter will handle them in the same way as assets originally created in CS1.

## 2. Tell the converter where things are

1. Close Citystate Metropolis.
2. In the converter, press **Folders...**.
3. Check the Cities: Skylines Workshop folder, the CSM game folder and the AppData folder.
4. Type the **name of your mod**. The default is "My CS1 Buildings". This is the one mod folder that will hold all the buildings you convert.

![The Folders window](images/02-folders-window.png)

## 3. Convert a building

1. In the list, pick one or more buildings. If you tagged your assets using Find It 2 in CS1, the converter will automatically detect and carry over those tags and categories. To convert a file that is not subscribed, use **Convert .crp files...**.
2. Choose **Import as**:
   - **Zoned building (CSMzoned)**: every building goes into your one mod folder.
   - **To be shared on the Workshop**: one mod folder per building, named after the asset, so you can publish each building by itself.
3. Press **Convert** and wait for the log to finish. Citystate Metropolis will open and close by itself during the conversion: this is part of the pipeline (the game builds the mod package), so leave it alone until the log is done.

![The converter window](images/03-converter-main.png)

![Import as](images/04-import-as.png)

The buildings are written to `AppData\LocalLow\Andy Sztark\Citystate Metropolis\Mods\<your mod>`. Nothing is ever written into the CSMzoned engine folder.

If you convert a building again into a new mod folder, the old copies in your city stop working: place them again.

### What the converter carries over from CS1

- **Opaque parts**: the model with its diffuse, normal and specular pictures.
- **Alpha (cut-outs)**: parts that use the alpha picture to cut their shape out (fences, railings, canopies) stay cut-outs.
- **Transparency (glass)**: glass parts stay see-through and keep the CS1 glass colour.
- **Additive shader (glow)**: CS1 light meshes (neon signs, logos) become glowing parts. The on and off hours and the intensity are read from the mesh name in CS1 (`AdditiveShader <on> <off> <fade> <intensity>`). In the glow picture, black means no light.
- **Animated**: the CS1 animated texture (AnimUV) keeps its frames and its speed.
- **Night lights**: the illumination picture lights the windows at night, and CS1 prop lights become Citystate Metropolis lights.
- **The rest**: the CS1 far model (LOD), the colour variations and the footprint slab under the building.

## 4. Change the textures and meshes of a converted building

Select a converted building in the list. You can swap its pictures or edit its meshes.

### Replace textures

1. Press **Pictures...**.
2. Each row is one picture of the building, at every size it has: **Diffuse**, **Normal / specular**, **specular only** (a grey picture: white reflects), **Alpha / colour mask / illumination**, and **illumination only** (a grey picture).
3. **Extract...** saves the picture so you can edit it. **Replace...** loads your edited picture. **Back to original** puts the converted one back.
4. The new picture must have exactly the same size. A swapped picture is used for this asset only, from its next conversion, so press **Convert this asset now**.

![The Pictures window](images/05-pictures-window.png)

### Modify meshes

1. Press **Meshes...**.
2. The window lists the converted FBX files of the building: the far model (shown from a distance), each part (main, glass or cut, with its texture set), the footprint slab, and the whole model.
3. Double-click a file to open it in your 3D program. **Choose 3D program...** picks the program, and **Show in folder** opens the folder.
4. Edit the part you want, save it under the same name, and restart the game to see it. The footprint slab is the converter's own pavement: leave it as it is.
5. Converting the building again writes the files again and replaces your edits, so make your edits last.

![The Meshes window](images/06-meshes-window.png)

## 5. Make a building from your own model

Your own model becomes a real zoned building of the type you choose (residents, jobs, a lot on the road). It gets its own mod, named after the building, so each building has its own Workshop page.

### Prepare the files in your 3D program

For a creator, it is exactly the same method as creating an asset for Cities: Skylines 1: you just drop your files in.

1. Export the models the way the game wants its own props: **front toward +Z, the ground at height 0**.
2. Export one file per kind of mesh: opaque, transparent (glass), glow (additive shader) and animated.
3. Name each picture after its mesh. A picture belongs to the mesh with the same name before the "_": `23.fbx` takes `23_d` (diffuse), `23_a` (alpha), `23_s` (specular), `23_n` (normal) and `23_i` (illumination).
4. A model named `23_LOD` is the far model of `23`.
5. Glass, cut-out and glowing meshes are seen from the side they face: model both sides if you need both.
6. If your pictures are in the same folder as your models and are named as above, you don't need to add them in the **Pictures (all of them)** box: the converter finds them by itself. Use that box only for pictures kept in another folder.

### Add it to your mod

1. Press **New building...**.
2. Fill the file lists with **Browse...** (**Clear** empties a list): **Pictures (all of them)**, **Opaque models**, **Transparent models (glass)**, **Additive shader models (glow)** and **Animated models**. Leave a list empty if you have none of that kind.
3. If the building glows, set the hours: the default is **on at 18.5, off at 6**. For animated models, enter the number of **frames** and the **cycles per minute**, and choose whether the frames lie **across** or **down** the picture.
4. Type the **Name** and, if you want, the **Tags**, separated by spaces.
5. Choose **What it is** (Residential, Commercial and the other types).
6. **Size in metres** is read from the models. Add a **Toolbar picture** if you have one.
7. Tick **Turn the front to the other side (180°)** if the building faces away from the road when you place it.
8. Press **Add to my mod**. The building appears in the CSMzoned panel in the game.

![The New building window](images/07-new-building.png)

## 6. Place a building

1. Open the CSMzoned panel. Buildings are sorted by tab (Residential, Commercial, Office, Industrial, Services, Workshop) and can be filtered by tags.
2. Pick a building and click a road. The building snaps to the road, and its lot is built for you.
3. The **Services** tab shows all service buildings. The small arrow beside it picks one service type.
4. The **Workshop** tab lists props from other mods, so you can zone them as buildings too.

![The CSMzoned panel](images/08-panel.png)

![A building being placed: the ghost on the road, the CSMzoned panel open](images/09-placing.jpg)

### While placing

| Key | What it does |
| --- | --- |
| **Ctrl+X** | Anarchy on or off. The building can overlap others, or be placed anywhere, and it does not snap to neighbouring buildings (useful on small lots). |
| **Page Up / Page Down** | With Anarchy on: raise or lower the building's own meshes in 10 cm steps. **End** puts it back to 0. |
| **Ctrl+L** | Cut the lot to the building's footprint instead of a plain rectangle (for this building). |

The height from Page Up and Page Down is for the odd building that stands too high or too low. The pavement slab stays at the placed height. Every selection starts at 0, and the height is kept for that one placed building, also after you reload the city.

![Lowering a building with Page Down](images/10-height.jpg)

## 7. Share your buildings on the Workshop

Only publish buildings you made yourself or have the creator's permission to share.

1. In the converter, choose **To be shared on the Workshop** and convert the building.
2. In the game, open **Create Mods** and pick your building mod in the **Your mods** list (for example "My CS1 Buildings", or the mod named after one building). Its **Content** list shows the buildings it holds. Press **Publish on the Workshop**. Never publish your buildings inside the **CSMzoned** mod: that one is the engine and its Content list stays empty.
3. Make sure the publish includes the mod's `CS1Textures` folder: players only get the textures if it does.
4. Players subscribe to **CSMzoned** and to each building mod they want.

![Create Mods: your mods on the left. Pick your building mod, never CSMzoned](images/11-workshop-publish.png)

## Troubleshooting

- **The game does not start and says "Mod problems"**: two folders in `Mods` have the same mod id, for example an old copy of the engine. Delete the old folder.
- **A building is missing after converting again**: the new mod folder has a new id. Place the building again.
- **The converter cannot find the game or the Workshop folder**: open **Folders...** and check the three paths.
