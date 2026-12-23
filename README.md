# Easy Edit Companion for Blender

Free, open-source (**GPL-3.0-or-later**) Blender companion add-on shared by both **Easy Edit Free** and **Easy Edit Pro** (Unreal Engine 5 plugins on Fab).

> **Note:** This repository contains **only** the Blender-side Python bridge scripts (`easy_edit_companion`). The Unreal Engine editor plugins (**Easy Edit Free** and **[Easy Edit Pro](https://www.fab.com/listings/050c5a1a-f243-40fd-83fe-00b5106d9276)**) are distributed separately on Fab.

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

Both **Easy Edit Free** and **Easy Edit Pro** automatically detect the companion from that folder—no manual path configuration or reinstall required when upgrading from Free to Pro.

## Usage

- **From Unreal Engine (Free & Pro):** Right-click a Static Mesh Actor in the viewport and choose **Edit This Actor Only** or **Edit Original Asset**, edit in Blender, and press **Ctrl+S** to return geometry.
- **From Blender & Live Workflows (Easy Edit Pro):** **Easy Edit Pro** listens automatically on startup (toggle anytime from the top Level Editor toolbar beside **Platforms**). Open the Blender 3D Viewport sidebar (`N > Easy Edit`), select the target UE project if multiple are open, and click **Send Selected to UE** or **Send Visible to UE** (supports Live two-way sync, multi-actor editing, lossless PBR / painted texture in-place refresh up to 8K / 1 GiB, pivot sync, UCX, LOD1–7, and Nanite).

## Uninstalling

1. In Blender **Edit > Preferences > Add-ons**, disable and remove **Easy Edit Companion**.
2. Close both Blender and Unreal Editor, then optionally delete `%LOCALAPPDATA%/EasyEdit/Companion/1`.

## License

This Blender companion add-on is licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. See `GPL-3.0-or-later.txt` for the full license text.
