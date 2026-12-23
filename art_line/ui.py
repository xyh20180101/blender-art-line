"""Art Line sidebar. The header keeps live controls available on every tab."""
import bpy

from . import config, drawing_writer, lineart_source, properties, sync, preview, palette, visibility
from . import management
from .presets import ART_OT_export_settings, ART_OT_import_settings
from .bake import ART_OT_bake, ART_OT_return_source


def _fields(layout):
    column = layout.column(align=True)
    column.use_property_split = True
    column.use_property_decorate = False
    return column


def _section(layout, key, title):
    header, body = layout.panel("art_line_" + key, default_closed=True)
    header.label(text=title)
    return body


def _ink(layout, props, s):
    if not s.ink_enabled:
        layout.label(text="开启描边即可调整笔触", icon="INFO")
        return
    col = _fields(layout)
    col.prop(props, "line_color", text="颜色")
    col.row(align=True).prop(s, "width_mode", expand=True)
    if s.width_mode == 'SCREEN':
        col.prop(s, "screen_width", text="线宽 (px)", slider=True)
    else:
        col.prop(s, "line_width", text="空间半径", slider=True)
    col.prop(s, "style_width_variation", text="粗细变化", slider=True)
    if s.style_width_variation:
        col.prop(s, "style_width_frequency", text="变化频率", slider=True)
    col.prop(s, "style_taper", text="收尖", slider=True)

    body = _section(layout, "ink_breaks", "断笔与短线")
    if body:
        col = _fields(body)
        col.prop(s, "style_break_ends")
        if s.style_break_ends:
            col.prop(s, "style_end_probability",slider=True)
        else:
            col.prop(s, "style_break_chance", text="断笔间隔", slider=True)
        if s.style_break_ends or s.style_break_chance:
            col.prop(s, "style_break_gap", text="缺口长度", slider=True)
        col.prop(s, "style_min_length", text="最短线长", slider=True)
        if not s.style_break_ends:
            body.label(text="间隔为 0 时不断笔", icon="INFO")

    body = _section(layout, "ink_depth", "材质与远近")
    if body:
        col = _fields(body)
        col.prop(props, "line_material", text="材质模板")
        col.prop(props, "line_show_in_front")
        if s.width_mode == 'WORLD':
            col.prop(s, "style_depth_width")
        if s.width_mode == 'WORLD' and s.style_depth_width:
            col.prop(s, "style_depth_distance", slider=True)
            col.prop(s, "style_depth_near_scale", slider=True)
            col.prop(s, "style_depth_far_scale", slider=True)


def _jitter(layout, props, s):
    layout.prop(s, "style_jitter", text="三维噪波")
    if s.style_jitter:
        col = _fields(layout)
        col.prop(s, "style_jitter_amount", text="幅度", slider=True)
        col.prop(s, "style_jitter_wavelength", text="波长", slider=True)
        col.prop(s, "style_jitter_detail", text="细节", slider=True)
        col.prop(s, "style_seed", text="种子")
        layout.separator(factor=.5)
        layout.prop(s, "style_animate_jitter", text="随时间变化")
        if s.style_animate_jitter:
            col = _fields(layout)
            col.prop(s, "style_jitter_speed", text="速度", slider=True)
            col.prop(s, "style_jitter_frame_step", text="跳帧")
        if not s.style_resample_spacing:
            layout.label(text="间距为 0，仅保留原有采样点", icon="INFO")

    body = _section(layout, "sampling", "采样与平滑")
    if body:
        col = _fields(body)
        col.prop(s, "style_resample_spacing", text="采样间距", slider=True)
        col.prop(s, "style_smooth", text="平滑次数", slider=True)
        if s.style_smooth:
            col.prop(s, "style_smooth_strength", text="平滑强度", slider=True)
            col.prop(s, "style_smooth_corner_angle", text="保角阈值", slider=True)
        if not props.fill_enabled:
            col.prop(s, "style_simplify", text="简化线条")
            if s.style_simplify:
                col.prop(s, "style_simplify_tolerance", text="简化容差", slider=True)
        col.prop(s, "max_points")


