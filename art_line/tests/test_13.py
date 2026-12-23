"""Blender 5.2 regression tests for light regions and animated depth of field."""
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


def count(p,layer):
    return len(p.output_object.data.layers[layer].frames[0].drawing.strokes)


from mathutils import Vector
import math
bpy.data.objects.remove(cube,do_unlink=True)
bpy.data.objects.remove(scene.objects['Light'],do_unlink=True)
cam.location=(0,0,7)
cam.rotation_euler=(0,0,0)
cam.data.lens=50
cam.data.dof.use_dof=True
cam.data.dof.aperture_fstop=.65
scene.view_settings.view_transform='Standard'
scene.render.resolution_x,scene.render.resolution_y=960,540
scene.render.resolution_percentage=100
scene.frame_start,scene.frame_end=1,2
for frame,depth in ((1,7.),(2,3.5)):
    cam.data.dof.focus_distance=depth
    cam.data.dof.keyframe_insert("focus_distance",frame=frame)
scene.frame_set(1)
lamps=[]
for i,name in enumerate(('Red','Green','Blue')):
    lamp=bpy.data.objects.new(name,bpy.data.lights.new(name,'SUN'))
    scene.collection.objects.link(lamp)
    lamp.data.energy=3
    lamp.data.color=tuple(float(j==i) for j in range(3))
    angle=2*math.pi*i/3+math.pi*.5
    lamp.rotation_euler=Vector((math.cos(angle),math.sin(angle),.46)).to_track_quat('Z','Y').to_euler()
    lamps.append(lamp)
items=[]
for x,z,size,name in [(0,7,.175,'Center'),(-.221,3.5,.108,'Near'),(.221,12,.102,'Far')]:
    bpy.ops.mesh.primitive_uv_sphere_add(segments=32,ring_count=16,radius=z*size,location=(x*z,0,7-z))
    mesh=ctx.object
    mesh.name=name
    for poly in mesh.data.polygons:poly.use_smooth=True
    p=generate(mesh,name+' source')
    p.output_object.name=name+' ink'
    items.append(p)
    p.bake_together=True
    p.fill_color_source='FIXED'
    p.fill_default_color=(1,1,1,1)
    p.shade_enabled=True
    p.light_mode='COVERAGE'
    p.light_mix=1
    p.shade_factor=.3
    p.shade_mix=.3
    p.settings.style_jitter=False
    p.settings.line_width=.002*z
    p.dof_strength=2.
    graph=sync_now(p)
    def color_set(g):
        return {tuple(round(float(c),3) for c in label[1][:3]) for label,_ in g.regions}
    print(name,len(color_set(graph)),'light combinations')
    assert len(color_set(graph))==7
    if x:
        lamp=lamps[0 if x<0 else 2]
        assert bpy.ops.art_line.light(action='TOGGLE',lamp_name=lamp.name)=={'FINISHED'}
        lamp.name+=' Sun'
        tick()
        assert len(a.palette.lights(p))==2 and len(a.palette.lights(items[0]))==3
        assert len(color_set(sync.get_session(p).graph))<=4
assert bpy.ops.art_line.light(action='NONE')=={'FINISHED'}
tick()
assert not a.palette.lights(p) and color_set(sync.get_session(p).graph)=={(1.,1.,1.)}
assert bpy.ops.art_line.light(action='ALL')=={'FINISHED'}
assert bpy.ops.art_line.light(action='TOGGLE',lamp_name=lamps[2].name)=={'FINISHED'}
tick()
assert len(a.palette.lights(p))==2
print('PASS additive overlap and independent light switches')
scene.frame_set(1)
target=a.bake.bake(scene,1,2,items[0],include_others=True)
assert scene.frame_current==1
tree=target.compositing_node_group
blurs=[n for n in tree.nodes if n.bl_idname=='CompositorNodeBlur']
assert len(blurs)==3
print('layers',[(l.name,l.use) for l in target.view_layers])
ctx.window.scene=target
for frame in (1,2):
    target.frame_set(frame)
    assert blurs[frame-1].inputs['Size'].default_value[0]<.01
    print('blur',frame,[tuple(n.inputs['Size'].default_value) for n in blurs])
    if '--render' in sys.argv:
        target.render.filepath=str(Path(f'focus-{frame}.png').resolve())
        bpy.ops.render.render(scene=target.name,write_still=True)
        im=bpy.data.images.load(target.render.filepath)
        pix=np.array(im.pixels[:]).reshape(540,960,4)
        print('center pixel',pix[270,480])
        assert pix[270,480,3]>.9 and pix[270,160,3]>.9 and pix[270,790,3]>.9
        assert pix[5,5,3]<.01
target.frame_set(1)
ctx.window.scene=scene
if '--example' in sys.argv:
    scene.name='Art Line 1.3'
    space.region_3d.view_perspective='CAMERA'
    space.overlay.show_overlays=False
    space.shading.type='SOLID'
    space.shading.color_type='MATERIAL'
    space.shading.light='FLAT'
    space.show_region_ui=True
    bpy.ops.art_line.select(name=items[0].output_object.name)
    items[0].panel_tab='COLOR'
    scene.render.filepath=target.render.filepath='//render/'
    ctx.preferences.filepaths.save_version=0
    bpy.ops.wm.save_as_mainfile(filepath=str(Path('ArtLine-1.3-demo.blend').resolve()),compress=True,relative_remap=False)
a.unregister()
