"""Continuous vector value noise. No stroke IDs, view coordinates or camera seeds."""
import numpy as np


class Space:
    """World-to-object sampling and a rotation-only basis for world-unit amplitude."""
    def __init__(self, matrix):
        world = np.asarray(matrix, dtype=np.float64)
        self.origin = world[:3, 3].copy()
        u, _, vt = np.linalg.svd(world[:3, :3])
        self.basis = u @ vt
        self.inverse = self.basis.T


def _mix(bits):
    bits = (bits ^ (bits >> 16)) * np.uint32(0x7feb352d)
    bits = (bits ^ (bits >> 15)) * np.uint32(0x846ca68b)
    return bits ^ (bits >> 16)


def _smooth(t):
    return t*t*t*(t*(t*6 - 15) + 10)


def _lattice(points, seed):
    """Trilinear interpolation with quintic easing and three decorrelated channels."""
    cell = np.floor(points)
    f = _smooth(points - cell)
    cell = cell.astype(np.int64).astype(np.uint32)
    primes = np.array([0x8da6b343, 0xd8163841, 0xcb1ab31f], np.uint32)
    channels = np.array([0x50a6e42d, 0x2b1853df, 0x98c52f13], np.uint32)
    key = np.uint32(seed & 0xffffffff)
    out = np.zeros_like(points, dtype=np.float64)
    for corner in range(8):
        offset = np.array([corner & 1, (corner >> 1) & 1, corner >> 2], np.uint32)
        x,y,z = ((cell + offset) * primes).T
        hashed = _mix((x ^ y ^ z ^ key)[:,None] ^ channels)
        weight = np.prod(np.where(offset, f, 1-f), axis=1)
        out += weight[:,None] * (hashed.astype(np.float64) / 2147483648.0 - 1.)
    return out


def field(points, wavelength, seed, detail, time):
    """Time interpolates independent 3D fields without moving the sampling domain."""
    coords = np.asarray(points, np.float64) / max(wavelength, 1e-6)
    # Offset the lattice to avoid synchronized extrema on integer-aligned meshes.
    coords += (.381, .716, .249)
    tick = int(np.floor(time))
    frac = _smooth(time - tick)
    key = int(round(seed * 1000003)) + tick * 0x9e3779b9

    def sample(k):
        result = _lattice(coords, k)
        if detail > 0:
            result += detail * _lattice(coords * 2.7, k ^ 0x6c8e9cf5)
        return result

    value = sample(key)
    if frac:
        value += frac * (sample(key + 0x9e3779b9) - value)
    return value / np.maximum(1., np.linalg.norm(value, axis=1, keepdims=True))


def coordinates(world, counts, frames, mode, rotation=False):
    if mode == 'WORLD' or not frames:
        return (world,None) if rotation else world
    # Reuse a transform per source mesh and evaluate all points in one batch.
    spaces = [frame.space for frame in frames]
    groups = {space:i for i, space in enumerate(dict.fromkeys(spaces))}
    ids = np.repeat([groups[space] for space in spaces], counts)
    transforms = [space if space is not None else Space(np.eye(4)) for space in groups]
    origins = np.asarray([t.origin for t in transforms])
    inverses = np.asarray([t.inverse for t in transforms])
    bases = np.asarray([t.basis for t in transforms])
    local = np.einsum('ijk,ik->ij', inverses[ids], world - origins[ids])
    return (local,bases[ids]) if rotation else local


def displacement(world, counts, frames, mode, wavelength, seed, detail, time):
    local,bases = coordinates(world,counts,frames,mode,rotation=True)
    vectors = field(local,wavelength,seed,detail,time)
    return vectors if bases is None else np.einsum('ijk,ik->ij',bases,vectors)
