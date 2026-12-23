"""Blender 5.2 overlapping GP planes and native F12 regression."""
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
ctx.view_layer.use_pass_z=False
if hasattr(scene,'eevee'): scene.eevee.taa_render_samples=2
cube.location=(-.03,0,2)
cube.scale=(.6,)*3
bpy.ops.mesh.primitive_uv_sphere_add(radius=1.35,location=(1.4,.6,-2))
ball=ctx.object
ctx.view_layer.update()
def paint(mesh,color):
    p=generate(mesh,mesh.name+' source')
    p.fill_color_source='FIXED'
    p.fill_default_color=color
    p.settings.style_jitter=True
    p.settings.style_jitter_amount=.055
    p.settings.width_mode="WORLD"  # Preserve the original 1.3 render fixture.
    p.settings.line_width=.014
    sync_now(p)
    return p
def render(stem):
    scene.render.filepath=str(Path(stem+'.png').resolve())
    bpy.ops.render.render(write_still=True)
    im=bpy.data.images.load(scene.render.filepath)
    pix=np.array(im.pixels[:]).reshape(360,640,4)
    return pix

p=paint(cube,(.8,.3,.1,1))
q=paint(ball,(.2,.5,.95,1))
tick()
for r in p,q:
    g=sync_now(r)
    assert len(g.regions)==1
    # Only the upper frame edge is allowed to truncate the sphere.
    assert all(arc.ink or arc.frame is None for arc in g.arcs if arc.border)
ctx.view_layer.update()
assert p.output_object.matrix_world.translation.z>q.output_object.matrix_world.translation.z
assert not ctx.view_layer.use_pass_z
def check(pix):
    # An uninterrupted dark stroke must separate orange and blue.
    band=pix[185:240,404:456]
    assert band[:,:,3].min()>.98
    assert (band[:,:,:3].max(axis=2).min(axis=1)<.3).all()
def feather(pix):
    alpha=pix[:,:,3]
    return ((alpha>.02)&(alpha<.98)).sum()
cam.data.dof.use_dof=True
cam.data.dof.focus_distance=5.
cam.data.dof.aperture_fstop=.1
ctx.view_layer.update()
assert a.dof.sample(scene,q).radius>15 and a.dof.sample(scene,p).radius<.01
preview.before_render(scene)
assert len(q.output_object.shader_effects)==1 and not p.output_object.shader_effects
assert ctx.view_layer.use_pass_z
preview.after_render()
assert not q.output_object.shader_effects and not ctx.view_layer.use_pass_z
if '--render' in sys.argv:
    cam.data.dof.use_dof=False
    clear=render('overlap-fixed')
    check(clear)
    cam.data.dof.use_dof=True
    focus=render('overlap-focus')
    check(focus)
    assert feather(focus[:,470:])>3*feather(clear[:,470:])
    assert not q.output_object.shader_effects and not ctx.view_layer.use_pass_z
    cam.data.dof.focus_object=ball
    near=render('overlap-near')
    assert feather(near[:,:300])>3*feather(clear[:,:300])
    assert near[185:240,404:456,3].min()>.98
    cam.data.dof.use_dof=False
    target=a.bake.bake(scene,1,1,p,True)
    ctx.window.scene=target
    scene=target
    check(render('overlap-baked'))
print('PASS shared silhouette coverage, source camera blur, render cleanup')
a.unregister()
