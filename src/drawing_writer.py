"""把 numpy 线条数据写进输出的 Grease Pencil 对象。

对应 tools/art-line.py 里的：

    get_output_object()      -> ensure_output_object()
    get_output_layer()       -> get_output_layer()
    get_output_frame()       -> get_output_frame()
    rebuild_output()         -> DrawingWriter.write()
    drawing.add_strokes()    -> DrawingWriter.write() 内部按需重建
    写 position attribute    -> position/curve_type/radius/opacity 批量写入

和 tools/art-line.py 的区别：
     1. 不每帧删掉再新建对象，对象只建一次；
     2. 拓扑没变时只更新数据，不重建 stroke；
     3. 全部用 foreach_get / foreach_set 批量读写。
"""

import numpy as np

import bpy

from . import config


# ============================================================
# 输出对象 / Layer / Frame
# ============================================================

def ensure_layer(gp_data, layer_name):
    """**严格**按名字取图层，没有就创建（不会退回别的层）。

    与 :func:`get_output_layer` 的区别：那个函数在找不到时会退回 "Lines"
    或第一个层，对填充/阴影层是灾难 —— 会把填充写进线条层。

    ⚠️ 图层叠压顺序（实测 tools/probe_layer_stack.py）：集合是**从下往上**排的
    —— `layers[0]` 在最下面，下标越大越靠上（渲染判定：索引 1 盖住索引 0）。
    这里只管建层，**顺序由** :func:`normalize_layer_order`
    在每次提交后统一归一化，所以调用方不需要关心谁先建。
    """

    layers = list(gp_data.layers)

    for layer in layers:

        if layer.name == layer_name:
            return layer

    try:
        return gp_data.layers.new(layer_name)
    except Exception:
        return None


def get_layer_drawing(obj, layer_name, frame_number=None):
    """按名字拿图层的 drawing（层 / 帧没有就建）。"""

    if obj is None or obj.data is None:
        raise RuntimeError("输出对象没有 Grease Pencil 数据")

    layer = ensure_layer(obj.data, layer_name)

    if layer is None:
        raise RuntimeError("无法创建图层: {}".format(layer_name))

    frame = get_output_frame(layer, frame_number)

    drawing = frame.drawing

    if drawing is None:
        raise RuntimeError("图层 {} 的 Frame 没有 Drawing".format(layer_name))

    return drawing


def remove_layer(gp_data, layer_name):
    """删掉一个图层（用于关掉填充时清场）。"""

    try:
        layers = list(gp_data.layers)
    except Exception:
        return False

    for layer in layers:

        if layer.name != layer_name:
            continue

        try:
            gp_data.layers.remove(layer)
            return True
        except Exception:
            return False

    return False


def layer_stack_order():
    """输出对象的图层叠压顺序，**从上到下**（语义上的顺序，不是集合顺序）。

    ⚠️ 实测（tools/probe_layer_stack.py）：`gp_data.layers` 这个集合是
    **从下往上**排的 —— `layers[0]` 在最下面，**下标越大越靠上**。
    两个同位置的填充方块，索引 1 的那个盖住索引 0 的那个（渲染判定）。
    所以 “从上到下” 的 (Lines, Shade, Fill) 对应集合里的
    ``["Fill", "Shade", "Lines"]``。

    （早期笔记里写的 “layers[0] 在最上面” 是**错的**，别再按那个改。）
    """

    return (
        config.OUTPUT_LAYER_NAME,
        config.OUTPUT_SHADE_LAYER_NAME,
        config.OUTPUT_FILL_LAYER_NAME,
    )


def normalize_layer_order(gp_data):
    """把输出图层排成 描边在上、填充在下（对应集合 ``[Fill, Shade, Lines]``）。

    因为叠压由层序决定（见 :func:`_configure_depth`），层序就是 “谁盖谁” 的
    唯一真相：**描边必须在最上面，填充必须在最下面**。用户手动改过层序、
    或者关掉填充又打开（中间删过层）都可能把顺序弄乱，所以每次提交都归一化一次。

    实现：从最下面那一层开始依次 :meth:`move_top`（move_top 把层放到
    集合末尾 = 最上面），最后调用 move_top 的停在最上面 —— 正好是
    从上到下的顺序。

    返回层序是否真的变了（方便测试断言 “重复调用是幂等的”）。
    """

    order = layer_stack_order()

    if not order:
        return False

    try:
        before = [layer.name for layer in gp_data.layers]
    except Exception:
        return False

    by_name = {}

    for layer in gp_data.layers:
        by_name.setdefault(layer.name, layer)

    wanted = [n for n in reversed(order) if n in by_name]
    if [n for n in before if n in order] == wanted:
        return False

    for name in reversed(order):

        layer = by_name.get(name)

        if layer is None:
            continue

        try:
            gp_data.layers.move_top(layer)
        except Exception:
            pass

    try:
        return before != [layer.name for layer in gp_data.layers]
    except Exception:
        return False


