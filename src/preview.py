"""Keep the input in the dependency graph while displaying the 2D drawing."""
import bpy
from contextlib import contextmanager
from bpy.app.handlers import persistent

from . import config, visibility, dof

# Only record changes made here. Already-hidden meshes and strokes stay hidden.
_meshes = {}
_render_sources = {}
_evaluating = 0
_sources = {}
_suspended = {}
_reading = set()
_render = []
_saving = False


def _enable(uid):
    source = _suspended.pop(uid, None)
    if source is not None:
        try:
            source.hide_viewport = False
        except (ReferenceError, RuntimeError):
            pass


def _suspend(source):
    # hide_set alone still evaluates a hidden Line Art modifier on every
    # camera change. Only own the monitor flag when it started enabled.
    if (not source.hide_viewport and source.is_editable and not source.library
            and source.session_uid not in _reading):
        source.hide_viewport = True
        _suspended[source.session_uid] = source


def _set_mesh(obj,layer,hide):
    try:
        if obj.name in layer.objects and obj.mode == 'OBJECT' and obj.hide_get(view_layer=layer) != hide:
            obj.hide_set(hide,view_layer=layer)
            return True
    except (ReferenceError,RuntimeError):
        pass
    return False


def owns_mesh(obj,layer):
    return (layer.as_pointer(),obj.session_uid) in _meshes


@contextmanager
def evaluating(source):
    """Give Line Art the real mesh set for the full duration of sync or bake."""
    global _evaluating
    uid = source.session_uid
    paused = uid in _suspended
    layer = bpy.context.view_layer
    restored = []
    _evaluating += 1
    try:
        if paused:
            _reading.add(uid)
            _enable(uid)
        if _evaluating == 1:
            for obj,owner in _meshes.values():
                if owner == layer and _set_mesh(obj,layer,False):
                    restored.append(obj)
        if paused or restored:
            source.update_tag(refresh={'DATA'})
            layer.update()
        yield
    finally:
        _evaluating -= 1
        for obj in restored:
            _set_mesh(obj,layer,True)
        if paused:
            _reading.discard(uid)
            update()
        if restored:
            layer.update()


def visible(p,layer=None):
    """The Outliner eye, monitor, and excluded/hidden collections all count."""
    layer = layer or bpy.context.view_layer
    obj = p.output_object
    return bool(obj and layer and obj.name in layer.objects and obj.visible_get(view_layer=layer))


def _sync_suspension(items,needed):
    # The monitor flag applies file-wide. Never disable shared scene data
    # for the benefit of one scene or a single paused consumer.
    paused = {p.source_object.session_uid:p.source_object for p in items
              if p.source_object.session_uid not in needed}
    for uid in tuple(_suspended):
        if uid not in paused:
            _enable(uid)
    for uid,source in paused.items():
        if uid not in _suspended and not source.hide_viewport and len(source.users_scene) == 1:
            _suspend(source)


def outputs(scene):
    return [p for p in config.entries(scene) if p.source_object
            and scene.objects.get(p.source_object.name) == p.source_object]


def _render_visibility(consumers):
    wanted = {p.source_object.session_uid:p.source_object for p in consumers}
    for uid in tuple(_render_sources):
        if uid not in wanted:
            source = _render_sources.pop(uid)
            try:
                source.hide_render = False
            except (ReferenceError,RuntimeError):
                pass
    for uid,source in wanted.items():
        if not source.hide_render and source.is_editable:
            source.hide_render = True
            _render_sources[uid] = source


