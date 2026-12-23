"""One session per (scene, output). Handlers only enqueue work. RNA writes
and evaluations run on the main thread, never during drawing or rendering.
"""
import time
from contextlib import nullcontext
import bpy
import numpy as np
from bpy.app.handlers import persistent

from . import config, debug, drawing_writer, edge_split, lineart_source
from .geometry import Batch
from . import style, visibility, fill, preview, palette, dof


class Status:
    IDLE, OK, ERROR = "IDLE", "OK", "ERROR"

    def __init__(self):
        self.status, self.message = self.IDLE, ""
        self.stroke_count = self.point_count = self.unmatched = 0
        self.region_count = self.reduced = 0
        self.sync_time_ms = 0.
        self.sync_count = self.style_count = 0


class Session:
    def __init__(self):
        self.status = Status()
        self.source = lineart_source.Source()
        self.split = edge_split.SplitGeometry()
        self.appearance = drawing_writer.Appearance()
        self.writer = drawing_writer.DrawingWriter()
        self.results = {}
        self.depth = None
        self.graph = self.graph_key = self.graph_color = None
        self.style_signature = self.source_id = None
        self.frame = None
        self.camera_location = self.width_camera = self.width_key = None
        self.membership = None
        self.retry_members = False
        self.pending = self.force = False
        self.hidden = False


_sessions = {}
_remove = set()
_draw_handle = None
_camera_deadline = 0.
_IN_HANDLER = _RENDERING = False
STATUS = Status()  # last operation, retained for existing diagnostic scripts


def _key(p):
    return p.id_data.session_uid, p.output_object.session_uid


def get_session(props=None):
    p = props or config.scene_props()
    if p and p.output_object:
        key = _key(p)
        if key not in _sessions:
            _sessions[key] = Session()
        return _sessions[key]
    return None


def get_status(props=None):
    session = get_session(props)
    return session.status if session else Status()


def note_visibility(p,shown):
    """Keep the last drawing frozen. Invalidate it once on return to view."""
    session = get_session(p)
    if not shown:
        session.hidden = True
        session.pending = False
    elif session.hidden:
        session.hidden = False
        if p.id_data.art_line_sync.realtime:
            session.force = True
        _schedule_deferred_sync()


def source_changed(p):
    if not p.output_object or not p.output_object.get(config.OUTPUT_MARKER):
        return
    key = _key(p)
    if not p.source_object:
        _remove.add(key)
    else:
        _remove.discard(key)
        get_session(p).force = True
    _schedule_deferred_sync()


def remove(p, *, refresh=True):
    obj = p.output_object
    if not obj or not obj.get(config.OUTPUT_MARKER):
        return
    key = _key(p)
    _remove.discard(key)
    scene = p.id_data
    # Never globally delete an output linked into a different scene.
    shared = len(obj.users_scene) > 1
    if shared:
        raise ValueError("输出已链接到多个场景，请先在大纲视图中解除其他场景的链接")
    _sessions.pop(key,None)
    p.output_object = None
    p.source_object = None
    drawing_writer.remove_object(obj)
    if p == scene.art_line:
        for prop in p.bl_rna.properties:
            if prop.identifier != 'rna_type':
                p.property_unset(prop.identifier)
    else:
        for i, other in enumerate(scene.art_lines):
            if p == other:
                scene.art_lines.remove(i)
                break
    if refresh:
        preview.update()
        config.tag_view3d_redraw()


def stop(props=None):
    if props and props.output_object:
        session = get_session(props)
        session.pending = session.force = False
        _schedule_deferred_sync()


def resume(props=None):
    if props and props.output_object:
        get_session(props).force = True
        _schedule_deferred_sync()


def release():
    _sessions.clear()
    _remove.clear()
    preview.clear()


def _is_busy():
    return _IN_HANDLER or _RENDERING or any(bpy.app.is_job_running(job) for job in
        ('RENDER','RENDER_PREVIEW','OBJECT_BAKE','SHADER_COMPILATION','COMPOSITE'))


@persistent
def on_render_pre(*args):
    global _RENDERING
    _RENDERING = True


@persistent
def on_render_post(*args):
    global _RENDERING
    _RENDERING = False


