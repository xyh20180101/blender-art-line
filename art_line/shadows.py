"""Inter-object hard shadows in the existing camera-space vector subdivision."""
from collections import defaultdict

import numpy as np
from mathutils.bvhtree import BVHTree

from . import palette


class Caster:
    """Use the original mesh, before splitting triangles into lighting bands."""
    def __init__(self, owner, points, triangles):
        self.owner = owner
        self.points = points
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


def boundaries(casters,lamps,xyz,tris,labels,tree,section):
    """Cut receiving triangles by shadow walls. Never add these as ink."""
    low,high = xyz.min(0),xyz.max(0)
    for caster in casters:
        reach = np.linalg.norm(np.maximum(high,caster.points.max(0))-
                               np.minimum(low,caster.points.min(0)))+1.
        for k,lamp in enumerate(lamps):
            if not lamp[8]:
                continue
            walls = caster.walls(lamp,reach)
            if walls is None:
                continue
            quads = np.arange(4*len(walls)).reshape(-1,4)
            volume = BVHTree.FromPolygons(walls.reshape(-1,3).tolist(),quads.tolist())
            for face,index in tree.overlap(volume):
                label = labels[face]
                if not label or label[0]==caster.owner or k not in label[3]:
                    continue
                wall = walls[index]
                normal = np.cross(wall[1]-wall[0],wall[3]-wall[0])
                tri = xyz[tris[face]]
                line = section(tri,(tri-wall[0]) @ normal)
                if line is None:
                    continue
                # Clip the intersection line to the four inside half-planes.
                axes = np.cross(normal,np.roll(wall,-1,axis=0)-wall)
                dist = np.einsum('ij,kij->ki',axes,line[:,None,:]-wall)
                if np.any(dist.max(axis=0)<0):
                    continue
                change = dist[1]-dist[0]
                t = -dist[0]/np.where(change!=0,change,1.)
                lo = t[change>0].max(initial=0.)
                hi = t[change<0].min(initial=1.)
                if hi>lo:
                    yield line[0]+np.array([[lo],[hi]])*(line[1]-line[0])


def _blocked(casters,owner,point,lamp):
    if lamp[0]=='SUN':
        ray,limit = lamp[2],1.e30
    else:
        ray = np.asarray(lamp[1])-point
        limit = float(np.linalg.norm(ray))
        if limit < 1.e-8:
            return False
        ray /= limit
    return any(c.owner != owner and c.tree.ray_cast(point,ray,limit)[2] is not None
               for c in casters)


def resolve(hits,labels,casters,lamps,props):
    """Ray-test one interior sample per cell after incorporating shadow edges."""
    colors = {}
    for point,_,face,_ in hits:
        if face is None or labels[face] is None:
            yield None
            continue
        owner,color,base,active,ramp = labels[face]
        blocked = tuple(k for k in active if lamps[k][8] and _blocked(casters,owner,point,lamps[k]))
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
