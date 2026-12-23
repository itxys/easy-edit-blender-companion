# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = {"name": "Easy Edit", "author": "Easy Edit", "version": (1, 0, 0),
           "blender": (4, 2, 0), "location": "View3D > Sidebar > Easy Edit", "category": "Import-Export"}

import bpy
import runpy
import sys
import json
import os
import re
import struct
import time
import uuid
from pathlib import Path
from mathutils import Matrix, Quaternion

header = struct.Struct("<5i")
point = struct.Struct("<3f")
index = struct.Struct("<i")
magic = 0x31424D45
pose = struct.Struct("<10d")


def write_pose(matrix):
    p, q, scale = matrix.decompose()
    recon = Matrix.LocRotScale(p, q, scale)
    if any(abs(a-b)>1e-5 for row, other in zip(matrix, recon) for a,b in zip(row,other)):
        raise ValueError("Shear is unsupported")
    return pose.pack(p.x*100, -p.y*100, p.z*100, -q.x, q.y, -q.z, q.w, *scale)


def read_pose(data):
    x,y,z,i,j,k,w,sx,sy,sz = pose.unpack(data)
    return Matrix.LocRotScale((x*.01,-y*.01,z*.01), Quaternion((w,-i,j,-k)), (sx,sy,sz))


def pack_mesh(mesh, color):
    uv_count = max(1, len(mesh.uv_layers))
    if not mesh.polygons or uv_count>8 or len(mesh.materials)>256:
        raise ValueError("Expected faces, up to 8 UV layers and 256 materials")
    mesh.calc_loop_triangles()
    triangles = mesh.loop_triangles
    corner = struct.Struct("<i" + "f" * (7 + 2 * uv_count))
    size = header.size + point.size * len(mesh.vertices) + len(triangles) * (4 + 3 * corner.size)
    if size > 256 * 1024 * 1024:
        raise ValueError("Transfer exceeds 256 MB")
    data = bytearray(size)
    header.pack_into(data, 0, magic, len(mesh.vertices), len(triangles), uv_count, max(1, len(mesh.materials)))
    import numpy as np

    def read(items, prop, width, dtype=np.float32):
        values = np.empty(len(items)*width, dtype=dtype)
        items.foreach_get(prop, values)
        return values.reshape(len(items),width)

    positions = np.frombuffer(data, '<f4', len(mesh.vertices)*3, header.size).reshape(-1,3)
    mesh.vertices.foreach_get("co", positions.ravel())
    positions *= (100,-100,100)
    # EMB1 interleaves material indices with three corner records per triangle.
    records = np.frombuffer(data, '<f4', offset=header.size+positions.nbytes).reshape(len(triangles),-1)
    records.view('<i4')[:,0] = read(triangles, "material_index", 1, np.int32)[:,0]
    corners = records[:,1:].reshape(len(triangles),3,corner.size//4)
    loops = read(triangles, "loops", 3, np.int32)
    vertices = read(mesh.loops, "vertex_index", 1, np.int32)[:,0][loops]
    corners.view('<i4')[:,:,0] = vertices
    corners[:,:,1:4] = read(mesh.corner_normals, "vector", 3)[loops]
    corners[:,:,2] *= -1
    if color:
        indices = loops if color.domain == 'CORNER' else vertices
        corners[:,:,4:8] = read(color.data, "color", 4)[indices]
    else:
        corners[:,:,4:8] = 1
    for i,layer in enumerate(mesh.uv_layers):
        uv = corners[:,:,8+2*i:10+2*i]
        uv[:] = read(layer.uv, "vector", 2)[loops]
        uv[:,:,1] = 1-uv[:,:,1]
    return data



def tr(en, zh):
    return zh if bpy.app.translations.locale.startswith("zh") else en


def receivers():
    result = {}
    for marker in (Path(os.environ["LOCALAPPDATA"]) / "EasyEdit").glob("*/active"):
        try:
            if time.time() - marker.stat().st_mtime < 10:
                label = marker.read_text(encoding="utf8")
                if label:
                    result[marker.parent] = label
        except OSError:
            continue
    return result


channels = ("Base Color", "Roughness", "Metallic", "Normal", "AO")
material_header = struct.Struct("<II")
channel_header = struct.Struct("<II4f")
material_magic = 0x31504245
max_material_bytes = 1024 * 1024 * 1024
max_texture_size = 8192


def image_pixels(image, channel, component=None):
    """Extract uncompressed BGRA8 texture pixels for a material channel."""
    import numpy as np
    x,y = image.size
    if not x or not y or max(x,y)>max_texture_size or image.source not in {'FILE','GENERATED'}:
        raise ValueError(tr(f"Use single images up to {max_texture_size} pixels",
                            f"单张贴图尺寸不能超过 {max_texture_size} 像素"))
    pixels = np.empty(x*y*4, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    pixels = pixels.reshape(y,x,4)[::-1]
    if component is not None:
        pixels[:,:,:3] = pixels[:,:,component:component+1].copy()
        pixels[:,:,3] = 1
    elif channel == "Base Color":
        rgb = pixels[:,:,:3].clip(0,1)
        pixels[:,:,:3] = np.where(rgb<=.0031308, rgb*12.92, 1.055*rgb**(1/2.4)-.055)
    elif channel == "Normal":
        pixels[:,:,1] = 1-pixels[:,:,1]
    return (pixels[:,:,[2,1,0,3]].clip(0,1)*255+.5).astype('uint8').tobytes()


def pack_materials(obj):
    """Serialize all Principled BSDF material slots and textures into an uncompressed .pbr payload."""
    if not any(slot.material for slot in obj.material_slots):
        return None
    if len(obj.material_slots)>64:
        raise ValueError(tr("Material transfer supports up to 64 slots", "单物体材质槽最多支持 64 个"))
    data = bytearray(material_header.pack(material_magic,len(obj.material_slots)))
    for slot in obj.material_slots:
        mat = slot.material
        data.extend(index.pack(int(bool(mat))))
        if not mat:
            continue
        tree = mat.node_tree
        shader = next((n for n in tree.nodes if n.type=='BSDF_PRINCIPLED'),None) if tree else None
        for key in channels:
            inp = shader.inputs.get(key) if shader else None
            node = inp.links[0].from_node if inp and inp.is_linked else None
            component = None
            if key in ("Roughness","Metallic") and node:
                if node.type=='SEPARATE_COLOR' and node.mode=='RGB' and node.inputs[0].is_linked:
                    component = list(node.outputs).index(inp.links[0].from_socket)
                    node = node.inputs[0].links[0].from_node
                elif node.type=='TEX_IMAGE' and inp.links[0].from_socket.name=='Alpha':
                    component = 3
            if key=="AO" and tree:
                node = tree.nodes.get("EE_AO")
                component = 0
            if key=="Normal" and node and node.type=='NORMAL_MAP':
                color = node.inputs['Color']
                node = color.links[0].from_node if color.is_linked else None
            image = node.image if node and node.type=='TEX_IMAGE' else None
            value = (mat.diffuse_color if key=="Base Color" else getattr(mat,key.lower(),1.0))
            if inp and key!="Normal":
                value = inp.default_value
            rgba = tuple(value) if key=="Base Color" else (float(value),)*3+(1.,)
            x,y = image.size if image else (0,0)
            if len(data)+24+x*y*4 > max_material_bytes:
                raise ValueError(tr("Material transfer exceeds 1 GiB", "材质贴图总传输体积超过 1 GiB 上限"))
            data.extend(channel_header.pack(x,y,*rgba))
            if image:
                data.extend(image_pixels(image,key,component))
    return data


def import_materials(mesh, path):
    """Import uncompressed .pbr material channels and textures into Blender materials."""
    if not path.exists():
        return
    import numpy as np
    with path.open('rb') as stream:
        if material_header.unpack(stream.read(8)) != (material_magic,len(mesh.materials)):
            raise ValueError("Material slot mismatch")
        for mat in mesh.materials:
            if not index.unpack(stream.read(4))[0]:
                continue
            if not mat.use_nodes:
                mat.use_nodes=True
            tree=mat.node_tree
            shader=next(n for n in tree.nodes if n.type=='BSDF_PRINCIPLED')
            for i,key in enumerate(channels):
                x,y,r,g,b,a=channel_header.unpack(stream.read(24))
                if x>max_texture_size or y>max_texture_size:
                    raise ValueError("Invalid texture size")
                if key=="Base Color":
                    shader.inputs[key].default_value=(r,g,b,a)
                    mat.diffuse_color=(r,g,b,a)
                elif key in ("Roughness","Metallic"):
                    shader.inputs[key].default_value=r
                if not x:
                    continue
                pixels=np.frombuffer(stream.read(x*y*4),dtype='uint8').reshape(y,x,4)[::-1,:,[2,1,0,3]].astype('float32')/255
                if key=="Base Color":
                    rgb=pixels[:,:,:3]
                    pixels[:,:,:3]=np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)
                elif key=="Normal":
                    pixels[:,:,1]=1-pixels[:,:,1]
                image=bpy.data.images.new(mat.name+"_"+key,x,y,alpha=True)
                if key!="Base Color":
                    image.colorspace_settings.name='Non-Color'
                image.pixels.foreach_set(pixels.ravel())
                image.update()
                image.pack()
                node=tree.nodes.new("ShaderNodeTexImage")
                node.image=image
                node.location=(-850,-i*330)
                node.name="EE_"+key
                if key=="AO":
                    continue
                output=node.outputs["Color"]
                if key=="Normal":
                    normal=tree.nodes.new("ShaderNodeNormalMap")
                    normal.location=(-480,-i*330)
                    tree.links.new(output,normal.inputs["Color"])
                    output=normal.outputs["Normal"]
                tree.links.new(output,shader.inputs[key])


def object_id(obj, owners):
    key = obj.get("easy_edit_id", "")
    if not isinstance(key,str) or not re.fullmatch("[a-f0-9]{32}",key):
        key = uuid.uuid4().hex
        obj["easy_edit_id"] = key
    elif len(owners.get(key, ())) > 1:
        if obj.name!=obj.get("ee_original") and obj.get("ee_original") in owners[key]:
            key = uuid.uuid4().hex
            obj["easy_edit_id"] = key
        elif obj.name!=obj.get("ee_original"):
            raise ValueError("Ambiguous duplicated link. Clear easy_edit_id on the copy.")
    obj["ee_original"] = obj.name
    return key


def pack_details(obj, graph, hulls):
    nanite = bool(obj.get("ee_nanite",False))
    lods = [bpy.context.scene.objects.get(f"{obj.name}_LOD{i}") for i in range(1,8)]
    if not hulls and not any(lods) and not nanite:
        return None
    while lods and not lods[-1]:
        lods.pop()
    if not all(lods) or len(hulls)>64:
        raise ValueError("Use consecutive _LOD1 to _LOD7 and up to 64 UCX hulls")
    inv = obj.evaluated_get(graph).matrix_world.inverted()
    data=bytearray(struct.pack("<3i",nanite,len(hulls),len(lods)))
    for child in hulls+lods:
        evaluated=child.evaluated_get(graph)
        try:
            mesh=evaluated.to_mesh(preserve_all_data_layers=True,depsgraph=graph)
            transform=inv @ evaluated.matrix_world
            mesh.transform(transform)
            if child in hulls:
                if not 4<=len(mesh.vertices)<=1024:
                    raise ValueError("Each UCX hull requires 4–1024 vertices")
                data.extend(index.pack(len(mesh.vertices)))
                for vertex in mesh.vertices:
                    x,y,z=vertex.co
                    data.extend(point.pack(100*x,-100*y,100*z))
            else:
                if transform.to_3x3().determinant()<0:
                    mesh.flip_normals()
                block=pack_mesh(mesh,mesh.color_attributes.active_color)
                data.extend(index.pack(len(block)))
                data.extend(block)
            if len(data)>256*1024*1024:
                raise ValueError("LOD and collision payload exceeds 256 MiB")
        finally:
            evaluated.to_mesh_clear()
    return data


def snapshot(obj):
    if obj.mode == 'EDIT':
        obj.update_from_editmode()
    graph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(graph)
    transform = write_pose(evaluated.matrix_world)
    try:
        mesh = evaluated.to_mesh(preserve_all_data_layers=True, depsgraph=graph)
        data = pack_mesh(mesh, mesh.color_attributes.active_color)
    finally:
        evaluated.to_mesh_clear()
    return transform, data


def queue(obj, folder, order, master, parent, key, hulls, link=None, sample=None):
    transform, data = sample or snapshot(obj)
    graph = bpy.context.evaluated_depsgraph_get()
    label = re.sub(r"[^\w]", "_", obj.name)[:48] or "Mesh"
    nonce = uuid.uuid4().hex[8:]
    if link:
        nonce = "live"+nonce[4:]
    path = folder / f"{order:08x}{nonce}_{key}_{label}.send"
    tmp = path.with_suffix(".tmp")
    materials = None if master or sample else pack_materials(obj)
    details = None if master or sample else pack_details(obj, graph, hulls)
    created = [tmp]
    try:
        with tmp.open("wb") as stream:
            stream.write(transform)
            stream.write(data)
        ref = (master+"|"+parent).encode("ascii") if master or parent else None
        request = None
        if link:
            link.base.with_suffix(".pulse").touch()
            request = f"{link.base.name}:{link.version}".encode()
            link.last = (transform, data)
        for suffix, payload in ((".link",request),(".ref",ref),(".pbr",materials),(".details",details)):
            if payload:
                sidecar = Path(str(path)+suffix)
                created.append(sidecar)
                sidecar.write_bytes(payload)
        tmp.replace(path)
    except OSError:
        for part in created:
            part.unlink(missing_ok=True)
        raise
    return Path(str(path) + ".result")


pending = {}
results = {}
automation = None
preview = None
preferred_target = ""


def selected_target(targets):
    """Resolve the active UE target folder when 1 receiver is open or the user picked one explicitly."""
    if len(targets) == 1:
        folder = next(iter(targets))
        return folder, targets[folder]
    if preferred_target:
        for folder, label in targets.items():
            if str(folder) == preferred_target:
                return folder, label
    return None, ""


def visible_meshes(context):
    return [o for o in context.visible_objects if o.type == 'MESH'
            and not o.name.startswith('UCX_') and not re.search(r'_LOD[1-7]$',o.name)]


def get_status():
    global preview
    meshes = visible_meshes(bpy.context)
    targets = receivers()
    selected = [obj.name for obj in meshes if obj.select_get()]
    visible = [obj.name for obj in meshes]
    signature = (bpy.context.scene.as_pointer(),tuple(targets.items()),tuple(selected),
                 tuple((o.name,o.as_pointer(),o.data.as_pointer()) for o in meshes))
    if not preview or preview[0]!=signature:
        preview = (signature,uuid.uuid4().hex)
    return dict(selected=selected, visible=visible, targets=list(targets.values()),
                preview=preview[1], pending=[item[0] for item in pending.values()],
                results=dict(results), error=failure)


def dispatch(request):
    global preview
    action=request.get("action")
    status=get_status()
    if action=="status":
        return status
    if action not in {"selected","all"}:
        return {"error":"Unsupported action"}
    if status["pending"] or len(status["targets"])!=1 or request.get("preview")!=status["preview"]:
        return {"error":"Refresh preview. Selection or receiver changed, unavailable or busy."}
    preview=None
    result=bpy.ops.easy_edit.send(all_visible=action=="all")
    return {"queued":'FINISHED' in result,"status":get_status()}


def automation_tick():
    if not automation:
        return None
    (automation/"active").touch()
    for path in automation.glob("*.request"):
        if not re.fullmatch("[a-f0-9]{32}",path.stem):
            continue
        try:
            if path.stat().st_size>1024 or time.time()-path.stat().st_mtime>8:
                reply={"error":"Invalid or expired request"}
            else:
                request=json.loads(path.read_text(encoding="utf8"))
                path.unlink()
                reply=dispatch(request)
        except Exception as exc:
            reply={"error":str(exc)}
        path.unlink(missing_ok=True)
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(reply),encoding="utf8")
        tmp.replace(path.with_suffix(".response"))
        break
    return .4


