"""Array-only geometry operations. No Blender RNA or persistent state."""
import numpy as np


def clip_segments(world, origin, axes, perspective, near, far, low, scale, size, epsilon):
    """Clip (N,2,3) world segments, preserving input order and depth references.

    Return the surviving input indices, clipped screen endpoints, and
    pre-screen-clip projections, depths and 3D positions for interpolation.
    """
    z = -((world-origin) @ axes)[...,2]
    dz = z[:,1]-z[:,0]
    varying = np.abs(dz)>1.e-12
    bounds = (np.array([near,far])-z[:,:1])/np.where(varying,dz,1.)[:,None]
    start = np.where(varying,np.maximum(0.,bounds.min(1)),0.)
    end = np.where(varying,np.minimum(1.,bounds.max(1)),1.)
    ok = varying | ((z[:,0]>=near-1.e-8)&(z[:,0]<=far+1.e-8))
    index = np.flatnonzero(ok & (end>start))
    t = np.stack((start[index],end[index]),axis=1)
    segment = world[index]
    clipped = segment[:,:1]+t[...,None]*(segment[:,1:]-segment[:,:1])
    local = (clipped-origin) @ axes
    depth = -local[...,2]
    xy = local[...,:2]
    if perspective:
        xy = xy / np.maximum(depth[...,None],near*.001)
    xy = (xy-low)*scale

    delta = xy[:,1]-xy[:,0]
    parallel = np.abs(delta)<1.e-10
    a = xy[:,0]
    divisor = np.where(parallel,1.,delta)
    u,v = -a/divisor, (size-a)/divisor
    start = np.maximum(0.,np.where(parallel,0.,np.minimum(u,v)).max(1))
    end = np.minimum(1.,np.where(parallel,1.,np.maximum(u,v)).min(1))
    outside = (parallel & ((a<0.) | (a>size))).any(1)
    keep = (~outside & (end>start) &
            (np.linalg.norm(delta,axis=1)*(end-start)>=epsilon))
    xy = xy[keep]
    t = np.stack((start[keep],end[keep]),axis=1)
    ends = xy[:,:1]+t[...,None]*delta[keep,None,:]
    return index[keep], ends, xy, depth[keep], clipped[keep]


def shadow_segments(tri, wall):
    """Intersect triangle/quad pairs in order, retaining the sign convention."""
    normal = np.cross(wall[:,1]-wall[:,0],wall[:,3]-wall[:,0])
    distance = ((tri-wall[:,:1]) @ normal[:,:,None])[...,0]
    pos = distance>0
    count = pos.sum(1)
    rows = np.flatnonzero((count==1)|(count==2))
    if not len(rows):
        return np.empty((0,2,3))
    unique = np.where(count[rows,None]==1,pos[rows],~pos[rows]).argmax(1)
    rest = (unique[:,None]+[1,2])%3
    first = tri[rows,unique]
    d = distance[rows,unique,None]
    t = d/(d-distance[rows[:,None],rest])
    line = first[:,None]+t[...,None]*(tri[rows[:,None],rest]-first[:,None])
    quad = wall[rows]
    axes = np.cross(normal[rows,None,:],np.roll(quad,-1,axis=1)-quad)
    dist = np.einsum('nij,nkij->nki',axes,line[:,:,None,:]-quad[:,None])
    change = dist[:,1]-dist[:,0]
    t = -dist[:,0]/np.where(change!=0,change,1.)
    low = np.where(change>0,t,0.).max(1,initial=0.)
    high = np.where(change<0,t,1.).min(1,initial=1.)
    valid = (high>low)&(dist.max(1)>=0).all(1)
    t = np.stack((low[valid],high[valid]),axis=1)
    line = line[valid]
    return line[:,:1]+t[...,None]*(line[:,1:]-line[:,:1])
