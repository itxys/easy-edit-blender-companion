# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender companion. Runs only inside the dedicated editor opened by UE."""
from pathlib import Path
import bpy
import importlib.util
spec = importlib.util.spec_from_file_location("easy_edit_wire", Path(__file__).with_name("easy_edit.py"))
ee = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ee)
import os
import struct
import sys
import time
import traceback
import uuid
from mathutils import Vector

reuse_window = "session_folder" in globals()
folder = session_folder if reuse_window else Path(sys.argv[sys.argv.index("--") + 1])
header = struct.Struct("<5i")
point = struct.Struct("<3f")
index = struct.Struct("<i")
magic = 0x31424D45
zh = (folder / "zh").exists()
free_edition = (folder / "free").exists()


def tr(en, cn):
    return cn if zh else en


state = {"message": tr("Ready", "已连接"), "last": None, "due": 0, "error": False}


def publish(name, data, target=None):
    destination = target or folder
    tmp = destination / (name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, destination / name)


def status(message, error=False):
    state.update(message=message, error=error)
    for area in bpy.context.screen.areas if bpy.context.screen else ():
        if area.type == 'VIEW_3D':
            area.tag_redraw()


class Link:
    def __init__(self, path):
        self.path = path
        source, self.mode, *self.slots = (path / "asset.txt").read_text(encoding="utf8").splitlines()
        self.name = source.rsplit(".", 1)[-1]
        if not self.name or not all(c.isalnum() or c in "_- " for c in self.name):
            self.name = "EasyEdit_Mesh"
        self.key = str(path.relative_to(folder.parent))
        self.revision = 0
        self.geometry = 0
        self.saved = None
        self.awaiting = False
        self.stamp = None
        self.reply = ""
        self.uv_count = load_mesh(self)


def load_mesh(link, data=None, existing=None):
    folder, slots, name, mode = link.path, link.slots, link.name, link.mode
    if data is None:
        data = (folder / "source.emb").read_bytes()
    sig, nv, nt, nu, ng = header.unpack_from(data)
    if sig != magic or ng != len(slots):
        raise ValueError("Invalid mesh header")
    corner = struct.Struct("<i" + "f" * (7 + 2 * nu))
    off = header.size
    vertices = [(x * .01, -y * .01, z * .01) for x, y, z in
                point.iter_unpack(data[off:off + nv * point.size])]
    off += nv * point.size
    faces, groups, normals, colors = [], [], [], []
    uv = [[] for _ in range(nu)]
    for _ in range(nt):
        groups.append(index.unpack_from(data, off)[0])
        off += index.size
        tri = []
        for _ in range(3):
            item = corner.unpack_from(data, off)
            off += corner.size
            tri.append(item[0])
            normals.append((item[1], -item[2], item[3]))
            colors.extend(item[4:8])
            for layer, values in enumerate(uv):
                values.extend((item[8 + 2 * layer], 1.0 - item[9 + 2 * layer]))
        faces.append(tri)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    for i, slot in enumerate(slots):
        material = existing.data.materials[i] if existing else bpy.data.materials.new(slot)
        material["emb_index"] = i
        mesh.materials.append(material)
    mesh.polygons.foreach_set("material_index", groups)
    for i, coords in enumerate(uv):
        layer = mesh.uv_layers.new(name="UV%d" % i, do_init=False)
        layer.uv.foreach_set("vector", coords)
    mesh.uv_layers.active_index = 0
    attr = mesh.color_attributes.new("Color", 'FLOAT_COLOR', 'CORNER')
    attr.data.foreach_set("color", colors)
    mesh.color_attributes.active_color = attr
    mesh.update()
    # Use flat faces when possible so edits update their normals automatically.
    smooth = []
    for poly in mesh.polygons:
        smooth.append(any(poly.normal.dot(Vector(normals[k])) < .9999 for k in poly.loop_indices))
    if any(smooth):
        mesh.polygons.foreach_set("use_smooth", smooth)
        mesh.normals_split_custom_set(normals)
    if existing:
        return mesh
    ee.import_materials(mesh, folder / "materials.bin")
    obj = bpy.data.objects.new(name, mesh)
    obj["emb_session"] = link.key
    bpy.context.collection.objects.link(obj)
    if mode == "UNIQUE" and (folder / "pose.bin").exists():
        obj.matrix_world = ee.read_pose((folder / "pose.bin").read_bytes())
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    return nu


