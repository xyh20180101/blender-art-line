"""线条画（Line Art）数据源。

这一部分对应 tools/art-line.py 里 “获取 Line Art evaluated Drawing” 的逻辑：

    depsgraph = bpy.context.evaluated_depsgraph_get()
    obj_eval   = obj.evaluated_get(depsgraph)
    gp_data    = obj_eval.data
    layer      = list(gp_data.layers)[0]
    frame      = list(layer.frames)[0]
    drawing    = frame.drawing

区别只在于：这里不是一次性读取，而是每次同步时都重新读一遍，
所以物体 / 摄像机 / 时间轴变化之后拿到的一定是最新结果。

读取几何时优先使用 attributes + foreach_get（numpy 批量读），
不用 strokes 逐个 point 访问 —— 后者在点数多的时候会拖慢实时更新。
"""

import numpy as np

import bpy

from . import config


class LineArtError(RuntimeError):
    """线条画数据源不可用。"""


# ============================================================
# 查找线条画对象
# ============================================================

def has_line_art_modifier(obj):
    """对象身上是否挂着 Line Art 修改器。"""

    if obj is None or obj.type != "GREASEPENCIL":
        return False

    try:
        modifiers = list(obj.modifiers)
    except Exception:
        return False

    for modifier in modifiers:

        try:
            if modifier.type == "LINEART":
                return True
        except Exception:
            continue

    return False


def is_output_object(obj):
    """是不是本插件生成的对象（避免把输出又当成输入）。"""

    if obj is None:
        return False

    try:
        return bool(obj.get(config.OUTPUT_MARKER, False))
    except Exception:
        return False


def _candidates():
    """按优先级列出场景里所有可能当数据源的 Grease Pencil 对象。"""

    objects = config.view_layer_objects()

    # 1. 带 Line Art 修改器的 Grease Pencil
    # 2. 名字叫 “线条画” 的 Grease Pencil（tools/art-line.py 的默认约定）
    # 3. 其它 Grease Pencil
    with_modifier = []
    named = []
    others = []

    for obj in objects:

        if obj.type != "GREASEPENCIL":
            continue

        if is_output_object(obj):
            continue

        if has_line_art_modifier(obj):
            with_modifier.append(obj)
        elif config.DEFAULT_SOURCE_NAME in obj.name:
            named.append(obj)
        else:
            others.append(obj)

    return with_modifier + named + others


def median_point_spacing(drawing):
    """一份 drawing 上相邻点间距的中位数（世界单位）。

    用来给 “简化容差” 挑一个合适的推荐值：容差只有和源点距同量级才有意义。
    没有线段（点数 < 2）时返回 None。
    """

    if drawing is None or len(drawing.strokes) == 0:
        return None

    sizes = stroke_sizes(drawing)

    total = int(sizes.sum())

    if total < 2:
        return None

    positions = np.zeros(total * 3, dtype=np.float32)

    try:
        drawing.attributes["position"].data.foreach_get("vector", positions)
    except Exception:
        return None

    positions = positions.reshape(-1, 3)

    steps = []
    index = 0

    for size in sizes:

        size = int(size)
        block = positions[index:index + size]
        index += size

        if size >= 2:

            delta = block[1:] - block[:-1]
            steps.extend(np.sqrt((delta * delta).sum(axis=1)).tolist())

    if not steps:
        return None

    value = float(np.median(np.asarray(steps, dtype=np.float64)))

    return value if value > 0.0 else None


def find_line_art_object(preferred_name=None):
    """找到场景里的线条画对象。

    preferred_name 是 UI 上手动指定的对象；没给就按
    “带 Line Art 修改器 → 名字里含线条画 → 其它 Grease Pencil” 的顺序找第一个。
    """

    if preferred_name:

        obj = config.resolve_object(preferred_name)

        if obj is not None and obj.type == "GREASEPENCIL" \
                and not is_output_object(obj):
            return obj

    for obj in _candidates():

        try:
            require_drawing(obj)
        except LineArtError:
            continue

        return obj

    return None


# ============================================================
# 取 evaluated Drawing
# ============================================================

def _evaluated_source(obj):
    """取对象的 evaluated 版本（真正参与计算的数据）。"""

    depsgraph = bpy.context.evaluated_depsgraph_get()

    evaluated = obj.evaluated_get(depsgraph)

    if evaluated is None:
        raise LineArtError("无法获取对象的 evaluated 版本")

    return evaluated


