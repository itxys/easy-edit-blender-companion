# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = {"name": "Easy Edit Companion", "author": "Easy Edit", "version": (1, 0, 0),
           "blender": (4, 2, 0), "location": "View3D > Sidebar > Easy Edit", "category": "Import-Export"}

import bpy
import os
from pathlib import Path
import tempfile
from . import easy_edit


def register():
    if 'easy_edit' in bpy.context.preferences.addons:
        raise RuntimeError("Disable the previous Easy Edit add-on first.")
    target = Path(os.environ["LOCALAPPDATA"]) / "EasyEdit/Companion/1"
    target.mkdir(parents=True, exist_ok=True)
    for name in ("GPL-3.0-or-later.txt", "easy_edit.py", "bridge.py"):
        data = Path(__file__).with_name(name).read_bytes()
        dest = target / name
        if dest.exists():
            if dest.read_bytes() == data:
                continue
            with tempfile.NamedTemporaryFile(dir=target, prefix=name+".", suffix=".bak", delete=False) as backup:
                backup.write(dest.read_bytes())
        with tempfile.NamedTemporaryFile(dir=target, delete=False) as temp:
            temp.write(data)
        Path(temp.name).replace(dest)
    easy_edit.register()


def unregister():
    easy_edit.unregister()