def pack(mesh, item):
    uv_count, slots = item.uv_count, item.slots
    if not mesh.polygons or len(mesh.uv_layers) != uv_count:
        raise ValueError("Keep the mesh and all original UV channels")
    if len(mesh.materials) != len(slots) or any(
            not m or m.get("emb_index") != i for i, m in enumerate(mesh.materials)):
        raise ValueError("Restore original material slots and order")
    color = mesh.color_attributes.get("Color")
    if not color:
        raise ValueError("Restore the Color attribute")
    return ee.pack_mesh(mesh, color)


def linked_objects():
    objects = {}
    for obj in bpy.context.scene.objects:
        key = obj.get("emb_session")
        if not key:
            continue
        if key in objects or obj.type != 'MESH':
            raise ValueError(tr("Duplicate or invalid link", "存在重复或无效的关联"))
        objects[key] = obj
    if set(objects) != {item.key for item in links}:
        raise ValueError(tr("Restore missing linked objects", "请还原缺失的关联物件"))
    return objects


def linked():
    return linked_objects()[links[0].key]


def payload(item, obj, graph):
    evaluated = obj.evaluated_get(graph)
    if (item.mode != "UNIQUE" or free_edition) and not evaluated.matrix_world.is_identity:
        raise ValueError(tr("Apply transforms or use Edit Mode", "请应用变换或使用编辑模式"))
    try:
        data = pack(evaluated.to_mesh(preserve_all_data_layers=True, depsgraph=graph), item)
    finally:
        evaluated.to_mesh_clear()
    if item.mode == "UNIQUE" and not free_edition and evaluated.matrix_world != item.start:
        return b"EEP1" + ee.write_pose(evaluated.matrix_world) + data
    return data


def send(*args, force=False):
    if state.get("sending") or state.get("idle"):
        return
    state.update(due=0, sending=True)
    try:
        if (folder / "closed").exists():
            raise ValueError("Disconnected by Unreal")
        if state.get("conflict"):
            raise ValueError(state["conflict"])
        objects = linked_objects()
        for obj in objects.values():
            if obj.mode == 'EDIT':
                obj.update_from_editmode()
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        changes = []
        for item in links:
            data = payload(item, objects[item.key], graph)
            if args and Path(bpy.data.filepath) == folder / (name + ".blend"):
                item.saved = data
            if data != item.last or (force and (len(links)==1 or item.reply.startswith("Blocked"))):
                changes.append((item, data))
        for item, data in changes:
            publish("update.emb", data, item.path)
            publish("ready", f"{item.revision}:{item.geometry}:{uuid.uuid4().hex}".encode(), item.path)
            item.awaiting = True
            item.last = data
            item.reply = ""
        if changes:
            status(tr("Sent · waiting for Unreal", "已发送，等待 UE 更新"))
        elif force:
            status(tr("No changes", "没有新的修改"))
    except Exception as exc:
        status(str(exc), True)
        (folder / "error.txt").write_text(traceback.format_exc(), encoding="utf8")
    finally:
        state["sending"] = False


def changed(scene, graph):
    if not state.get("sending") and not state.get("conflict") and getattr(scene, "emb_live", False) and any(u.is_updated_geometry or (mode == "UNIQUE" and u.is_updated_transform) for u in graph.updates):
        state["due"] = time.monotonic() + .55


def receive_geometry(item):
    path = item.path / "geometry.bin"
    if not path.exists() or item.awaiting:
        return
    with path.open("rb") as stream:
        stream.seek(-4, 2)
        revision, = struct.unpack("<I", stream.read(4))
        if revision <= item.geometry:
            return
        obj = linked_objects()[item.key]
        editing = obj.mode == 'EDIT'
        if editing:
            obj.update_from_editmode()
            bpy.context.view_layer.update()
        elif obj.mode != 'OBJECT':
            return
        graph = bpy.context.evaluated_depsgraph_get()
        if (obj.modifiers or obj.data.shape_keys or obj.vertex_groups or obj.data.users>1
                or item.reply.startswith("Blocked") or payload(item,obj,graph)!=item.last):
            raise ValueError(tr("Mesh conflict. Save a copy before reopening.",
                                "网格有冲突，请另存副本后重新连接。"))
        stream.seek(0)
        data = stream.read()[:-4]
    old = obj.data
    state["sending"] = True
    try:
        if editing and bpy.ops.object.mode_set(mode='OBJECT') != {'FINISHED'}:
            raise ValueError("Finish the active edit before receiving UE changes")
        mesh = load_mesh(item, data, obj)
        if editing and len(mesh.vertices)==len(old.vertices):
            # Blender 5.0 creates .select_edge as INT32_2D on from_pydata meshes, causing a crash on edge.select write.
            bad_select = mesh.attributes.get(".select_edge")
            if bad_select and bad_select.data_type != 'BOOLEAN':
                mesh.attributes.remove(bad_select)
            for src,dst in zip(old.vertices,mesh.vertices):
                dst.select=src.select
            for src,dst in zip(old.edges,mesh.edges):
                dst.select=src.select
            for src,dst in zip(old.polygons,mesh.polygons):
                dst.select=src.select
        obj.data = mesh
        if editing:
            bpy.ops.object.mode_set(mode='EDIT')
            obj.update_from_editmode()
        bpy.context.view_layer.update()
        item.last = payload(item,obj,bpy.context.evaluated_depsgraph_get())
        item.geometry = revision
        status(tr("Mesh updated from Unreal", "已接收 UE 网格"))
    except Exception:
        if obj.mode=='OBJECT':
            obj.data = old
            if editing:
                bpy.ops.object.mode_set(mode='EDIT')
        raise
    finally:
        state["sending"] = False
    if not old.users:
        bpy.data.meshes.remove(old)