@bpy.app.handlers.persistent
def disable_automation(*args):
    global automation,preview
    if automation:
        (automation/"active").unlink(missing_ok=True)
    automation=preview=None
    if bpy.app.timers.is_registered(automation_tick):
        bpy.app.timers.unregister(automation_tick)


class EE_OT_Automation(bpy.types.Operator):
    bl_idname="easy_edit.automation"
    bl_label="Easy Edit · Local automation"
    bl_description="Allow local programs to list visible meshes and send them to UE until this file closes"

    def execute(self,context):
        global automation
        if automation:
            disable_automation()
        else:
            automation=Path(os.environ["LOCALAPPDATA"])/"EasyEdit"/"Automation"/uuid.uuid4().hex
            automation.mkdir(parents=True)
            bpy.app.timers.register(automation_tick)
        return {'FINISHED'}

message = ""
failure = ""


live_links = {}
live_due = 0
syncing = False


class LiveLink:
    def __init__(self, folder, obj):
        self.base = folder / uuid.uuid4().hex
        self.version = "new"
        self.scene = bpy.context.scene.session_uid
        self.uid = obj.session_uid
        self.pulse = 0


def stop_link(key):
    link = live_links.pop(key)
    link.base.with_suffix(".pulse").unlink(missing_ok=True)