class ART_OT_light(bpy.types.Operator):
    bl_idname = 'art_line.light'
    bl_label = '灯光影响'
    bl_description = '仅切换当前 Art Line 使用的灯光，不修改场景中的灯'
    action: bpy.props.EnumProperty(items=(('TOGGLE','切换',''),('ALL','全部启用',''),('NONE','全部禁用','')))
    lamp_name: bpy.props.StringProperty(options={'SKIP_SAVE'})

    def execute(self,context):
        p = config.scene_props(context)
        if not p:
            return {'CANCELLED'}
        lamps = {o for o in context.scene.objects if o.type=='LIGHT'}
        disabled = palette.excluded(p) & lamps
        if self.action=='TOGGLE':
            lamp = context.scene.objects.get(self.lamp_name)
            if lamp not in lamps:
                return {'CANCELLED'}
            disabled.symmetric_difference_update({lamp})
        else:
            disabled = lamps if self.action=='NONE' else set()
        p.excluded_lights.clear()
        for lamp in sorted(disabled,key=lambda o:o.name):
            p.excluded_lights.add().lamp = lamp
        sync.restyle(force=False)
        config.tag_view3d_redraw()
        return {'FINISHED'}


def _light_list(layout,props):
    lamps = [o for o in props.id_data.objects if o.type=='LIGHT']
    if not lamps:
        layout.label(text="场景中没有灯光，使用填充色",icon='INFO')
        return
    disabled = palette.excluded(props)
    actions = layout.row(align=True)
    actions.operator("art_line.light",text="全部启用").action='ALL'
    actions.operator("art_line.light",text="全部禁用").action='NONE'
    icons = {'AREA':'LIGHT_AREA','SUN':'LIGHT_SUN','POINT':'LIGHT_POINT','SPOT':'LIGHT_SPOT'}
    for obj in sorted(lamps,key=lambda o:o.name):
        row = layout.row(align=True)
        row.enabled = palette.available(obj,bpy.context.view_layer)
        sub = row.row(align=True)
        icon = 'CHECKBOX_DEHLT' if obj in disabled else 'CHECKBOX_HLT'
        op = sub.operator("art_line.light",text=obj.name,icon=icon,emboss=False)
        op.action,op.lamp_name = 'TOGGLE',obj.name
        row.label(text="",icon=icons.get(obj.data.type,'LIGHT'))
        swatch = row.row()
        swatch.ui_units_x=1.5
        swatch.enabled=False
        swatch.prop(obj.data,'color',text="")


def _color(layout, props, s):
    if not props.fill_enabled:
        layout.label(text="开启上方的填充即可上色", icon="INFO")
        return
    layout.row(align=True).prop(props, "fill_color_source", expand=True)
    col = _fields(layout)
    label = "填充色" if props.fill_color_source == "FIXED" else "缺省色"
    col.prop(props, "fill_default_color", text=label)
    layout.separator(factor=.5)
    layout.prop(props, "shade_enabled", text="灯光影响")
    if props.shade_enabled:
        _light_list(layout,props)
        col = _fields(layout)
        col.prop(props,"light_mode")
        col.prop(props,"shade_normals")
        col.prop(props, "light_gain", slider=True)
        if props.light_mode == 'THRESHOLD':
            col.prop(props, "shade_threshold", slider=True)
        col.prop(props, "light_mix", slider=True)
        col.prop(props, "shade_mix", slider=True)
        col.prop(props, "shade_factor", text="暗部亮度", slider=True)
        layout.separator(factor=.5)
        layout.prop(props,"shadow_enabled")
        if props.shadow_enabled:
            col = _fields(layout)
            col.prop(props,"shadow_mix",slider=True)
            col.prop(props,"shadow_factor",slider=True)


