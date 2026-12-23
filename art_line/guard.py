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


def _neighbors(chords, reach):
    """Sweep expanded bounds. The soft limit starts at 0.8 * 0.48 * distance."""
    low, high = chords.min(axis=1), chords.max(axis=1)
    margin = reach * 2.61
    neighbors = [[] for _ in chords]
    active = []
    for i in np.argsort(low[:,0] - margin):
        x = low[i,0] - margin[i]
        active = [j for j in active if high[j,0] + margin[j] >= x]
        for j in active:
            gap = max(low[i,1]-high[j,1], low[j,1]-high[i,1])
            if gap <= margin[i]:
                neighbors[i].append(j)
            if gap <= margin[j]:
                neighbors[j].append(i)
        active.append(i)
    return neighbors


def constrain(curves):
    """Update the shared samples once, returning the number of adjusted arcs."""
    keys = list(curves)
    if not keys:
        return 0
    paths = list(curves.values())
    chords = np.array([(p[0], p[-1]) for p in paths], dtype=np.float64)
    delta = chords[:,1] - chords[:,0]
    length = np.linalg.norm(delta, axis=1)
    axis = delta / np.maximum(length[:,None], 1e-12)
    normal = np.column_stack((-axis[:,1], axis[:,0]))
    sizes = np.array([len(p) for p in paths])
    ends = sizes.cumsum()
    starts = ends-sizes
    ids = np.repeat(np.arange(len(paths)), sizes)
    relative = np.vstack(paths) - chords[ids,0]
    along = _dot(relative, axis[ids])
    lateral = _dot(relative, normal[ids])
    reach = np.maximum.reduceat(np.abs(lateral), starts)
    neighbors = _neighbors(chords, reach)
    adjusted = 0
    for i, path in enumerate(paths):
        if len(path) < 3:
            continue
        part = slice(starts[i], ends[i])
        t = along[part]
        offset = lateral[part]
        # Monotone envelopes preserve ordered samples exactly. A small minimum
        # step prevents the creation of duplicate points at severe compression.
        ramp = np.linspace(0., length[i]*.01, len(t))
        v = np.clip(t-ramp, 0., length[i]-ramp[-1])
        folded = np.any(np.diff(t) < ramp[1])
        if folded:
            t = ramp + .5*(np.maximum.accumulate(v) + np.minimum.accumulate(v[::-1])[::-1])
            t[0], t[-1] = 0., length[i]
        base = chords[i,0] + t[:, None]*axis[i]
        cap = np.full(len(t), np.inf)
        separate = []
        for j in neighbors[i]:
            # At a junction only constrain bending towards the other ray.
            a,b = keys[i]
            c,d = keys[j]
            if a != c and a != d and b != c and b != d:
                separate.append(j)
                continue
            at_start = a == c or a == d
            node = a if at_start else b
            other = axis[j] if c == node else -axis[j]
            side = other @ normal[i]
            if abs(side) < 1e-12:
                continue
            cosine = (axis[i] if at_start else -axis[i]) @ other
            tangent = max(0., 1. - cosine) / abs(side)
            distance = t if at_start else length[i]-t
            cap = np.minimum(cap, np.where(offset*side > 0, .98*tangent*distance, np.inf))
        if separate:
            # For two disjoint line segments the minimum is attained at an
            # endpoint of at least one. Use both ends of each sampling interval.
            batch = max(1, 32768 // len(t))
            for k in range(0,len(separate),batch):
                ab = chords[separate[k:k+batch]]
                a,b = ab[:,0], ab[:,1]
                distances = _distance(base[:,None], a, b)
                gap = np.minimum(distances[:-1], distances[1:])
                for point in (a,b):
                    gap = np.minimum(gap, _distance(point, base[:-1,None], base[1:,None]))
                safe = .48 * gap.min(axis=1)
                cap[:-1] = np.minimum(cap[:-1], safe)
                cap[1:] = np.minimum(cap[1:], safe)
        limited = _soft_limit(np.abs(offset), cap)
        if folded or np.any(limited[1:-1] < np.abs(offset[1:-1])):
            xy = base + np.copysign(limited, offset)[:,None]*normal[i]
            xy[[0,-1]] = chords[i]
            curves[keys[i]] = xy
            adjusted += 1
    return adjusted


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
    sweep = []
    for i in np.argsort(lo[:,0]):
        sweep = [j for j in sweep if hi[j,0] >= lo[i,0]]
        a,b = edges[i]
        for j in sweep:
            if (active[i] or active[j]) and hi[j,1] >= lo[i,1] and lo[j,1] <= hi[i,1]:
                if a not in edges[j] and b not in edges[j]:
                    pairs.append((i,j))
        sweep.append(i)
    def cross(u,v):
        return u[:,0]*v[:,1]-u[:,1]*v[:,0]
    old = before[:,1]-before[:,0]
    if pairs:
        u,v = np.asarray(pairs).T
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
