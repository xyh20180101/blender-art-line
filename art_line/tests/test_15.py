"""Art Line 1.5 line continuity, diffuse color and range bake."""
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

from art_line import style, palette, bake
p=generate(cube,'Source')
s=p.settings
assert s.width_mode=='SCREEN'
assert palette.toon((0.,0.,1.,1.),1.,(1.,0.,0.),None,p,True,1.)==(0.,0.,0.,1.)
assert palette.toon((0.,0.,1.,1.),1.,(1.,0.,1.),None,p,True,1.)==(0.,0.,1.,1.)
print('PASS screen by default and diffuse response')
s.style_smooth=0
s.style_jitter=True
s.style_jitter_amount=.05
s.style_jitter_wavelength=.6
s.style_resample_spacing=.025
s.style_animate_jitter=False
s.style_width_variation=s.style_taper=0.
s.style_break_chance=0
s.style_jitter_space='WORLD'

def segments(n):
    x=np.linspace(0,2,n+1,dtype=np.float32)
    xyz=np.column_stack((x,np.zeros_like(x),np.zeros_like(x)))
    edges=np.stack((xyz[:-1],xyz[1:]),axis=1)
    frame=style.EdgeFrame(None)
    return style.apply_style(edges.ravel(),np.full(n,2,np.int32),s,[frame]*n)

single=segments(1).positions.reshape(-1,3)
split=segments(20)
joined=np.vstack([b[:-1] for b in style.stroke_blocks(split.positions,split.counts)]+[single[-1:]])
assert np.allclose(single,joined,atol=1e-5),(single.shape,joined.shape)
assert np.linalg.norm(single[40,1:])>1e-4
print('PASS same waveform across 20 short edges')
s.style_break_ends=True
s.style_end_probability=1.
s.style_break_gap=.09
s.style_jitter=False
trimmed=segments(20)
assert len(trimmed.counts)==1
assert np.allclose(trimmed.positions.reshape(-1,3)[[0,-1],0],[.09,1.91])
g=sync_now(p)
with_gap=a.fill.draw(g,scene,s)
s.style_break_ends=False
without=a.fill.draw(g,scene,s)
assert all(np.array_equal(u[2],v[2]) for u,v in zip(with_gap.loops,without.loops))
print('PASS trim pen ends without holes at smooth joins or changed fill')
scene.frame_start,scene.frame_end=1,4
scene.frame_set(3)
gen=bake.bake_steps(scene,1,4,p)
assert next(gen)==1
assert next(gen)==2
gen.close()
assert scene.frame_current==3 and not preview._evaluating and len(bpy.data.scenes)==1
assert bpy.ops.art_line.bake()=={'FINISHED'}
result=ctx.scene
assert result.get("art_line_bake") and result.frame_current==1
total=sync.get_status(p).sync_count
for i in range(1,5):
    result.frame_set(i)
    tick()
assert sync.get_status(p).sync_count==total
assert bpy.ops.art_line.return_source()=={'FINISHED'}
assert ctx.scene==scene and scene.frame_current==3
print('PASS cancellation, playback without source rebuild and scene return')
a.unregister()