def receive_pose(item):
    path = item.path / "world.bin"
    if not path.exists():
        return
    data = path.read_bytes()
    revision, = struct.unpack_from("<I", data, 80)
    if revision <= item.revision:
        return
    obj = linked_objects()[item.key]
    if obj.mode not in {'OBJECT','EDIT'} or item.awaiting:
        return
    if obj.mode=='EDIT':
        obj.update_from_editmode()
        bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    if (obj.parent or obj.constraints or obj.animation_data or item.reply.startswith("Blocked")
            or payload(item, obj, graph) != item.last):
        raise ValueError(tr("Both sides changed. Sync paused. Save a copy and reopen.",
                            "两端均有修改，已暂停同步。请另存副本后重新连接。"))
    state["sending"] = True
    try:
        obj.matrix_world = ee.read_pose(data[:80])
        bpy.context.view_layer.update()
        item.last = payload(item, obj, bpy.context.evaluated_depsgraph_get())
        item.revision = revision
        status(tr("Updated from Unreal", "已接收 UE 变换"))
    finally:
        state["sending"] = False


def reusable():
    clean_dirty = not bpy.data.is_dirty or (bpy.app.background and bpy.app.version < (5, 1, 0))
    return (clean_dirty and bpy.context.mode == 'OBJECT'
            and Path(bpy.data.filepath) == folder / (name + ".blend")
            and Path(bpy.data.filepath).is_file() and len(bpy.data.scenes) == 1
            and len(bpy.data.objects) == count and not state.get("conflict")
            and not any(i.awaiting or i.reply.startswith("Blocked") for i in links))


def decline_switch(target):
    publish("declined", b"1", target)
    status(tr("Keep editing · Save in Object Mode before switching",
              "已保留当前编辑，请回到物体模式保存后再切换"), True)
    return .25


def switch_session():
    global folder
    available = folder / "available"
    request = folder / "next"
    if not request.exists():
        if reusable():
            if not available.exists() or time.time() - available.stat().st_mtime > 1:
                available.touch()
        else:
            available.unlink(missing_ok=True)
        return .4
    try:
        key = request.read_text(encoding="ascii").strip()
    except OSError:
        return .25
    if len(key)!=32 or not all(c in "0123456789abcdefABCDEF" for c in key):
        return .4
    target = folder.parent / key
    request.unlink(missing_ok=True)
    available.unlink(missing_ok=True)
    if not reusable() or (target / "closed").exists():
        return decline_switch(target)
    try:
        old = linked_objects()
        graph = bpy.context.evaluated_depsgraph_get()
        if any(payload(item, old[item.key], graph) != item.saved for item in links):
            return decline_switch(target)
    except Exception:
        return decline_switch(target)
    try:
        state.update(sending=True, due=0)
        bpy.context.scene.emb_live = False
        for obj in old.values():
            bpy.data.objects.remove(obj, do_unlink=True)
        folder = target
        open_session()
        if not bpy.app.background:
            bpy.app.timers.register(focus, first_interval=.3)
        status(tr("Connected", "已连接"))
    except Exception:
        publish("error.txt", traceback.format_exc().encode(), target)
        publish("failed", b"1", target)
        status(tr("Failed to load selection", "载入选中物件失败"), True)
        return None
    finally:
        state["sending"] = False
    return .25


