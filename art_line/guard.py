"""Local screen-space constraints for a planar graph of straight input arcs.

A curve is a graph over its original chord, so it cannot fold through itself.
Incident edges stay on their respective sides of the angle bisector. For
disjoint edges each piece may use less than half the distance to the other
chord. These bounds hold along the segments, not just at sample points.
"""
import numpy as np


def _dot(a, b):
    return np.einsum('...i,...i->...', a, b)


def _distance(p, a, b):
    """Distance from points to finite segments, including their ends."""
    d = b - a
    t = np.clip(_dot(p-a, d) / np.maximum(_dot(d, d), 1e-24), 0., 1.)
    delta = p - (a + d*t[..., None])
    return np.sqrt(_dot(delta, delta))


def _soft_limit(value, limit):
    """Identity up to 80% of clearance, then C1 compression to the bound."""
    result = value.copy()
    mask = value > limit * .8
    cap = limit[mask]
    extra = value[mask] - .8*cap
    result[mask] = cap * (.8 + .2*extra / (.2*cap + extra))
    return result


def _ranges(starts, lengths, limit=65536):
    """Expand half-open integer ranges in bounded blocks of (row, column)."""
    ends = lengths.cumsum()
    if not len(ends):
        return
    for start in range(0,int(ends[-1]),limit):
        flat = np.arange(start,min(start+limit,ends[-1]))
        row = np.searchsorted(ends,flat,side='right')
        yield row, starts[row]+flat-(ends[row]-lengths[row])


def _overlap(left, right):
    """Sparse x sweep. Touching intervals count, no dense N by N array."""
    order = np.argsort(left)
    stop = np.searchsorted(left[order],right[order],side='right')
    starts = np.arange(1,len(order)+1)
    for i,j in _ranges(starts,stop-starts):
        yield order[i],order[j]


def _neighbors(chords, reach, sizes):
    # Both segments participate in clearance tests, even when one is fixed.
    low, high = chords.min(axis=1), chords.max(axis=1)
    margin = reach * 2.61
    for i,j in _overlap(low[:,0]-margin, high[:,0]+margin):
        gap = np.maximum(low[i,1]-high[j,1],low[j,1]-high[i,1])
        for a,b in ((i,j),(j,i)):
            keep = (gap <= margin[a]) & (sizes[a]>2)
            if keep.any():
                yield a[keep],b[keep]


def _clearance(cap, base, chords, axis, normal, links, starts, sizes,
               along, lateral, length, i, j):
    """Apply junction bisectors and exact segment clearances to sample caps."""
    a,b = links[i].T
    c,d = links[j].T
    head = (a==c)|(a==d)
    joined = head|(b==c)|(b==d)
    if joined.any():
        idx = i[joined]
        at_start = head[joined]
        sign = np.where(np.where(head,a,b)[joined]==c[joined],1.,-1.)
        other = axis[j[joined]]*sign[:,None]
        side = (other[:,None,:] @ normal[idx,:,None]).ravel()
        cosine = (axis[idx,None,:] @ other[:,:,None]).ravel()*np.where(at_start,1.,-1.)
        valid = np.abs(side)>=1.e-12
        tangent = np.maximum(0.,1.-cosine)/np.where(valid,np.abs(side),1.)
        for r,k in _ranges(starts[idx],sizes[idx]*valid):
            dist = np.where(at_start[r],along[k],length[idx[r]]-along[k])
            limit = np.where(lateral[k]*side[r]>0,.98*tangent[r]*dist,np.inf)
            np.minimum.at(cap,k,limit)
    # The minimum for disjoint segments is attained at an endpoint.
    # Scatter the same limit to both samples of every interval.
    idx = i[~joined]
    other = j[~joined]
    for r,k in _ranges(starts[idx],sizes[idx]-1):
        p,q = base[k],base[k+1]
        a,b = chords[other[r]].transpose(1,0,2)
        gap = np.minimum(_distance(p,a,b),_distance(q,a,b))
        gap = np.minimum(gap,_distance(a,p,q))
        gap = np.minimum(gap,_distance(b,p,q))
        safe = .48*gap
        np.minimum.at(cap,k,safe)
        np.minimum.at(cap,k+1,safe)


