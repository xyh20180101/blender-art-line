"""Hidden output suspension and 1.6.0 shadow behavior."""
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
p.light_mode='THRESHOLD'
lamp.data.energy=.3
p.shade_threshold=.5
p.shade_factor=.5
p.shade_mix=.0
p.shadow_mix=0.
p.shadow_enabled=True
p.shadow_factor=.4
p.settings.style_jitter=False
g=sync_now(p)
assert len(g.regions)==1
q=generate(cube,'box')
q.fill_color_source='FIXED'
q.fill_default_color=(.75,.5,.3,1)
q.settings.style_jitter=False
g=sync_now(p)
sync_now(q)
assert len(g.regions)==1


def colors():
    return {tuple(label[1]) for label,_ in sync_now(p).regions}

dark=(.4,.35,.3,1.)
assert colors()=={dark}
p.shadow_mix=1.
assert colors()=={dark}
p.shadow_factor=0.
assert colors()=={dark}
p.shadow_factor=.4
lamp.data.energy=4.
assert (.32,.14,.06,1.) in colors()
lamp.data.energy=.3
assert colors()=={dark}
print("PASS 1.6.0 preserves dark fill and casts shadows on lit areas")
if '--render' in sys.argv:
    scene.render.filepath=str(Path('shadow-dark-1.6.2.png').resolve())
    bpy.ops.render.render(write_still=True)
    image=bpy.data.images.load(scene.render.filepath)
    pix=np.array(image.pixels[:]).reshape(360,640,4)
    assert np.allclose(pix[180,250,:3],pix[180,121,:3],atol=.01)
    assert pix[180,250,3]>.99

def counters(p):
    state=sync.get_status(p)
    return state.sync_count,state.style_count,state.sync_time_ms

def move():
    scene.frame_set(scene.frame_current+1)
    cam.location.x+=.03
    cube.location.x+=.02
    ctx.view_layer.update()
    preview.poll()
    tick()

obj=q.output_object
source=q.source_object
op=bpy.ops.art_line.manage_output
assert op(action='TOGGLE',uid=obj.session_uid)=={'FINISHED'}
assert obj.hide_get() and source.hide_viewport and not p.source_object.hide_viewport
hidden=counters(q)
visible=counters(p)
q.settings.screen_width=7
for i in range(4):
    move()
    assert not sync._needs_sync(q)
assert counters(q)==hidden and counters(p)!=visible
assert not obj.hide_render
obj.hide_set(False)
preview.poll()
tick()
assert not source.hide_viewport and counters(q)[0]>hidden[0]
assert sync.get_session(q).frame[0]==scene.frame_current
obj.hide_viewport=True
ctx.view_layer.update()
preview.poll()
hidden=counters(q)
move()
assert source.hide_viewport and counters(q)==hidden
obj.hide_viewport=False
ctx.view_layer.update()
preview.poll()
tick()
assert not source.hide_viewport and counters(q)[0]>hidden[0]
print("PASS single output hidden, Outliner eye and monitor, catch-up on show")

# No source reads while everything is hidden, even on a mesh membership change.
p.source_object.modifiers[0].source_type='SCENE'
tick()
op(action='HIDE_ALL')
assert p.source_object.hide_viewport and source.hide_viewport
hidden=[counters(x) for x in (p,q)]
bpy.ops.mesh.primitive_cube_add(size=.1,location=(0.,0.,3.))
for i in range(4):
    move()
assert [counters(x) for x in (p,q)]==hidden
op(action='SHOW_ALL')
tick()
assert all(sync.get_session(r).frame[0]==scene.frame_current for r in (p,q))
q.source_object=p.source_object
tick()
op(action='TOGGLE',uid=obj.session_uid)
assert not p.source_object.hide_viewport
scene.art_line_sync.realtime=False
tick()
assert p.source_object.hide_viewport
held=counters(p)
move()
op(action='SHOW_ALL')
tick()
assert p.source_object.hide_viewport
assert not scene.art_line_sync.realtime and counters(p)==held
scene.art_line_sync.realtime=True
tick()
assert not p.source_object.hide_viewport
print('PASS hide all, scene source, shared input and paused consumer')
a.unregister()
