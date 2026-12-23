"""模型固有色与按面法线计算的色带。颜色为场景线性 RGBA。"""

import math

import numpy as np
from . import config


def excluded(props):
    return {entry.lamp for entry in props.excluded_lights if entry.lamp} if props else set()


def available(obj, layer):
    return (obj.name in layer.objects and not obj.hide_render and obj.visible_get(view_layer=layer)
            and obj.data.energy > 0 and obj.data.diffuse_factor > 0 and max(obj.data.color)>0)


def lights(props=None):
    """Immutable evaluated light inputs, also used as a cache key."""
    import bpy
    deps = bpy.context.evaluated_depsgraph_get()
    result = []
    disabled = excluded(props)
    for obj in bpy.context.view_layer.objects:
        if obj.type != 'LIGHT' or obj in disabled or obj.hide_render or not obj.visible_get():
            continue
        ev = obj.evaluated_get(deps)
        data = ev.data
        if data.type not in {'SUN','POINT','AREA','SPOT'}:
            continue
        power = data.energy * getattr(data,'diffuse_factor',1.) * 2.**getattr(data,'exposure',0.)
        rgb = tuple(float(c) for c in data.color)
        if getattr(data,'use_temperature',False):
            rgb = tuple(a*b for a,b in zip(rgb,data.temperature_color))
        if power <= 0 or max(rgb) <= 0:
            continue
        axis = ev.matrix_world.to_3x3().col[2].normalized()
        result.append((data.type,tuple(ev.matrix_world.translation),tuple(axis),
                       rgb,power,getattr(data,'spot_size',0.),getattr(data,'spot_blend',0.),
                       data.cutoff_distance if getattr(data,'use_custom_distance',False) else 0.,
                       getattr(data,'use_shadow',True)))
    return tuple(result)


def _vectors(collection, name):
    values = np.empty(3*len(collection),np.float32)
    collection.foreach_get(name,values)
    return values.reshape(-1,3)


def illumination(centers, normals, matrix, lamps, props):
    """Sample the light field at polygon centers or mesh corners."""
    count = len(centers)
    normals = normals @ np.linalg.pinv(matrix[:3,:3])
    normals /= np.maximum(np.linalg.norm(normals,axis=1,keepdims=True),1e-12)
    # Keep one signed field per lamp until AFTER clipping. Summing fields here
    # would create brightness bands and lose the actual overlap boundaries.
    signed = np.empty((count,len(lamps)),np.float64)
    for k,lamp in enumerate(lamps):
        kind,position,axis,rgb,power,angle,blend,cutoff = lamp[:8]
        if kind == 'SUN':
            direction = np.asarray(axis)
            energy = np.full(count,power)
            beam = np.ones(count)
        else:
            delta = position - centers
            dist2 = np.maximum(np.sum(delta*delta,axis=1),1.e-10)
            direction = delta/np.sqrt(dist2[:,None])
            energy = power / (4*math.pi*dist2)
            beam = np.ones(count)
            if cutoff:
                beam = 1.-dist2/cutoff**2
                energy *= np.maximum(0.,1.-(dist2/cutoff**2)**2)**2
            if kind == 'AREA':
                cosine = direction @ axis
                beam = np.minimum(beam,cosine)
                energy *= np.maximum(0.,cosine)
            elif kind == 'SPOT':
                edge = math.cos(angle*.5)
                cone = direction @ axis-edge
                beam = np.minimum(beam,cone)
                t = np.clip(cone/max(blend*(1.-edge),1.e-8),0.,1.)
                energy *= t*t*(3.-2.*t)
        dot = np.sum(normals * direction,axis=1)
        # Sign is independent of energy, falloff and the user's threshold.
        reach = np.minimum(dot,beam)
        if props.light_mode == 'COVERAGE':
            signed[:,k] = reach
        else:
            signed[:,k] = np.maximum(dot,0.)*energy*max(rgb)*props.light_gain - props.shade_threshold
    return signed


def power(lamp):
    return lamp[4] / (1. if lamp[0]=='SUN' else 100.)


def shadow_color(base,lamps,blocked,props):
    light = sum(np.asarray(lamps[i][3])*power(lamps[i]) for i in blocked)
    tint = light / max(float(light.max()),1.e-15)
    rgb = np.asarray(base[:3]) * (1.-props.shadow_mix+props.shadow_mix*tint)
    return tuple(rgb*props.shadow_factor)+(base[3],)


