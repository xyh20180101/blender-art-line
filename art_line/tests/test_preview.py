"""Blender 5.2 manual preview quality, F12, range baking and save."""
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

from mathutils import Vector
cam.data.type='ORTHO'
cam.data.ortho_scale=7
scene.render.film_transparent=True
cube.scale=(.48,.48,.48)
cube.location=(.85,0,1.5)
bpy.ops.mesh.primitive_plane_add(size=6,location=(0,0,0))
floor=ctx.object
lamp=scene.objects["Light"]
lamp.data.type='SUN'
lamp.data.energy=4
lamp.data.color=(1.,.5,.25)
lamp.rotation_euler=Vector((1.,0,1.)).to_track_quat("Z","Y").to_euler()
p=generate(floor,'ground')
p.fill_color_source='FIXED'
p.fill_default_color=(.8,.7,.6,1)
p.shade_enabled=True
p.light_mode='COVERAGE'
p.shadow_enabled=True
p.shadow_factor=.4
p.settings.style_jitter=False
g=sync_now(p)
assert len(g.regions)==2
q=generate(cube,'box')
q.fill_color_source='FIXED'
q.fill_default_color=(.75,.5,.3,1)
q.settings.style_jitter=False
g=sync_now(p)
sync_now(q)
assert len(g.regions)==2

mode=scene.art_line_sync
assert mode.quality=='FULL'
q.settings.style_jitter=True
q.settings.style_jitter_amount=.04
assert bpy.ops.art_line.refresh()=={'FINISHED'}

def state(objects):
    rows=[]
    for obj in objects:
        for name in ('Fill','Lines'):
            data=obj.data.layers.get(name)
            if data is None:
                rows.append(None)
                continue
            for f in data.frames:
                rows.append(tuple((stroke.material_index,tuple((tuple(v.position),v.radius)
                                                              for v in stroke.points))
                                  for stroke in f.drawing.strokes))
    return rows

def baked(start,end):
    result=a.bake.bake(scene,start,end,p,True)
    return state([o for o in result.objects if o.type=='GREASEPENCIL'])

def render(name):
    ctx.view_layer.update()
    scene.render.filepath=str(Path('quality-'+name+'.png').resolve())
    bpy.ops.render.render(write_still=True)
    im=bpy.data.images.load(scene.render.filepath,check_existing=False)
    image=np.array(im.pixels[:])
    bpy.data.images.remove(im)
    return image

outputs=[p.output_object,q.output_object]
ref=state(outputs)
one=baked(1,1)
many=baked(1,2)
if '--render' in sys.argv:
    ref_image=render('full')
    assert np.ptp(ref_image)>.5
for quality in ('FAST','INK'):
    mode.quality=quality
    tick()
    assert all(o.get(config.PREVIEW_MARKER)==quality for o in outputs)
    assert state(outputs)!=ref
    assert p.fill_enabled and p.shadow_enabled and q.settings.style_prevent_crossing
    if quality=='FAST':
        assert sync.get_status(p).region_count==1
    else:
        assert all(not o.data.layers.get('Fill') for o in outputs)
    if '--render' in sys.argv:
        pixels=render(quality)
        assert state(outputs)==ref
        np.testing.assert_array_equal(pixels,ref_image)
        tick()
        assert all(o.get(config.PREVIEW_MARKER)==quality for o in outputs)
    assert baked(1,1)==one
    tick()
    assert baked(1,2)==many
    tick()
    assert state(outputs)!=ref
    mode.quality='FULL'
    tick()
    assert state(outputs)==ref
    print('PASS',quality,'matches FULL in F12 and single/multi frame bakes',flush=True)
mode.realtime=False
mode.quality='INK'
tick()
assert not p.output_object.data.layers.get('Fill')
assert bpy.ops.art_line.refresh()=={'FINISHED'}
if '--render' in sys.argv:
    np.testing.assert_array_equal(render("paused"),ref_image)
    assert state(outputs)==ref and not mode.realtime
    tick()
    assert not p.output_object.data.layers.get('Fill')
with tempfile.TemporaryDirectory() as temp:
    path=str(Path(temp)/'check.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path,relative_remap=False)
    assert state(outputs)==ref
    tick()
    assert not p.output_object.data.layers.get('Fill')
    bpy.ops.wm.open_mainfile(filepath=path)
    scene=bpy.context.scene
    props=list(config.entries(scene))
    assert state([item.output_object for item in props])==ref
    assert not scene.art_line_sync.realtime
print('PASS paused preview, manual refresh and save with full geometry')
a.unregister()
