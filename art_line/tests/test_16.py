"""Blender 5.2 hard shadows and synchronized output management."""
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

from art_line import management, presets
def colors():
    return {label[1] for label,_ in sync_now(p).regions}
assert (.32,.14,.06,1.) in colors()
p.shadow_mix=0
assert (.32,.28,.24,1.) in colors()
p.shadow_mix=1
lamp.data.use_shadow=False
assert len(colors())==1
lamp.data.use_shadow=True
cube.visible_shadow=False
assert len(colors())==1
cube.visible_shadow=True
light=lamp.copy()
light.data=lamp.data.copy()
scene.collection.objects.link(light)
light.data.color=(.25,.5,1)
light.rotation_euler=Vector((1.,.3,1.)).to_track_quat("Z","Y").to_euler()
assert len(colors())==4
p.excluded_lights.add().lamp=light
assert len(colors())==2
bpy.data.objects.remove(light,do_unlink=True)
p.excluded_lights.clear()
for kind in ['POINT','SPOT','AREA']:
    lamp.data.type=kind
    lamp.data.energy=300
    lamp.location=(3,0,4)
    if kind=='SPOT':
        lamp.data.spot_size=2.8
    assert (.32,.14,.06,1.) in colors()
lamp.data.type='SUN'
lamp.data.energy=4
sync_now(p)
print('PASS 4 light types, projection across separate outputs, tint and light overlap')
settings=presets.capture(p)
assert 'shade_hue_shift' not in settings['options']
assert not {'realtime','refresh_mode'}.intersection(settings['options'])
settings['options'].update(shade_hue_shift=.1,realtime=False,refresh_mode='FRAME')
p.shadow_enabled=False
presets.restore(p,settings)
assert p.shadow_enabled
assert scene.art_line_sync.realtime and scene.art_line_sync.refresh_mode=='RELEASE'
assert p.light_mix==p.shade_mix==1. and p.shade_factor==.5
if '--render' in sys.argv:
    scene.render.filepath=str(Path('shadow-check.png').resolve())
    ctx.view_layer.update()
    bpy.ops.render.render(write_still=True)
    im=bpy.data.images.load(scene.render.filepath)
    pix=np.array(im.pixels[:]).reshape(360,640,4)
    print('samples',pix[180,[121,250,402,531]],flush=True)
    assert pix[180,250,0] < pix[180,121,0]-.2
    assert pix[180,250,3]>.99

normal=bpy.data.scenes.new('ArtLine_2D')
cam.data.dof.use_dof=True
first=a.bake.bake(scene,1,2,p,True)
second=a.bake.bake(scene,1,2,p,True)
third=a.bake.bake(scene,1,2,p,True)
assert len(management.baked_scenes())==3
first.name='手动重命名'
bpy.data.scenes.remove(second)
preview.poll()
assert set(management.baked_scenes())=={first,third}
cmd=bpy.ops.art_line.baked_scene
scene.name='源改名'
assert cmd(action='OPEN',uid=first.session_uid)=={'FINISHED'} and ctx.scene==first
assert bpy.ops.art_line.return_source()=={'FINISHED'} and ctx.scene==scene
assert cmd(action='DELETE',uid=first.session_uid)=={'FINISHED'}
assert management.baked_scenes()==[third]
assert cmd(action='DELETE_ALL')=={'FINISHED'}
assert not management.baked_scenes() and normal.name in bpy.data.scenes
print('PASS bake rename, external deletion, return after rename, single and bulk delete')
op=bpy.ops.art_line.manage_output
one,two=p.output_object,q.output_object
src1,src2=p.source_object,q.source_object
bpy.ops.art_line.select(name='')
one.hide_set(True)
preview.poll()
assert management._hidden(one,ctx.view_layer) and not management._hidden(two,ctx.view_layer)
assert op(action='TOGGLE',uid=one.session_uid)=={'FINISHED'} and not one.hide_get()
assert op(action='HIDE_ALL')=={'FINISHED'} and one.hide_get() and two.hide_get()
assert not one.hide_render and not two.hide_render
assert op(action='SHOW_ALL')=={'FINISHED'} and not one.hide_get() and not two.hide_get()
bpy.data.objects.remove(two,do_unlink=True)
preview.poll()
assert len(list(config.entries(scene)))==1 and not src2.hide_get()
other=generate(cube,'Fresh')
assert op(action='DELETE',uid=one.session_uid)=={'FINISHED'}
assert len(list(config.entries(scene)))==1 and not src1.hide_get()
generate(floor,'More')
assert op(action='DELETE_ALL')=={'FINISHED'}
assert not list(config.entries(scene)) and cube.name in scene.objects and floor.name in scene.objects
print('PASS external visibility, individual and batch toggles, external and managed deletion')
# Ground and foreground belong to one drawing. A third object between
# them must cut a hole in the ground and be cut by the foreground.
cam.data.dof.use_dof=False
scene.art_line_sync.realtime=False
bpy.ops.mesh.primitive_cube_add(size=.4,location=(.85,0,4))
front=ctx.object
group=bpy.data.collections.new('Ground and foreground')
scene.collection.children.link(group)
for obj in (floor,front):
    group.objects.link(obj)
p=generate(floor,'Grouped')
mod=p.source_object.modifiers[0]
mod.source_type='COLLECTION'
mod.source_collection=group
q=generate(cube,'Middle')
assert not scene.art_line_sync.realtime
for item in p,q:
    item.settings.style_jitter=False
    item.shade_enabled=False
bpy.ops.art_line.select(name='')
assert bpy.ops.art_line.refresh()=={'FINISHED'}
assert not scene.art_line_sync.realtime
def holes(item):
    return sum(len(loops)-1 for _,loops in sync.get_session(item).graph.regions)
assert holes(p)==holes(q)==1, (holes(p),holes(q))
assert sync.get_session(p).depth < sync.get_session(q).depth
counts=[sync.get_status(item).sync_count for item in (p,q)]
q.output_object.hide_set(True)
preview.poll()
assert bpy.ops.art_line.refresh()=={'FINISHED'}
assert [sync.get_status(item).sync_count for item in (p,q)]==[counts[0]+1,counts[1]]
scene.art_line_sync.property_unset('realtime')
scene.art_line_sync.property_unset('refresh_mode')
p['realtime'],p['refresh_mode']=0,1
q['realtime'],q['refresh_mode']=1,0
sync.resume_from_scene()
assert not scene.art_line_sync.realtime and scene.art_line_sync.refresh_mode=='FRAME'
scene.art_line_sync.refresh_mode='RELEASE'
sync.resume_from_scene()
assert scene.art_line_sync.refresh_mode=='RELEASE'
print('PASS overlapping depth ranges, global pause during creation, hidden refresh exclusion')
a.unregister()
