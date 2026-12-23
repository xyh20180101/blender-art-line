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
