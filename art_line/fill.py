"""Deform each visible edge once. Both incident regions reuse its samples."""
from dataclasses import dataclass

import bpy
import numpy as np

from . import config, drawing_writer as writer, style, guard


@dataclass
class Drawing:
    lines: style.StyleResult
    loops: list
    reduced: int


def _paths(ink):
    return (np.vstack([a.world for a in ink]).astype(np.float32).ravel(),
            np.full(len(ink),2,np.int32), [a.frame for a in ink], [a.nodes for a in ink])


def _plane(cam, depth):
    if depth is not None:
        return depth
    return 5.0 if cam.near < 5.0 < cam.far else (cam.near + cam.far) * 0.5


def update_screen_width(obj, graph, scene, settings, depth):
    """Recompute radii from original samples, never scale previous radii.

    Width in pixels is independent of deformation on a single GP plane.
    Minimum length filtering depends on the deformed paths, so bail out.
    """
    if (not settings.ink_enabled or settings.width_mode != 'SCREEN'
            or settings.style_min_length > 0):
        return False
    ink = [a for a in graph.arcs if a.ink]
    layer = obj.data.layers.get(config.OUTPUT_LAYER_NAME)
    if not ink or not layer or len(layer.frames)!=1:
        return False
    drawing = layer.frames[0].drawing
    attr = drawing.attributes.get('radius')
    if attr is None:
        return False
    positions, counts, frames, nodes = _paths(ink)
    world, counts, coords, _, chains = style.sample_paths(positions,counts,settings,frames,nodes)
    lines = style.finish_lines(world.ravel(),counts,settings,graph.camera.origin,
                               coords=coords,chains=chains)
    if (len(attr.data)!=len(lines.radii) or len(drawing.strokes)!=len(lines.counts)
            or any(len(c.points)!=n for c,n in zip(drawing.strokes,lines.counts))):
        return False
    lines.radii *= graph.camera.screen_radius(scene,_plane(graph.camera,depth))
    attr.data.foreach_set("value",np.ascontiguousarray(lines.radii,dtype=np.float32))
    obj.data.update_tag()
    return True


def _shape(graph, scene, settings, frame=None, reference_out=None):
    if reference_out is None:
        reference_out = []
    tick, sub = frame or (scene.frame_current, scene.frame_subframe)
    cam = graph.camera
    ink = [a for a in graph.arcs if a.ink]
    curves = {a.nodes: graph.points[list(a.nodes)] for a in graph.arcs}
    if not ink:
        return curves, [], 0
    positions, counts, frames, nodes = _paths(ink)
    pos, counts = style.apply_style(
        positions, counts, settings, frames,
        frame=tick, subframe=sub,
        fps=scene.render.fps/scene.render.fps_base, shape_only=True, reference_out=reference_out,
        nodes=nodes)
    projected, z = cam.project(pos.reshape(-1,3))
    protect = settings.style_jitter and settings.style_prevent_crossing
    # Reuse the moved vertex for both incident ink edges and attached seams.
    # Pin true corners, junctions and intersections with the film gate.
    nodes = np.asarray([a.nodes for a in ink])
    ends = counts.cumsum()
    tips = np.column_stack((ends-counts,ends-1))
    moved = graph.points.copy()
    if settings.style_jitter and reference_out[1] is not None:
        # Scatter only joined nodes. At an occlusion junction projected
        # endpoints may differ slightly from the exact CDT intersection.
        _,_,remap,_ = reference_out[1]
        uses = np.bincount(remap[tips].ravel())
        movable = uses[remap[tips]] > 1
        moved[nodes[movable]] = projected[tips[movable]]
    rim = np.any((graph.points <= .001) | (graph.points >= cam.size-.001),axis=1)
    moved[rim] = graph.points[rim]
    if protect:
        guard.protect_nodes(graph.points,moved,list(curves))
    for edge in curves:
        curves[edge] = moved[list(edge)]
    for arc, part in zip(ink, style.point_slices(counts)):
        xy = projected[part]
        xy[[0,-1]] = curves[arc.nodes]
        curves[arc.nodes] = xy

    reduced = guard.constrain(curves) if protect else 0
    world = cam.unproject(np.vstack([curves[a.nodes] for a in ink]), z)
    return curves, style.stroke_blocks(world, counts), reduced