def enforce_output_order(obj):
    """把 “叠压规则” 补齐：**2D 层序** + ``Lines → Shade → Fill`` 的层序。

    为什么单独有这么个函数、而且每次提交都要调：

    * 用户存过盘的旧对象里可能还是 ``stroke_depth_order = '3D'``
      （那时填充会被 z-fighting 顶到描边上面）；
    * 用户手动删过 / 加过图层，层序也可能乱。

    这两件事都不该让用户自己去发现和修，所以每次提交顺手压一遍 ——
    代价只是几次属性读，符合就什么都不做。

    返回是否改动过（方便测试断言 “重复调用是幂等的”）。
    """

    changed = False

    try:
        if obj.data is not None and obj.data.stroke_depth_order != "2D":
            _configure_depth(obj)
            changed = True
    except Exception:
        pass

    try:
        if normalize_layer_order(obj.data):
            changed = True
    except Exception:
        pass

    return changed


def find_output_object(name=None):
    """按名字找输出对象。"""

    if name is None:
        name = config.DEFAULT_OUTPUT_NAME

    obj = bpy.data.objects.get(name)

    if obj is None:
        return None

    if obj.type != "GREASEPENCIL":
        return None

    return obj


def _link_to_scene(obj, collection=None):
    """把对象链接进场景。"""

    if collection is None:
        collection = bpy.context.collection

    if collection is None:
        collection = bpy.context.scene.collection

    try:
        for existing in obj.users_collection:
            if existing == collection:
                return
    except Exception:
        pass

    collection.objects.link(obj)


def new_output(scene):
    """Always allocate new data. A matching name can belong to someone else."""
    gp = bpy.data.grease_pencils.new(config.DEFAULT_OUTPUT_NAME)
    obj = bpy.data.objects.new(config.DEFAULT_OUTPUT_NAME, gp)
    try:
        scene.collection.objects.link(obj)
        _mark_output(obj)
        _configure_output_object(obj)
        return obj
    except Exception:
        remove_object(obj)
        raise


def _configure_output_object(obj):

    _configure_depth(obj)
    _configure_in_front(obj, True)


def _configure_depth(obj):
    """用 **2D 层序**（layer order）决定笔画之间的叠压。

    ⚠️ 这一条是填充能不能正确叠在描边下面的关键。

    曾经这里设的是 ``'3D'``（按真实 3D 位置决定深度），理由是 “3D 线条就该按
    3D 排序”。但填充的顶点深度取自离它最近的线条点，于是**填充和描边几乎共面**
    —— 共面 + 3D 深度测试 = z-fighting，填充会一块一块压到描边上
    （实测用户场景：`stroke_depth_order='3D'` 时填充盖住描边）。

    改成 ``'2D'`` 之后，叠压完全由**图层顺序**决定（集合是从下往上排的，
    见 :func:`normalize_layer_order`）：
    最上面是 ``Lines``，中间 ``Shade``，最下面 ``Fill``，
    确定、无闪烁 —— 这也是 GP 2D 工作流的常规做法。

    （顺带纠正另一个曾经的误解：这个属性**不管**模型会不会挡住线条，
    视口里的遮挡由 ``show_in_front`` 决定。）
    """

    try:
        if obj.data is not None:
            obj.data.stroke_depth_order = "2D"
    except Exception:
        pass