@persistent
def on_depsgraph_update(scene, depsgraph=None):
    if _IN_HANDLER or preview._evaluating or _RENDERING or scene.get("art_line_bake") or not hasattr(scene,"art_line"):
        return
    if not scene.art_line_sync.realtime:
        return
    live = [p for p in config.slots(scene) if p.output_object and p.source_object
            and not getattr(_sessions.get(_key(p)), "hidden", False)]
    if not live:
        return
    mesh = material = light = camera = depsgraph is None
    changed = set()
    moving_camera = False
    if depsgraph:
        for update in depsgraph.updates:
            obj = update.id
            if isinstance(obj, bpy.types.Object):
                if obj.get(config.OUTPUT_MARKER):
                    continue
                if obj.type == 'MESH':
                    mesh |= update.is_updated_geometry or update.is_updated_transform or update.is_updated_shading
                elif obj.type == 'LIGHT':
                    light = True
                elif obj.type == 'CAMERA':
                    camera = True
                    moving_camera |= update.is_updated_transform
                elif obj.type == 'GREASEPENCIL':
                    changed.add(obj.original.session_uid)
            elif isinstance(obj, bpy.types.Mesh):
                mesh = True
            elif isinstance(obj, (bpy.types.NodeTree,bpy.types.Material)):
                material |= not (obj.get("art_line_color") or obj.get("art_line_ink"))
            elif isinstance(obj, bpy.types.Light):
                light = True
            elif isinstance(obj, (bpy.types.Camera,bpy.types.Collection,bpy.types.Scene)):
                camera = True
    if moving_camera and not bpy.app.background:
        global _camera_deadline
        _camera_deadline = time.monotonic() + .12
    for p in live:
        session = _sessions.get(_key(p))
        if not session or session.status.status == Status.ERROR:
            continue
        if mesh:
            session.split.mesh_key = session.split.signature = None
        if mesh or (material and p.fill_enabled):
            session.graph_key = None
        if (camera or mesh or (p.fill_enabled and (material or (light and p.shade_enabled)))
                or p.source_object.session_uid in changed):
            session.pending = True
            _schedule_deferred_sync()


@persistent
def on_frame_change(scene, depsgraph=None):
    if _IN_HANDLER or _RENDERING or preview._evaluating or scene.get('art_line_bake'):
        return
    if not scene.art_line_sync.realtime:
        return
    for p in config.slots(scene):
        if p.output_object and p.source_object:
            session = _sessions.get(_key(p))
            if session and not session.hidden and session.status.status != Status.ERROR:
                session.pending = True
                _schedule_deferred_sync()


def _quality(p):
    return p.id_data.art_line_sync.quality if p.fill_enabled else 'FULL'


def _needs_sync(p):
    if _key(p) in _remove:
        return True
    if not p.source_object or not preview.visible(p):
        return False
    session = _sessions.get(_key(p))
    if session is None:
        return True
    if session.status.status == Status.ERROR and not session.force:
        return False
    if session.force or session.source_id != p.source_object.session_uid:
        return True
    if p.output_object.get(config.PREVIEW_MARKER,'FULL') != _quality(p):
        return True
    return ((p.id_data.art_line_sync.realtime and session.pending) or _style_signature(p) != session.style_signature
            or drawing_writer.appearance_signature(p,p.output_object) != session.appearance.signature)


def on_draw():
    if not preview._evaluating and not _is_busy() and any(_needs_sync(p) for p in config.entries(bpy.context.scene)):
        _schedule_deferred_sync()


def _schedule_deferred_sync():
    if not bpy.app.timers.is_registered(_deferred_sync_timer):
        bpy.app.timers.register(_deferred_sync_timer, first_interval=0.0)


def _dragging(context):
    screen = getattr(context,"screen",None)
    if not screen or screen.is_animation_playing:
        return False
    if time.monotonic() < _camera_deadline:
        return True
    window = getattr(context,"window",None)
    for op in getattr(window,"modal_operators",()):
        name = getattr(op,"bl_idname","") or getattr(getattr(op,"bl_rna",None),"identifier","")
        if "." in name:
            category,action = name.split(".",1)
            name = category.upper()+"_OT_"+action
        if name.startswith(("VIEW3D_OT_rotate","VIEW3D_OT_zoom","VIEW3D_OT_move",
                            "VIEW3D_OT_dolly","VIEW3D_OT_walk","VIEW3D_OT_fly")):
            return True
        if name.startswith("TRANSFORM_OT_") and any(o.type == 'CAMERA' for o in context.selected_objects):
            return True
    return False


