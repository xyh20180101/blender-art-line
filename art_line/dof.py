"""Order painted layers and apply camera focus in source renders and 2D bakes."""
from contextlib import contextmanager
from dataclasses import dataclass
import bpy
import numpy as np

from . import visibility, config


@dataclass
class Sample:
    enabled: bool
    depth: float
    radius: float
    targets: set


def _evaluated(obj, deps):
    return obj.evaluated_get(deps) if deps is not None else obj


def _depth_bounds(objects, deps, camera):
    """Enclosing backgrounds belong behind the subject, even at the eye."""
    lo, hi = np.full(3,np.inf), np.full(3,-np.inf)
    eye = np.asarray(camera.matrix_world.translation)
    forward = -np.asarray(camera.matrix_world.to_3x3().col[2].normalized())
    front, back = np.inf, -np.inf
    for original in objects:
        obj = _evaluated(original, deps)
        corners = np.array(obj.bound_box)
        if np.all(corners == -1):
            continue
        m = np.asarray(obj.matrix_world)
        world = corners @ m[:3,:3].T + m[:3,3]
        lo, hi = np.minimum(lo,world.min(0)),np.maximum(hi,world.max(0))
        depths = (world-eye) @ forward
        front = min(front, float(depths.min()))
        back = max(back, float(depths.max()))
    if not np.isfinite(lo).all():
        return None, -np.inf, np.inf
    center = float((((lo+hi)*.5)-eye) @ forward)
    if np.all((lo <= eye) & (eye <= hi)):
        center = back
    return min(back, max(front, center)), front, back


def sample(scene, props, *, source=None, render_init=False):
    """Compute blur radius in final image pixels along the camera optical axis."""
    obj, _, targets = source or visibility.sources(scene,props.source_object)
    if obj is None:
        raise ValueError("烘焙需要源摄像机")
    deps = None if render_init else bpy.context.evaluated_depsgraph_get()
    camera = _evaluated(obj, deps)
    lens = camera.data
    settings = lens.dof
    eye = camera.matrix_world.translation
    forward = -camera.matrix_world.to_3x3().col[2].normalized()
    depth = _depth_bounds(targets,deps,camera)[0]
    ref = props.dof_reference
    if depth is None:
        depth = settings.focus_distance
    z = depth
    if ref:
        z = (_evaluated(ref,deps).matrix_world.translation-eye).dot(forward)
    z = max(z,lens.clip_start)
    enabled = props.dof_enabled and settings.use_dof
    if not enabled or (not targets and not ref):
        return Sample(enabled,depth,0.,targets)
    focus = settings.focus_distance
    if settings.focus_object:
        target = _evaluated(settings.focus_object, deps)
        pos = target.matrix_world.translation
        if settings.focus_subtarget and target.pose:
            bone = target.pose.bones.get(settings.focus_subtarget)
            if bone:
                pos = target.matrix_world @ bone.matrix.translation
        focus = abs((pos-eye).dot(forward))
    focus = max(focus,lens.clip_start,1.e-5)
    gate = np.array(lens.view_frame(scene=scene))
    width = np.ptp(gate[:,0])
    px = scene.render.resolution_x * scene.render.resolution_percentage * .01
    aperture = max(.01,settings.aperture_fstop)
    if lens.type == 'ORTHO':
        # Orthographic cameras have no physical focal length.
        diameter = 1./aperture
    else:
        width *= z / max(abs(gate[0,2]),1.e-8)
        scale = scene.unit_settings.scale_length if scene.unit_settings.system != 'NONE' else 1.
        diameter = lens.lens / (1000.*scale*aperture)
    radius = .5*diameter*abs(1.-z/focus)*px/max(width,1.e-8)
    radius = min(props.dof_limit, props.dof_strength*radius)
    return Sample(True,depth,float(radius),targets)


def layer_plan(scene, props, camera, targets, *, batch=None):
    """Only separate full drawings if their depth intervals prove a strict order.

    A foreground prop and a floor may share one output, with a second
    output between them. In that case both Line Art and the fill BVH
    need the other meshes present to find the actual visible surfaces.
    """
    groups = []
    if targets:
        for p in config.entries(scene):
            obj = p.output_object
            if (obj == props.output_object or not p.source_object or not p.fill_enabled
                    or obj.hide_render or not obj.visible_get()):
                continue
            cam, _, meshes = visibility.sources(scene,p.source_object,batch=batch)
            if cam == camera and meshes and targets.isdisjoint(meshes):
                groups.append(meshes)
    if not groups and not camera.data.dof.use_dof:
        return set(), None

    deps = bpy.context.evaluated_depsgraph_get()
    cam = camera.evaluated_get(deps)
    def bounds(group):
        if batch is None:
            return _depth_bounds(group,deps,cam)
        key = camera.session_uid, frozenset(group)
        if key not in batch.bounds:
            batch.bounds[key] = _depth_bounds(group,deps,cam)
        return batch.bounds[key]

    z, front, back = bounds(targets)
    if z is None:
        return set(), None
    near, far = cam.data.clip_start, cam.data.clip_end
    margin = min((far-near)*.01, max(.001,far*1.e-5))
    def plane(value):
        return min(far-margin, max(near+margin, value))

    isolated, retained = set(), set()
    for meshes in groups:
        other, first, last = bounds(meshes)
        if (other is not None and (last < front or back < first)
                and abs(plane(z)-plane(other)) > max(1.,abs(z),abs(other))*1.e-6):
            isolated.update(meshes)
        else:
            retained.update(meshes)
    return isolated - retained, plane(z)


