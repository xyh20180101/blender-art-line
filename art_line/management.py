"""Manage live Blender IDs, without a second list that could become stale."""
import bpy

from . import config, preview, sync


def baked_scenes():
    return [s for s in bpy.data.scenes if s.get("art_line_bake")]


def _can_delete(scene):
    return (scene.is_editable and not scene.library and
            not any(w.scene == scene for w in bpy.context.window_manager.windows))


def _delete_bake(scene):
    # Only reclaim generated IDs that no other scene, collection or object uses.
    objects = [obj for obj in scene.objects if obj.get("art_line_baked_data")]
    groups = [c for c in scene.collection.children if c.get("art_line_baked_data")]
    tree = scene.compositing_node_group
    bpy.data.scenes.remove(scene)
    if tree and tree.get("art_line_baked_data") and not tree.users:
        bpy.data.node_groups.remove(tree)
    for group in groups:
        if not group.users:
            bpy.data.collections.remove(group)
    for obj in objects:
        if obj.users:
            continue
        data = obj.data
        bpy.data.objects.remove(obj)
        if not data or data.users or not data.get("art_line_baked_data"):
            continue
        if isinstance(data,bpy.types.Camera):
            bpy.data.cameras.remove(data)
        elif isinstance(data,bpy.types.GreasePencil):
            materials = [m for m in data.materials if m and m.get("art_line_baked_data")]
            bpy.data.grease_pencils.remove(data)
            for mat in materials:
                if not mat.users:
                    bpy.data.materials.remove(mat)


class ART_OT_baked_scene(bpy.types.Operator):
    bl_idname = "art_line.baked_scene"
    bl_label = "管理烘焙场景"
    bl_description = "打开或删除本文件的 Art Line 烘焙场景。删除会一并移除场景中的手动修改"
    bl_options = {'UNDO'}
    action: bpy.props.EnumProperty(items=(
        ('OPEN','查看',''),('DELETE','删除',''),('DELETE_ALL','全部删除','')))
    uid: bpy.props.IntProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls,context):
        return (context.mode == 'OBJECT' and not context.scene.get("art_line_bake")
                and not preview._evaluating and not bpy.app.is_job_running('RENDER'))

    def invoke(self,context,event):
        if self.action == 'DELETE_ALL':
            return context.window_manager.invoke_confirm(self,event,
                title="删除本文件中的全部烘焙场景？",message="手动修改也会移除。已打开或只读的场景会保留。",
                confirm_text="全部删除")
        return self.execute(context)

    def execute(self,context):
        items = [s for s in baked_scenes() if self.action=='DELETE_ALL' or s.session_uid==self.uid]
        if not items:
            self.report({'WARNING'},"烘焙场景已移除")
            return {'CANCELLED'}
        if self.action == 'OPEN':
            context.window.scene = items[0]
            return {'FINISHED'}
        skipped = 0
        for scene in items:
            if _can_delete(scene):
                _delete_bake(scene)
            else:
                skipped += 1
        if skipped:
            self.report({'WARNING'},f"已保留 {skipped} 个正在使用或只读的场景")
        config.tag_view3d_redraw()
        return {'FINISHED'} if skipped < len(items) else {'CANCELLED'}


def _can_toggle(obj,layer):
    return obj.name in layer.objects and not obj.hide_viewport


def _hidden(obj,layer):
    return not _can_toggle(obj,layer) or obj.hide_get(view_layer=layer)


_last_state = None


def redraw_if_changed():
    """External Outliner edits do not always redraw a different editor's panel."""
    global _last_state
    state = tuple((s.session_uid,s.name) for s in baked_scenes())
    for window in bpy.context.window_manager.windows:
        layer = window.view_layer
        state += tuple((obj.session_uid,obj.name,_hidden(obj,layer),obj.hide_viewport)
                       for obj in (p.output_object for p in config.entries(window.scene)))
    if state != _last_state:
        _last_state = state
        config.tag_view3d_redraw()