def _deferred_sync_timer():
    if preview._evaluating or _is_busy():
        return .1
    dragging = _dragging(bpy.context)
    deferred = False
    scene = bpy.context.scene
    mode = scene.art_line_sync
    # Collection elements can be invalidated on removal. Resolve them fresh.
    for p in list(config.entries(scene))[::-1]:
        if _key(p) in _remove and not p.source_object:
            try:
                remove(p)
            except ValueError as error:
                _fail(get_session(p),error)
    changed = False
    batch = Batch()
    for p in config.entries(scene):
        if _needs_sync(p):
            if dragging and mode.realtime and mode.refresh_mode == 'RELEASE':
                deferred = True
                continue
            changed |= _try_sync(props=p,batch=batch)
    if changed or not deferred:
        preview.update()
    if changed:
        config.tag_view3d_redraw()
    return .04 if deferred else None


def _automatic_source(source):
    return source and any(m.type == 'LINEART' and m.show_viewport and
                          m.source_type in {'SCENE','COLLECTION'} for m in source.modifiers)


def _members(layer):
    # Visibility changes from clean preview must not invalidate membership.
    return frozenset(o.session_uid for o in layer.objects if o.type == 'MESH')


def watch_members():
    """Recover additions/removals even if Blender only updated a hidden source."""
    if _is_busy() or preview._evaluating:
        return
    scene = bpy.context.scene
    if not scene.art_line_sync.realtime:
        return
    members = None
    for p in config.entries(scene):
        if not preview.visible(p) or not _automatic_source(p.source_object):
            continue
        session = _sessions.get(_key(p))
        if session is None:
            _schedule_deferred_sync()
            continue
        if members is None:
            members = _members(bpy.context.view_layer)
        if members != session.membership or session.retry_members:
            session.retry_members = False
            session.force = True
            _schedule_deferred_sync()


def prune():
    # Manual deletion in the outliner bypasses the remove operator.
    if not _sessions:
        return
    scene = bpy.context.scene
    if not scene:
        return
    alive = {_key(p) for p in config.entries(scene)}
    for key in list(_sessions):
        if key[0] == scene.session_uid and key not in alive:
            _sessions.pop(key)
            _remove.discard(key)


@persistent
def on_load_post(*args):
    _sessions.clear()
    _remove.clear()
    resume_from_scene()


def resume_from_scene():
    # Before 1.7 these were per-output ID properties. Use the first binding
    # once, including its implicit defaults if the other bindings disagree.
    for scene in getattr(bpy.data, "scenes", ()):
        if not scene.is_editable or scene.get("art_line_bake"):
            continue
        mode = scene.art_line_sync
        first = next(config.entries(scene), None)
        if not first or not any(key in first for key in ("realtime", "refresh_mode")):
            continue
        if not mode.is_property_set("realtime"):
            mode.realtime = bool(first.get("realtime", True))
        if not mode.is_property_set("refresh_mode"):
            mode.refresh_mode = 'FRAME' if first.get("refresh_mode") == 1 else 'RELEASE'
    if getattr(bpy.context,"scene",None):
        for p in config.entries(bpy.context.scene):
            if p.source_object:
                _schedule_deferred_sync()
                break


def register_handlers():
    global _draw_handle
    for collection, handler in _handler_pairs():
        if handler not in collection:
            collection.append(handler)
    if _draw_handle is None:
        _draw_handle = bpy.types.SpaceView3D.draw_handler_add(on_draw, (), "WINDOW", "PRE_VIEW")
    preview.register()


def unregister_handlers():
    global _draw_handle, _RENDERING
    if bpy.app.timers.is_registered(_deferred_sync_timer):
        bpy.app.timers.unregister(_deferred_sync_timer)
    preview.unregister()
    if _draw_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, "WINDOW")
        _draw_handle = None
    for collection, handler in _handler_pairs():
        if handler in collection:
            collection.remove(handler)
    _RENDERING = False