def _output(layout, props, s):
    scene = bpy.context.scene
    camera = visibility.source_camera(scene,props.source_object) if props.source_object else None
    # Free navigation is clipped by the active 3D view itself. Line Art,
    # the camera view and the render use the source camera projection.
    space = bpy.context.space_data
    if not space or space.type != 'VIEW_3D':
        space = next((a.spaces.active for a in bpy.context.screen.areas if a.type=='VIEW_3D'),None)
    def clip_range(data):
        units = scene.unit_settings
        def fmt(value):
            if units.system == 'NONE':
                return f"{value:.5g}"
            return bpy.utils.units.to_string(units.system,'LENGTH',value*units.scale_length,precision=4)
        return f"{fmt(data.clip_start)} – {fmt(data.clip_end)}"
    if space:
        layout.label(text="自由视图裁剪  " + clip_range(space),icon="VIEW3D")
    if camera:
        label = "线条画相机  " if camera != scene.camera else "相机取景 / 渲染  "
        layout.label(text=label + clip_range(camera.data),icon="CAMERA_DATA")
        if camera != scene.camera and scene.camera:
            layout.label(text="场景渲染相机  " + clip_range(scene.camera.data))
        if camera.data.clip_start >= camera.data.clip_end:
            layout.label(text="远裁剪必须大于近裁剪", icon="ERROR")
        layout.separator()
    if props.fill_enabled:
        layout.prop(props,"dof_enabled",text="跟随摄像机景深")
        if props.dof_enabled:
            fields = _fields(layout)
            fields.prop(props,"dof_strength",slider=True)
            fields.prop(props,"dof_limit",slider=True)
            fields.prop(props,"dof_reference",text="深度参考")
            if camera and camera.data.dof.use_dof:
                layout.label(text="F12 显示景深，视口保持清晰",icon="INFO")
            else:
                layout.label(text="请在源摄像机上开启景深",icon="INFO")
            layout.label(text="前后景需分别创建 Art Line")
        layout.separator()
        layout.label(text="烘焙到新场景 · 透明背景", icon="SCENE_DATA")
        multiple = any(p.output_object != props.output_object and p.fill_enabled
                       for p in config.entries(scene))
        if multiple:
            layout.prop(props,"bake_together")
        col = layout.column(align=True)
        col.scale_y = 1.25
        col.operator_context = "INVOKE_DEFAULT"
        layout.label(text="范围烘焙后自动切换，Esc 取消",icon="INFO")
        op = col.operator("art_line.bake",text=f"烘焙帧范围  ·  {scene.frame_start} – {scene.frame_end}",
                          icon="RENDER_ANIMATION")
        op.include_others = multiple and props.bake_together
    else:
        layout.label(text="开启填充后可烘焙二维场景", icon="INFO")
    management.draw_bakes(layout)
    status = sync.get_status(props)
    layout.separator()
    layout.label(text=f"{status.stroke_count} 条线   {status.point_count} 个点")
    if props.fill_enabled:
        layout.label(text=f"{status.region_count} 个色块   {status.reduced} 段已限幅")
    if status.unmatched:
        layout.label(text=f"{status.unmatched} 段使用原线稿坐标", icon="INFO")
    layout.label(text=f"上次同步   {status.sync_time_ms:.1f} ms", icon="TIME")


_TABS = {"INK": _ink, "JITTER": _jitter, "COLOR": _color, "OUTPUT": _output}