def _configure_in_front(obj, enabled=True):
    """视口里把线条画在模型上面（``obj.show_in_front``）。

    **这才是 “模型穿出线条、线再宽也没用” 的原因和解药。**

    Grease Pencil 在视口里会跟网格做深度测试，而 Line Art 描出来的线条
    正好贴在模型表面上：压在表面上的那一半被模型面片切掉，
    于是线条看着时断时续、模型从线条里穿出来 —— 线加粗也没用，
    被吃掉的正是最粗的那部分。

    两个佐证（都是实测的）：

      * 同一场景视口里打开 In Front，黑色线条像素从 155650 涨到 203256，
        多出来的 47600 个像素就是被模型挡掉的部分；
      * 渲染（EEVEE）本来就不做这个遮挡 —— 塞在立方体正中心的线条照样画在
        模型上面。所以打开 In Front 等于让 **视口和渲染看到同一个结果**。

    这个属性只影响视口，不影响渲染结果。
    """

    try:
        obj.show_in_front = bool(enabled)
    except Exception:
        pass


def _mark_output(obj):
    """打标记：这是我的输出对象，别把它当成线条画数据源。"""

    try:
        obj[config.OUTPUT_MARKER] = True
    except Exception:
        pass

    try:
        obj.data.use_fake_user = False
    except Exception:
        pass


def get_output_layer(gp_data, layer_name=None):
    """取得输出 Layer，没有就创建。"""

    if layer_name is None:
        layer_name = config.OUTPUT_LAYER_NAME

    layers = list(gp_data.layers)

    for layer in layers:

        if layer.name == layer_name:
            return layer

    if not layers:

        try:
            return gp_data.layers.new(layer_name, set_active=True)
        except TypeError:
            return gp_data.layers.new(layer_name)

    for layer in layers:

        if layer.name == config.OUTPUT_LAYER_NAME:
            return layer

    return layers[0]


def output_hold_frame(scene=None):
    """输出线条的 GP 帧钉在哪一帧。

    ⚠️ 为什么必须钉在时间轴开头：

    Grease Pencil 的笔画**必须装在一个 Frame 里**（`layer.frames[i].drawing`），
    没有 “无关键帧的 drawing” 这种东西 —— 这是 GP 的数据结构决定的，
    插件层面去不掉那一个帧。

    但帧号决定了 “从哪一帧开始显示”：在第 50 帧创建线条，
    1~49 帧就是**完全空白**的（用户看到的 “前面没有线条”）。

    所以这里统一把它钉在时间轴开头（默认第 1 帧；场景 frame_start 更小就跟着更小），
    这样**整条时间轴都有线条**，而且永远只有一个帧，
    不会像逐帧建帧那样堆出一大串关键帧。
    """

    start = 1

    if scene is None:
        scene = getattr(bpy.context, "scene", None)

    if scene is not None:

        try:
            start = min(int(scene.frame_start), 1)
        except Exception:
            start = 1

    return start


def get_output_frame(layer, frame_number=None):
    """取得输出 Frame。

    永远只有这一个帧：
        * 没有 -> 建在时间轴开头；
        * 已经在当前帧（老版本的行为，比如第 50 帧）-> 挪到时间轴开头，
          否则前面那些帧全是空的。
          frame_number 是只读属性，要挪只能用 frames.move()。
    """

    hold = output_hold_frame() if frame_number is None else int(frame_number)

    frames = list(layer.frames)

    if frames:

        frame = frames[0]

        if int(frame.frame_number) > hold:

            try:
                frame = layer.frames.move(int(frame.frame_number), hold)
            except Exception:
                return frame

            try:
                # 标记成 “工具生成的帧”，Dopesheet 里和手动 K 的帧能区分开
                frame.keyframe_type = "GENERATED"
            except Exception:
                pass

        return frame

    frame = layer.frames.new(hold)

    try:
        frame.keyframe_type = "GENERATED"
    except Exception:
        pass

    return frame


def get_output_drawing(obj, layer_name=None, frame_number=None):
    """一路拿到可以写的 Drawing。"""

    if obj.data is None:
        raise RuntimeError("输出对象没有 Grease Pencil 数据")

    layer = get_output_layer(obj.data, layer_name)

    frame = get_output_frame(layer, frame_number)

    drawing = frame.drawing

    if drawing is None:
        raise RuntimeError("输出 Frame 没有 Drawing")

    return drawing


# ============================================================
# 材质
# ============================================================

