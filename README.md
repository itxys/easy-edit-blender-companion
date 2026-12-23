# Easy Edit Companion for Blender

Free, open-source (**GPL-3.0-or-later**) Blender companion add-on for **Easy Edit** (Unreal Engine 5 plugin).

> **Note:** This repository contains **only** the Blender-side Python bridge scripts (`easy_edit_companion`). The Unreal Engine editor plugin (**Easy Edit**) is distributed separately on Fab.

## Supported Versions

- **Blender:** 4.2 LTS – 5.3 (Windows) — verified on 4.2.22 LTS, 4.3.2, 4.5.3 LTS, 5.0.1, 5.1.2, 5.2.0, and 5.3.0
- **Unreal Engine:** UE 5.5, UE 5.8 (Win64)

## Installation

1. Download the latest `EasyEdit-1.0.0-Blender.zip` from the [Releases](https://github.com/itxys/easy-edit-blender-companion/releases) page (direct link: [EasyEdit-1.0.0-Blender.zip](https://github.com/itxys/easy-edit-blender-companion/releases/latest/download/EasyEdit-1.0.0-Blender.zip)).
2. Open Blender (**4.2 LTS – 5.3**).
3. Go to **Edit > Preferences > Add-ons**.
4. Click the top-right dropdown (or **Install from Disk…**) and select the downloaded ZIP file.
5. Enable **Import-Export: Easy Edit Companion** and save preferences.

Enabling the add-on automatically copies the companion scripts and license text to:
`%LOCALAPPDATA%/EasyEdit/Companion/1`

Unreal Engine's **Easy Edit** plugin automatically detects the companion from that folder—no manual path configuration required.

## Usage

- **From Unreal Engine:** Right-click any Static Mesh Actor in the viewport and choose **Easy Edit · Edit This Actor Only**, **Easy Edit · Edit Original Asset**, or **Easy Edit · Edit Selected Together**.
- **From Blender:** In Unreal Engine enable **Tools > Easy Edit > Receive from Blender**, then open the Blender 3D Viewport sidebar (`N > Easy Edit`) and click **Send Selected to UE** or **Send Visible to UE**.

## Uninstalling

1. In Blender **Edit > Preferences > Add-ons**, disable and remove **Easy Edit Companion**.
2. Close both Blender and Unreal Editor, then optionally delete `%LOCALAPPDATA%/EasyEdit/Companion/1`.

## License

This Blender companion add-on is licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. See `GPL-3.0-or-later.txt` for the full license text.
