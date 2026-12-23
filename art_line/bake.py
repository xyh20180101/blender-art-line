"""Bake the camera drawing into a separate, transparent 2D scene."""
from contextlib import ExitStack
import bpy
import numpy as np

from . import config, drawing_writer, fill, lineart_source, visibility, preview, dof


def _flatten(drawing, camera, output_camera):
    """Map the live camera plane to one fixed orthographic film gate."""
    def convert(points):
        xy, z = camera.project(points.reshape(-1, 3))
        return output_camera.unproject(xy, 5.).astype(np.float32), z
    lines = drawing.lines
    positions, z = convert(lines.positions)
    lines.positions = positions.ravel()
    lines.radii *= camera.scale / output_camera.scale
    if camera.persp:
        lines.radii /= z
    drawing.loops = [(idx, color, convert(points)[0])
                     for idx, color, points in drawing.loops]


def bake(scene, start, end, props=None, include_others=False):
    steps = bake_steps(scene,start,end,props,include_others)
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


def bake_steps(scene, start, end, props=None, include_others=False):
    """A generator allows UI timers and scripts to use exactly the same bake."""
    props = props or config.scene_props()
    if not props or props.id_data != scene:
        raise ValueError("请选中需要烘焙的 Art Line")
    source = props.source_object
    if not props.fill_enabled or not source or not props.output_object:
        raise ValueError("请先创建线条并开启填充")
    items = [props]
    if include_others:
        items.extend(p for p in config.entries(scene) if p.output_object != props.output_object
                     and p.fill_enabled and not p.output_object.hide_render
                     and p.output_object.visible_get())
    with ExitStack() as stack:
        for src in {p.source_object for p in items}:
            if not src:
                raise ValueError("有输出缺少线条画来源，请先重新绑定")
            stack.enter_context(preview.evaluating(src))
        return (yield from _bake(scene,start,end,items))


def _bake(scene,start,end,items):
    from . import sync
    bpy.context.view_layer.update()
    batch = sync.Batch()
    for p in items:
        if not sync._try_sync(force=True,props=p,batch=batch):
            raise ValueError(p.output_object.name + " · " + (sync.get_status(p).message or "无法刷新当前帧"))
    result = bpy.data.scenes.new("ArtLine_2D")
    result["art_line_bake"] = True
    result["art_line_origin"] = scene.name
    result["art_line_origin_scene"] = scene
    result.frame_end = end
    result.frame_start = start
    result.frame_end = end
    for attr in ("resolution_x", "resolution_y", "resolution_percentage",
                 "pixel_aspect_x", "pixel_aspect_y", "fps", "fps_base"):
        setattr(result.render, attr, getattr(scene.render, attr))
    result.view_layers[0].use_pass_combined = result.view_layers[0].use_pass_z = True
    result.render.film_transparent = True
    result.render.image_settings.file_format = 'PNG'
    result.render.image_settings.color_mode = 'RGBA'
    result.view_settings.view_transform = scene.view_settings.view_transform
    for name in ("look", "exposure", "gamma"):
        setattr(result.view_settings, name, getattr(scene.view_settings, name))
    camera = bpy.data.cameras.new("ArtLine_Camera")
    camera.type, camera.ortho_scale = 'ORTHO', 10.
    result.camera = bpy.data.objects.new("ArtLine_Camera", camera)
    result.collection.objects.link(result.camera)
    result.camera["art_line_baked_data"] = camera["art_line_baked_data"] = True
    output_camera = visibility.Camera(result, result.camera)
    names = (config.OUTPUT_FILL_LAYER_NAME, config.OUTPUT_LAYER_NAME)
    outputs, frames = [], []
    saved = scene.frame_current, scene.frame_subframe
    wm = bpy.context.window_manager
    wm.progress_begin(0, end - start + 1)
    try:
        for p in items:
            name = p.output_object.name + "_2D" if len(items)>1 else 'ArtLine_2D'
            gp = bpy.data.grease_pencils.new(name)
            obj = bpy.data.objects.new(name,gp)
            result.collection.objects.link(obj)
            outputs.append((p,obj,lineart_source.Source()))
            ink = p.output_object.data.materials[0].copy()
            gp.materials.append(ink)
            obj["art_line_baked_data"] = gp["art_line_baked_data"] = ink["art_line_baked_data"] = True
            for layer in names:
                gp.layers.new(layer)
        current_only = start == end == saved[0]
        for frame in range(start, end+1):
            if not current_only:
                scene.frame_set(frame)
            batch = sync.Batch()
            samples = [dof.sample(scene,p,source=visibility.sources(scene,p.source_object,batch=batch))
                       for p in items]
            active = any(s.enabled for s in samples)
            order = sorted(range(len(items)),key=lambda i:-samples[i].depth)
            frames.append((active,order,[s.radius for s in samples]))

            for (p,obj,reader),sample in zip(outputs,samples):
                if current_only:
                    graph = sync.get_session(p).graph
                else:
                    source = p.source_object
                    camera = visibility.source_camera(scene,source)
                    others, _ = dof.layer_plan(scene,p,camera,sample.targets,batch=batch)
                    with dof.isolate(others,source):
                        graph = visibility.build(scene, source, reader.read(source), p, ignore=others,batch=batch)
                drawing = fill.draw(graph, scene, p.settings)
                _flatten(drawing, graph.camera, output_camera)
                drawings = [obj.data.layers[name].frames.new(frame).drawing for name in names]
                fill.write(obj,drawing,drawings)
            wm.progress_update(frame - start + 1)
            del batch
            yield frame
        dof.compose(result,outputs,frames,start)
        result.frame_set(start)
    except (Exception, GeneratorExit):
        cam_obj = result.camera
        bpy.data.scenes.remove(result)
        for _,obj,_ in outputs:
            ink = obj.data.materials[0] if obj.data.materials else None
            drawing_writer.remove_object(obj)
            if ink and not ink.users:
                bpy.data.materials.remove(ink)
        bpy.data.objects.remove(cam_obj)
        if not camera.users:
            bpy.data.cameras.remove(camera)
        raise
    finally:
        if (scene.frame_current, scene.frame_subframe) != saved:
            scene.frame_set(saved[0], subframe=saved[1])
        wm.progress_end()
    return result