def render_blur(scene, props, source):
    """Convert the pixel radius to Grease Pencil effect units at the GP origin."""
    camera, _, targets = source
    if not (camera and camera.data.dof.use_dof and props.dof_enabled and targets):
        return None
    radius = sample(scene,props,source=source,render_init=True).radius
    if radius < .5:
        return None
    obj = props.output_object
    lens = camera.data
    gate = np.array(lens.view_frame(scene=scene))
    width = np.ptp(gate[:,0])
    if lens.type == 'PERSP':
        axis = camera.matrix_world.to_3x3().col[2].normalized()
        depth = abs((camera.matrix_world.translation-obj.matrix_world.translation).dot(axis))
        width *= max(depth, lens.clip_start) / max(abs(gate[0,2]),1.e-8)
    px = scene.render.resolution_x * scene.render.resolution_percentage * .01
    size = float(1000. * radius * width / px)
    fx = obj.shader_effects.new("Art Line · 景深","FX_BLUR")
    try:
        fx.size = (size,size)
        fx.samples = min(32,max(8,int(radius)+1))
        fx.show_viewport = False
    except Exception:
        obj.shader_effects.remove(fx)
        raise
    return fx


@contextmanager
def isolate(others, source):
    """Remove only other painted layers from the Line Art occluders, temporarily."""
    layer = bpy.context.view_layer
    hidden = []
    try:
        for obj in others:
            if obj.mode != 'OBJECT' or obj.hide_get(view_layer=layer):
                continue
            selected = obj.select_get(view_layer=layer)
            obj.hide_set(True,view_layer=layer)
            hidden.append((obj,selected))
        if hidden:
            # Hidden Line Art sources can otherwise keep the previous occlusion.
            source.update_tag(refresh={'DATA'})
            layer.update()
        yield
    finally:
        for obj,selected in hidden:
            obj.hide_set(False,view_layer=layer)
            if selected:
                obj.select_set(True,view_layer=layer)
        if hidden:
            # Hidden Line Art sources can otherwise keep the previous occlusion.
            source.update_tag(refresh={'DATA'})
            layer.update()


def _animate(socket, start, values):
    socket.default_value = values[0]
    if all(v == values[0] for v in values):
        return
    for frame,v in enumerate(values,start):
        socket.default_value = v
        socket.keyframe_insert(data_path="default_value",frame=frame)


def compose(result, outputs, frames, start):
    """One render layer per GP object, then premultiplied far-to-near alpha over."""
    if len(outputs) > 1:
        # The orthographic preview can sort whole GP layers by their origins.
        # Translating along the optical axis leaves the drawing unchanged.
        for i,(_,obj,_) in enumerate(outputs):
            levels = [order.index(i) - len(outputs) for _,order,_ in frames]
            obj.location.z = levels[0] / len(outputs)
            if any(rank != levels[0] for rank in levels):
                for frame,rank in enumerate(levels,start):
                    obj.location.z = rank / len(outputs)
                    obj.keyframe_insert(data_path="location",index=2,frame=frame)
    if not any(enabled for enabled,_,_ in frames):
        return
    tree = bpy.data.node_groups.new("Art Line · 景深","CompositorNodeTree")
    tree["art_line_baked_data"] = True
    result.compositing_node_group = tree
    result.render.use_compositing = True
    tree.interface.new_socket(name="Image",in_out="OUTPUT",socket_type="NodeSocketColor")
    def node(kind,label,x,y):
        n = tree.nodes.new(kind)
        n.label = label
        n.location = (x,y)
        return n
    connect = tree.links.new
    objects = [o for _,o,_ in outputs]
    layers = [result.view_layers[0]]
    if len(objects)>1:
        layers[0].name = "全景预览"
        layers[0].use = False
        groups = []
        for obj in objects:
            group = bpy.data.collections.new(obj.name)
            group["art_line_baked_data"] = True
            result.collection.children.link(group)
            group.objects.link(obj)
            result.collection.objects.unlink(obj)
            groups.append(group)
        layers = []
        for obj,group in zip(objects,groups):
            layer = result.view_layers.new(obj.name)
            for child in layer.layer_collection.children:
                child.exclude = child.collection != group
            layers.append(layer)

    images = []
    for i,(obj,layer) in enumerate(zip(objects,layers)):
        layer.use_pass_combined = layer.use_pass_z = True
        y = -420*i
        source = node("CompositorNodeRLayers",obj.name,-650,y)
        source.scene = result
        source.layer = layer.name
        blur = node("CompositorNodeBlur","景深 · "+obj.name,-355,y)
        connect(source.outputs['Image'],blur.inputs['Image'])
        sizes = [(row[2][i],)*2 for row in frames]
        _animate(blur.inputs["Size"],start,sizes)
        images.append(blur.outputs["Image"])

    # Only add switches if relative layer order changes during the shot.
    stack = []
    for rank in range(len(images)):
        history = [row[1][rank] for row in frames]
        choices = list(dict.fromkeys(history))
        image = images[choices[0]]
        for offset,index in enumerate(choices[1:]):
            switch = node("CompositorNodeSwitch","前后顺序",65+210*offset,-420*rank)
            connect(image,switch.inputs["Off"])
            connect(images[index],switch.inputs["On"])
            _animate(switch.inputs["Switch"],start,[v==index for v in history])
            image = switch.outputs["Image"]
        stack.append(image)
    x = 80 + 210*(max(len(set(row[1][i] for row in frames)) for i in range(len(images)))-1)
    image = stack[0]
    for i,front in enumerate(stack[1:],1):
        over = node("CompositorNodeAlphaOver","图层合成",x,-215*i)
        connect(image,over.inputs["Background"])
        connect(front,over.inputs["Foreground"])
        image = over.outputs["Image"]
        x += 240
    final = node("NodeGroupOutput","景深合成",x,-215*(len(images)-1))
    connect(image,final.inputs["Image"])
