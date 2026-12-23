"""全局常量与工具函数。"""

import bpy


# ============================================================
# 命名
#
# 生成出来的数据块（对象 / 材质）统一用英文名，方便脚本、导出器和
# 其它插件按名字处理；界面文案仍然是中文。
# ============================================================

# 默认的 “线条画” 对象名（用来在场景里认用户的数据源）
DEFAULT_SOURCE_NAME = "线条画"

# 生成出来的实时线条对象名
DEFAULT_OUTPUT_NAME = "ArtLines"

# 输出对象里使用的 Grease Pencil Layer 名
#
# ⚠️ 层叠压顺序（实测 tools/probe_layer_stack.py，用渲染判定）：
#     `layers` 集合是**从下往上**排的 —— `layers[0]` 在**最下面**，
#     下标越大越靠上（同位置的两个填充方块，索引 1 的盖住索引 0 的）。
#     所以 “描边在上、填充在下” 对应集合顺序 `["Fill", "Shade", "Lines"]`。
#     谁先建不重要：drawing_writer.normalize_layer_order 每次提交都会排一遍。
#     （早期这条注释写反了，是填充盖住描边的另一个原因。）
OUTPUT_LAYER_NAME = "Lines"
OUTPUT_SHADE_LAYER_NAME = "Shade"
OUTPUT_FILL_LAYER_NAME = "Fill"

# 填充 / 阴影用的 GP 材质名前缀
FILL_MATERIAL_PREFIX = "ArtLine_Fill_"
SHADE_MATERIAL_PREFIX = "ArtLine_Shade_"

# 进阶色阶：材质里名为这个的 ColorRamp 会被读成色带表
RAMP_NODE_NAME = "ArtLine"

# 输出对象默认材质名
DEFAULT_MATERIAL_NAME = "ArtLine_Material"

# 早期版本用过的中文名。老场景里这些数据块仍然算 “插件自己的”，
# 否则升级之后自带材质会被当成用户材质 —— 面板颜色就不再接管它了。
LEGACY_OUTPUT_NAMES = ("艺术线条",)
LEGACY_MATERIAL_NAMES = ("艺术线条_材质",)

# 标记：这个对象是由本插件生成的
OUTPUT_MARKER = "art_line_output"
PREVIEW_MARKER = "art_line_preview_quality"

# 面板/菜单
PANEL_CATEGORY = "艺术线条"

# 属性组名称
SCENE_PROPS_ATTR = "art_line"


def is_builtin_material_name(name):
    """这个名字是不是插件自带的线条材质（含旧版本的中文名）？"""

    if not name:
        return False

    return name == DEFAULT_MATERIAL_NAME or name in LEGACY_MATERIAL_NAMES


def output_name_candidates(preferred=None):
    """查找输出对象时按顺序尝试的名字（含旧版本用过的中文名）。

    输出对象还可能通过 `Scene.art_line.output_object` 指针直接拿到，
    这个列表是 “只有名字” 时的兜底（老文件、指针丢失、删除按钮等）。
    """

    names = []

    for name in (preferred, DEFAULT_OUTPUT_NAME) + LEGACY_OUTPUT_NAMES:

        if name and name not in names:
            names.append(name)

    return names


# ============================================================
# 工具函数
# ============================================================

def slots(scene):
    # Preserve the original RNA path (including animated settings) for 1.0.
    yield scene.art_line
    yield from scene.art_lines


def entries(scene):
    if not scene or scene.get("art_line_bake") or not hasattr(scene, "art_line"):
        return
    for p in slots(scene):
        obj = p.output_object
        if obj and obj.get(OUTPUT_MARKER) and scene.objects.get(obj.name) == obj:
            yield p


def scene_props(context=None):
    """Only expose the active selected output. Never guess from a name."""
    context = context or bpy.context
    obj = getattr(context, 'active_object', None)
    if not obj or not obj.get(OUTPUT_MARKER) or not obj.select_get():
        return None
    return next((p for p in entries(context.scene) if p.output_object == obj), None)


def valid_source(obj, scene):
    return bool(obj and obj.type == 'GREASEPENCIL' and not obj.get(OUTPUT_MARKER)
                and scene.objects.get(obj.name) == obj
                and any(m.type == 'LINEART' for m in obj.modifiers))


def view_layer_objects():
    """当前 View Layer 里的对象。

    优先使用 view_layer.objects，这样隐藏/未链接的对象不会参与查找。
    """

    view_layer = getattr(bpy.context, "view_layer", None)

    if view_layer is not None:

        try:
            return list(view_layer.objects)
        except Exception:
            pass

    return list(bpy.context.scene.objects)


def safe_name(obj):
    try:
        return obj.name
    except Exception:
        return "<invalid>"


def resolve_object(name):
    """按名字取对象，取不到返回 None。"""

    if not name:
        return None

    return bpy.data.objects.get(name)


def tag_view3d_redraw():
    """请求所有 3D 视图重绘（这样 draw handler 会跑一次同步）。"""

    wm = getattr(bpy.context, "window_manager", None)

    if wm is None:
        return

    try:
        windows = list(wm.windows)
    except Exception:
        return

    for window in windows:

        try:
            screen = window.screen
        except Exception:
            continue

        if screen is None:
            continue

        for area in screen.areas:

            if area.type != "VIEW_3D":
                continue

            try:
                area.tag_redraw()
            except Exception:
                pass