def read_stroke_depth_offset(obj):
    """读 Line Art 修改器的 ``stroke_depth_offset``（没有就返回 0）。

    ⚠️ **只读，永远不要去改它。**

    官方说明：

        stroke_depth_offset
            Move strokes slightly towards the camera to avoid clipping
            while preserve depth for the viewport
            (in [-0.1, inf], **default 0.05**)

    它把每个线点沿 “点 → 相机” 推出去 0.05（世界单位），实测立方体
    （边长 2）上每个线点到最近模型顶点**精确差 0.050000**，看起来很像是
    “端点不落在模型顶点上” 的元凶。

    但它是 Line Art 的**输入条件**，不是可以随手抹掉的显示偏移。实测
    （``tools/probe_fill_align2.py``，正交正视立方体）把它归零会改变
    Line Art 自己输出**哪些边**：

        offset = 0.05 → 链 (1,-1.05,1) → (1,-1.05,-1) → (-1,-1.05,-1)
                        → (-1,-1.05,1) → (1,0.95,1)，闭合，四条轮廓边都在
        offset = 0    → 链 (1,-1,1) → (1,-1,-1) → (-1,-1,-1) → (-1,-1,1)
                        → (1,1,1)，**v1 → v5 那条边没了**

    少了那条边，填充边界缺一整条，``fill_boundary_aligns_with_strokes``
    从 1.0 掉到 0.75。所以插件只读它、不改它 —— 用户怎么设就怎么用。
    """

    if obj is None:
        return 0.0

    try:
        modifiers = list(obj.modifiers)
    except Exception:
        return 0.0

    for modifier in modifiers:

        try:
            if modifier.type != "LINEART":
                continue
        except Exception:
            continue

        try:
            return float(modifier.stroke_depth_offset)
        except Exception:
            continue

    return 0.0


def get_source_drawing(obj):
    """取回 Line Art 算完之后的 Drawing。

    ⚠️ **只从 evaluated data 里取，绝不回退到 `obj.data`。**

    原始 data 上的 drawing 可能是**上一次求值留下的缓存**：它相对模型顶点
    有一个固定的世界偏移（实测把立方体平移 0.75 之后，旧点离模型顶点的
    距离正好也是 0.75）。一旦按 “stroke 最多” 去挑，那些陈旧的几何就会
    因为条数不少而胜出 —— 表现是移动 / 旋转模型之后线条不跟着走。

    evaluated data 里的 drawing 才是这一帧 Blender 真正算出来的那份，
    没有可挑的余地。
    """

    if obj is None:
        raise LineArtError("没有指定线条画对象")

    if obj.type != "GREASEPENCIL":
        raise LineArtError(
            "数据源对象不是 Grease Pencil 对象: {}".format(config.safe_name(obj))
        )

    gp_data = _evaluated_source(obj).data

    if gp_data is None:
        raise LineArtError("线条画 evaluated data 为空")

    if len(gp_data.layers) == 0:
        raise LineArtError("线条画没有 Grease Pencil Layer")

    # Read the held frame at the current time, including baked Line Art.
    # Never pick a denser drawing from a different frame.
    targets = {m.target_layer for m in obj.modifiers if m.type == "LINEART"}
    layers = [layer for layer in gp_data.layers if layer.name in targets]
    drawing = None
    for layer in layers or gp_data.layers:
        frame = layer.current_frame()
        if frame and (drawing is None or len(frame.drawing.strokes) > len(drawing.strokes)):
            drawing = frame.drawing

    if drawing is None:
        raise LineArtError("线条画没有可用的 Drawing")

    return drawing


def require_drawing(obj):
    """只做“能不能读出 drawing”的检查。"""

    return get_source_drawing(obj)


# ============================================================
# 读取几何（numpy）
# ============================================================

def stroke_sizes(drawing):
    """每条 stroke 的点数。

    ⚠️ **直接数 stroke.points**，不要用 ``drawing.curve_offsets`` 做差分推：
    那个属性会滞后 / 不完整（实测视图里 7 条 stroke 时它只给出 2 条），
    于是下游按错条数解释坐标 —— 位置全乱、认不上模型的边。
    几百条 stroke 直接数也是毫秒级。
    """

    return np.asarray([len(stroke.points) for stroke in drawing.strokes],
                      dtype=np.int32)