@bpy.app.handlers.persistent
def clear_live(*args):
    global live_due
    for key in list(live_links):
        stop_link(key)
    live_due = 0
    if args:
        global message, failure
        message = failure = ""
        pending.clear()
        if bpy.app.timers.is_registered(refresh):
            bpy.app.timers.unregister(refresh)


@bpy.app.handlers.persistent
def live_changed(scene, graph):
    global live_due
    if live_links and not syncing and any(u.is_updated_geometry or u.is_updated_transform for u in graph.updates):
        live_due = time.monotonic()+.55


def receive_live(obj, link, path, sample):
    import numpy as np
    packet = path.read_bytes()
    version, = struct.unpack_from("<i",packet,len(packet)-4)
    if version != link.version+1 or sample != link.last:
        raise ValueError(tr("Both sides changed. Live stopped.", "两端均有修改，Live 已停止"))
    if not np.isfinite(np.frombuffer(packet,'<f8',count=10)).all():
        raise ValueError("Invalid UE transform")
    mesh = obj.data
    old_pose = obj.matrix_world.copy()
    coords = None
    if len(packet)>84:
        data = packet[80:-4]
        local = sample[1]
        error = tr("Incompatible UE geometry. Live stopped.", "UE 网格不兼容，Live 已停止")
        if obj.modifiers or mesh.shape_keys or len(data)!=len(local) or data[:20]!=local[:20]:
            raise ValueError(error)
        _,nv,nt,nu,_ = header.unpack_from(data)
        if nv!=len(mesh.vertices):
            raise ValueError(error)
        # Keep native quads, UVs, attributes and material slots intact.
        def records(buf):
            return np.frombuffer(buf,'<u4',offset=20+12*nv).reshape(nt,-1)
        coords = np.frombuffer(data,'<f4',count=nv*3,offset=20).copy()
        coords.reshape(-1,3)[:] *= (.01,-.01,.01)
        if not np.isfinite(coords).all():
            raise ValueError(error)
        # Moving a corner can flip Blender's quad diagonal. Validate the
        # triangulation at the incoming positions before touching the original.
        probe = mesh.copy()
        try:
            probe.vertices.foreach_set("co",coords)
            probe.update()
            local = pack_mesh(probe,probe.color_attributes.active_color)
        finally:
            bpy.data.meshes.remove(probe)
        before, after = records(local), records(data)
        stride = 8+2*nu
        if not np.array_equal(before[:,0],after[:,0]):
            raise ValueError(error)
        for i in range(3):
            start = 1+i*stride
            if not np.array_equal(before[:,start],after[:,start]) or not np.array_equal(
                    before[:,start+4:start+stride],after[:,start+4:start+stride]):
                raise ValueError(error)
        original = np.empty_like(coords)
        mesh.vertices.foreach_get("co",original)
    try:
        if coords is not None:
            mesh.vertices.foreach_set("co",coords)
            mesh.update()
        obj.matrix_world = read_pose(packet[:80])
        bpy.context.view_layer.update()
        link.last = snapshot(obj)
        path.unlink()
        link.version = version
    except Exception:
        obj.matrix_world = old_pose
        if coords is not None:
            mesh.vertices.foreach_set("co",original)
            mesh.update()
        raise