def is_grease_pencil_material(material):
    """这个材质能不能画线条？

    ⚠️ 结论（实测，见 tools/probe_material5.py）：

      * 线条对象是 Grease Pencil 对象，它的槽位里放的东西
        **必须是 “线条材质”** —— 也就是带 ``material.grease_pencil`` 数据的材质；
      * 普通材质（哪怕带节点树、Principled BSDF）放进槽位里，
        笔画渲染出来是 **0 个像素**，等于什么都没画；
      * 但随便哪个普通材质都能一键补上 GP 数据
        （``bpy.data.materials.create_gpencil_data(mat)``），
        补完就能用了，而且节点树原样保留 —— 只是节点树对笔画颜色无效，
        笔画颜色看的是 ``mat.grease_pencil.color``。
    """

    if material is None:
        return False

    try:
        return material.grease_pencil is not None
    except Exception:
        return False


def ensure_gpencil_material(material):
    """保证材质带 GP 数据（没有就补一个）。"""

    if material is None:
        return None

    if is_grease_pencil_material(material):
        return material

    try:
        bpy.data.materials.create_gpencil_data(material)
    except Exception:
        return material

    # 刚补出来的 GP 数据颜色是默认值；用材质的 “视口显示色” 兜一下，
    # 让用户自己做的材质一放上去就能看见颜色，而不是黑/白一片。
    try:
        style = material.grease_pencil

        if style is not None:
            style.color = tuple(material.diffuse_color)
            style.show_stroke = True
            style.mode = "LINE"
            style.stroke_style = "SOLID"
    except Exception:
        pass

    return material


def apply_material_color(material, color):
    """把颜色写进材质的描边色。

    注意写的是 ``grease_pencil.color``（GP 描边色），
    不是节点树里的 Base Color —— 笔画不看节点树。
    ``diffuse_color`` 也一起写，那是视口 “实体显示” 和无 GP 数据时的兜底色。
    """

    if material is None or color is None:
        return False

    changed = False

    try:
        material.diffuse_color = color
    except Exception:
        pass

    try:
        style = material.grease_pencil

        if style is not None and tuple(style.color) != tuple(color):

            style.color = color
            changed = True

            for attribute, value in (
                ("show_stroke", True),
                ("mode", "LINE"),
                ("stroke_style", "SOLID"),
            ):

                try:
                    setattr(style, attribute, value)
                except Exception:
                    continue
    except Exception:
        pass

    return changed


def ensure_stroke_material(name=None, color=(0.0, 0.0, 0.0, 1.0),
                           thickness=0.01):
    """取得/创建 **插件自带** 的描边材质。

    注意：Blender 5.x 里 Material.grease_pencil 默认是 None，
    必须先调用 bpy.data.materials.create_gpencil_data()。

    另外 show_stroke / show_fill 在 Blender 5.2 里已经标记为
    “预计 6.0 移除”，所以这里只在必要的时候才碰它们。
    """

    if name is None:
        name = config.DEFAULT_MATERIAL_NAME

    material = bpy.data.materials.get(name)

    if material is None:
        material = bpy.data.materials.new(name)

    ensure_gpencil_material(material)
    apply_material_color(material, color)

    return material


def resolve_line_material(props, obj=None):
    """Use a private copy, even when several outputs share a template."""
    custom = props.line_material
    slots = obj.data.materials
    mat = slots[0] if slots else None
    template = custom.name_full if custom else ""
    if not (mat and mat.get("art_line_ink") and mat.users == 1
            and mat.get("art_line_template") == template):
        mat = custom.copy() if custom else bpy.data.materials.new(config.DEFAULT_MATERIAL_NAME)
        mat["art_line_ink"] = True
        mat["art_line_template"] = template
        ensure_gpencil_material(mat)
    apply_material_color(mat, tuple(props.line_color))
    return mat, True


def ensure_material_slot(obj, material):
    """把材质放进输出对象的槽位，返回槽位索引（已存在就复用）。

    线条材质固定用 0 号槽位（见 :func:`assign_material`），
    填充 / 阴影材质从这里往后排。
    """

    if obj is None or material is None:
        return -1

    try:
        materials = obj.data.materials
    except Exception:
        return -1

    for index, existing in enumerate(materials):

        if existing == material:
            return index

    try:
        materials.append(material)
        obj.data.update_tag()

        return len(materials) - 1
    except Exception:
        return -1


def clear_material_slots_after(obj, keep=1):
    """清掉 0 号槽位之后的填充材质（关掉填充时用）。"""

    if obj is None:
        return

    try:
        materials = obj.data.materials
    except Exception:
        return

    while len(materials) > int(keep):

        try:
            materials.pop(index=len(materials) - 1)
        except Exception:
            break

    try:
        obj.data.update_tag()
    except Exception:
        pass