def _mix32(values):
    """murmur3 的 32 位终结器。

    纯异或校验的问题是：它会把很多变化互相抵消
    （比如两个坐标一增一减，异或结果不变），
    变化检测就被骗过去了 —— 表现就是 “物体在动，线条却不动”。
    这里用乘法 + 移位把每个字都扩散开，再求和，可靠得多。
    """

    values = np.ascontiguousarray(values, dtype=np.uint32)

    values = values ^ (values >> np.uint32(16))
    values = values * np.uint32(0x85EBCA6B)
    values = values ^ (values >> np.uint32(13))
    values = values * np.uint32(0xC2B2AE35)
    values = values ^ (values >> np.uint32(16))

    return values


def strong_checksum_of(array):
    """可靠的 64 位校验（32 位累加 + 32 位平方和）。

    比 checksum_of 贵一点点，但在几万个点这个量级上依然是微秒级。
    """

    if array is None or len(array) == 0:
        return 0

    view = np.ascontiguousarray(array, dtype=np.float32).view(np.uint32)

    mixed = _mix32(view).astype(np.uint64)

    low = int(mixed.sum() & np.uint64(0xFFFFFFFF))
    high = int(((mixed * mixed) >> np.uint64(32)).sum() & np.uint64(0xFFFFFFFF))

    return ((high << 32) | low) & 0xFFFFFFFFFFFFFFFF


def checksum_of(array):
    """便宜的数组校验和（异或）。

    只在不需要严格可靠的地方使用（比如抽稀前后的自比较）。
    变化检测请用 strong_checksum_of。
    """

    if array is None or len(array) == 0:
        return 0

    # 统一转成 int32 再取二进制；int8 / float32 都能安全转换
    # （直接 view 会在长度不是 4 的倍数时报错）
    view = np.ascontiguousarray(array, dtype=np.int32)

    if view.size == 0:
        return 0

    return int(np.bitwise_xor.reduce(view))


# ============================================================
# 源快照（含它自己的变化检测）
# ============================================================

class Snapshot(object):
    """一份源几何快照（纯 numpy）。"""

    __slots__ = ("positions", "sizes", "curve_types", "point_count", "cyclic")

    def __init__(self):

        self.positions = np.zeros(0, dtype=np.float32)
        self.sizes = np.zeros(0, dtype=np.int32)
        self.curve_types = np.zeros(0, dtype=np.int8)
        self.point_count = 0
        self.cyclic = np.zeros(0, dtype=bool)


class Source(object):
    """持续读取同一个线条画对象，并记住上一次的快照。

    “变化检测” 是数据源自己的事，所以放在这里：调用方只管要一份最新的
    ``Snapshot``，不用关心怎么比对。签名相同就把上一份原样还回去。
    """

    def __init__(self):

        self.name = ""
        self.snapshot = None
        self.signature = None

    def reset(self):

        self.snapshot = None
        self.signature = None

    def read(self, obj):
        """读一次源。参数没变就复用上一份快照。"""

        if obj is None:
            raise LineArtError("没有指定线条画对象")

        drawing = get_source_drawing(obj)

        sizes = stroke_sizes(drawing)
        if sizes.size == 0:

            signature = (0, 0, 0)

            if self.signature == signature and self.snapshot is not None:
                return self.snapshot

            self.signature = signature
            self.snapshot = Snapshot()

            return self.snapshot

        point_count = int(sizes.sum())

        positions = np.zeros(point_count * 3, dtype=np.float32)

        drawing.attributes["position"].data.foreach_get("vector", positions)

        cyclic = np.zeros(sizes.size, dtype=bool)
        curve_types = np.ones(sizes.size, dtype=np.int8)
        if "curve_type" in drawing.attributes:
            drawing.attributes["curve_type"].data.foreach_get("value", curve_types)
        if "cyclic" in drawing.attributes:
            drawing.attributes["cyclic"].data.foreach_get("value", cyclic)
        signature = (sizes.tobytes(), cyclic.tobytes(), curve_types.tobytes(),
                     positions.tobytes())
        if self.signature == signature and self.snapshot is not None:
            return self.snapshot

        snapshot = Snapshot()
        snapshot.positions = positions
        snapshot.cyclic = cyclic
        snapshot.sizes = sizes.astype(np.int32, copy=False)
        snapshot.curve_types = curve_types
        snapshot.point_count = point_count

        self.snapshot = snapshot
        self.signature = signature

        return snapshot


# ============================================================
# 统计信息
# ============================================================