def _handler_pairs():
    """(处理器列表, 我们的函数) —— 注册 / 注销都用这一份。"""

    return (
        (bpy.app.handlers.depsgraph_update_post, on_depsgraph_update),
        (bpy.app.handlers.frame_change_post, on_frame_change),
        (bpy.app.handlers.load_pre, preview.clear),
        (bpy.app.handlers.load_post, on_load_post),
        (bpy.app.handlers.save_pre, preview.before_save),
        (bpy.app.handlers.save_post, preview.after_save),
        (bpy.app.handlers.save_post_fail, preview.after_save),
        (bpy.app.handlers.render_init, preview.before_render),
        (bpy.app.handlers.render_complete, preview.after_render),
        (bpy.app.handlers.render_cancel, preview.after_render),
        (bpy.app.handlers.render_pre, on_render_pre),
        (bpy.app.handlers.render_post, on_render_post),
        (bpy.app.handlers.render_cancel, on_render_post),
    )


_STYLE_FIELDS = (
    "ink_enabled",
    "line_width",
    "width_mode",
    "screen_width",
    "style_simplify",
    "style_simplify_tolerance",
    "style_resample_spacing",
    "style_smooth",
    "style_smooth_strength",
    "style_smooth_corner_angle",
    "style_jitter",
    "style_prevent_crossing",
    "style_jitter_amount",
    "style_jitter_space",
    "style_jitter_wavelength",
    "style_jitter_detail",
    "style_width_frequency",
    "style_jitter_speed",
    "style_jitter_frame_step",
    "style_animate_jitter",
    "style_break_ends",
    "style_end_probability",
    "style_break_chance",
    "style_break_gap",
    "style_seed",
    "style_taper",
    "style_width_variation",
    "style_min_length",
    "style_depth_width",
    "style_depth_distance",
    "style_depth_near_scale",
    "style_depth_far_scale",
    "max_points",
)


def _fill_signature(p):
    if not p.fill_enabled:
        return (False,)
    light = (p.light_mode,p.shade_normals,p.light_gain,p.shade_threshold,p.shade_factor,
             p.shade_mix,p.light_mix,p.shadow_enabled,p.shadow_mix,p.shadow_factor,tuple(sorted(o.session_uid for o in palette.excluded(p)))) if p.shade_enabled else ()
    return True, p.fill_color_source, tuple(p.fill_default_color), light


def _style_signature(p):
    signature = tuple(getattr(p.settings, name) for name in _STYLE_FIELDS) + _fill_signature(p)
    if p.settings.width_mode == 'SCREEN':
        render = p.id_data.render
        signature += (render.resolution_x, render.resolution_percentage)
    return signature


def _only_screen_width(previous, current):
    i = _STYLE_FIELDS.index("screen_width")
    return (previous is not None and previous[i]!=current[i] and
            previous[:i]==current[:i] and previous[i+1:]==current[i+1:])


def _fail(session, error):
    session.status.status = Status.ERROR
    session.status.message = str(error)
    session.force = session.pending = False
    config.tag_view3d_redraw()
    return False


def _ink(scene, p, session):
    cache = session.split
    settings = p.settings
    session.results[debug.SPLIT] = (cache.positions, cache.counts, cache.edge_ids)
    result = style.apply_style(
        cache.samples,
        cache.counts, settings, cache.frames, camera_location=session.camera_location,
        frame=session.frame[0], subframe=session.frame[1],
        fps=scene.render.fps/max(scene.render.fps_base,1e-6)) if settings.ink_enabled else style.empty_lines()
    if settings.width_mode == 'SCREEN' and result.radii.size:
        camera = session.width_camera
        if camera is None:
            raise ValueError("屏幕线宽需要透视或正交相机")
        _, z = camera.project(result.positions.reshape(-1,3))
        result.radii *= camera.screen_radius(scene,z)
    obj = p.output_object
    session.writer.write(drawing_writer.get_output_drawing(obj),
                         result.positions, result.counts,
                         curve_types=np.ones(len(result.counts),np.int8),
                         radii=result.radii, material_index=0)
    drawing_writer.enforce_output_order(obj)
    session.results[debug.STYLED] = (result.positions,result.counts)
    session.status.region_count = session.status.reduced = 0
    session.status.unmatched = cache.unmatched
    return result


