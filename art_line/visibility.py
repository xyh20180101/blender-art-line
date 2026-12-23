"""Camera-space subdivision of the unstyled, evaluated scene.

CDT resolves occlusion junctions before any noise is applied. Rays label cells,
never individual vertices of the displaced drawing.
"""
from collections import defaultdict
from dataclasses import dataclass

import bpy
import numpy as np
from mathutils.geometry import delaunay_2d_cdt

from . import palette, style, shadows, geometry

# Coordinates in the image are scaled to a 2048-unit wide frame.
EPS = 0.002


class Camera:
    def __init__(self, scene, camera):
        if camera is None or camera.data.type not in {'ORTHO', 'PERSP'}:
            raise ValueError("填充需要透视或正交相机")
        self.persp = camera.data.type == 'PERSP'
        self.near = camera.data.clip_start
        self.far = camera.data.clip_end
        matrix = np.array(camera.matrix_world.normalized())
        self.origin, self.axes = matrix[:3, 3], matrix[:3, :3]
        corners = np.array(camera.data.view_frame(scene=scene))
        xy = corners[:, :2]
        if self.persp:
            xy = xy / -corners[:, 2:]
        self.scale = 2048 / np.ptp(xy[:, 0])
        self.low = xy.min(axis=0)
        self.size = np.ptp(xy, axis=0) * self.scale

    def screen_radius(self, scene, depth):
        """World units per output pixel at the given axial depth."""
        render = scene.render
        pixels = max(1, render.resolution_x * render.resolution_percentage // 100)
        unit = 2048. / (self.scale * pixels)
        return unit * np.maximum(depth,self.near) if self.persp else unit

    def project(self, world):
        local = (world - self.origin) @ self.axes
        z = -local[..., 2]
        xy = local[..., :2]
        if self.persp:
            xy = xy / np.maximum(z[..., None], self.near * 0.001)
        return (xy - self.low) * self.scale, z

    def unproject(self, points, depth):
        xy = np.asarray(points) / self.scale + self.low
        z = np.broadcast_to(depth, xy.shape[:-1])[..., None]
        local = np.concatenate((xy * z if self.persp else xy, -z), axis=-1)
        return local @ self.axes.T + self.origin

    def sample(self, bvh, points, details=False):
        start = self.unproject(points, self.near)
        end = self.unproject(points, self.far)
        rays = end - start
        length = np.linalg.norm(rays, axis=1)
        hits = (bvh.ray_cast(a,v,d) for a,v,d in zip(start.tolist(),rays.tolist(),length.tolist()))
        return hits if details else [hit[2] for hit in hits]


@dataclass
class Arc:
    nodes: tuple
    world: np.ndarray
    frame: style.EdgeFrame
    ink: bool
    border: bool


@dataclass
class Graph:
    camera: Camera
    points: np.ndarray
    arcs: list
    regions: list


def _collection_mask(scene):
    """Collect exceptional Line Art rules once per collection, not per object."""
    excluded, occluders = set(),set()
    for coll in scene.collection.children_recursive:
        if coll.lineart_usage in {'EXCLUDE','INTERSECTION_ONLY'}:
            excluded.update(coll.all_objects)
        elif coll.lineart_usage == 'OCCLUSION_ONLY':
            occluders.update(coll.all_objects)
    return excluded,occluders


def source_camera(scene, source):
    return next((m.source_camera for m in source.modifiers
                 if m.type == 'LINEART' and m.show_viewport and m.use_custom_camera and m.source_camera),
                scene.camera)


def sources(scene, source, layer=None, *, batch=None):
    if batch is None:
        return _sources(scene,source,layer)
    key = source.session_uid
    if key not in batch.sources:
        batch.sources[key] = _sources(scene, source, layer)
    return batch.sources[key]


def _sources(scene, source, layer):
    from . import preview
    layer = layer or bpy.context.view_layer
    mods = [m for m in source.modifiers if m.type == 'LINEART' and m.show_viewport]
    cam = source_camera(scene, source)
    excluded, occluders = _collection_mask(scene)
    objects = []
    for o in layer.objects:
        if o.type != 'MESH' or o.hide_viewport:
            continue
        usage = o.lineart.usage
        if usage in {'EXCLUDE','INTERSECTION_ONLY'} or (usage == 'INHERIT' and o in excluded):
            continue
        if not (o.visible_get(view_layer=layer) or preview.owns_mesh(o,layer)):
            continue
        objects.append(o)
        if usage == 'OCCLUSION_ONLY':
            occluders.add(o)
        elif usage != 'INHERIT':
            occluders.discard(o)
    target = set()
    for mod in mods:
        if mod.source_type == 'OBJECT':
            target.add(mod.source_object)
        elif mod.source_type == 'COLLECTION' and mod.source_collection:
            members = set(mod.source_collection.all_objects)
            target.update(o for o in objects if (o in members) != mod.use_invert_collection)
        elif mod.source_type == 'SCENE':
            target.update(objects)
    return cam, objects, (target.intersection(objects) - occluders)


def _partition(ids, signed, world, extra, shared):
    """Clip convex polygons by every crossing field, preserving winding.
    Vertices carry the remaining light samples so boundaries can intersect
    inside a single original triangle. Never enumerate absent combinations.
    """
    vertices = [(int(idx), values) for idx,values in zip(ids,signed)]
    positive = signed > 0
    fixed = tuple(np.flatnonzero(positive.all(axis=0)))
    polys = [(vertices, fixed)]
    for k in np.flatnonzero(positive.any(axis=0) & ~positive.all(axis=0)):
        pieces = []
        for poly,active in polys:
            sides = ([],[])
            for i,(a,va) in enumerate(poly):
                b,vb = poly[(i+1)%len(poly)]
                u,v = va[k],vb[k]
                lit = int(u>0)
                sides[lit].append((a,va))
                if lit == int(v>0):
                    continue
                t = float(u/(u-v))
                if t<=1e-8:
                    vertex = (a,va)
                elif t>=1.-1e-8:
                    vertex = (b,vb)
                else:
                    key = min(a,b),max(a,b),round(t if a<b else 1.-t,8)
                    cut = shared.get(key)
                    if cut is None:
                        pa = world[a] if a<len(world) else extra[a-len(world)]
                        pb = world[b] if b<len(world) else extra[b-len(world)]
                        cut = shared[key] = len(world)+len(extra)
                        extra.append(pa+t*(pb-pa))
                    vertex = cut,va+t*(vb-va)
                for side in sides:
                    side.append(vertex)
            for lit,side in enumerate(sides):
                ring = list(dict(side).items())
                if len(ring)>=3:
                    pieces.append((ring,active+(k,) if lit else active))
        polys = pieces
    for ring,active in polys:
        mask = tuple(sorted(active))
        for j in range(2,len(ring)):
            yield (ring[0][0],ring[j-1][0],ring[j][0]),mask


def _shade(mesh, world, ids, mat, slots, lights, props, owner, details=False):
    # Most triangles lie entirely in one light band. Classify those in bulk
    # and run polygon clipping only on triangles straddling a threshold.
    n = len(ids)
    slots_by_tri = np.empty(n, np.int32)
    mesh.loop_triangles.foreach_get('material_index', slots_by_tri)
    colors = {}
    def label(slot,active):
        key = slot,active
        if key not in colors:
            base, ramp = tuple(props.fill_default_color), None
            if props.fill_color_source == 'MATERIAL':
                mat_slot = slots[slot] if slot < len(slots) else None
                base = palette.extract_base_color(mat_slot,base)
                if lights:
                    ramp = palette.read_ramp(mat_slot)
            colors[key] = owner,palette.region_color(base,ramp,lights,active,props) if lights else base
            if details:
                colors[key] += (tuple(base),active,tuple(ramp) if ramp else None)
        return colors[key]

    if not lights:
        if props.fill_color_source != 'MATERIAL' or not np.any(slots_by_tri != slots_by_tri[0]):
            return world,ids,[label(int(slots_by_tri[0]),())]*n
        cache = {slot:label(slot,()) for slot in np.unique(slots_by_tri).tolist()}
        return world,ids,[cache[k] for k in slots_by_tri.tolist()]

    flat,corner = palette.samples(mesh,world,mat,lights,props)
    faces = np.empty(n,np.int32)
    mesh.loop_triangles.foreach_get('polygon_index',faces)
    active = flat[faces] > 0
    cuts = np.zeros(n,bool)
    if corner is not None:
        if props.shade_normals == 'SMOOTH':
            at = ids
            smooth = np.ones(n,bool)
        else:
            at = np.empty_like(ids)
            mesh.loop_triangles.foreach_get('loops',at.ravel())
            flags = np.empty(len(mesh.polygons),bool)
            mesh.polygons.foreach_get('use_smooth',flags)
            smooth = flags[faces]
        active[smooth] = corner[at[smooth,0]] > 0
        for col in (1,2):
            cuts |= smooth & np.any((corner[at[:,col]] > 0) != active,axis=1)
    # Packed masks support arbitrary light counts without enumerating 2**N.
    packed = np.packbits(active,axis=1)
    keys = np.column_stack((slots_by_tri,packed))
    unique, inverse = np.unique(keys,axis=0,return_inverse=True)
    table = [label(int(row[0]),tuple(np.flatnonzero(np.unpackbits(row[1:].astype(np.uint8)))))
             for row in unique]
    tags = [table[k] for k in inverse.ravel().tolist()]
    if not cuts.any():
        return world,ids,tags
    extra, shared, chunks, labels = [], {}, [], []
    start = 0
    for i in np.flatnonzero(cuts):
        chunks.append(ids[start:i])
        labels.extend(tags[start:i])
        for vertices,mask in _partition(ids[i],corner[at[i]],world,extra,shared):
            labels.append(label(int(slots_by_tri[i]),mask))
            chunks.append(vertices)
        start = i+1
    chunks.append(ids[start:])
    labels.extend(tags[start:])
    if extra:
        world = np.vstack((world,extra))
    return world,np.vstack(chunks).astype(np.int32,copy=False),labels


def _surface(objects, target, deps, props, lights, casters, ignore, batch):
    """Share mesh inputs but classify every output with its own palette."""
    vertices, triangles, labels, spaces = [], [], [], []
    offset = 0
    split = False
    for owner,obj in enumerate(objects + (list(ignore) if casters is not None else [])):
        uid = obj.session_uid
        data = batch.inputs.get(uid)
        painted = obj in target and obj.lineart.usage != 'OCCLUSION_ONLY'
        ev = mesh = None
        try:
            if data is None or painted:
                ev = obj.evaluated_get(deps)
                mesh = ev.to_mesh()
            if data is None:
                data = batch.inputs[uid] = geometry.MeshInput.read(mesh,ev.matrix_world)
            spaces.append(data.space)
            world,ids = data.world,data.triangles
            if not len(ids):
                continue
            if casters is not None and not obj.hide_render and obj.visible_shadow:
                casters.append(batch.caster(uid,owner,data))
            if obj in ignore:
                continue
            if not painted:
                labels.extend([None]*len(ids))
            else:
                slots = [s.material for s in ev.material_slots]
                world,ids,tags = _shade(mesh,world,ids,data.matrix,slots,lights,props,owner,casters is not None)
                split |= ids is not data.triangles
                labels.extend(tags)
            vertices.append(world)
            triangles.append(ids+offset)
            offset += len(world)
        finally:
            if mesh is not None:
                ev.to_mesh_clear()
    if not triangles:
        return None
    xyz, tris = np.vstack(vertices), np.vstack(triangles)
    tree, adjacent = batch.geometry(objects,xyz,tris,split)
    return xyz, tris, labels, spaces, tree, adjacent


def _section(tri, distances):
    # The two edges crossing a plane meet at the vertex with unique sign.
    pos = distances > 0
    if pos.all() or not pos.any():
        return None
    i = int(np.flatnonzero(pos if pos.sum() == 1 else ~pos)[0])
    rest = [(i + 1) % 3, (i + 2) % 3]
    t = distances[i] / (distances[i] - distances[rest])
    return tri[i] + t[:, None] * (tri[rest] - tri[i])


def _features(xyz, tris, labels, camera, tree, adjacent):
    """Only silhouettes, open boundaries, material/lighting seams and cuts
    need to constrain the planar graph. Interior tessellation stays invisible.
    """
    geom = xyz[tris]
    normals = np.cross(geom[:, 1] - geom[:, 0], geom[:, 2] - geom[:, 0])
    view = camera.origin - geom[:, 0] if camera.persp else camera.axes[:, 2]
    signs = np.sign(np.sum(normals * view, axis=1))
    for pair, faces in adjacent.items():
        a, b = faces[0], faces[-1]
        if len(faces) == 2 and signs[a] == signs[b] and labels[a] == labels[b]:
            continue
        label = labels[a] or labels[b]
        yield xyz[list(pair)], label[0] if label else None
    depth = camera.project(xyz)[1][tris]
    for plane in (camera.near, camera.far):
        for i in np.where((depth.min(1) < plane) & (depth.max(1) > plane))[0]:
            seg = _section(geom[i], depth[i] - plane)
            if seg is not None:
                yield seg, None
    # For interpenetrating surfaces visibility also changes in the interior of
    # both triangles. Intersect their two plane cuts on a common 1D axis.
    if len(set(labels)) < 2:
        return
    for i, j in tree.overlap(tree):
        if i >= j or labels[i] == labels[j] or set(tris[i]) & set(tris[j]):
            continue
        p, q = geom[i], geom[j]
        a = _section(p, (p - q[0]) @ normals[j])
        b = _section(q, (q - p[0]) @ normals[i])
        if a is None or b is None:
            continue
        d = a[1] - a[0]
        length2 = d @ d
        if length2 < 1e-18:
            continue
        lo, hi = sorted((b - a[0]) @ d / length2)
        if min(hi, 1) > max(lo, 0):
            yield a[0] + np.array([[max(lo, 0)], [min(hi, 1)]]) * d, None


def _clip(camera, world):
    """Clip to camera depth and image before CDT. Keep endpoint depths."""
    z = camera.project(world)[1]
    lo, hi = 0., 1.
    if abs(z[1] - z[0]) > 1e-12:
        t = (np.array([camera.near, camera.far]) - z[0]) / (z[1] - z[0])
        lo, hi = max(lo, min(t)), min(hi, max(t))
        if hi <= lo:
            return None
    elif not camera.near - 1e-8 <= z[0] <= camera.far + 1e-8:
        return None
    clipped = world[0] + np.array([[lo], [hi]]) * (world[1] - world[0])
    xy, depth = camera.project(clipped)
    delta = xy[1] - xy[0]
    lo, hi = 0., 1.
    for x, d, size in zip(xy[0], delta, camera.size):
        if abs(d) < 1e-10:
            if x < 0 or x > size:
                return None
            continue
        t, u = -x / d, (size - x) / d
        lo, hi = max(lo, min(t,u)), min(hi, max(t,u))
    if hi <= lo or np.linalg.norm(delta) * (hi - lo) < EPS:
        return None
    return xy[0] + np.array([[lo], [hi]]) * delta, xy, depth, clipped


def _rings(faces, labels):
    """Walk a region with the interior on the left. Cross internal diagonals
    through their twins so holes and point contacts retain distinct walks.
    """
    owner = {}
    successor = {}
    for i, (a,b,c) in enumerate(faces):
        for u,v,w in ((a,b,c), (b,c,a), (c,a,b)):
            owner[u,v] = i
            successor[u,v] = (v,w)
    def other(e):
        idx = owner.get(e[::-1])
        return labels[idx] if idx is not None else None

    boundary = {e for e, i in owner.items() if labels[i] != other(e)}
    regions = []
    seen = set()
    for i, label in enumerate(labels):
        if label is None or i in seen:
            continue
        stack, rim = [i], set()
        seen.add(i)
        while stack:
            f = stack.pop()
            a,b,c = faces[f]
            for e in ((a,b), (b,c), (c,a)):
                if e in boundary:
                    rim.add(e)
                else:
                    j = owner[e[::-1]]
                    if j not in seen:
                        seen.add(j)
                        stack.append(j)
        loops = []
        while rim:
            start = next(iter(rim))
            edge = start
            loop = []
            while True:
                rim.remove(edge)
                loop.append(edge)
                edge = successor[edge]
                while edge not in boundary:
                    edge = successor[edge[::-1]]
                if edge == start:
                    break
            loops.append(loop)
        regions.append((label, loops))
    return regions, boundary


def _recover_edge(camera, triangle, pair, original, xy, z):
    """Recover actual mesh coordinates for a projected crease or material line."""
    uv, depths = camera.project(triangle)
    for i,j in ((0,1), (1,2), (2,0)):
        if min(depths[i], depths[j]) < camera.near:
            continue
        d = uv[j]-uv[i]
        if d @ d < EPS**2:
            continue
        t = np.clip((pair-uv[i]) @ d / (d @ d), 0., 1.)
        if np.max(np.abs(uv[i] + t[:,None]*d - pair)) < .06:
            indices = sorted((i,j))
            return triangle[indices], uv[indices], depths[indices]
    # For a non-edge Line Art stroke (e.g. an intersection), remove any
    # depth offset using the plane of the visible triangle where possible.
    normal = np.cross(triangle[1]-triangle[0], triangle[2]-triangle[0])
    start = camera.unproject(pair, 0.)
    ray = camera.unproject(pair, 1.) - start
    denom = ray @ normal
    if np.min(np.abs(denom)) > 1e-10:
        depth = ((triangle[0]-start) @ normal) / denom
        if np.all((depth >= camera.near) & (depth <= camera.far)):
            return camera.unproject(pair, depth), pair, depth
    return original, xy, z


def build(scene, source, snapshot, props, retry=True, ignore=(), *, batch=None):
    # Isolation changes the evaluated object set. Do not share across it.
    if batch is None or ignore:
        batch = geometry.Batch()
    cam, objects, target = sources(scene, source, batch=batch)
    if ignore:
        objects = [o for o in objects if o not in ignore]
    deps = bpy.context.evaluated_depsgraph_get()
    camera = Camera(scene, cam.evaluated_get(deps) if cam else None)
    lights = palette.lights(props) if props.shade_enabled else ()
    casters = [] if props.shadow_enabled and any(lamp[8] for lamp in lights) and len(objects)+len(ignore)>1 else None
    surface = _surface(objects, target, deps, props, lights, casters, ignore, batch)
    if surface is None:
        return Graph(camera, np.empty((0,2)), [], [])
    xyz, tris, labels, spaces, tree, adjacent = surface
    w,h = camera.size
    verts = [(0.,0.), (w,0.), (w,h), (0.,h)]
    edges = [(0,1), (1,2), (2,3), (3,0)]
    refs = [None] * 4

    # Explicitly intern nearly coincident endpoints before triangulation.
    # Line Art stores float32 points with a camera-depth offset. A second
    # projection can otherwise leave long, thin false regions along the rim.
    cells = defaultdict(list)
    def intern(point):
        x, y = point
        i, j = int(x * 20), int(y * 20)
        for a in (i-1,i,i+1):
            for b in (j-1,j,j+1):
                for k in cells.get((a,b), ()):
                    u,v = verts[k]
                    if (x-u)**2 + (y-v)**2 <= .05**2:
                        return k
        cells[i,j].append(len(verts))
        verts.append((float(x),float(y)))
        return len(verts)-1

    for k,(x,y) in enumerate(verts):
        cells[int(x*20),int(y*20)].append(k)

    def add(world, owner, ink):
        clipped = _clip(camera, world)
        if clipped is None:
            return
        ends, xy, z, original = clipped
        a, b = map(intern, ends)
        if a == b:
            return
        edges.append((a,b))
        refs.append((ink, xy, z, original, owner))

    for seg, owner in _features(xyz, tris, labels, camera, tree, adjacent):
        add(seg, owner, False)
    if casters:
        for seg in shadows.boundaries(casters,lights,xyz,tris,labels,tree,_section):
            add(seg,None,False)
    transform = np.array(source.evaluated_get(deps).matrix_world)
    raw = snapshot.positions.reshape(-1,3) @ transform[:3,:3].T + transform[:3,3]
    k = 0
    for size, cyclic in zip(snapshot.sizes, snapshot.cyclic):
        for j in range(k, k + size - 1):
            add(raw[j:j+2], None, True)
        if cyclic and size > 2:
            add(raw[[k+size-1,k]], None, True)
        k += size

    nodes, links, faces, _, origins, _ = delaunay_2d_cdt(verts, edges, [], 0, EPS)
    points = np.array(nodes)
    samples = points[np.asarray(faces)].mean(axis=1)
    if casters is not None:
        hits = camera.sample(tree,samples,details=True)
        visible = list(shadows.resolve(hits,labels,casters,lights,props))
    else:
        visible = [labels[i] if i is not None else None for i in camera.sample(tree,samples)]
    regions, boundary = _rings(faces,visible)
    # Blender can hand back an empty evaluated GP drawing immediately after
    # meshes have been replaced. Retry once only when visible regions exist.
    if retry and regions and not snapshot.point_count and any(
            m.type == 'LINEART' and m.show_viewport for m in source.modifiers):
        from .lineart_source import Source
        source.update_tag(refresh={'DATA'})
        bpy.context.view_layer.update()
        fresh = Source().read(source)
        if fresh.point_count:
            return build(scene, source, fresh, props, retry=False, ignore=ignore)
    arcs = []
    for (a,b), ids in zip(links, origins):
        border = (a,b) in boundary or (b,a) in boundary
        choices = [refs[i] for i in ids if refs[i] is not None]
        ink = any(x[0] for x in choices)
        if not (ink or border):
            continue
        pair = points[[a,b]]
        if choices:
            # Prefer true mesh geometry. Coincident projections use the nearer edge.
            raw_edge, xy, z, original, owner = min(
                choices, key=lambda x:(x[0], x[2].mean()))
            if raw_edge or owner is None:
                # A ray exactly on a crease may pass between two triangles
                # numerically and hit a back face. Line Art's 3D midpoint
                # disambiguates those coincident projections.
                hit = tree.find_nearest(original.mean(axis=0))[2]
                if hit is not None and labels[hit] is not None:
                    owner = labels[hit][0]
                    if raw_edge:
                        original, xy, z = _recover_edge(camera, xyz[np.sort(tris[hit])], pair,
                                                        original, xy, z)
            d = xy[1] - xy[0]
            t = np.clip((pair - xy[0]) @ d / (d @ d), 0., 1.)
            # Canonicalize direction and snap endpoints to exact model positions.
            # CDT link order and float32 projection can both vary across views.
            if t[0] > t[1]:
                a,b = b,a
                t = t[::-1]
            tolerance = min(.055 / np.linalg.norm(d), .1)
            t[t < tolerance] = 0.
            t[t > 1.-tolerance] = 1.
            if camera.persp:
                t = t*z[0] / (t*z[0] + (1.-t)*z[1])
            world = original[0] + t[:,None] * (original[1] - original[0])
            frame = style.EdgeFrame(spaces[owner] if owner is not None else None)
        else:
            world = camera.unproject(pair, camera.near)
            frame = None
        arcs.append(Arc((a,b), world, frame, ink, border))
    return Graph(camera, points, arcs, regions)
