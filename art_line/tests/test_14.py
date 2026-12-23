"""Blender 5.2 regression tests for Art Line 1.4."""
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import zipfile
import numpy as np
import bpy

if '--package' in sys.argv:
    sandbox = tempfile.TemporaryDirectory()
    with zipfile.ZipFile('art_line.zip') as z:
        z.extractall(Path(sandbox.name)/'art_line')
    sys.path.insert(0,sandbox.name)
else:
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import art_line as a
from art_line import config, preview, sync, visibility
a.register()
ctx = bpy.context
scene = ctx.scene
cam = scene.camera
space = next(area.spaces.active for area in ctx.screen.areas if area.type=='VIEW_3D')
cube = scene.objects['Cube']


def generate(mesh, name):
    src = bpy.data.objects.new(name,bpy.data.grease_pencils.new(name))
    scene.collection.objects.link(src)
    mod = src.modifiers.new('Line Art','LINEART')
    mat = a.drawing_writer.ensure_stroke_material('Original')
    mod.target_layer = a.drawing_writer.ensure_layer(src.data,'Lines').name
    a.drawing_writer.assign_material(src,mat)
    mod.target_material,mod.source_type,mod.source_object = mat,'OBJECT',mesh
    ctx.view_layer.update()
    assert bpy.ops.art_line.generate(source_name=src.name,with_fill=True)=={'FINISHED'}
    assert src.hide_render and src.hide_get()
    return config.scene_props()


def sync_now(p):
    ctx.view_layer.update()
    assert sync._try_sync(props=p,force=True),sync.get_status(p).message
    return sync.get_session(p).graph


def tick():
    ctx.view_layer.update()
    sync._deferred_sync_timer()
    ctx.view_layer.update()


cam.location=(0,0,7)
cam.rotation_euler=(0,0,0)
scene.render.resolution_x,scene.render.resolution_y=640,360
scene.render.resolution_percentage=100
scene.render.film_transparent=True
scene.view_settings.view_transform='Standard'
ctx.view_layer.use_pass_z=True
if hasattr(scene,'eevee'): scene.eevee.taa_render_samples=2

from art_line import presets
p=generate(cube,'Scene source')
src=p.source_object
mod=src.modifiers[0]
mod.source_type='SCENE'
space.region_3d.view_perspective='CAMERA'
sync_now(p)
tick()
session=sync.get_session(p)
before=session.status.point_count
assert session.status.region_count==1
bpy.ops.mesh.primitive_cube_add(size=.55,location=(1.68,0,0))
extra=ctx.object
ctx.view_layer.update()
# Simulate a missed dependency notification on a hidden source.
session.pending=False
preview.poll()
tick()
assert session.status.region_count==2 and session.status.point_count>before
scene.art_line_sync.realtime=False
tick()
bpy.data.objects.remove(extra,do_unlink=True)
preview.poll()
tick()
assert session.status.region_count==2
scene.art_line_sync.realtime=True
tick()
assert session.status.region_count==1
print('PASS automatic mesh refresh, missed event recovery and pause')
mod.source_type='OBJECT'
p.fill_color_source='FIXED'
p.fill_default_color=(1,1,1,1)
settings=p.settings
settings.style_jitter=False
settings.style_depth_width=True
settings.style_width_variation=settings.style_taper=0
settings.width_mode='SCREEN'
settings.screen_width=8
def projected_width(obj, camera, scene):
    draw=obj.data.layers['Lines'].frames[0].drawing
    radii=np.array([item.value for item in draw.attributes['radius'].data])
    xyz=np.array([item.vector[:] for item in draw.attributes['position'].data])
    _,z=camera.project(xyz+np.array(obj.matrix_world.translation))
    return 2*radii/camera.screen_radius(scene,z)
def image(name):
    scene.render.filepath=str(Path(name+'.png').resolve())
    bpy.ops.render.render(write_still=True)
    im=bpy.data.images.load(scene.render.filepath)
    return np.array(im.pixels[:]).reshape(360,640,4)