def assign_material(obj, material):
    """把材质放到输出对象上（只用 0 号槽位）。

    注意：换完槽位**必须**给数据打更新标记，
    否则渲染 / 视口还拿着旧材质的求值结果（实测：不打标记就渲染不出来）。
    """

    if material is None or obj is None:
        return False

    try:
        materials = obj.data.materials
    except Exception:
        return False

    try:
        if len(materials) == 0:
            materials.append(material)
        elif materials[0] == material:
            return False
        else:
            materials[0] = material

        obj.data.update_tag()

        return True
    except Exception:
        return False


def apply_output_settings(obj, props):
    """把 “线条颜色 / 线条材质 / 视口置顶” 应用到输出对象上。

    返回 True 表示这次真的改动了什么。
    """

    if obj is None or props is None:
        return False

    changed = False

    material, _owned = resolve_line_material(props, obj)

    if assign_material(obj, material):
        changed = True

    try:
        enabled = bool(getattr(props, "line_show_in_front", True))
    except Exception:
        enabled = True

    if bool(getattr(obj, "show_in_front", False)) != enabled:

        _configure_in_front(obj, enabled)
        changed = True

    return changed


def apply_material_to_strokes(drawing, material_index=0):
    """把 material_index 写到所有 curve 上。"""

    try:
        attribute = drawing.attributes["material_index"]
    except Exception:
        return

    count = len(attribute.data)

    if count == 0:
        return

    try:
        attribute.data.foreach_set(
            "value",
            np.full(count, int(material_index), dtype=np.int32),
        )
    except Exception:
        pass


# ============================================================
# 写入器
# ============================================================

