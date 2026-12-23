"""Inter-object hard shadows in the existing camera-space vector subdivision."""
from collections import defaultdict

import numpy as np
from mathutils.bvhtree import BVHTree

from . import palette, kernels


class Caster:
    """Use the original mesh, before splitting triangles into lighting bands."""
    def __init__(self, owner, points, triangles):
        self.owner = owner
        self.points = points
        self.triangles = triangles
        self.volumes = {}
        self.tree = BVHTree.FromPolygons(points.tolist(),triangles.tolist(),all_triangles=True)
        geom = points[triangles]
        self.origins = geom[:,0]
        self.normals = np.cross(geom[:,1]-geom[:,0],geom[:,2]-geom[:,0])
        self.edges = defaultdict(list)
        for i,(a,b,c) in enumerate(triangles.tolist()):
            for u,v in ((a,b),(b,c),(c,a)):
                self.edges[min(u,v),max(u,v)].append(i)

    def walls(self,lamp,reach):
        # A silhouette swept away from the lamp bounds its shadow volume.
        sun = lamp[0]=='SUN'
        source = np.asarray(lamp[2] if sun else lamp[1])
        direction = source if sun else source-self.origins
        front = np.sum(self.normals*direction,axis=1) > 0
        rim = [edge for edge,faces in self.edges.items()
               if len(faces)!=2 or front[faces[0]]!=front[faces[1]]]
        if not rim:
            return None
        a,b = self.points[np.asarray(rim)].transpose(1,0,2)
        if sun:
            c,d = b-source*reach,a-source*reach
        else:
            # Scale both endpoints equally so the far edge is parallel.
            edge = b-a
            t = np.sum((source-a)*edge,axis=1)/np.maximum(np.sum(edge*edge,axis=1),1e-16)
            closest = a+np.clip(t,0.,1.)[:,None]*edge
            scale = reach/np.maximum(np.linalg.norm(closest-source,axis=1),1e-6)
            c,d = b+(b-source)*scale[:,None],a+(a-source)*scale[:,None]
        return np.stack((a,b,c,d),axis=1)

    def volume(self,lamp,reach):
        # Light color and power do not change the silhouette. This object
        # is owned only by the current geometry.Batch.
        key = lamp[0], lamp[2] if lamp[0]=='SUN' else lamp[1], float(reach)
        if key not in self.volumes:
            walls = self.walls(lamp,reach)
            if walls is None:
                self.volumes[key] = None
            else:
                quads = np.arange(4*len(walls)).reshape(-1,4)
                tree = BVHTree.FromPolygons(walls.reshape(-1,3).tolist(),quads.tolist())
                self.volumes[key] = walls,tree
        return self.volumes[key]


def boundaries(casters,lamps,xyz,tris,labels,tree):
    """One batch per caster and light. Never add shadow segments as ink."""
    low,high = xyz.min(0),xyz.max(0)
    for caster in casters:
        reach = np.linalg.norm(np.maximum(high,caster.points.max(0))-
                               np.minimum(low,caster.points.min(0)))+1.
        for k,lamp in enumerate(lamps):
            if not lamp[8]:
                continue
            volume = caster.volume(lamp,reach)
            if volume is None:
                continue
            walls,wall_tree = volume
            pairs = [(f,i) for f,i in tree.overlap(wall_tree)
                     if labels[f] and labels[f][0]!=caster.owner and k in labels[f][3]]
            for j in range(0,len(pairs),4096):
                face,index = np.asarray(pairs[j:j+4096]).T
                yield from kernels.shadow_segments(xyz[tris[face]],walls[index])


class Occlusion:
    """Group small casters to avoid one ray per scene object per cell.

    Queries against the receiver's own group still test individual trees
    to exclude exactly that object, without biases or shifted ray origins.
    """
    def __init__(self,casters):
        self.casters = casters
        self.groups = []
        if len(casters)<20:
            return
        size = int(np.sqrt(len(casters)))
        for start in range(0,len(casters),size):
            group = casters[start:start+size]
            points,faces = [],[]
            offset = 0
            for c in group:
                points.append(c.points)
                faces.append(c.triangles+offset)
                offset += len(c.points)
            tree = BVHTree.FromPolygons(np.vstack(points).tolist(),
                                        np.vstack(faces).tolist(),all_triangles=True)
            self.groups.append(({c.owner for c in group},group,tree))

    def blocked(self,owner,point,ray,limit):
        if not self.groups:
            return any(c.owner != owner and c.tree.ray_cast(point,ray,limit)[2] is not None
                       for c in self.casters)
        for owners,group,tree in self.groups:
            if owner in owners:
                for c in group:
                    if c.owner!=owner and c.tree.ray_cast(point,ray,limit)[2] is not None:
                        return True
            elif tree.ray_cast(point,ray,limit)[2] is not None:
                return True
        return False


def _blocked(occlusion,owner,point,lamp):
    if lamp[0]=='SUN':
        ray,limit = lamp[2],1.e30
    else:
        ray = np.asarray(lamp[1])-point
        limit = float(np.linalg.norm(ray))
        if limit < 1.e-8:
            return False
        ray /= limit
    return occlusion.blocked(owner,point,ray,limit)


def resolve(hits,labels,occlusion,lamps,props):
    """Ray-test one interior sample per cell after incorporating shadow edges."""
    colors = {}
    for point,_,face,_ in hits:
        if face is None or labels[face] is None:
            yield None
            continue
        owner,color,base,active,ramp = labels[face]
        blocked = tuple(k for k in active if lamps[k][8] and _blocked(occlusion,owner,point,lamps[k]))
        if not blocked:
            yield owner,color
            continue
        key = labels[face],blocked
        if key not in colors:
            remaining = tuple(k for k in active if k not in blocked)
            rgb = palette.shadow_color(base,lamps,blocked,props)
            if remaining:
                direct = palette.region_color(base,ramp,lamps,remaining,props)
                weight = sum(palette.power(lamps[k]) for k in blocked)/sum(
                    palette.power(lamps[k]) for k in active)
                rgb = tuple(weight*x+(1.-weight)*y for x,y in zip(rgb,direct))
            colors[key] = tuple(round(c,5) for c in rgb[:3])+(base[3],)
        yield owner,colors[key]