for fill_on in (False,True):
    p.fill_enabled=fill_on
    for kind,dist in [('ORTHO',7),('PERSP',7),('PERSP',12)]:
        cam.location.z=dist
        cam.data.type=kind
        cam.data.ortho_scale=6
        sync_now(p)
        ctx.view_layer.update()
        width=projected_width(p.output_object,visibility.Camera(scene,cam),scene)
        assert len(width) and np.allclose(width,8,atol=.02),width
        if fill_on and kind=='PERSP' and '--render' in sys.argv:
            row=image('width-'+str(dist))[180,:320]
            assert abs(np.sum(row[:,3]*(1-row[:,0]))-8)<1
def drawing_state():
    data=p.output_object.data.layers['Lines'].frames[0].drawing
    return np.asarray([(tuple(pt.position),pt.radius) for st in data.strokes for pt in st.points],
                      dtype=[("pos","3f"),("radius","f")])

# Once a typed edit has been applied, a forced rebuild must be bit-identical.
for jitter,taper,variation,ends,minimum in (
        (False,0,0,False,0),(True,.3,.35,True,0),(True,.65,.9,False,0),(True,.5,.1,False,.02)):
    settings.style_jitter=jitter
    settings.style_taper=taper
    settings.style_width_variation=variation
    settings.style_break_ends=ends
    settings.style_break_chance=.3
    settings.style_end_probability=.4
    settings.style_min_length=minimum
    sync_now(p)
    for width in (1.5,7.25,3.,8.):
        settings.screen_width=width
        tick()
        edited=drawing_state()
        sync_now(p)
        assert len(edited) and np.array_equal(edited,drawing_state())
for field in ('style_break_ends','style_break_chance','style_end_probability','style_min_length'):
    settings.property_unset(field)
settings.style_jitter=False
settings.style_width_variation=settings.style_taper=0.
print('PASS exact width edits vs full redraw with taper, jitter, breaks and length filtering')
settings.width_mode='WORLD'
settings.style_depth_width=False
widths=[]
for dist in (7,12):
    cam.location.z=dist
    sync_now(p)
    widths.append(projected_width(p.output_object,visibility.Camera(scene,cam),scene).mean())
assert widths[0]>widths[1]*1.6
settings.width_mode='SCREEN'
scene.render.resolution_percentage=50
tick()
assert np.allclose(projected_width(p.output_object,visibility.Camera(scene,cam),scene),8,atol=.02)
scene.render.resolution_percentage=100
baked=a.bake.bake(scene,1,1,p)
out=next(o for o in baked.objects if o.type=='GREASEPENCIL')
assert np.allclose(projected_width(out,visibility.Camera(baked,baked.camera),baked),8,atol=.02)
print('PASS camera distance, orthographic, resolution and baked width')
bpy.ops.mesh.primitive_uv_sphere_add(radius=100,location=cam.location)
ball=ctx.object
q=generate(ball,'Sky source')
q.fill_color_source='FIXED'
q.fill_default_color=(.3,.6,.9,1)
cam.data.clip_end=50
assert not sync_now(q).regions
cam.data.clip_end=200
sync_now(p)
assert len(sync_now(q).regions)==1
assert sync.get_session(q).depth>session.depth
if '--render' in sys.argv:
    pixels=image('sky-check')
    assert pixels[:,:,3].min()>.98
    assert pixels[10,20,0]<.8 and pixels[180,320,0]>.9
print('PASS camera inside 100 m sphere')
p.dof_reference=cube
p.excluded_lights.add().lamp=scene.objects['Light']
assert bpy.ops.art_line.select(name=p.output_object.name)=={'FINISHED'}
with tempfile.TemporaryDirectory() as folder:
    path=str(Path(folder)/'手绘.json')
    expected=presets.capture(p)
    assert bpy.ops.art_line.export_settings(filepath=path)=={'FINISHED'}
    assert bpy.ops.art_line.select(name=q.output_object.name)=={'FINISHED'}
    obj,src=q.output_object,q.source_object
    assert bpy.ops.art_line.import_settings(filepath=path)=={'FINISHED'}
    assert presets.capture(q)==expected
    assert (obj,src)==(q.output_object,q.source_object)
    bad=presets.capture(p)
    bad['options']['fill_enabled']=False
    bad['style']['width_mode']='UNKNOWN'
    try:
        presets.restore(q,bad)
    except ValueError:
        pass
    else:
        raise AssertionError('accepted an invalid enum')
    assert presets.capture(q)==expected
print('PASS JSON round trip across outputs, bindings and invalid file')
a.unregister()
