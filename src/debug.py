"""调试文本输出：**唯一的**诊断文件，每次写入都整份重写。

用户的要求很明确 —— 不做增量累积。所以这里不持有常开句柄，
每次 :func:`dump` 都自己 ``open(..., "w")``：文件里永远只有最近这一次同步的数据。

**这一整块（写什么、写到哪、怎么写）都归这个模块**：别处只管把当前这一轮的
数据交给 :func:`dump`，不参与任何格式或路径的决定。

写进去的是这条链上每一段的数据：

  1. Line Art 原始数据（切分之前）
  2. 切分后的单条模型边（带边号）
  3. 艺术化之后的线（真正写到输出对象的那些点）
  4. 输出对象**真正画出来**的线（以它为准核对拐角在不在模型顶点上）

各步骤的产物按名字放进 ``results`` 字典（见 :func:`dump`），想加一段新的
诊断就在这里读它、写它。
"""

import os

import numpy as np

# 调试文件名（固定放在插件目录下）
DEBUG_FILE_NAME = "art_line_trace.log"


def debug_path():
    """调试文件的绝对路径。"""

    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        DEBUG_FILE_NAME)


def remove_legacy_files():
    """删掉旧版本散落在 temp 目录里的诊断文件。

    现在**只有**插件目录下的 art_line_trace.log 一个调试文件，
    这里把老版本留下的清掉，免得用户还在看那些过期的数据。
    """

    import shutil
    import tempfile

    folder = os.path.join(tempfile.gettempdir(), "art_line_points")

    if os.path.isdir(folder):
        shutil.rmtree(folder, ignore_errors=True)


# ============================================================
# 数据来源：从会话里按名字取各步骤的产物
# ============================================================

RAW = "raw"
SPLIT = "split"
STYLED = "styled"


def _format_points(block, indent="    "):
    """一个点一行。"""

    return ["{}{:4d} {:+.6f} {:+.6f} {:+.6f}".format(
        indent, index, float(point[0]), float(point[1]), float(point[2]))
        for index, point in enumerate(np.asarray(block, dtype=np.float64))]


def _stroke_lines(flat, counts, label):
    """把扁平点数组按 stroke 写成若干行。"""

    points = np.asarray(flat, dtype=np.float64).reshape(-1, 3)
    counts = np.asarray(counts, dtype=np.int64)

    lines = []
    cursor = 0

    for index, size in enumerate(counts.tolist()):

        block = points[cursor:cursor + size]
        cursor += size

        lines.append("  {} {} n={}".format(label, index, size))
        lines.extend(_format_points(block))

    return lines


def _output_lines(output_obj):
    """输出对象里真正存在的笔画。"""

    data = getattr(output_obj, "data", None)

    if data is None:
        return ["  （输出对象没有数据）"]

    lines = []

    for layer in data.layers:

        for frame in list(layer.frames):

            drawing = getattr(frame, "drawing", None)

            if drawing is None:
                continue

            lines.append("  layer {} strokes={}".format(
                layer.name, len(drawing.strokes)))

            for index, stroke in enumerate(drawing.strokes):

                points = stroke.points

                if not len(points):
                    continue

                first = points[0].position
                last = points[len(points) - 1].position

                lines.append(
                    "    s{:03d} n={:4d} "
                    "first {:+.6f} {:+.6f} {:+.6f}  "
                    "last {:+.6f} {:+.6f} {:+.6f}".format(
                        index, len(points),
                        first[0], first[1], first[2],
                        last[0], last[1], last[2]))

    return lines


def _section(lines, title, body):
    """加一段标题 + 若干行。"""

    lines.append("")
    lines.append("# ===== {} =====".format(title))

    if isinstance(body, str):
        lines.append(body)
    else:
        lines.extend(body)


# ============================================================
# 唯一的对外入口
# ============================================================

def dump(scene, output_obj, results):
    """整份重写调试文件。

    scene      : 当前场景（取帧号）
    output_obj : 输出对象
    results    : ``{名字: 该步骤的产物}``，键见 :data:`RAW` / :data:`SPLIT` /
                 :data:`STYLED`；缺谁的当场说明谁没跑。
    """

    results = results or {}

    lines = [
        "=== art_line: 当前帧的数据（每次同步整份重写）===",
        "frame={}  scene={}".format(int(getattr(scene, "frame_current", -1)),
                                   getattr(scene, "name", "")),
    ]

    raw = results.get(RAW)

    if raw is None:
        _section(lines, "1) Line Art 原始数据（切分前）", "（这一帧没有读到）")
    else:
        positions, counts = raw
        _section(lines, "1) Line Art 原始数据（切分前）",
                 "strokes={} points={}".format(int(np.asarray(counts).size),
                                               int(np.asarray(positions).size
                                                   // 3)))
        lines.extend(_stroke_lines(positions, counts, "stroke"))

    split = results.get(SPLIT)

    if split is None:
        _section(lines, "2) 切分后的单条模型边", "（这一帧没有切出单边）")
    else:
        positions, counts, edge_ids = split
        _section(lines, "2) 切分后的单条模型边",
                 "edges={} points={}".format(int(np.asarray(counts).size),
                                             int(np.asarray(positions).size
                                                 // 3)))
        lines.extend(_stroke_lines(positions, counts, "edge"))

        lines.append("  edge_ids: {}".format(
            " ".join(str(int(value))
                     for value in np.asarray(edge_ids).tolist())))

    styled = results.get(STYLED)

    if styled is None:
        _section(lines, "3) 艺术化之后的线", "（这一帧没有上风格）")
    else:
        positions, counts = styled
        _section(lines, "3) 艺术化之后的线",
                 "strokes={} points={}".format(int(np.asarray(counts).size),
                                               int(np.asarray(positions).size
                                                   // 3)))
        lines.extend(_stroke_lines(positions, counts, "stroke"))

    # 以后新增步骤：在这里按名字取 results，自己写一段即可。

    if output_obj is None:
        _section(lines, "4) 输出对象真正画出来的线", "（没有输出对象）")
    else:
        _section(lines, "4) 输出对象真正画出来的线",
                 _output_lines(output_obj))

    with open(debug_path(), "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
        handle.write("\n")
