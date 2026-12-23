"""线条形状、三维抖动、断笔与线宽。共享边界的形状处理早于笔触处理。"""
import math
import numpy as np
from . import noise


class EdgeFrame:
    """所属物体的采样坐标系。未归属的辅助线使用世界坐标。"""
    def __init__(self, space):
        self.space = space


class StyleResult(object):
    """一遍艺术化的结果。"""

    __slots__ = ("positions", "counts", "radii", "seed")

    def __init__(self, positions, counts, radii, seed):

        self.positions = positions
        self.counts = counts
        self.radii = radii
        self.seed = seed


# ============================================================
# 基础工具
# ============================================================

def stroke_blocks(flat, counts):
    """按 counts 逐条切出 ``(n,3)`` 的**视图**（就地改写会作用到原数组）。

    ⚠️ 刻意不指定 dtype：调用方手里的数组是 float32 时，
    逐条平滑之类的就地运算必须留在 float32 里。
    """

    points = np.asarray(flat).reshape(-1, 3)
    counts = np.asarray(counts, dtype=np.int64)

    blocks = []
    cursor = 0

    for size in counts.tolist():

        blocks.append(points[cursor:cursor + size])
        cursor += size

    return blocks


def point_slices(counts):
    """每条 stroke 的 ``slice``（**按点索引**，不是扁平 float 下标）。"""

    slices = []
    start = 0

    for count in counts:

        count = int(count)

        if count <= 0:
            continue

        end = start + count

        slices.append(slice(start, end))

        start = end

    return slices


def arc_length(block):
    """一条 stroke 上每个点到起点的累计弧长。"""

    count = block.shape[0]

    parameter = np.zeros(count, dtype=np.float64)

    if count < 2:
        return parameter

    delta = block[1:] - block[:-1]

    parameter[1:] = np.cumsum(np.sqrt((delta * delta).sum(axis=1)))

    return parameter


def _fade(value, edge0, edge1):
    """smoothstep：把 value 从 edge0..edge1 平滑映射到 0..1。"""

    t = np.clip((value - edge0) / max(edge1 - edge0, 1e-9), 0.0, 1.0)

    return t * t * (3.0 - 2.0 * t)


def resample(positions, counts, spacing, maximum=0):
    """把折线**逐段**加密成大致等距的点。

    Line Art 的点很稀疏（立方体轮廓只有 2~7 个点），而手绘波浪的波长只有
    0.3 单位左右，直接在稀疏点上采样噪声等于完全采不到波形，所以必须先加密。

    ⚠️ 必须在**每段内部**插点，而不是按整条弧长重新布点：后者会把落在采样点
    之间的原始顶点（模型尖角）丢掉，轮廓会被圆化。这里每个原始顶点恰好
    出现一次，位置分毫不动。
    """

    spacing = float(spacing)

    if spacing <= 0.0 or positions.size == 0 or counts.size == 0:
        return positions, counts

    blocks = positions.reshape(-1, 3)

    # Very small typed values can otherwise allocate gigabytes before the
    # final point limit. Exclude jumps between strokes from the arc length.
    steps = np.linalg.norm(np.diff(blocks, axis=0), axis=1)
    ends = np.cumsum(counts[counts > 0])[:-1]
    steps[ends-1] = 0.
    budget = min(1_000_000, max(1, int(maximum))) if maximum else 1_000_000
    spacing = max(spacing, float(steps.sum(dtype=np.float64)) / budget)

    # One vectorized interpolation pass. Each last point has a single
    # sample and no interpolation into the next stroke.
    ratio = steps.astype(np.float64) / spacing
    repeat = np.ones(len(blocks),np.int64)
    repeat[:-1] = np.maximum(1,np.ceil(ratio-np.minimum(.01,2e-6*ratio)))
    index = np.repeat(np.arange(len(blocks)),repeat)
    first = np.cumsum(repeat)-repeat
    t = (np.arange(len(index))-first[index])/repeat[index]
    result = blocks[index].astype(np.float64)
    result += t[:,None]*(blocks[np.minimum(index+1,len(blocks)-1)]-blocks[index])
    starts = np.r_[0,ends]
    sizes = np.add.reduceat(repeat,starts).astype(np.int32)
    return result.astype(np.float32).ravel(),sizes