def live_tick():
    global live_due, syncing, failure, message
    if not live_links:
        return None
    now = time.monotonic()
    targets = receivers()
    due = live_due and now>=live_due and not pending
    if due:
        live_due = 0
    syncing = True
    try:
        objects = {}
        for o in bpy.context.scene.objects:
            key = o.get("easy_edit_id")
            if isinstance(key,str) and key in live_links:
                objects[key] = None if key in objects else o
        for key,link in list(live_links.items()):
            try:
                obj = objects.get(key)
                if link.base.parent not in targets or link.scene!=bpy.context.scene.session_uid:
                    raise ValueError(tr("Disconnected", "已断开连接"))
                if (not obj or obj.session_uid!=link.uid or obj.type!='MESH' or obj.parent or obj.constraints
                        or obj.animation_data or obj.data.users>1):
                    raise ValueError(tr("Object link changed. Live stopped.", "物件关联已变更，Live 已停止"))
                if now>=link.pulse:
                    link.base.with_suffix(".pulse").touch()
                    link.pulse = now+2
                if link.file in pending:
                    continue
                if not link.base.with_suffix(".connected").exists():
                    raise ValueError(tr("Live unavailable. Send manually.", "当前连接不支持 Live，请手动发送"))
                back = link.base.with_suffix(".back")
                if obj.mode not in {'EDIT','OBJECT'} or not obj.visible_get():
                    continue
                if back.exists():
                    if obj.mode=='OBJECT':
                        receive_live(obj,link,back,snapshot(obj))
                elif due:
                    sample = snapshot(obj)
                    if sample != link.last:
                        link.file = queue(obj,link.base.parent,0,"","",key,[],link,sample)
                        pending[link.file] = (obj.name,now+60)
                        if not bpy.app.timers.is_registered(refresh):
                            bpy.app.timers.register(refresh,first_interval=.3)
            except Exception as exc:
                stop_link(key)
                failure = message = str(exc)
                print("Easy Edit",failure)
                for window in bpy.context.window_manager.windows:
                    for area in window.screen.areas:
                        if area.type=='VIEW_3D':
                            area.tag_redraw()
    finally:
        syncing = False
    return .25 if live_links else None


