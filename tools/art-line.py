import bpy


# ============================================================
# 配置
# ============================================================

LINE_ART_NAME = "线条画"
OUTPUT_NAME = "艺术线条"
LAYER_NAME = "Lines"


# ============================================================
# 获取 Line Art evaluated Drawing
# ============================================================

def get_line_art_drawing():

    obj = bpy.data.objects.get(LINE_ART_NAME)

    if obj is None:
        raise RuntimeError(
            f"找不到 Line Art 对象: {LINE_ART_NAME}"
        )

    depsgraph = bpy.context.evaluated_depsgraph_get()
    depsgraph.update()

    obj_eval = obj.evaluated_get(depsgraph)

    if obj_eval.data is None:
        raise RuntimeError(
            "Line Art evaluated data 为空"
        )

    gp_data = obj_eval.data

    if len(gp_data.layers) == 0:
        raise RuntimeError(
            "Line Art 没有 Grease Pencil Layer"
        )

    # 直接取第一个 Layer
    layer = list(gp_data.layers)[0]

    # --------------------------------------------------------
    # 不使用:
    #
    #     layer.frames.get(frame_number)
    #
    # Blender 5.2.1 这里会把 int 当成 key，
    # 从而报 "key must be a string or tuple"
    # --------------------------------------------------------

    frames = list(layer.frames)

    if not frames:
        raise RuntimeError(
            "Line Art Layer 没有 Frame"
        )

    # 当前先使用第一个 Frame
    frame = frames[0]

    return frame.drawing


# ============================================================
# 创建 / 获取输出 Grease Pencil
# ============================================================

def get_output_object():

    obj = bpy.data.objects.get(OUTPUT_NAME)

    if obj is not None:

        if obj.type != "GREASEPENCIL":
            raise RuntimeError(
                f"{OUTPUT_NAME} 已存在，但不是 Grease Pencil 对象"
            )

        return obj

    # 这是你当前 Blender 5.2.1 环境已经验证可用的 API
    gp_data = bpy.data.grease_pencils.new(
        OUTPUT_NAME
    )

    obj = bpy.data.objects.new(
        OUTPUT_NAME,
        gp_data
    )

    bpy.context.collection.objects.link(obj)

    return obj


# ============================================================
# 获取输出 Layer
# ============================================================

def get_output_layer(gp_data):

    layers = list(gp_data.layers)

    for layer in layers:

        if layer.name == LAYER_NAME:
            return layer

    return gp_data.layers.new(
        LAYER_NAME,
        set_active=True
    )


# ============================================================
# 获取输出 Frame
# ============================================================

def get_output_frame(layer):

    frames = list(layer.frames)

    # 已经存在 Frame 就直接使用第一个
    if frames:
        return frames[0]

    # 没有 Frame 才创建
    return layer.frames.new(
        bpy.context.scene.frame_current
    )


# ============================================================
# 重建输出 Drawing
# ============================================================

def rebuild_output(drawing_src):

    output_obj = get_output_object()

    gp_data = output_obj.data

    layer = get_output_layer(
        gp_data
    )

    frame = get_output_frame(
        layer
    )

    drawing_dst = frame.drawing

    # --------------------------------------------------------
    # 清空旧 Stroke
    # --------------------------------------------------------

    old_stroke_count = len(
        drawing_dst.strokes
    )

    if old_stroke_count > 0:

        drawing_dst.remove_strokes(
            list(range(old_stroke_count))
        )

    # --------------------------------------------------------
    # 提取 Source Stroke
    # --------------------------------------------------------

    source_strokes = []
    stroke_sizes = []

    for stroke in drawing_src.strokes:

        point_count = len(
            stroke.points
        )

        if point_count < 2:
            continue

        points = []

        for point in stroke.points:

            # 这里就是我们之前已经验证过的关键：
            # 直接复制 Line Art 的 3D position
            points.append(
                point.position.copy()
            )

        source_strokes.append(
            points
        )

        stroke_sizes.append(
            len(points)
        )

    # --------------------------------------------------------
    # 没有 Stroke
    # --------------------------------------------------------

    if not stroke_sizes:

        print(
            "[LineArt] 当前没有可输出的 Stroke"
        )

        return output_obj

    # --------------------------------------------------------
    # 创建 Stroke
    # --------------------------------------------------------

    drawing_dst.add_strokes(
        stroke_sizes
    )

    # --------------------------------------------------------
    # Position Attribute
    # --------------------------------------------------------

    position_attr = (
        drawing_dst.attributes["position"]
    )

    # --------------------------------------------------------
    # 写入 3D 坐标
    # --------------------------------------------------------

    point_index = 0

    for points in source_strokes:

        for pos in points:

            position_attr.data[
                point_index
            ].vector = pos

            point_index += 1

    return output_obj


# ============================================================
# 主函数
# ============================================================

def generate_line_art():

    print()
    print("========================================")
    print("[LineArt] 开始生成")
    print("========================================")

    # --------------------------------------------------------
    # 获取 Evaluated Line Art
    # --------------------------------------------------------

    drawing_src = get_line_art_drawing()

    print(
        "[LineArt] Source Stroke:",
        len(drawing_src.strokes)
    )

    total_points = 0

    for index, stroke in enumerate(
        drawing_src.strokes
    ):

        count = len(
            stroke.points
        )

        total_points += count

        print(
            f"  Stroke {index}: {count} points"
        )

    print(
        "[LineArt] Source Points:",
        total_points
    )

    # --------------------------------------------------------
    # 复制到新的 Grease Pencil
    # --------------------------------------------------------

    output_obj = rebuild_output(
        drawing_src
    )

    # --------------------------------------------------------
    # 获取输出 Drawing
    # --------------------------------------------------------

    output_layers = list(
        output_obj.data.layers
    )

    output_layer = None

    for layer in output_layers:

        if layer.name == LAYER_NAME:
            output_layer = layer
            break

    if output_layer is None:
        raise RuntimeError(
            "找不到输出 Layer"
        )

    output_frames = list(
        output_layer.frames
    )

    if not output_frames:
        raise RuntimeError(
            "输出 Layer 没有 Frame"
        )

    output_drawing = (
        output_frames[0].drawing
    )

    output_stroke_count = (
        len(output_drawing.strokes)
    )

    output_point_count = sum(
        len(stroke.points)
        for stroke in output_drawing.strokes
    )

    print(
        "[LineArt] Output Stroke:",
        output_stroke_count
    )

    print(
        "[LineArt] Output Points:",
        output_point_count
    )

    print(
        "[LineArt] 输出对象:",
        output_obj.name
    )

    print("========================================")
    print("[LineArt] 完成")
    print("========================================")
    print()


# ============================================================
# 执行
# ============================================================

generate_line_art()