# ============================================================
# 简化
# ============================================================

def simplify(positions, counts, tolerance):
    """去掉与上一个保留点距离小于 tolerance 的中间点。

    每条 stroke 的第一个点和最后一个点一定保留。
    """

    if tolerance <= 0.0 or positions.size == 0 or not np.any(counts > 2):
        return positions, counts

    keep = np.zeros(positions.shape[0] // 3, dtype=bool)

    tolerance_sq = float(tolerance) * float(tolerance)
    index = 0

    for count in counts:

        count = int(count)

        if count <= 0:
            continue

        block = positions[index * 3:(index + count) * 3].reshape(count, 3)

        if count <= 2:

            keep[index:index + count] = True
            index += count
            continue

        local_keep = np.zeros(count, dtype=bool)
        local_keep[0] = True
        local_keep[count - 1] = True

        last = block[0]

        for local in range(1, count - 1):

            delta = block[local] - last

            if float(delta.dot(delta)) >= tolerance_sq:
                local_keep[local] = True
                last = block[local]

        keep[index:index + count] = local_keep
        index += count

    new_positions = positions.reshape(-1, 3)[keep].reshape(-1)

    new_counts = []
    index = 0

    for count in counts:

        count = int(count)
        kept = int(keep[index:index + count].sum())

        if kept >= 2:
            new_counts.append(kept)

        index += count

    if not new_counts:
        return positions, counts

    return (
        new_positions.astype(np.float32, copy=False),
        np.asarray(new_counts, dtype=np.int32),
    )


# ============================================================
# 平滑
# ============================================================

def smooth(positions, counts, iterations, strength=1.0, corner_threshold=60.0, modulation=None):
    """保角平滑。

    朴素三点平均有两个问题，这里各有一条对策：

      * 直角会被抹圆并缩进去 —— 立方体的角点被平均后朝中心移动一大截。
        所以按转角调节力度：接近直线的地方正常平滑，接近直角的拐点几乎不动。
      * 端点会漂 —— 端点固定不动。
    """

    iterations = int(iterations)

    if iterations <= 0 or positions.size == 0:
        return positions

    result = positions.reshape(-1, 3).copy()

    counts_array = np.asarray(counts, dtype=np.int32)

    strength = float(np.clip(strength, 0.0, 1.0))
    threshold = float(corner_threshold)

    valid = np.ones(len(result),bool)
    ends = counts_array.cumsum()
    valid[ends-counts_array] = valid[ends-1] = False
    middle = np.flatnonzero(valid)
    for _ in range(iterations):
        block = result[middle]
        previous,following = result[middle-1],result[middle+1]
        incoming,outgoing = block-previous,following-block
        norms = np.linalg.norm(incoming,axis=1)*np.linalg.norm(outgoing,axis=1)
        cosine = np.ones(len(middle),np.float32)
        np.divide((incoming*outgoing).sum(axis=1),norms,out=cosine,where=norms>1e-18)
        turn = np.degrees(np.arccos(np.clip(cosine,-1.,1.)))
        factor = np.clip(1.-turn/max(threshold,1e-6),0.,1.)
        if modulation is not None:
            factor *= modulation[middle]
        result[middle] += ((previous+block+following)/3.-block)*(factor*strength)[:,None]

    return result.reshape(-1).astype(np.float32, copy=False)


# ============================================================
# 抖动
# ============================================================

def _chains(points, counts, frames, nodes=None):
    """Map connected pairs through smooth vertices, never through branches."""
    ends = np.cumsum(counts)
    starts = ends-counts
    tips = np.column_stack((starts,ends-1)).ravel()
    xyz = points[tips].astype(np.float64)
    if nodes is None:
        keys = np.round(xyz,5).tolist()
        keys = list(map(tuple,keys))
    else:
        keys = np.asarray(nodes).ravel().tolist()
    incident = {}
    for i,key in enumerate(keys):
        incident.setdefault(key,[]).append(i)
    link = {}
    directions = points[tips+np.tile([1,-1],len(counts))]-xyz
    directions /= np.maximum(np.linalg.norm(directions,axis=1,keepdims=True),1.e-12)
    for group in incident.values():
        if len(group)!=2:
            continue
        a,b = group
        if frames and frames[a//2].space is not frames[b//2].space:
            continue
        if nodes is not None and np.max(np.abs(xyz[a]-xyz[b])) > 1e-4:
            continue
        # Sharp creases and T-junctions remain pinned. A smooth tessellation
        # vertex is an ordinary sample, including where a shade seam ends.
        if directions[a] @ directions[b] < -.70710678:
            link[a],link[b] = b,a
    if not link:
        return None
    visited,indices,sizes,closed = set(),[],[],[]
    remap = np.empty(len(points),np.int64)
    cursor = 0
    tips = range(2*len(counts))
    for start in [i for i in tips if i not in link] + list(link):
        if start//2 in visited:
            continue
        head,tip = cursor,start
        while tip//2 not in visited:
            edge = tip//2
            visited.add(edge)
            ids = np.arange(starts[edge],ends[edge])
            if tip%2:
                ids = ids[::-1]
            if cursor != head:
                remap[ids[0]] = cursor-1
                ids = ids[1:]
            remap[ids] = np.arange(cursor,cursor+len(ids))
            indices.append(ids)
            cursor += len(ids)
            if (tip^1) not in link:
                tip = -1
                break
            tip = link[tip^1]
        sizes.append(cursor-head)
        closed.append(tip==start)
        if tip==start:
            remap[indices[-1][-1]] = head
    return np.concatenate(indices),np.asarray(sizes,np.int32),remap,np.asarray(closed)


def _deform(points, counts, coords, basis, settings, seed, time, closed):
    world = points.astype(np.float64)
    amount = settings.style_jitter_amount
    if settings.style_jitter and amount>0:
        wavelength = settings.style_jitter_wavelength
        vectors = noise.field(coords,wavelength,seed,settings.style_jitter_detail,time)
        if basis is not None:
            vectors = np.einsum('ijk,ik->ij',basis,vectors)
        ends = np.cumsum(counts)
        first,last = world[ends-counts],world[ends-1]
        ids = np.repeat(np.arange(len(counts)),counts)
        dist = np.minimum(np.linalg.norm(world-first[ids],axis=1),
                          np.linalg.norm(world-last[ids],axis=1))
        # Absolute transition length only at actual pen ends, never per mesh edge.
        weight = _fade(dist,0.,.35*wavelength)
        if closed is not None:
            weight[closed[ids]] = 1.
        world += vectors * (amount*weight)[:,None]
    pos = world.astype(np.float32).ravel()
    if settings.style_smooth:
        pos = smooth(pos,counts,settings.style_smooth,settings.style_smooth_strength,
                     settings.style_smooth_corner_angle,
                     modulation=.9+.1*noise.field(coords,.55,seed+11.61,.15,0.)[:,2])
    return pos.reshape(-1,3)


# ============================================================
# 线宽
# ============================================================

def depth_width(radii, positions, camera_location, depth, near_scale,
                far_scale):
    """按到摄像机的距离缩放线宽（近粗远细）。"""

    if depth <= 0.0 or positions.size == 0:
        return radii

    points = positions.reshape(-1, 3)

    eye = np.asarray(camera_location, dtype=np.float32).reshape(1, 3)

    delta = points - eye

    distance = np.sqrt((delta * delta).sum(axis=1))

    t = np.clip(distance / float(depth), 0.0, 1.0)

    factor = (1.0 - t) * float(near_scale) + t * float(far_scale)

    return (radii * factor).astype(np.float32, copy=False)


# ============================================================
# 断线
# ============================================================

def _cut_indices(coords, counts, chance, gap, seed):
    """Gaps around zero crossings in the same static spatial field everywhere.
    Preserve source indices so cutting never changes width noise or ordering.
    """
    values = noise.field(coords, max(1e-5,chance*.52),seed+19.35,0.,0.)[:,1]
    selected, sizes = [], []
    for part in point_slices(counts):
        n = part.stop-part.start
        signs = values[part]
        cross = np.flatnonzero((signs[:-1] < 0) != (signs[1:] < 0))
        keep = np.ones(n,dtype=bool)
        if n >= 5 and len(cross):
            lengths = arc_length(coords[part])
            c = cross
            alpha = signs[c] / (signs[c]-signs[c+1])
            centers = lengths[c] + alpha*(lengths[c+1]-lengths[c])
            left = np.searchsorted(lengths,centers-.5*gap)
            right = np.searchsorted(lengths,centers+.5*gap,side='right')
            closest = c + (alpha>.5)
            left = np.minimum(left,closest)
            right = np.maximum(right,closest+1)
            valid = (left>=2) & (right<=n-2)
            changes = np.zeros(n+1,np.int32)
            np.add.at(changes,left[valid],1)
            np.add.at(changes,right[valid],-1)
            keep = changes[:-1].cumsum()==0
        bounds = np.flatnonzero(np.diff(np.r_[False,keep,False])).reshape(-1,2)
        for lo,hi in bounds:
            if hi-lo >= 2:
                sizes.append(hi-lo)
                selected.append(np.arange(part.start+lo,part.start+hi))
    idx = np.concatenate(selected) if selected else np.empty(0,np.int64)
    return idx,np.asarray(sizes,np.int32)


def break_strokes(positions, counts, chance, gap):
    if chance<=0 or gap<=0 or not positions.size:
        return positions,counts
    idx, sizes = _cut_indices(positions.reshape(-1,3),counts,chance,gap,0.)
    return positions.reshape(-1,3)[idx].ravel(),sizes


def filter_by_length(positions, counts, minimum_length):
    """丢掉长度小于 ``minimum_length`` 的 stroke。

    返回 ``(positions, counts, keep_mask)``；keep_mask 是长度 = stroke 数的
    bool 数组，调用方用它同步过滤逐点数据。
    """

    if positions.size == 0 or counts.size == 0:
        return positions, counts, np.zeros(0, dtype=bool)

    if minimum_length <= 0.0:
        return positions, counts, np.ones(len(counts), dtype=bool)

    keep = []
    index = 0

    for count in counts:

        count = int(count)

        if count <= 0:
            continue

        block = positions[index * 3:(index + count) * 3].reshape(count, 3)

        if count >= 2:

            delta = block[1:] - block[:-1]

            length = float(np.sqrt((delta * delta).sum(axis=1)).sum())

        else:
            length = 0.0

        keep.append(length >= minimum_length and count >= 2)

        index += count

    keep_mask = np.asarray(keep, dtype=bool)

    if keep_mask.all():
        return positions, counts, keep_mask
    if not keep_mask.any():
        return positions[:0], counts[:0], keep_mask

    kept_counts = counts[keep_mask].astype(np.int32)

    kept_positions = np.zeros(int(kept_counts.sum()) * 3, dtype=np.float32)

    write_index = 0
    read_index = 0

    for index, count in enumerate(counts):

        count = int(count)

        if count <= 0:
            continue

        if keep_mask[index]:

            end = write_index + count * 3

            kept_positions[write_index:end] = positions[
                read_index * 3:(read_index + count) * 3
            ]

            write_index = end

        read_index += count

    return kept_positions, kept_counts, keep_mask


def limit_points(positions, counts, maximum):
    """点数上限保护：超了就抽稀（只挑一部分点，保持顺序）。"""

    maximum = int(maximum)

    if maximum <= 0:
        return positions, counts

    total = int(sum(int(c) for c in counts))

    if total <= maximum:
        return positions, counts

    stride = max(2, int(math.ceil(float(total) / float(maximum))))

    keep = np.zeros(total, dtype=bool)
    index = 0

    for count in counts:

        count = int(count)

        if count <= 0:
            continue

        local = np.zeros(count, dtype=bool)

        local[0] = True
        local[count - 1] = True
        local[::stride] = True

        keep[index:index + count] = local

        index += count

    new_positions = positions.reshape(-1, 3)[keep].reshape(-1)

    new_counts = []
    index = 0

    for count in counts:

        count = int(count)
        kept = int(keep[index:index + count].sum())

        if kept >= 2:
            new_counts.append(kept)

        index += count

    if not new_counts:
        return positions, counts

    return (
        new_positions.astype(np.float32, copy=False),
        np.asarray(new_counts, dtype=np.int32),
    )


def expand_curve_mask(curve_mask, counts):
    """把 “每条 stroke 一个 bool” 展开成 “每个点一个 bool”。"""

    counts = np.asarray(counts)

    if counts.size == 0:
        return np.zeros(0, dtype=bool)

    return np.repeat(np.asarray(curve_mask, dtype=bool),
                     counts.astype(np.int64))


# ============================================================
# 总管线
# ============================================================

def _time_offset(settings, frame, subframe, fps):
    """时间相位独立于相机和空间波长。"""

    if not getattr(settings, "style_animate_jitter", False):
        return 0.0

    # 抖动跳帧：0 = 每帧都变；1 = 隔一帧才变（每 2 帧重复）……
    step = max(int(getattr(settings, "style_jitter_frame_step", 0) or 0), 0)

    frame_number = float(frame) + float(subframe)

    # 减 1 再量化、最后加回来：让第 1 帧落在干净的分组边界上
    frame_number = (
        math.floor((frame_number - 1.0) / (step + 1)) * (step + 1) + 1.0
    )

    speed = float(getattr(settings, "style_jitter_speed", 0.3))

    seconds = max(frame_number - 1.0, 0.0) / max(float(fps), 1e-6)

    return seconds * speed


def sample_paths(positions, counts, settings, edges, nodes):
    """Build the reference paths used by both deformation and brush radii."""
    # ---- 简化 ----
    if getattr(settings, "style_simplify", False):

        positions, counts = simplify(
            positions,
            counts,
            float(getattr(settings, "style_simplify_tolerance", 0.002)),
        )

    # ---- 重采样 ----
    #
    # 线宽变化和断笔也需要足够的三维采样点。
    spacing = float(getattr(settings, "style_resample_spacing", 0.0))

    if spacing > 0.0 and (
        getattr(settings, "style_jitter", False)
        or settings.style_width_variation or settings.style_taper or (settings.style_break_chance and not settings.style_break_ends)
    ):

        positions, counts = resample(positions, counts, spacing, getattr(settings, "max_points", 0))

    if settings.max_points:
        positions, counts = limit_points(positions,counts,settings.max_points)
    world = positions.reshape(-1,3)
    coords,basis = noise.coordinates(world.astype(np.float64),counts,edges,
                                     settings.style_jitter_space,rotation=True)
    chains = _chains(world,counts,edges,nodes) if (settings.style_jitter or settings.style_break_ends
                                                  or settings.style_taper) else None
    return world,counts,coords,basis,chains


def apply_style(positions, counts, settings, edges,
                camera_location=None, frame=1, subframe=0.0, fps=24.0, shape_only=False,
                reference_out=None, nodes=None):
    """按面板参数跑一遍全部处理，返回 :class:`StyleResult`。

    edges : 每条 stroke 的 :class:`EdgeFrame`（抖动定图案与位移方向用）
    """

    empty_radii = np.zeros(0, dtype=np.float32)

    if positions.size == 0 or counts.size == 0:
        if shape_only:
            return positions, counts
        return StyleResult(positions, counts, empty_radii, 0.0)

    seed = float(settings.style_seed)*.017

    world,counts,coords,basis,chains = sample_paths(positions, counts, settings, edges, nodes)
    time = _time_offset(settings,frame,subframe,fps)
    if settings.style_jitter and chains is not None:
        index,sizes,remap,closed = chains
        joined = _deform(world[index],sizes,coords[index],basis[index] if basis is not None else None,
                         settings,seed,time,closed)
        positions = joined[remap].ravel()
    else:
        positions = _deform(world,counts,coords,basis,settings,seed,time,None).ravel()
    if shape_only:
        if reference_out is not None:
            reference_out.extend((coords,chains))
        return positions,counts
    return finish_lines(positions,counts,settings,camera_location,coords=coords,chains=chains)


def _trim_ends(positions,coords,counts,radii,probability,gap,seed,closed):
    """Trim a continuous interval at either tip, interpolating sub-segment gaps."""
    points = positions.reshape(-1,3)
    ends = counts.cumsum()
    tips = np.column_stack((ends-counts,ends-1))
    # Stable per-position choices, independent of stroke ordering and direction.
    xyz = np.rint(coords[tips]*10000).astype(np.int64).astype(np.uint32)
    keys = (xyz * np.array([73856093,19349663,83492791],np.uint32)).sum(2,dtype=np.uint32)
    roll = noise._mix(keys ^ np.uint32(int(seed*1000003)&0xffffffff)) / 4294967296.
    trim = roll < probability
    if closed is not None:
        trim[closed] = False
    lengths = counts.copy()
    keep = np.ones(len(points),bool)
    for i in np.flatnonzero(trim.any(axis=1)):
        a,b = tips[i]
        dist = arc_length(coords[a:b+1])
        if dist[-1] < 1.e-8:
            continue
        amount = min(gap,dist[-1]*.4)
        lo = amount if trim[i,0] else 0.
        hi = dist[-1]-amount if trim[i,1] else dist[-1]
        left = max(0,dist.searchsorted(lo,side='right')-1)
        right = min(b-a,dist.searchsorted(hi))
        # Compute both interpolants before modifying a two-point edge.
        j = np.array([left,right-1])
        t = (np.array([lo,hi])-dist[j])/np.maximum(dist[j+1]-dist[j],1.e-12)
        out = a+np.array([left,right])
        points[out] = points[a+j]*(1.-t[:,None])+points[a+j+1]*t[:,None]
        radii[out] = radii[a+j]*(1.-t)+radii[a+j+1]*t
        keep[a:a+left] = keep[a+right+1:b+1] = False
        lengths[i] = right-left+1
    return points[keep].ravel(),lengths,radii[keep]


def finish_lines(positions, counts, settings, camera_location=None, coords=None, chains=None):
    """Ink operations reference unmodified 3D samples even after projection constraints."""
    if not positions.size:
        return empty_lines()
    seed = float(settings.style_seed)*.017
    coords = coords if coords is not None else positions.reshape(-1,3)
    closed = None
    if chains is not None and (settings.style_break_ends or settings.style_taper):
        index,counts,_,closed = chains
        positions = positions.reshape(-1,3)[index].ravel()
        coords = coords[index]
    screen = getattr(settings, "width_mode", "WORLD") == "SCREEN"
    # Screen radii stay in pixels until the final GP drawing depth is known.
    radius = settings.screen_width * .5 if screen else settings.line_width
    radii = np.full(len(coords),radius,np.float32)
    if settings.style_width_variation:
        wavelength = 1./max(settings.style_width_frequency,.01)
        wave = noise.field(coords,wavelength,seed+3.77,.25,0.)[:,0]
        radii *= 1.+settings.style_width_variation*wave
    if settings.style_break_ends:
        if settings.style_end_probability and settings.style_break_gap:
            positions,counts,radii = _trim_ends(
                positions,coords,counts,radii,settings.style_end_probability,
                settings.style_break_gap,seed,closed)
    elif settings.style_break_chance>0 and settings.style_break_gap>0:
        idx, counts = _cut_indices(coords,counts,settings.style_break_chance,
                                   settings.style_break_gap,seed)
        positions = positions.reshape(-1,3)[idx].ravel()
        radii = radii[idx]
    if settings.style_taper and counts.size:
        ids = np.repeat(np.arange(len(counts)),counts)
        starts = counts.cumsum()-counts
        local = (np.arange(len(radii))-starts[ids])/np.maximum(counts[ids]-1,1)
        taper = settings.style_taper*((1.-local)**2+local**2)
        if closed is not None and len(closed) == len(counts):
            taper[closed[ids]] = 0.
        radii *= 1.-taper

    # ---- 过滤 ----
    minimum_length = float(getattr(settings, "style_min_length", 0.0))

    if minimum_length > 0.0:

        counts_before = counts

        positions, counts, keep_mask = filter_by_length(
            positions, counts, minimum_length)

        if counts.size == 0:
            return empty_lines()

        if keep_mask.size and not keep_mask.all():
            radii = radii[expand_curve_mask(keep_mask, counts_before)]

    # ---- 近粗远细 ----
    if not screen and getattr(settings, "style_depth_width", False) and \
            camera_location is not None:

        radii = depth_width(
            radii,
            positions,
            camera_location,
            float(getattr(settings, "style_depth_distance", 10.0)),
            float(getattr(settings, "style_depth_near_scale", 1.0)),
            float(getattr(settings, "style_depth_far_scale", 0.4)),
        )

    return StyleResult(positions, counts, radii, seed)


def empty_lines():
    return StyleResult(np.zeros(0,np.float32),np.zeros(0,np.int32),np.zeros(0,np.float32),0.)