def _sync(scene, p, session, force, batch, quality):
    realtime = scene.art_line_sync.realtime
    obj, source = p.output_object, p.source_object
    status = session.status
    # Files written before 1.5 omitted the default WORLD enum. Do not
    # silently replace the artist's existing stroke width on first load.
    if session.source_id is None and not obj.get("art_line_screen_default") and scene.is_editable:
        if not p.settings.is_property_set("width_mode"):
            p.settings.width_mode = 'WORLD'
        if obj.is_editable:
            obj["art_line_screen_default"] = True
    signature = _style_signature(p)
    edited = signature != session.style_signature
    # Bind a paused project without rebuilding whatever was saved on disk.
    if not realtime and session.source_id is None and not force:
        session.source_id = source.session_uid
        session.style_signature = signature
        session.appearance.signature = drawing_writer.appearance_signature(p,obj)
        return False
    if session.source_id != source.session_uid:
        session.__init__()
        session.source_id = source.session_uid
        status = session.status
        force = True
    session.force = session.pending = False
    if not config.valid_source(source,scene):
        raise ValueError("请选择本场景中带线条画修改器的对象")
    appearance = session.appearance.apply(p,obj)
    if not (realtime or force or edited):
        return appearance
    # A change to region labeling requires fresh source geometry as well.
    # Never project an old snapshot through a new camera.
    color = _fill_signature(p)
    reload = force or realtime or session.source.snapshot is None or session.graph_color != color
    if reload:
        if not any(m.type == 'LINEART' and m.show_viewport for m in source.modifiers):
            raise ValueError("请开启线条画修改器的视口显示")
        if source.name not in bpy.context.view_layer.objects or source.hide_viewport:
            raise ValueError("线条画在当前视图层不可用，请检查集合和显示器开关")
        if _automatic_source(source):
            members = _members(bpy.context.view_layer)
            changed = members != session.membership
            # A mesh can enter the depsgraph before its geometry is ready.
            # Allow one delayed retry on an exception during that transition.
            session.retry_members = changed and session.membership is not None and realtime
            session.membership = members
            if changed or force:
                # A hidden Line Art modifier may otherwise retain its old edges
                # after the depsgraph rebuilt its collection dependencies.
                source.update_tag(refresh={'DATA'})
                bpy.context.view_layer.update()
                force = True
        else:
            session.membership = None
        snapshot = session.source.read(source)
        session.results[debug.RAW] = (snapshot.positions,snapshot.sizes)
    else:
        snapshot = session.source.snapshot
    frame = (scene.frame_current,scene.frame_subframe) if reload else session.frame
    timed = p.settings.style_animate_jitter and frame != session.frame
    geometry = False
    if p.fill_enabled and quality!='INK':
        if reload or session.graph is None or session.graph_color != color:
            cam, meshes, targets = visibility.sources(scene, source,batch=batch)
            if not cam:
                raise ValueError("填充需要相机")
            others, depth = dof.layer_plan(scene,p,cam,targets,batch=batch)
            key = (snapshot, color, depth, frozenset(o.session_uid for o in others), cam.session_uid, cam.data.clip_start, cam.data.clip_end,
                   tuple(map(tuple,cam.matrix_world)), tuple(map(tuple,cam.data.view_frame(scene=scene))),
                   tuple(map(tuple,source.matrix_world)), tuple((o.session_uid,o in targets,o.visible_shadow and not o.hide_render if p.shade_enabled and p.shadow_enabled else None) for o in meshes),
                   palette.lights(p) if p.shade_enabled else (), frame)
            if force or session.graph is None or key != session.graph_key:
                with dof.isolate(others,p.source_object):
                    raw = lineart_source.Source().read(source) if others else snapshot
                    session.graph = visibility.build(scene,source,raw,p,ignore=others,batch=batch,fast=quality=='FAST')
                session.depth = depth
                session.graph_key, session.graph_color = key, color
                geometry = True
        if not (force or geometry or timed or edited):
            return appearance
        if (not force and not geometry and frame == session.frame and
                _only_screen_width(session.style_signature,signature) and
                fill.update_screen_width(obj,session.graph,scene,p.settings,session.depth)):
            session.style_signature = signature
            status.style_count += 1
            return True
        drawing = fill.draw(session.graph,scene,p.settings,frame=frame,depth=session.depth,fast=quality=='FAST')
        # Blender sorts 2D GP objects by origin. Move the origin and compensate
        # local points so the image projection and the user's location stay fixed.
        offset = np.zeros(3)
        if session.depth is not None:
            camera = session.graph.camera
            offset = (camera.origin - camera.axes[:,2]*session.depth).astype(np.float32)
            drawing.lines.positions.reshape(-1,3)[:] -= offset
            for _,_,points in drawing.loops:
                points -= offset
        if not np.allclose(obj.delta_location,offset,rtol=0.,atol=1e-7):
            obj.delta_location = offset
        fill.write(obj,drawing)
        session.writer.invalidate()
        status.region_count = len(session.graph.regions)
        status.reduced = drawing.reduced
        status.unmatched = 0
        lines = drawing.lines
    else:
        if session.graph is not None or (force or session.graph_color is None):
            if session.depth is not None or any(obj.delta_location):
                obj.delta_location = (0.,0.,0.)
                session.depth = None
            drawing_writer.remove_layer(obj.data,config.OUTPUT_FILL_LAYER_NAME)
            session.graph = session.graph_key = None
            session.graph_color = color
        if reload or session.split.signature is None:
            cam, meshes, target = visibility.sources(scene,source)
            if force:
                session.split = edge_split.SplitGeometry()
            edge_split.split_strokes(snapshot,session.split,source.matrix_world,
                                     [o for o in meshes if o in target])
            location = tuple(cam.matrix_world.translation) if cam else None
            geometry = (session.split.rebuilt or
                        (p.settings.style_depth_width and location != session.camera_location))
            session.camera_location = location
            camera = visibility.Camera(scene,cam) if cam and cam.data.type in {'PERSP','ORTHO'} else None
            key = (camera.persp, camera.scale, tuple(camera.axes[:,2]), location) if camera else None
            geometry |= p.settings.width_mode == 'SCREEN' and key != session.width_key
            session.width_camera, session.width_key = camera,key
        if not (force or geometry or timed or edited):
            return appearance
        session.frame = frame
        lines = _ink(scene,p,session)
    session.style_signature, session.frame = signature,frame
    status.status, status.message = Status.OK, ""
    status.stroke_count, status.point_count = len(lines.counts), int(lines.counts.sum())
    if geometry:
        status.sync_count += 1
    else:
        status.style_count += 1
    return True


