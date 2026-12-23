"""Transient evaluated inputs for one synchronous pass over the outputs.

Only plain arrays and geometric acceleration structures are shared. Never
hold evaluated RNA over a dependency-graph update or keep this on a Session.
"""
from dataclasses import dataclass

import numpy as np
from mathutils.bvhtree import BVHTree

from . import noise, shadows


@dataclass
class MeshInput:
    matrix: np.ndarray
    world: np.ndarray
    triangles: np.ndarray
    space: noise.Space

    @classmethod
    def read(cls, mesh, transform):
        mat = np.array(transform)
        xyz = np.empty(len(mesh.vertices)*3, np.float32)
        mesh.vertices.foreach_get("co", xyz)
        world = xyz.reshape(-1,3) @ mat[:3,:3].T + mat[:3,3]
        ids = np.empty(3*len(mesh.loop_triangles), np.int32)
        mesh.loop_triangles.foreach_get("vertices", ids)
        return cls(mat, world, ids.reshape(-1,3), noise.Space(transform))


def acceleration(xyz, tris):
    return BVHTree.FromPolygons(xyz.tolist(), tris.tolist(), all_triangles=True)


def adjacency(tris):
    edges = {}
    for i,(a,b,c) in enumerate(tris.tolist()):
        for u,v in ((a,b),(b,c),(c,a)):
            pair = (u,v) if u<v else (v,u)
            edges.setdefault(pair,[]).append(i)
    return edges


class Batch:
    """One per timer tick, manual refresh, or individual bake frame."""
    def __init__(self):
        self.sources = {}
        self.bounds = {}
        self.inputs = {}
        self.casters = {}
        self.topology = {}
        self.occluders = {}

    def caster(self, uid, owner, data):
        key = uid,owner
        if key not in self.casters:
            self.casters[key] = shadows.Caster(owner,data.world,data.triangles)
        return self.casters[key]

    def occlusion(self, casters):
        key = tuple(casters)
        if key not in self.occluders:
            self.occluders[key] = shadows.Occlusion(casters)
        return self.occluders[key]

    def geometry(self, objects, xyz, tris, split):
        # Lighting can subdivide triangles differently per output.
        if split:
            return acceleration(xyz,tris), adjacency(tris)
        key = tuple(o.session_uid for o in objects)
        if key not in self.topology:
            self.topology[key] = acceleration(xyz,tris), adjacency(tris)
        return self.topology[key]
