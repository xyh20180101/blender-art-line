"""Match evaluated Line Art to mesh edges without a point × vertex matrix."""
import bpy
import numpy as np
from mathutils.kdtree import KDTree

from . import style, noise


class SplitGeometry:
    def __init__(self):
        self.signature = self.mesh_key = self.index = None
        self.positions = self.samples = np.empty(0, np.float32)
        self.counts = self.edge_ids = np.empty(0, np.int32)
        self.frames = []
        self.unmatched = 0
        self.rebuilt = False


def _index(objects):
    deps = bpy.context.evaluated_depsgraph_get()
    vertices, pairs, ends, spaces = [], [], [], []
    offset = 0
    for obj in objects:
        ev = obj.evaluated_get(deps)
        mesh = ev.to_mesh()
        try:
            if not mesh or not mesh.edges:
                continue
            xyz = np.empty(3*len(mesh.vertices), np.float32)
            mesh.vertices.foreach_get('co', xyz)
            mat = np.asarray(ev.matrix_world)
            vertices.append(xyz.reshape(-1,3) @ mat[:3,:3].T + mat[:3,3])
            edges = np.empty(2*len(mesh.edges), np.int32)
            mesh.edges.foreach_get('vertices', edges)
            pairs.append(edges.reshape(-1,2) + offset)
            offset += len(mesh.vertices)
            ends.append(offset)
            spaces.append(style.EdgeFrame(noise.Space(mat)))
        finally:
            ev.to_mesh_clear()
    if not vertices:
        return None
    xyz, edges = np.vstack(vertices), np.vstack(pairs)
    tree = KDTree(len(xyz))
    for i, point in enumerate(xyz):
        tree.insert(point, i)
    tree.balance()
    # Keep the native edge direction stable when Line Art reverses a chain.
    keys = edges.min(1).astype(np.int64)*len(xyz) + edges.max(1)
    order = keys.argsort()
    return tree, xyz, edges, keys[order], order, np.asarray(ends), spaces


def split_strokes(snapshot, cache, source_matrix, objects):
    mat = np.asarray(source_matrix)
    mesh_key = tuple((o.session_uid, len(o.data.vertices), len(o.data.edges),
                      tuple(map(tuple,o.matrix_world))) for o in objects)
    signature = (snapshot, mat.tobytes(), mesh_key)
    cache.rebuilt = signature != cache.signature
    if not cache.rebuilt:
        return
    points = snapshot.positions.reshape(-1,3) @ mat[:3,:3].T + mat[:3,3]
    if cache.mesh_key != mesh_key:
        cache.index = _index(objects) if len(points) else None
        cache.mesh_key = mesh_key if len(points) else None
    raw, samples, ids, frames = [], [], [], []
    fallback = style.EdgeFrame(None)
    if cache.index and len(points):
        tree, xyz, edges, keys, order, ends, spaces = cache.index
        found = [tree.find(p) for p in points]
        nodes = np.array([v[1] for v in found], np.int64)
        distances = np.array([v[2] for v in found])
        owners = np.searchsorted(ends, nodes, side='right')
    cursor = 0
    for count, cyclic in zip(snapshot.sizes, snapshot.cyclic):
        end = cursor + int(count)
        # Keep connected fallback portions together so they can still be
        # simplified, smoothed and tapered as strokes instead of tiny dashes.
        run = []
        run_frame = None
        def finish_run():
            if len(run) > 1:
                block = points[run]
                raw.append(block)
                samples.append(block)
                ids.append(-1)
                frames.append(run_frame)
            run.clear()

        for i in range(cursor, end if cyclic else end-1):
            j = i+1 if i+1 < end else cursor
            length = np.linalg.norm(points[i]-points[j])
            if length < 1e-9:
                continue
            frame, edge_id = fallback, -1
            if cache.index:
                u,v = nodes[i],nodes[j]
                if owners[i] == owners[j]:
                    frame = spaces[owners[i]]
                key = min(u,v)*len(xyz)+max(u,v)
                k = int(np.searchsorted(keys, key))
                if (k < len(keys) and keys[k] == key and
                        max(distances[i],distances[j]) <= max(1e-5, .25*length)):
                    edge_id = int(order[k])
            if edge_id < 0:
                if run and frame is not run_frame:
                    finish_run()
                if not run:
                    run_frame = frame
                    run.append(i)
                run.append(j)
            else:
                finish_run()
                raw.append(points[[i,j]])
                samples.append(xyz[edges[edge_id]])
                ids.append(edge_id)
                frames.append(frame)
        finish_run()
        cursor = end
    cache.positions = np.vstack(raw).astype(np.float32).ravel() if raw else np.empty(0,np.float32)
    cache.samples = np.vstack(samples).astype(np.float32).ravel() if samples else np.empty(0,np.float32)
    cache.counts = np.asarray([len(block) for block in raw],np.int32)
    cache.edge_ids = np.asarray(ids, np.int32)
    cache.frames = frames
    cache.unmatched = ids.count(-1)
    cache.signature = signature