class DrawingWriter(object):
    """把 numpy 数据写进输出 Drawing。

    缓存上一次的 stroke 结构：
        - 结构没变 -> 直接覆盖 position / radius / opacity（最快）
        - 结构变了 -> 重新 add_strokes，再写数据
    """

    def __init__(self):
        self.sizes = None
        self.curve_types = None
        self.point_count = 0

    def invalidate(self):
        """外部改动了输出对象时调用，强制下一次重建。"""

        self.sizes = None
        self.curve_types = None
        self.point_count = 0

    # --------------------------------------------------------

    def _remove_all_strokes(self, drawing):
        """清空 drawing 里所有 stroke。

        不同 Blender 版本对 indices 是位置参数还是关键字参数要求不一样
        （5.2 起强制关键字），所以这里逐种写法退让。
        """

        existing = len(drawing.strokes)

        if existing <= 0:
            return

        indices = list(range(existing))

        # 注意：千万不要用 remove_strokes() 的默认参数，
        # indices 的默认值是 (0,) —— 只会删掉第一条 stroke。
        attempts = (
            ((), {"indices": indices}),
            ((indices,), {}),
        )

        last_error = None

        for args, kwargs in attempts:

            try:
                drawing.remove_strokes(*args, **kwargs)

                if len(drawing.strokes) == 0:
                    return
            except TypeError as error:
                last_error = error
            except Exception as error:
                last_error = error

        if len(drawing.strokes) > 0 and last_error is not None:
            raise last_error

    def _rebuild(self, drawing, sizes):
        """重新构建 stroke 结构。"""

        self._remove_all_strokes(drawing)

        drawing.add_strokes([int(size) for size in sizes])

        self.sizes = np.asarray(sizes, dtype=np.int32).copy()
        self.curve_types = None
        self.point_count = int(self.sizes.sum())

    def _structure_matches(self, drawing, sizes):
        """判断当前 drawing 里的 stroke 结构和 sizes 是否一致。"""

        if self.sizes is None:
            return False

        if self.sizes.size != len(sizes):
            return False

        if not np.array_equal(self.sizes, np.asarray(sizes, dtype=np.int32)):
            return False

        try:
            # 用户手动清空过输出对象 -> 缓存作废，必须重建
            if len(drawing.strokes) == 0:
                return False

            if len(drawing.strokes) != len(sizes):
                return False
        except Exception:
            return False

        return True

    def _write_curve_types(self, drawing, curve_types):
        """只在曲线类型真的变了的时候才写。"""

        curve_types = np.asarray(curve_types, dtype=np.int8)

        if (self.curve_types is not None
                and self.curve_types.shape == curve_types.shape
                and np.array_equal(self.curve_types, curve_types)):

            return

        try:
            drawing.attributes["curve_type"].data.foreach_set(
                "value",
                np.ascontiguousarray(curve_types, dtype=np.int8),
            )
            self.curve_types = curve_types.copy()
        except Exception:
            self.curve_types = None

    # --------------------------------------------------------

    def write(self, drawing, positions, sizes, curve_types=None,
              radii=None, opacity=None, material_index=None,
              material_indices=None, fill_ids=None):
        """写入几何数据。

        positions : float32，长度 = 点数 * 3
        sizes     : 每条 stroke 的点数（>= 2）
        curve_types : int8，长度 = stroke 数（可选）
        radii / opacity : float32，长度 = 点数（可选）
        material_index : int，所有笔画共用一个材质槽位（可选）
        material_indices : int32，长度 = stroke 数，**逐笔画**材质槽位（可选）
        fill_ids : int32，长度 = stroke 数（可选）

            ⚠️ 填充必须写 `fill_id`（实测：只有 `curve_type` 或只有 `fill_id`
            都不会被 GP 填充，两者齐备才填）。同一个 fill_id 的嵌套闭合笔画
            按**奇偶**判定，正好用来表达带孔的区域。
        """

        if drawing is None:
            raise RuntimeError("输出 Drawing 为空")

        sizes = np.asarray(sizes, dtype=np.int32)

        if sizes.size == 0:
            # 没有线条：清空输出
            self._remove_all_strokes(drawing)
            self.invalidate()

            return 0, 0

        point_count = int(sizes.sum())

        if positions.size != point_count * 3:
            raise RuntimeError(
                "positions 长度和 stroke 点数不一致: {} != {}".format(
                    positions.size, point_count * 3
                )
            )

        # ----------------------------------------------------
        # 结构
        # ----------------------------------------------------

        if not self._structure_matches(drawing, sizes):
            self._rebuild(drawing, sizes)

        # ----------------------------------------------------
        # 曲线类型
        # ----------------------------------------------------

        if curve_types is not None and curve_types.size == sizes.size:
            self._write_curve_types(drawing, curve_types)

        # ----------------------------------------------------
        # 位置
        #
        # 一定要先确认属性长度和点数一致再写：
        # 长度对不上还去 foreach_set，是会把 Blender 直接搞崩的。
        # ----------------------------------------------------

        position_attribute = self._point_attribute(drawing, "position",
                                                   point_count)

        try:
            position_attribute.data.foreach_set(
                "vector",
                np.ascontiguousarray(positions, dtype=np.float32),
            )
        except Exception as error:
            raise RuntimeError("写入 position 失败: {}".format(error))

        # ----------------------------------------------------
        # 半径
        # ----------------------------------------------------

        if radii is not None and radii.size == point_count:

            attribute = self._point_attribute(drawing, "radius", point_count,
                                              create=True)

            if attribute is not None:

                try:
                    attribute.data.foreach_set(
                        "value",
                        np.ascontiguousarray(radii, dtype=np.float32),
                    )
                except Exception:
                    pass

        # ----------------------------------------------------
        # 透明度
        # ----------------------------------------------------

        if opacity is not None and opacity.size == point_count:

            attribute = self._point_attribute(drawing, "opacity", point_count,
                                              create=True)

            if attribute is not None:

                try:
                    attribute.data.foreach_set(
                        "value",
                        np.ascontiguousarray(opacity, dtype=np.float32),
                    )
                except Exception:
                    pass

        # ----------------------------------------------------
        # 材质
        # ----------------------------------------------------

        if material_indices is not None:

            self._write_curve_int(drawing, "material_index",
                                  material_indices, sizes.size)

        elif material_index is not None:
            apply_material_to_strokes(drawing, material_index)

        # ----------------------------------------------------
        # 填充标记
        # ----------------------------------------------------

        if fill_ids is not None:
            if not self._write_curve_int(drawing, "fill_id", fill_ids, sizes.size):
                raise RuntimeError("写入 Grease Pencil fill_id 失败")
            for name in ("cyclic", "hide_stroke"):
                attr = drawing.attributes.get(name)
                if attr is None:
                    attr = drawing.attributes.new(name, "BOOLEAN", "CURVE")
                attr.data.foreach_set("value", np.ones(sizes.size, dtype=bool))

        # 通知 Blender 点的位置变了（视图要重画）
        try:
            drawing.tag_positions_changed()
        except Exception:
            pass

        return int(sizes.size), point_count

    def _write_curve_int(self, drawing, name, values, expected_count):
        """写一个 CURVE 域的整数属性（material_index / fill_id）。

        长度对不上时宁可不写 —— 拿错长度的数组去 foreach_set
        会把 Blender 直接搞崩（这条教训在 position 上已经吃过一次）。
        """

        values = np.asarray(values, dtype=np.int32)

        if values.size != int(expected_count):
            return False

        attribute = None

        try:
            attribute = drawing.attributes[name]
        except Exception:
            attribute = None

        if attribute is None:

            try:
                attribute = drawing.attributes.new(name, "INT", "CURVE")
            except Exception:
                return False

        try:
            if len(attribute.data) != values.size:
                return False

            attribute.data.foreach_set(
                "value", np.ascontiguousarray(values, dtype=np.int32))

            return True
        except Exception:
            return False

    def _point_attribute(self, drawing, name, expected_count,
                         create=False):
        """取 POINT 域属性，并确保长度和点数一致。

        长度不一致时返回 None（radii/opacity），
        position 是必需属性，取不到或长度不对就直接报错。

        create=True 时会在属性不存在的情况下创建它 ——
        radius / opacity 就是这种 “可以没有、但我们想写” 的属性。
        """

        attribute = None

        try:
            attribute = drawing.attributes[name]
        except Exception:
            attribute = None

        if attribute is None and create:

            try:
                attribute = drawing.attributes.new(name, "FLOAT", "POINT")
            except Exception:
                attribute = None

        if attribute is None:

            if name == "position":
                raise RuntimeError("输出 Drawing 缺少 position 属性")

            return None

        try:
            size = len(attribute.data)
        except Exception:

            if name == "position":
                raise RuntimeError("无法读取 position 属性长度")

            return None

        if size != expected_count:

            if name == "position":
                raise RuntimeError(
                    "position 属性长度和点数不一致: {} != {}".format(
                        size, expected_count
                    )
                )

            return None

        return attribute