def region_color(base, ramp, lamps, active, props):
    """One linear additive mixture per set of lights and material."""
    # Normalize powers across sun and local units as in the coverage mode.
    # Back-facing regions retain the combined shadow tint of the enabled rig.
    rgb = np.zeros(3)
    for i in active or range(len(lamps)):
        lamp = lamps[i]
        rgb += np.asarray(lamp[3])*power(lamp)
    peak = float(rgb.max())
    tint = rgb/max(peak,1e-15)
    value = peak*props.light_gain if active else 0.
    brightness = 1.-(1.-props.shade_factor)*math.exp2(-value)
    return toon(base,value,tint,ramp,props,bool(active),brightness)


def samples(mesh, world, matrix, lamps, props):
    centers = _vectors(mesh.polygons,'center') @ matrix[:3,:3].T + matrix[:3,3]
    flat = illumination(centers,_vectors(mesh.polygons,'normal'),matrix,lamps,props)
    mode = props.shade_normals
    if mode == 'FLAT':
        return flat,None
    if mode == 'MESH':
        smooth = np.empty(len(mesh.polygons),bool)
        mesh.polygons.foreach_get('use_smooth',smooth)
        if not smooth.any():
            return flat,None
        # Evaluated corner normals respect custom normals and marked sharp edges.
        verts = np.empty(len(mesh.loops),np.int32)
        mesh.loops.foreach_get('vertex_index',verts)
        corners = illumination(world[verts],_vectors(mesh.corner_normals,'vector'),
                               matrix,lamps,props)
        return flat,corners
    return flat,illumination(world,_vectors(mesh.vertices,'normal'),matrix,lamps,props)


def toon(base, value, tint, ramp, props, lit, brightness):
    if ramp:
        base = band_color(base, min(1.,value), ramp)
    mix = props.light_mix if lit else props.shade_mix
    # Diffuse reflection in linear RGB. Only the light channels reflected
    # by the pigment contribute. The remaining fraction is neutral fill.
    rgb = tuple(float(c * ((1.-mix) + t*mix)) for c,t in zip(base,tint))
    if not lit and not ramp:
        rgb = shade_color(rgb, props.shade_factor)[:3]
    if lit and props.light_mode=='COVERAGE':
        rgb = tuple(c*brightness for c in rgb)
    return tuple(round(c,5) for c in rgb)+(base[3],)


def _socket_color(socket):

    if socket is None or socket.is_linked:
        return None

    try:
        value = socket.default_value

        return (float(value[0]), float(value[1]), float(value[2]), 1.0)
    except Exception:
        return None


def extract_base_color(material, default=(0.8, 0.8, 0.8, 1.0)):
    """材质 → 固有色（线性 RGBA）。

    颜色全部按**线性**处理：材质里的 Base Color / diffuse_color 与 GP 的
    fill_color 都是线性，直接写，不做 sRGB 转换（转换会让整体偏亮）。
    """

    if material is None:
        return tuple(default)

    tree = getattr(material, "node_tree", None)

    if tree is not None:

        try:
            for node in tree.nodes:

                if node.bl_idname == "ShaderNodeBsdfPrincipled":

                    color = _socket_color(node.inputs.get("Base Color"))

                    if color is not None:
                        return color

            for node in tree.nodes:

                if node.bl_idname == "ShaderNodeEmission":

                    color = _socket_color(node.inputs.get("Color"))

                    if color is not None:
                        return color

        except Exception:
            pass

    try:
        value = material.diffuse_color

        return (float(value[0]), float(value[1]), float(value[2]), 1.0)
    except Exception:
        return tuple(default)


def shade_color(base, factor=0.5):
    factor = max(0., min(1.,float(factor)))
    return tuple(c*factor for c in base[:3]) + (1.,)


def read_ramp(material, node_name=None):
    """读材质里名为 ``ArtLine`` 的 ColorRamp，作为色带表。

    返回 [(position, (r, g, b, a)), ...]（按 position 升序），没有就返回 None。
    """

    if node_name is None:
        node_name = config.RAMP_NODE_NAME

    tree = getattr(material, "node_tree", None)

    if tree is None:
        return None

    try:
        for node in tree.nodes:

            if node.bl_idname != "ShaderNodeValToRGB":
                continue

            if node.name != node_name and node.label != node_name:
                continue

            elements = sorted(node.color_ramp.elements,
                              key=lambda item: float(item.position))

            table = []

            for element in elements:

                color = element.color

                table.append((float(element.position),
                              (float(color[0]), float(color[1]),
                               float(color[2]), 1.0)))

            return table or None

    except Exception:
        return None

    return None


def band_color(base, value, table=None, factor=0.5):
    """按 N·L 取色带颜色。

    table 给了就按色阶查（找不到区间就用最近的一端），否则用默认的两档规则。
    """

    if table:

        chosen = table[0][1]

        for position, color in table:

            if value >= position:
                chosen = color
            else:
                break

        return chosen

    if value >= 0.5:
        return tuple(base)

    return shade_color(base, factor=factor)