class ART_OT_manage_output(bpy.types.Operator):
    bl_idname = "art_line.manage_output"
    bl_label = "管理 Art Line"
    bl_description = "切换当前视图层的眼睛开关，或删除输出。保留源线条画、模型和独立烘焙场景"
    bl_options = {'UNDO'}
    action: bpy.props.EnumProperty(items=(
        ('TOGGLE','显示或隐藏',''),('HIDE_ALL','全部隐藏',''),('SHOW_ALL','全部显示',''),
        ('DELETE','删除',''),('DELETE_ALL','全部删除','')))
    uid: bpy.props.IntProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls,context):
        return (context.mode == 'OBJECT' and not context.scene.get("art_line_bake")
                and not preview._evaluating and not bpy.app.is_job_running('RENDER'))

    def invoke(self,context,event):
        if self.action == 'DELETE_ALL':
            return context.window_manager.invoke_confirm(self,event,
                title="删除当前场景的全部 Art Line？",message="保留源线条画、网格和烘焙场景。",
                confirm_text="全部删除")
        return self.execute(context)

    def execute(self,context):
        scene,layer = context.scene,context.view_layer
        # Blender invalidates CollectionProperty elements on removal.
        # Retain only IDs, then resolve each slot again before deleting.
        items = [p.output_object for p in config.entries(scene)
                 if self.action.endswith('_ALL') or p.output_object.session_uid == self.uid]
        if not items:
            self.report({'WARNING'},"输出已移除")
            return {'CANCELLED'}
        skipped = 0
        for obj in reversed(items):
            if self.action.startswith('DELETE'):
                if not obj.is_editable or len(obj.users_scene)>1:
                    skipped += 1
                    continue
                p = next(p for p in config.entries(scene) if p.output_object == obj)
                sync.remove(p,refresh=False)
            elif _can_toggle(obj,layer):
                hide = not _hidden(obj,layer) if self.action=='TOGGLE' else self.action=='HIDE_ALL'
                obj.hide_set(hide,view_layer=layer)
            else:
                skipped += 1
        if skipped:
            self.report({'WARNING'},f"跳过 {skipped} 个共享、只读或当前视图层不可用的输出")
        layer.update()
        preview.update()
        config.tag_view3d_redraw()
        return {'FINISHED'} if skipped < len(items) else {'CANCELLED'}


def _button(row,operator,action,text,icon,uid=0):
    row.operator_context = 'INVOKE_DEFAULT'
    op = row.operator(operator,text=text,icon=icon)
    op.action,op.uid = action,uid


def draw_outputs(layout,context):
    items = list(config.entries(context.scene))
    layer = context.view_layer
    if not items:
        return
    op = 'art_line.manage_output'
    row = layout.row(align=True)
    visible = any(not _hidden(p.output_object,layer) for p in items)
    if visible:
        _button(row,op,'HIDE_ALL',"全部隐藏",'HIDE_ON')
    else:
        _button(row,op,'SHOW_ALL',"全部显示",'HIDE_OFF')
    _button(row,op,'DELETE_ALL',"全部删除",'TRASH')
    total = 0.
    for p in items:
        if preview.visible(p,layer):
            total += sync.get_status(p).sync_time_ms
        obj = p.output_object
        icon = 'GREASEPENCIL' if p.source_object else 'ERROR'
        row = layout.row(align=True)
        row.operator("art_line.select",text=obj.name,icon=icon).name = obj.name
        if not p.source_object:
            row.label(text="源已丢失")
        eye = row.row(align=True)
        eye.enabled = _can_toggle(obj,layer)
        _button(eye,op,'TOGGLE',"",'HIDE_ON' if _hidden(obj,layer) else 'HIDE_OFF',obj.session_uid)
        _button(row,op,'DELETE',"",'TRASH',obj.session_uid)
    layout.label(text=f"可见项上次同步合计   {total:.1f} ms",icon="TIME")


def draw_bakes(layout):
    items = baked_scenes()
    op = 'art_line.baked_scene'
    layout.separator()
    row = layout.row(align=True)
    row.label(text=f"烘焙场景  ·  {len(items)}",icon="SCENE_DATA")
    if not items:
        return
    _button(row,op,'DELETE_ALL',"全部删除",'TRASH')
    for scene in items:
        row = layout.row(align=True)
        _button(row,op,'OPEN',scene.name,'PLAY',scene.session_uid)
        cell = row.row(align=True)
        cell.enabled = _can_delete(scene)
        _button(cell,op,'DELETE',"",'TRASH',scene.session_uid)


classes = (ART_OT_baked_scene,ART_OT_manage_output)