def draw(graph, scene, settings, frame=None, depth=None):
    reference = []
    curves, strokes, reduced = _shape(graph, scene, settings, frame, reference)
    cam = graph.camera
    # A common camera-facing plane avoids nonplanar GP triangulation.
    depth = _plane(cam,depth)
    def flat(xy):
        return cam.unproject(xy, depth).astype(np.float32)

    loops = []
    for fill_id, ((_, color), rings) in enumerate(graph.regions, 1):
        for ring in rings:
            pieces = []
            for edge in ring:
                xy = curves[edge] if edge in curves else curves[edge[::-1]][::-1]
                pieces.append(xy[:-1])
            xy = np.vstack(pieces)
            # A background bounded entirely by the film gate has no ink along
            # that rim. Extend it past the antialiasing footprint at the gate.
            if len(ring) == 4 and len(xy) == 4 and np.all(
                    (np.abs(xy) < .001) | (np.abs(xy-cam.size) < .001)):
                render = scene.render
                bleed = 2. * 2048 / max(1,render.resolution_x*render.resolution_percentage//100)
                xy = np.where(xy < cam.size*.5, -bleed, cam.size+bleed)
            loops.append((fill_id, color, flat(xy)))
    empty = np.zeros(0, np.float32)
    lines = style.StyleResult(empty, np.zeros(0, np.int32), empty, 0)
    if strokes and settings.ink_enabled:
        sizes = np.array([len(p) for p in strokes], np.int32)
        lines = style.finish_lines(np.vstack(strokes).ravel(), sizes, settings,
                                   cam.origin, coords=reference[0], chains=reference[1])
        xy, z = cam.project(lines.positions.reshape(-1,3))
        if settings.width_mode == 'SCREEN':
            lines.radii *= cam.screen_radius(scene,depth)
        elif cam.persp:
            lines.radii *= depth / np.maximum(z, cam.near)
        lines.positions = flat(xy).ravel()
    return Drawing(lines, loops, reduced)


def _slot(obj, color):
    # Reuse only materials owned by the add-on, never edit a user's namesake.
    key = tuple(round(float(v), 5) for v in color)
    name = config.FILL_MATERIAL_PREFIX + "_".join(str(round(v*100000)) for v in key)
    mat = bpy.data.materials.get(name)
    if mat is None or not mat.get("art_line_color"):
        mat = bpy.data.materials.new(name)
        mat["art_line_color"] = True
        bpy.data.materials.create_gpencil_data(mat)
        mat.grease_pencil.fill_style = 'SOLID'
        mat.grease_pencil.fill_color = key
        mat.grease_pencil.color = (0,0,0,0)
        mat.diffuse_color = key
    return writer.ensure_material_slot(obj, mat)


def write(obj, result, drawings=None):
    """Write a live pair of drawings or an explicit pair of baked frames."""
    live = drawings is None
    if live:
        drawings = [writer.get_layer_drawing(obj, name) for name in
                    (config.OUTPUT_FILL_LAYER_NAME, config.OUTPUT_LAYER_NAME)]
    fill, ink = drawings
    for layer in obj.data.layers:
        if layer.name in (config.OUTPUT_FILL_LAYER_NAME, config.OUTPUT_LAYER_NAME):
            layer.use_lights = False
    loops = result.loops
    # A live drawing is replaced entirely each sync. Its material slots need
    # not keep every intermediate color seen while dragging the color picker.
    if live:
        keep = {tuple(round(float(v), 5) for v in color) for _, color, _ in loops}
        materials = obj.data.materials
        for i in range(len(materials)-1, 0, -1):
            mat = materials[i]
            if not mat or not mat.get("art_line_color"):
                continue
            if tuple(round(float(v),5) for v in mat.grease_pencil.fill_color) not in keep:
                materials.pop(index=i)
    slots = {color: _slot(obj, color) for _, color, _ in loops}
    sizes = np.array([len(loop) for _,_,loop in loops], np.int32)
    positions = np.vstack([loop for _,_,loop in loops]).ravel() if loops else np.empty(0)
    writer.DrawingWriter().write(
        fill, positions, sizes, curve_types=np.ones(len(loops), np.int8),
        radii=np.zeros(int(sizes.sum()), np.float32),
        material_indices=[slots[color] for _,color,_ in loops],
        fill_ids=[idx for idx,_,_ in loops])
    lines = result.lines
    writer.DrawingWriter().write(
        ink, lines.positions, lines.counts, radii=lines.radii, material_index=0,
        curve_types=np.ones(len(lines.counts), np.int8))
    writer.enforce_output_order(obj)
    obj.data.update_tag()