def _try_sync(force=False, props=None, *, batch=None, full=False, render_init=False):
    global _IN_HANDLER, STATUS
    if _IN_HANDLER or _RENDERING or (not render_init and _is_busy()):
        return False
    p = props or config.scene_props()
    if not p or not p.source_object or not p.output_object or p.id_data != bpy.context.scene:
        return False
    if not force and not preview.visible(p):
        return False
    session = get_session(p)
    quality = 'FULL' if full else _quality(p)
    force |= session.force or p.output_object.get(config.PREVIEW_MARKER,'FULL') != quality
    if session.status.status == Status.ERROR and not force:
        return False
    realtime = p.id_data.art_line_sync.realtime
    if not force and not realtime and not _needs_sync(p):
        return False
    _IN_HANDLER = True
    started = time.perf_counter()
    try:
        # A pure style edit can reuse frozen geometry without waking Line Art.
        wake = (force or realtime or session.source_id != p.source_object.session_uid
                or session.source.snapshot is None or session.graph_color != _fill_signature(p))
        if not realtime and session.source_id is None and not force:
            wake = False
        with preview.evaluating(p.source_object) if wake else nullcontext():
            wrote = _sync(p.id_data,p,session,force,batch,quality)
            session.retry_members = False
        if wrote:
            obj = p.output_object
            if quality=='FULL':
                if config.PREVIEW_MARKER in obj:
                    del obj[config.PREVIEW_MARKER]
            elif obj.get(config.PREVIEW_MARKER)!=quality:
                obj[config.PREVIEW_MARKER] = quality
            if full and _quality(p)!='FULL':
                _schedule_deferred_sync()
            session.status.sync_time_ms = (time.perf_counter()-started)*1000
        return wrote
    except Exception as error:
        if realtime and _automatic_source(p.source_object):
            session.membership = _members(bpy.context.view_layer)
        return _fail(session,error)
    finally:
        STATUS = session.status
        _IN_HANDLER = False


def restyle(force=True):
    if force:
        return _try_sync(force=True)
    _schedule_deferred_sync()
    return False


def write_debug_file():
    p = config.scene_props()
    if p:
        debug.dump(p.id_data,p.output_object,get_session(p).results)
        return True
    return False