# ============================================================
# 颜色 / 材质 / 视口置顶（输出对象的 “外表”，和几何无关）
# ============================================================

def appearance_signature(props, obj):
    """线条颜色 / 材质 / 视口置顶 的现状。

    改动这些不需要重算线条，所以单独比一个签名就够。
    签名里带上 “输出对象**当前**是什么样”，于是层序被手动改乱、或者老文件
    里存着 3D 层序时，下次同步会自愈。
    """

    custom = getattr(props, "line_material", None)

    color = tuple(round(float(channel), 6)
                  for channel in getattr(props, "line_color",
                                         (0.0, 0.0, 0.0, 1.0)))

    slot = None

    if obj is not None and len(obj.data.materials) > 0:
        material = obj.data.materials[0]
        slot = material.name if material is not None else None

    return (custom.name if custom is not None else None,
            color,
            bool(getattr(props, "line_show_in_front", True)),
            slot)


class Appearance(object):
    """输出对象 “外表” 的同步器（带自己的变化检测）。"""

    def __init__(self):

        self.signature = None

    def reset(self):

        self.signature = None

    def apply(self, props, output_obj):
        """颜色 / 材质 / 视口置顶 有变化就应用一次。返回是否干了活。"""

        signature = appearance_signature(props, output_obj)

        if signature == self.signature:
            return False

        apply_output_settings(output_obj, props)

        # 顺手把叠压规则压回正轨（2D 层序 + Lines → Shade → Fill）：
        # 老对象里存着 3D 层序时，线与填充共面会让填充一块块压上来。
        enforce_output_order(output_obj)

        # 就算没写成功也记下签名，否则每次同步都会重试
        self.signature = appearance_signature(props, output_obj)

        return True


# ============================================================
# 删除
# ============================================================

def remove_object(obj):
    """彻底删掉输出对象。"""

    if obj is None:
        return

    data = None

    try:
        data = obj.data
    except Exception:
        data = None

    try:
        bpy.data.objects.remove(obj, do_unlink=True)
    except Exception:
        return

    if data is not None:

        try:
            if data.users == 0:
                bpy.data.grease_pencils.remove(data)
        except Exception:
            pass