class EE_OT_StopLive(bpy.types.Operator):
    bl_idname = "easy_edit.stop_live"
    bl_label = "Stop Live"

    def execute(self, context):
        global message, failure
        clear_live()
        failure = ""
        message = tr("Live stopped","Live 已停止")
        return {'FINISHED'}


def refresh():
    global message, failure
    for file, (name, deadline) in list(pending.items()):
        try:
            reply = file.read_text(encoding="utf8")
            if not reply:
                continue
            file.unlink(missing_ok=True)
        except OSError:
            if time.monotonic() < deadline:
                continue
            reply = "No reply. Check UE before retrying."
        for key,link in list(live_links.items()):
            if link.file==file:
                if reply.startswith("OK | ") and link.base.with_suffix(".connected").exists():
                    if link.version=="new":
                        link.version = 0
                else:
                    stop_link(key)
        results[name]=reply
        if not reply.startswith("OK | "):
            failure = f"{name}: {reply}"
            print("Easy Edit", failure)
        del pending[file]
    if pending:
        done = len(results)
        total = done + len(pending)
        message = tr(f"Processed · {done}/{total}", f"已处理 · {done}/{total}")
    else:
        message = failure or tr(f"Synced · {len(results)}", f"已同步 · {len(results)}")
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
    return .4 if pending else None