def constrain(curves):
    """Each curve is modified once, even where two fills share a border."""
    keys = list(curves)
    if not keys:
        return 0
    paths = list(curves.values())
    sizes = np.array([len(p) for p in paths])
    if sizes.max()<3:
        return 0
    links = np.asarray(keys)
    chords = np.array([(p[0], p[-1]) for p in paths], dtype=np.float64)
    delta = chords[:,1] - chords[:,0]
    length = np.linalg.norm(delta, axis=1)
    axis = delta / np.maximum(length[:,None], 1e-12)
    normal = np.column_stack((-axis[:,1], axis[:,0]))
    ends = sizes.cumsum()
    starts = ends-sizes
    ids = np.repeat(np.arange(len(paths)), sizes)
    relative = np.vstack(paths) - chords[ids,0]
    along = _dot(relative, axis[ids])
    lateral = _dot(relative, normal[ids])
    reach = np.maximum.reduceat(np.abs(lateral), starts)

    # Monotone envelopes are only needed for curves that fold back.
    steps = length*.01/(sizes-1)
    folded = np.zeros(len(paths),bool)
    within = ids[1:]==ids[:-1]
    reversed_step = np.diff(along)<steps[ids[1:]]
    folded[ids[1:][within & reversed_step]] = True
    folded &= sizes>2
    for i in np.flatnonzero(folded):
        t = along[starts[i]:ends[i]]
        ramp = np.linspace(0., length[i]*.01, len(t))
        v = np.clip(t-ramp, 0., length[i]-ramp[-1])
        t[:] = ramp + .5*(np.maximum.accumulate(v) + np.minimum.accumulate(v[::-1])[::-1])
        t[0],t[-1] = 0.,length[i]
    base = chords[ids,0]+along[:,None]*axis[ids]
    cap = np.full(len(ids),np.inf)
    for i,j in _neighbors(chords,reach,sizes):
        _clearance(cap,base,chords,axis,normal,links,starts,sizes,
                   along,lateral,length,i,j)
    limited = _soft_limit(np.abs(lateral),cap)
    changed = limited<np.abs(lateral)
    changed[starts] = changed[ends-1] = False
    adjusted = np.flatnonzero(folded | np.logical_or.reduceat(changed,starts))
    for i in adjusted:
        sl = slice(starts[i],ends[i])
        xy = base[sl]+np.copysign(limited[sl],lateral[sl])[:,None]*normal[i]
        xy[[0,-1]] = chords[i]
        curves[keys[i]] = xy
    return len(adjusted)


def protect_nodes(original, moved, edges):
    """Backtrack shared vertex displacement until the new chords are planar."""
    delta = moved-original
    moving = np.linalg.norm(delta,axis=1) > .001
    moved[~moving] = original[~moving]
    if not moving.any():
        return
    links = np.asarray(edges)
    active = moving[links].any(1)
    delta[~moving] = 0.
    # Broad phase over the swept bounding boxes, reused for all retries.
    before,after = original[links],moved[links]
    lo = np.minimum(before.min(1),after.min(1))
    hi = np.maximum(before.max(1),after.max(1))
    pairs = []
    for i,j in _overlap(lo[:,0],hi[:,0]):
        keep = (active[i]|active[j]) & (hi[j,1]>=lo[i,1]) & (lo[j,1]<=hi[i,1])
        i,j = i[keep],j[keep]
        a,b = links[i].T
        c,d = links[j].T
        unique = (a!=c)&(a!=d)&(b!=c)&(b!=d)
        if unique.any():
            pairs.append(np.stack((i[unique],j[unique])))
    def cross(u,v):
        return u[:,0]*v[:,1]-u[:,1]*v[:,0]
    old = before[:,1]-before[:,0]
    if pairs:
        u,v = np.concatenate(pairs,axis=1)
    for _ in range(8):
        a,b = moved[links].transpose(1,0,2)
        d = b-a
        invalid = _dot(old,d) <= 0
        if pairs:
            first = cross(d[u],a[v]-a[u])*cross(d[u],b[v]-a[u])
            second = cross(d[v],a[u]-a[v])*cross(d[v],b[u]-a[v])
            low,high = np.minimum(a,b),np.maximum(a,b)
            hit = ((first<=0)&(second<=0)&np.all(high[u]>=low[v],axis=1)
                   &np.all(high[v]>=low[u],axis=1))
            invalid[u[hit]] = invalid[v[hit]] = True
        if not invalid.any():
            return
        # A very narrow gap must not attenuate unrelated strokes.
        delta[np.unique(links[invalid])] *= .5
        moved[:] = original+delta
    moved[:] = original