def update(clear=False):
    """Filter only participating meshes. Never toggle the viewport mesh category."""
    from . import sync
    wanted, meshes, consumers, needed = {}, {}, [], set()
    for window in getattr(getattr(bpy.context, 'window_manager', None), 'windows', ()):
        scene = window.scene
        items = outputs(scene) if not clear and not _saving else []
        if not items:
            continue
        consumers.extend(items)
        layer = window.view_layer
        camera = any(area.type == 'VIEW_3D' and area.spaces.active.region_3d
                     and area.spaces.active.region_3d.view_perspective == 'CAMERA'
                     for area in window.screen.areas)
        for p in items:
            source, obj = p.source_object, p.output_object
            if source.name in layer.objects:
                wanted[layer.as_pointer(),source.session_uid] = (source,layer)
            shown = visible(p,layer)
            if shown and scene.art_line_sync.realtime:
                needed.add(source.session_uid)
            if not _evaluating and scene == bpy.context.scene and layer == bpy.context.view_layer:
                sync.note_visibility(p,shown)
            if not (shown and camera and p.fill_enabled and p.clean_preview):
                continue
            _, objects, targets = visibility.sources(scene,source,layer)
            for mesh in objects:
                if mesh in targets and mesh.lineart.usage != 'OCCLUSION_ONLY':
                    meshes[layer.as_pointer(),mesh.session_uid] = (mesh,layer)
    _sync_suspension(consumers,needed)
    _render_visibility(consumers)
    if not _evaluating:
        for key in tuple(_meshes):
            if key not in meshes:
                _set_mesh(*_meshes.pop(key),False)
        for key,(mesh,layer) in meshes.items():
            if _set_mesh(mesh,layer,True):
                _meshes[key] = (mesh,layer)
    for key in list(_sources):
        if key not in wanted:
            source, layer = _sources.pop(key)
            try:
                if source.name in layer.objects:
                    source.hide_set(False, view_layer=layer)
            except (ReferenceError, RuntimeError):
                pass
    for key, (source,layer) in wanted.items():
        if not source.hide_get(view_layer=layer):
            source.hide_set(True, view_layer=layer)
            _sources[key] = (source,layer)


def poll():
    # Camera view changes do not necessarily trigger depsgraph updates.
    if not _saving and not _evaluating and not bpy.app.is_job_running("RENDER"):
        from . import sync, management
        sync.prune()
        management.redraw_if_changed()
        sync.watch_members()
        update()
    return .2


def _full_drawings(items, *, rendering=False):
    """Replace drafts before Blender evaluates the render graph or saves."""
    from . import sync
    batch = sync.Batch()
    for p in items:
        if rendering and p.output_object.hide_render:
            continue
        if not p.output_object.get(config.PREVIEW_MARKER):
            continue
        if not sync._try_sync(force=True,props=p,batch=batch,full=True,render_init=rendering):
            raise RuntimeError(p.output_object.name+" · "+(sync.get_status(p).message or "无法恢复完整质量"))


@persistent
def before_save(*_):
    global _saving
    _full_drawings(outputs(bpy.context.scene))
    _saving = True
    update(clear=True)


@persistent
def after_save(*_):
    global _saving
    _saving = False
    update()


@persistent
def before_render(scene, *_):
    """Suppress participating originals only during a source-scene render."""
    if _render or scene != bpy.context.scene:
        return
    items = outputs(scene)
    if not items:
        return
    try:
        _full_drawings(items,rendering=True)
        _prepare_render(scene,items)
    except Exception:
        after_render()
        raise


def _prepare_render(scene,items):
    sources, targets = set(), set()
    for layer in scene.view_layers:
        if layer.use:
            for attr in ("use_pass_combined", "use_pass_z"):
                if not getattr(layer, attr):
                    _render.append((layer,attr,False))
                    setattr(layer,attr,True)
    for p in items:
        sources.add(p.source_object)
        if not p.fill_enabled or p.output_object.hide_render:
            continue
        source = visibility.sources(scene,p.source_object)
        if p.clean_preview:
            targets.update(source[2])
        if p.output_object.is_editable:
            fx = dof.render_blur(scene,p,source)
            if fx:
                _render.append((p.output_object,"shader_effects",fx.name))
    for obj in sources | targets:
        if obj.hide_render or not obj.is_editable:
            continue
        if obj in sources:
            obj.hide_render = True
            _render.append((obj, "hide_render", False))
        elif obj.visible_camera:
            obj.visible_camera = False
            _render.append((obj, "visible_camera", True))


@persistent
def after_render(*_):
    while _render:
        obj, attr, value = _render.pop()
        try:
            if attr == "shader_effects":
                fx = obj.shader_effects.get(value)
                if fx:
                    obj.shader_effects.remove(fx)
            else:
                setattr(obj, attr, value)
        except (ReferenceError, RuntimeError):
            pass


@persistent
def clear(*_):
    after_render()
    global _saving
    _saving = False
    update(clear=True)


def register():
    if not bpy.app.timers.is_registered(poll):
        bpy.app.timers.register(poll, first_interval=.15, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(poll):
        bpy.app.timers.unregister(poll)
    clear()