class EE_OT_Send(bpy.types.Operator):
    bl_idname = "easy_edit.send"
    bl_label = "Send to Unreal"
    all_visible: bpy.props.BoolProperty(default=False, options={'SKIP_SAVE'})

    def execute(self, context):
        global message, failure
        targets = receivers()
        folder, _ = selected_target(targets)
        if pending or not folder:
            self.report({'WARNING'}, tr("Choose a receiving UE level and wait for pending sends", "请先选择目标 UE 工程，并等待当前发送完成"))
            return {'CANCELLED'}
        objects = [o for o in visible_meshes(context) if self.all_visible or o.select_get()]
        results.clear()
        if not objects:
            self.report({'WARNING'}, tr("No visible meshes", "没有可发送的可见网格"))
            return {'CANCELLED'}
        failure = ""
        included=set(objects)
        owners, hulls = {}, {}
        for other in bpy.data.objects:
            key = other.get("easy_edit_id")
            if isinstance(key, str):
                owners.setdefault(key, set()).add(other.name)
        for helper in context.scene.objects:
            if helper.type == "MESH" and helper.name.startswith("UCX_"):
                name = helper.name[4:]
                hulls.setdefault(name, []).append(helper)
                stem = re.sub(r"_\d+$", "", name)
                if stem != name:
                    hulls.setdefault(stem, []).append(helper)
        def depth(obj):
            n=0
            while obj.parent in included:
                n+=1
                obj=obj.parent
            return n
        objects.sort(key=lambda o:(depth(o),o.get("easy_edit_id")!=o.data.get("ee_master"),o.name))
        for order,obj in enumerate(objects):
            try:
                key=object_id(obj, owners)
                master=""
                if obj.data.users>1 and not obj.modifiers and not any(s.link=="OBJECT" for s in obj.material_slots):
                    if not obj.data.get("ee_master"):
                        obj.data["ee_master"]=key
                    if obj.data["ee_master"]!=key:
                        master=obj.data["ee_master"]
                parent=object_id(obj.parent, owners) if obj.parent in included else ""
                link = live_links.get(key)
                if link and (link.base.parent!=folder or link.uid!=obj.session_uid or link.base.with_suffix(".back").exists()):
                    raise ValueError("Stop Live before changing target")
                if (not link and obj.data.users==1 and not obj.library and not obj.data.library and not obj.parent and not obj.constraints and
                        not obj.animation_data and not hasattr(bpy.types.Scene,"emb_live")):
                    link = LiveLink(folder,obj)
                file = queue(obj,folder,order,master,parent,key,hulls.get(obj.name, []),link)
                pending[file] = (obj.name, time.monotonic()+60+len(objects))
                if link:
                    link.file = file
                    live_links[key] = link
            except Exception as exc:
                failure = f"{obj.name}: {exc}"
                results[obj.name]=failure
                self.report({'WARNING'}, failure)
        message = tr(f"Waiting for UE · {len(pending)}", f"等待 UE 接收 · {len(pending)}") if pending else failure
        if not pending:
            return {'CANCELLED'}
        if live_links and not bpy.app.timers.is_registered(live_tick):
            bpy.app.timers.register(live_tick,first_interval=.25)
        bpy.app.timers.register(refresh, first_interval=.4, persistent=True)
        return {'FINISHED'}


