"""Portable, versioned Art Line settings. Never serialize output or source IDs."""
import json
import math
from pathlib import Path

import bpy
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import config, sync

_FIELDS = (
    "bake_together", "line_color", "line_show_in_front",
    "fill_enabled", "clean_preview", "fill_color_source", "fill_default_color",
    "dof_enabled", "dof_strength", "dof_limit", "shade_enabled", "light_gain",
    "light_mode", "shade_normals", "shade_threshold", "shade_mix", "light_mix",
    "shade_factor", "shadow_enabled", "shadow_mix", "shadow_factor",
)


def _values(group, fields):
    result = {}
    for name in fields:
        value = getattr(group, name)
        result[name] = list(value) if getattr(group.bl_rna.properties[name],"is_array",False) else value
    return result


def capture(p):
    disabled = {entry.lamp for entry in p.excluded_lights if entry.lamp}
    return dict(format="art_line", version=1, options=_values(p,_FIELDS),
                style=_values(p.settings,sync._STYLE_FIELDS),
                lights={o.name:o not in disabled for o in p.id_data.objects if o.type == 'LIGHT'},
                material=p.line_material.name if p.line_material else None,
                reference=p.dof_reference.name if p.dof_reference else None)


def _valid(prop, value):
    if prop.type == 'BOOLEAN':
        return type(value) is bool
    if prop.type == 'ENUM':
        return isinstance(value,str) and value in prop.enum_items.keys()
    if prop.type == 'INT':
        return type(value) is int and prop.hard_min <= value <= prop.hard_max
    if prop.type == 'FLOAT':
        if prop.is_array and (not isinstance(value,list) or len(value) != prop.array_length):
            return False
        return all(type(v) in (int,float) and math.isfinite(v) and prop.hard_min <= v <= prop.hard_max
                   for v in (value if prop.is_array else [value]))
    return False


def _validate(p, data):
    if not isinstance(data,dict) or data.get("format") != "art_line" or data.get("version") != 1:
        raise ValueError("请选择受支持的 Art Line 配置文件")
    for group, key, fields in ((p,"options",_FIELDS),(p.settings,"style",sync._STYLE_FIELDS)):
        values = data.get(key)
        if not isinstance(values,dict) or not values:
            raise ValueError("配置缺少 " + key)
        for name,value in values.items():
            if name not in fields or not _valid(group.bl_rna.properties[name],value):
                raise ValueError("参数无效或超出范围 · " + name)
    for key in ("material","reference"):
        if data.get(key) is not None and not isinstance(data[key],str):
            raise ValueError("无效引用 · " + key)
    lights = data.get("lights",{})
    if not isinstance(lights,dict) or any(type(v) is not bool for v in lights.values()):
        raise ValueError("无效灯光列表")


def _apply(p, data, match):
    missing = 0
    if match:
        for key, name, collection in (("material","line_material",bpy.data.materials),
                                      ("reference","dof_reference",p.id_data.objects)):
            if key not in data:
                continue
            target = data[key]
            item = collection.get(target) if target else None
            if target and not item:
                missing += 1
            else:
                setattr(p,name,item)
        lights = data.get("lights",{})
        disabled = {entry.lamp for entry in p.excluded_lights if entry.lamp}
        for name,enabled in lights.items():
            lamp = p.id_data.objects.get(name)
            if not lamp or lamp.type != 'LIGHT':
                missing += 1
            elif enabled:
                disabled.discard(lamp)
            else:
                disabled.add(lamp)
        p.excluded_lights.clear()
        for lamp in sorted(disabled,key=lambda obj:obj.name):
            p.excluded_lights.add().lamp = lamp
    # Set color after the material callback, which copies the template color.
    for group,key in ((p.settings,"style"),(p,"options")):
        for name,value in data[key].items():
            if getattr(group,name) != value:
                setattr(group,name,value)
    sync.restyle(force=False)
    config.tag_view3d_redraw()
    return missing


def restore(p, data, match=True):
    # Older style presets also stored hue and per-output sync options.
    if isinstance(data,dict) and isinstance(data.get("options"),dict):
        data = dict(data,options={k:v for k,v in data["options"].items() if k not in {"shade_hue_shift","refresh_mode","realtime"}})
    _validate(p,data)
    saved = capture(p)
    try:
        return _apply(p,data,match)
    except Exception:
        _apply(p,saved,match)
        raise


class _Selected:
    @classmethod
    def poll(cls,context):
        return bool(config.scene_props(context))


class ART_OT_export_settings(_Selected, bpy.types.Operator, ExportHelper):
    bl_idname = "art_line.export_settings"
    bl_label = "导出配置"
    bl_description = "将当前 Art Line 的参数保存为 JSON，保留源、输出及相机绑定在当前工程中"
    filename_ext = ".json"
    filter_glob: bpy.props.StringProperty(default="*.json",options={'HIDDEN'})

    def invoke(self,context,event):
        name = bpy.path.clean_name(config.scene_props(context).output_object.name)
        self.filepath = name + ".json"
        return ExportHelper.invoke(self,context,event)

    def execute(self,context):
        try:
            data = capture(config.scene_props(context))
            text = json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)
            Path(bpy.path.abspath(self.filepath)).write_text(text,encoding="utf-8")
        except Exception as error:
            self.report({'ERROR'},"导出失败 · "+str(error))
            return {'CANCELLED'}
        self.report({'INFO'},"已导出 Art Line 配置")
        return {'FINISHED'}


class ART_OT_import_settings(_Selected, bpy.types.Operator, ImportHelper):
    bl_idname = "art_line.import_settings"
    bl_label = "导入配置"
    bl_description = "仅应用到当前 Art Line，保留源线条画、输出对象和相机参数"
    bl_options = {'UNDO'}
    filename_ext = ".json"
    filter_glob: bpy.props.StringProperty(default="*.json",options={'HIDDEN'})
    match_names: bpy.props.BoolProperty(
        name="匹配同名灯光、材质和深度参考", default=True,
        description="找不到的引用保留原设置。关闭后仅导入数值、颜色和开关")

    def execute(self,context):
        try:
            data = json.loads(Path(bpy.path.abspath(self.filepath)).read_text(encoding="utf-8-sig"))
            missing = restore(config.scene_props(context),data,self.match_names)
        except Exception as error:
            self.report({'ERROR'},"导入失败 · "+str(error))
            return {'CANCELLED'}
        if missing:
            self.report({'WARNING'},f"配置已导入，跳过 {missing} 个未找到的引用")
        else:
            self.report({'INFO'},"已导入 Art Line 配置")
        return {'FINISHED'}