def sync_selection():
    marker=folder/"select"
    if count<2 or not bpy.context.scene.emb_selection:
        marker.unlink(missing_ok=True)
        state["mask"]=None
        return
    if bpy.context.mode!='OBJECT':
        return
    if not marker.exists():
        marker.touch()
    objects=linked_objects()
    ordered=[objects[item.key] for item in links]
    current="".join("1" if obj.select_get() else "0" for obj in ordered)
    if state.get("mask") and current!=state["mask"]:
        publish("selection.in",(uuid.uuid4().hex+":"+current).encode())
        state["mask"]=current
        return
    src=folder/"selection.out"
    if not src.exists() or src.stat().st_mtime_ns==state.get("selection_stamp"):
        state["mask"]=current
        return
    stamp=src.stat().st_mtime_ns
    mask=src.read_text(encoding="ascii")
    if len(mask)!=count or not set(mask)<={"0","1"}:
        return
    for obj,bit in zip(ordered,mask):
        obj.select_set(bit=="1")
    if "1" in mask:
        bpy.context.view_layer.objects.active=ordered[mask.index("1")]
    state.update(mask=mask,selection_stamp=stamp)


def poll():
    if (folder / "closed").exists():
        if not state.get("idle"):
            status(tr("Disconnected", "已断开连接"))
            state.update(idle=True, due=0)
        return switch_session()
    try:
        sync_selection()
    except (OSError,ValueError,RuntimeError) as exc:
        status(str(exc),True)
    live = (not free_edition) and bpy.context.scene.emb_live
    marker = folder / "live"
    if live and not state.get("conflict"):
        if not marker.exists():
            marker.touch()
    else:
        marker.unlink(missing_ok=True)
        state["due"] = 0
    updated = False
    for item in links:
        path = item.path / "status.txt"
        try:
            stamp = path.stat().st_mtime_ns
            if stamp != item.stamp:
                reply = path.read_text(encoding="utf8")
                if reply:
                    item.stamp, item.reply = stamp, reply
                    item.awaiting = False
                    updated = True
        except OSError:
            pass
    if updated:
        errors = [i.name + " · " + i.reply for i in links if i.reply.startswith("Blocked")]
        status(errors[0] if errors else tr("Synced", "已同步") if len(links)>1 else links[0].reply, bool(errors))
    if live and not state.get("conflict"):
        for item in links:
            try:
                receive_geometry(item)
                if mode=="UNIQUE":
                    receive_pose(item)
            except OSError:
                continue
            except Exception as exc:
                state.update(conflict=str(exc), due=0)
                break
    if state.get("conflict"):
        status(state["conflict"], True)
    elif state["due"] and time.monotonic() >= state["due"]:
        send()
    if (folder / "next").exists():
        return switch_session()
    return .25


class EMB_OT_Send(bpy.types.Operator):
    bl_idname = "emb.send"
    bl_label = tr("Send to Unreal", "立即同步到 UE")
    bl_description = "Send the evaluated local mesh without saving the Blender file"

    def execute(self, context):
        send(force=True)
        return {'FINISHED'}