def offer_empty_window():
    if "--easy-edit-launch" in sys.argv or not os.environ.get("LOCALAPPDATA") or not Path(__file__).with_name("bridge.py").is_file():
        return
    marker = Path(os.environ["LOCALAPPDATA"])/"EasyEdit"/"Idle"/f"{os.getpid()}.idle"
    request = marker.with_suffix(".idle.request")
    # Blender 4.2-5.0 leaves is_dirty True in --background headless tests.
    clean_dirty = not bpy.data.is_dirty or (bpy.app.background and bpy.app.version < (5, 1, 0))
    clean = (not bpy.data.filepath and clean_dirty and not bpy.data.objects
             and len(bpy.data.scenes)==1 and len(bpy.context.window_manager.windows)==1
             and bpy.context.mode=='OBJECT' and not pending and not automation
             and not hasattr(bpy.types.Scene,"emb_live"))
    if not clean:
        marker.unlink(missing_ok=True)
    if request.is_file():
        target = Path(request.read_text(encoding="utf8"))
        request.unlink()
        marker.unlink(missing_ok=True)
        if (time.time()-target.stat().st_mtime>15 or not target.is_absolute() or not re.fullmatch("[a-fA-F0-9]{32}",target.name)
                or target.parent.name!="EasyEdit" or target.parent.parent.name!="Saved"
                or (target/"closed").exists() or (target/"loaded").exists()
                or not ((target/"asset.txt").is_file() or (target/"count").is_file())):
            return
        if not clean:
            (target/"declined").touch()
            return
        runpy.run_path(str(Path(__file__).with_name("bridge.py")),init_globals={"session_folder":target})
    elif clean:
        marker.parent.mkdir(parents=True,exist_ok=True)
        if marker.exists():
            marker.touch()
        else:
            marker.write_text(bpy.app.binary_path,encoding="utf8")


def watch_receivers():
    try:
        offer_empty_window()
    except Exception:
        import traceback
        traceback.print_exc()
    targets = receivers()
    if getattr(watch_receivers, "last", None) != targets:
        watch_receivers.last = targets
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
    return 1.0


def buttons(ui, context):
    meshes = visible_meshes(context)
    selected = sum(o.select_get() for o in meshes)
    for all_visible,count,label,icon in (
        (False,selected,tr("Send Selected to UE","发送选中到 UE"),'EXPORT'),
        (True,len(meshes),tr("Send Visible to UE","发送全部可见到 UE"),'SCENE_DATA')):
        row = ui.row()
        row.enabled = count > 0 and not pending
        row.operator("easy_edit.send", text=f"{label}  ·  {count}", icon=icon).all_visible = all_visible