class ART_OT_bake(bpy.types.Operator):
    bl_idname = "art_line.bake"
    bl_label = "烘焙到独立场景"
    bl_description = "新建透明背景的二维场景，只包含相机和逐帧线稿、填充。保留源场景"
    include_others: bpy.props.BoolProperty(default=False)

    def invoke(self,context,event):
        if bpy.app.background:
            return self.execute(context)
        if context.screen.is_animation_playing:
            bpy.ops.screen.animation_cancel(restore_frame=False)
        self._scene = context.scene
        self._start, self._end = self._scene.frame_start,self._scene.frame_end
        self._steps = bake_steps(self._scene,self._start,self._end,config.scene_props(context),
                                 self.include_others)
        wm = context.window_manager
        self._timer = wm.event_timer_add(.02,window=context.window)
        wm.modal_handler_add(self)
        context.workspace.status_text_set("Art Line 正在准备烘焙    Esc 取消")
        return {'RUNNING_MODAL'}

    def _finish(self,context):
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        context.workspace.status_text_set(None)
        self._steps.close()

    def cancel(self,context):
        self._finish(context)

    def modal(self,context,event):
        if event.type == 'ESC' or context.scene != self._scene:
            self.cancel(context)
            self.report({'INFO'},"已取消烘焙")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            if event.type in {'MIDDLEMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE','MOUSEMOVE'}:
                return {'PASS_THROUGH'}
            return {'RUNNING_MODAL'}
        try:
            frame = next(self._steps)
            context.workspace.status_text_set(
                f"Art Line 已烘焙 {frame-self._start+1} / {self._end-self._start+1} 帧    Esc 取消")
            return {'RUNNING_MODAL'}
        except StopIteration as done:
            result = done.value
        except Exception as error:
            self._finish(context)
            self.report({'ERROR'},str(error))
            return {'CANCELLED'}
        self._finish(context)
        context.window.scene = result
        self.report({'INFO'},f"已切换到 {result.name}，可直接播放")
        return {'FINISHED'}

    def execute(self, context):
        scene = context.scene
        start, end = scene.frame_start, scene.frame_end
        try:
            result = bake(scene, start, end, include_others=self.include_others)
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        if context.window:
            context.window.scene = result
        self.report({'INFO'}, f"已生成场景 {result.name}，共 {end-start+1} 帧")
        return {'FINISHED'}

class ART_OT_return_source(bpy.types.Operator):
    bl_idname = "art_line.return_source"
    bl_label = "返回源场景"
    bl_description = "保留烘焙结果，切回源场景调整参数"

    def execute(self,context):
        scene = context.scene.get("art_line_origin_scene") or bpy.data.scenes.get(context.scene.get("art_line_origin",""))
        if not scene or scene.get("art_line_bake"):
            self.report({'WARNING'},"未找到源场景，请从场景列表中手动切换")
            return {'CANCELLED'}
        context.window.scene = scene
        preview.update()
        return {'FINISHED'}