class ART_PT_main(bpy.types.Panel):
    bl_idname = "ART_PT_main"
    bl_label = "艺术线条"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = config.PANEL_CATEGORY

    def draw_header_preset(self, context):
        self.layout.label(text="1.7.0")

    def draw(self, context):
        layout = self.layout
        if context.scene.get("art_line_bake"):
            layout.label(text="二维场景已烘焙", icon="CHECKMARK")
            if context.scene.compositing_node_group:
                layout.label(text="F12 查看合成结果（Composite）")
            if context.scene.get("art_line_origin"):
                layout.operator("art_line.return_source",icon="BACK")
            else:
                layout.label(text="切回源场景可继续调整")
            return
        p = config.scene_props(context)
        if p is None:
            row = layout.row()
            row.scale_y = 1.25
            row.operator_context = "INVOKE_DEFAULT"
            row.operator("art_line.generate", text="添加 Art Line", icon="ADD")
            mode = context.scene.art_line_sync
            row = layout.row(align=True)
            row.scale_y = 1.15
            row.prop(mode, "realtime", text="实时同步", toggle=True)
            row.operator("art_line.refresh", text="刷新全部", icon="FILE_REFRESH")
            if mode.realtime:
                layout.row(align=True).prop(mode, "refresh_mode", expand=True)
            management.draw_outputs(layout,context)
            if management.baked_scenes():
                management.draw_bakes(layout)
            return

        row = layout.row(align=True)
        row.operator("art_line.select", text="", icon="BACK").name = ""
        row.prop(p.output_object,"name",text="")
        row = layout.row(align=True)
        row.operator_context = 'INVOKE_DEFAULT'
        row.operator("art_line.import_settings",icon='IMPORT')
        row.operator("art_line.export_settings",icon='EXPORT')
        row = layout.row(align=True)
        row.enabled = context.mode == 'OBJECT'
        row.prop(p, "source_object", text="", icon="GREASEPENCIL")
        row.operator("art_line.remove", text="", icon="TRASH")
        if not p.source_object:
            layout.label(text="源已丢失，请重新指定线条画", icon="ERROR")
            return
        row = layout.row(align=True)
        row.scale_y = 1.15
        row.prop(p.settings, "ink_enabled", text="描边", toggle=True)
        row.prop(p, "fill_enabled", text="填充", toggle=True)
        if not (p.settings.ink_enabled or p.fill_enabled):
            layout.label(text="描边和填充均已关闭", icon="INFO")
        layout.row(align=True).prop(p.settings,"style_jitter_space",expand=True)
        if p.fill_enabled:
            row = layout.row(align=True)
            row.prop(p, "clean_preview", text="隐藏原模型")
            cell = row.row(align=True)
            cell.enabled = p.settings.style_jitter
            cell.prop(p.settings, "style_prevent_crossing", text="防交叉")
            if p.clean_preview and context.space_data.region_3d.view_perspective != 'CAMERA':
                layout.label(text="小键盘 0 进入相机预览", icon="CAMERA_DATA")
        status = sync.get_status(p)
        if status.status == status.ERROR:
            layout.label(text=status.message, icon="ERROR")
            layout.label(text="修复后返回列表，点击刷新全部")
        layout.separator(factor=.6)
        row = layout.row(align=True)
        row.scale_y = 1.18
        row.prop(p, "panel_tab", expand=True)
        layout.separator(factor=.5)
        _TABS[p.panel_tab](layout, p, p.settings)


def _select(context, obj):
    if obj:
        if obj.name not in context.view_layer.objects or obj.hide_viewport or obj.hide_select:
            raise ValueError("请先在当前视图层启用该对象的显示和选择")
        obj.hide_set(False)
        if not obj.visible_get():
            raise ValueError("请先显示对象所在的集合")
    for item in list(context.selected_objects):
        item.select_set(False)
    if obj:
        obj.select_set(True)
    context.view_layer.objects.active = obj
    config.tag_view3d_redraw()