class EE_OT_SelectTarget(bpy.types.Operator):
    bl_idname = "easy_edit.select_target"
    bl_label = "Select UE Target"
    bl_description = "Select which open Unreal Engine project receives meshes from Blender"
    target: bpy.props.StringProperty()

    def execute(self, context):
        global preferred_target
        preferred_target = self.target
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
        return {'FINISHED'}


class EE_PT_Send(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Easy Edit"
    bl_label = "Easy Edit"

    @classmethod
    def poll(cls, context):
        return not hasattr(bpy.types.Scene, "emb_live")

    def draw(self, context):
        ui = self.layout
        targets = receivers()
        active_folder, active_label = selected_target(targets)
        if len(targets) == 1:
            ui.label(text=active_label, icon='LINKED')
        elif len(targets) > 1:
            if active_folder:
                ui.label(text=active_label, icon='LINKED')
            else:
                ui.label(text=tr("Multiple UE projects open", "检测到多个 UE 工程"), icon='INFO')
            box = ui.box()
            box.label(text=tr("Choose target UE project:", "点击选择目标 UE 工程："))
            for folder, label in sorted(targets.items(), key=lambda kv: kv[1]):
                chosen = (folder == active_folder)
                row = box.row()
                row.operator(
                    "easy_edit.select_target",
                    text=label,
                    icon='RADIOBUT_ON' if chosen else 'RADIOBUT_OFF',
                    depress=chosen,
                ).target = str(folder)
        else:
            ui.label(text=tr("Waiting for Unreal", "等待 UE 连接"), icon='UNLINKED')
            ui.label(text=tr("Requires Easy Edit Pro in UE", "需在 UE 中启用 Easy Edit Pro"))
        col = ui.column(align=True)
        col.scale_y = 1.4
        col.enabled = not pending and bool(active_folder)
        buttons(col, context)
        if live_links:
            ui.operator("easy_edit.stop_live",text=tr("Stop Live","停止实时同步")+f" · {len(live_links)}",icon='PAUSE')
        if automation:
            ui.operator("easy_edit.automation",text=tr("Stop local automation","停止本机自动化"),icon='CANCEL')
        if message and (failure or bool(active_folder)):
            import textwrap
            for line in textwrap.wrap(message, max(20, int(context.region.width/8))):
                ui.label(text=line, icon='ERROR' if failure else 'INFO')


def menu(self, context):
    if hasattr(bpy.types.Scene, "emb_live"):
        return
    self.layout.separator()
    buttons(self.layout, context)


def register():
    bpy.utils.register_class(EE_OT_Automation)
    bpy.app.handlers.load_pre.append(disable_automation)
    bpy.app.handlers.load_pre.append(clear_live)
    bpy.app.handlers.depsgraph_update_post.append(live_changed)
    bpy.utils.register_class(EE_OT_StopLive)
    bpy.utils.register_class(EE_OT_SelectTarget)
    bpy.utils.register_class(EE_OT_Send)
    bpy.utils.register_class(EE_PT_Send)
    bpy.types.VIEW3D_MT_object_context_menu.append(menu)
    if not bpy.app.background:
        bpy.app.timers.register(watch_receivers, persistent=True)


def unregister():
    if os.environ.get("LOCALAPPDATA") and not bpy.app.background:
        (Path(os.environ["LOCALAPPDATA"])/"EasyEdit"/"Idle"/f"{os.getpid()}.idle").unlink(missing_ok=True)
    disable_automation()
    if disable_automation in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(disable_automation)
    bpy.utils.unregister_class(EE_OT_Automation)
    if bpy.app.timers.is_registered(watch_receivers):
        bpy.app.timers.unregister(watch_receivers)
    if bpy.app.timers.is_registered(refresh):
        bpy.app.timers.unregister(refresh)
    pending.clear()
    clear_live()
    if bpy.app.timers.is_registered(live_tick):
        bpy.app.timers.unregister(live_tick)
    bpy.app.handlers.load_pre.remove(clear_live)
    bpy.app.handlers.depsgraph_update_post.remove(live_changed)
    bpy.utils.unregister_class(EE_OT_StopLive)
    bpy.types.VIEW3D_MT_object_context_menu.remove(menu)
    bpy.utils.unregister_class(EE_PT_Send)
    bpy.utils.unregister_class(EE_OT_Send)
    bpy.utils.unregister_class(EE_OT_SelectTarget)