class EMB_PT_Link(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Easy Edit"
    bl_label = "Easy Edit"

    def draw(self, context):
        ui = self.layout
        if state.get("idle"):
            ui.label(text=tr("Disconnected", "已断开连接"), icon='UNLINKED')
            return
        title = name if count==1 else tr(f"{count} linked meshes", f"已关联 {count} 个网格")
        ui.label(text=title, icon='MESH_DATA')
        if mode=="ORIGINAL":
            ui.label(text=tr("Edits affect every instance", "修改会影响全部引用"), icon='ERROR')
        else:
            scope = tr("Only this actor", "仅编辑此物件") if count==1 else tr("Only changed objects", "仅回传改过的物件")
            ui.label(text=scope, icon='LINKED')
        controls = ui.column()
        controls.enabled = not state.get("conflict")
        action = controls.row()
        action.scale_y = 1.35
        action.operator("emb.send", icon='EXPORT')
        if free_edition:
            ui.label(text=tr("Live & materials: Easy Edit Pro", "实时联动与贴图同步需 Easy Edit Pro"), icon='INFO')
        else:
            controls.prop(context.scene, "emb_live", text=tr("Live sync · Two-way transforms", "实时同步 · 双向变换") if mode=="UNIQUE" else tr("Live mesh updates", "实时回传网格"))
        if count>1:
            controls.prop(context.scene, "emb_selection", text=tr("Sync selection","同步选择"))
        ui.separator()
        import textwrap
        msg = state["message"]
        if msg.startswith("OK | "):
            msg = tr("Synced", "已同步")
        for line in textwrap.wrap(msg, max(16, int(context.region.width / (15 if zh else 8)))):
            ui.label(text=line, icon='ERROR' if state["error"] else 'INFO')
        ui.label(text=tr("Ctrl+S · Save and sync", "Ctrl+S 保存并同步"))


def header_hint(self, context):
    if (folder / "closed").exists():
        self.layout.label(text=tr("UE disconnected", "UE 已断开"), icon='UNLINKED')
        return
    row = self.layout.row(align=True)
    if free_edition:
        label = tr("UE · Free", "UE · 免费版")
    else:
        label = tr("UE · Unique", "UE · 独立") if mode == "UNIQUE" else tr("UE · Original", "UE · 原件")
    if count>1:
        label = f"Easy Edit  ·  {count}"
    row.popover(panel="EMB_PT_Link", text=label, icon='ERROR' if state["error"] else 'LINKED')
    row = row.row(align=True)
    row.enabled = not state.get("conflict")
    if not free_edition:
        row.prop(context.scene, "emb_live", text=tr("Live", "实时"), toggle=True)
    row.operator("emb.send", text="", icon='EXPORT')


def focus():
    for area in bpy.context.screen.areas:
        if area.type != 'VIEW_3D':
            continue
        space = area.spaces.active
        if "--factory-startup" in sys.argv:
            space.shading.type = 'SOLID'
            space.shading.color_type = 'VERTEX'
            space.overlay.show_floor = False
            space.show_region_ui = False
        region = next(r for r in area.regions if r.type == 'WINDOW')
        with bpy.context.temp_override(area=area, region=region):
            bpy.ops.view3d.view_selected(use_all_regions=False)



def open_session():
    global count, links, mode, name, zh, free_edition
    state.update(idle=False, due=0, conflict=None, mask=None, selection_stamp=None)
    bpy.context.scene.emb_selection=False
    zh = (folder / "zh").exists()
    free_edition = (folder / "free").exists()
    count = int((folder / "count").read_text()) if (folder / "count").exists() else 1
    links = [Link(folder / str(i)) for i in range(count)] if count>1 else [Link(folder)]
    mode = links[0].mode
    name = links[0].name if count==1 else "EasyEdit_Selection"
    bpy.context.view_layer.update()
    result = bpy.ops.wm.save_as_mainfile(filepath=str(folder / (name + ".blend")), compress=True, relative_remap=False)
    if 'FINISHED' not in result:
        raise RuntimeError("Could not save the new Blender session")
    initial = linked_objects()
    for item in links:
        item.start = initial[item.key].matrix_world.copy()
        item.saved = item.last = payload(item, initial[item.key], bpy.context.evaluated_depsgraph_get())
    publish("loaded", str(os.getpid()).encode())


def detach_on_load(*args):
    if not bpy.app.background:
        bpy.types.VIEW3D_HT_header.remove(header_hint)
    for cls in (EMB_PT_Link, EMB_OT_Send):
        bpy.utils.unregister_class(cls)
    del bpy.types.Scene.emb_live
    del bpy.types.Scene.emb_selection
    publish("detached", b"1")


try:
    if bpy.data.filepath or (folder/"closed").exists():
        raise RuntimeError("A clean Blender process is required")
    if reuse_window:
        if bpy.data.is_dirty or bpy.data.objects or len(bpy.data.scenes)!=1:
            raise RuntimeError("The Blender window is no longer empty")
    elif "--factory-startup" in sys.argv and set(bpy.data.objects.keys())=={"Cube","Light","Camera"}:
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.object.delete(use_global=False)
    elif "--easy-edit-launch" in sys.argv:
        # Reset only the new process's data, retaining loaded preferences and UI.
        bpy.ops.wm.read_homefile(use_empty=True, load_ui=False, use_splash=False)
    else:
        raise RuntimeError("Start this session from Easy Edit")
    if bpy.data.objects or bpy.data.filepath or len(bpy.data.scenes)!=1:
        raise RuntimeError("Could not create an empty editing scene")
    bpy.utils.register_class(EMB_OT_Send)
    bpy.utils.register_class(EMB_PT_Link)
    bpy.types.Scene.emb_selection = bpy.props.BoolProperty(default=False)
    bpy.types.Scene.emb_live = bpy.props.BoolProperty(default=False)
    open_session()
    bpy.app.handlers.save_post.append(send)
    bpy.app.handlers.depsgraph_update_post.append(changed)
    bpy.app.handlers.load_pre.append(detach_on_load)
    if not bpy.app.background:
        bpy.types.VIEW3D_HT_header.prepend(header_hint)
        bpy.app.timers.register(focus, first_interval=.45)
        bpy.app.timers.register(poll, first_interval=.3)

except Exception:
    publish("error.txt", traceback.format_exc().encode())
    publish("failed", b"1")
    raise