class ART_OT_select(bpy.types.Operator):
    bl_idname = "art_line.select"
    bl_label = "选择 Art Line 或返回列表"
    name: bpy.props.StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def execute(self, context):
        obj = next((p.output_object for p in config.entries(context.scene)
                    if p.output_object.name == self.name), None)
        if self.name and not obj:
            self.report({'WARNING'},"输出已移除")
            return {'CANCELLED'}
        try:
            _select(context,obj)
        except ValueError as error:
            self.report({'WARNING'},str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


class ART_OT_generate(bpy.types.Operator):
    bl_idname = "art_line.generate"
    bl_label = "添加 Art Line"
    bl_description = "选择线条画，新建独立的手绘输出。允许共用同一份线条画"
    source_name: bpy.props.StringProperty(options={'HIDDEN','SKIP_SAVE'})
    with_fill: bpy.props.BoolProperty(name="同时生成填充",default=False,options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and not context.scene.get('art_line_bake')

    def invoke(self,context,event):
        scene = context.scene
        choices = [o for o in context.view_layer.objects if config.valid_source(o,scene)]
        if not choices:
            self.report({'WARNING'},"请先添加带线条画修改器的蜡笔对象")
            return {'CANCELLED'}
        used = {p.source_object for p in config.entries(scene)}
        scene.art_line_target = (context.active_object if context.active_object in choices
                                 else next((o for o in choices if o not in used),choices[0]))
        return context.window_manager.invoke_props_dialog(self,width=350)

    def draw(self,context):
        layout = self.layout
        layout.prop(context.scene,'art_line_target')
        layout.prop(self,"with_fill")
        layout.label(text="创建后会自动隐藏源线稿", icon="INFO")
        if any(p.source_object == context.scene.art_line_target for p in config.entries(context.scene)):
            layout.label(text="该线条画已有输出，将共用原线稿",icon="INFO")

    def cancel(self,context):
        context.scene.art_line_target = None

    def execute(self,context):
        scene = context.scene
        src = scene.art_line_target
        dialog = self.options.is_invoke
        scene.art_line_target = None
        if self.source_name:
            src = scene.objects.get(self.source_name)
        elif not dialog and src is None:
            src = scene.art_line.source_object or lineart_source.find_line_art_object()
        if not config.valid_source(src,scene) or src.name not in context.view_layer.objects:
            self.report({'ERROR'},"请选择当前视图层中带线条画修改器的对象")
            return {'CANCELLED'}
        if not any(m.type == 'LINEART' and m.show_viewport for m in src.modifiers):
            self.report({'ERROR'},"请先开启线条画修改器的视口显示")
            return {'CANCELLED'}
        # New outputs always get a fresh data block, including when a source is shared.
        p = next((slot for slot in config.slots(scene) if not slot.output_object),None)
        if p is None:
            p = scene.art_lines.add()
        if dialog or self.source_name:
            for prop in p.bl_rna.properties:
                if prop.identifier != 'rna_type':
                    p.property_unset(prop.identifier)
            p.fill_enabled = self.with_fill
        p.source_object = src
        try:
            settings = p.settings
            if not settings.is_property_set("width_mode"):
                settings.width_mode = 'SCREEN'
            if not settings.is_property_set("line_width"):
                settings.line_width = properties.suggest_line_width(context,src.name) or properties.DEFAULT_LINE_WIDTH
            if not src.hide_viewport and not settings.is_property_set("style_simplify_tolerance"):
                settings.style_simplify_tolerance = (properties.suggest_simplify_tolerance(context,src.name)
                                                     or properties.DEFAULT_SIMPLIFY_TOLERANCE)
            output = drawing_writer.new_output(scene)
            output["art_line_screen_default"] = True
            p.output_object, p.output_name = output, output.name
            context.view_layer.update()
            if not sync._try_sync(force=True,props=p):
                raise ValueError(sync.get_status(p).message or "当前无法同步，请稍后重试")
            _select(context,output)
            preview.update()
        except Exception as error:
            if p.output_object:
                sync.remove(p)
            self.report({'ERROR'},str(error))
            return {'CANCELLED'}
        status = sync.get_status(p)
        if not status.stroke_count and not status.region_count:
            self.report({'WARNING'},"当前帧没有可见线条，请检查相机、目标层和修改器")
        elif status.unmatched:
            self.report({'INFO'},f"{status.unmatched} 段沿用原线条画坐标")
        return {'FINISHED'}


class ART_OT_refresh(bpy.types.Operator):
    bl_idname = "art_line.refresh"
    bl_label = "刷新全部可见 Art Line"
    bl_description = "按当前帧刷新本场景所有可见的 Art Line，保留实时同步开关"

    @classmethod
    def poll(cls,context):
        return context.mode == 'OBJECT' and any(
            preview.visible(p) for p in config.entries(context.scene))

    def execute(self,context):
        context.view_layer.update()
        updated = 0
        batch = sync.Batch()
        for p in config.entries(context.scene):
            if not preview.visible(p):
                continue
            if p.source_object and sync._try_sync(force=True,props=p,batch=batch):
                updated += 1
            else:
                message = sync.get_status(p).message if p.source_object else "源已丢失"
                self.report({'WARNING'}, f"{p.output_object.name} · {message or '暂时无法刷新'}")
        preview.update()
        config.tag_view3d_redraw()
        return {'FINISHED'} if updated else {'CANCELLED'}


class ART_OT_remove(bpy.types.Operator):
    bl_idname = "art_line.remove"
    bl_label = "删除当前 Art Line"
    bl_description = "删除当前输出，保留源线稿和其他 Art Line"

    @classmethod
    def poll(cls,context):
        return context.mode == 'OBJECT' and bool(config.scene_props(context))

    def execute(self,context):
        try:
            sync.remove(config.scene_props(context))
        except ValueError as error:
            self.report({'ERROR'},str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


classes = management.classes + (ART_OT_return_source, ART_OT_import_settings, ART_OT_export_settings, ART_OT_light, ART_OT_bake, ART_OT_generate, ART_OT_refresh, ART_OT_select, ART_OT_remove, ART_PT_main)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
