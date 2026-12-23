"""Blender 5.2 regression tests for camera filtering, spatial brushes and light contours."""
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


other = cube.copy()
other.location.x = 9
scene.collection.objects.link(other)
p = generate(cube,"Test")
src = p.source_object
space.region_3d.view_perspective = 'CAMERA'
preview.update()
assert cube.hide_get() and other.visible_get() and space.show_object_viewport_mesh
mod = src.modifiers[0]
group = bpy.data.collections.new('Test collection')
scene.collection.children.link(group)
group.objects.link(other)
mod.source_type,mod.source_collection = 'COLLECTION',group
preview.update()
assert other.hide_get() and not cube.hide_get()
mod.use_invert_collection=True
preview.update()
assert not other.hide_get() and cube.hide_get()
mod.source_type='SCENE'
group.lineart_usage='OCCLUSION_ONLY'
preview.update()
assert not other.hide_get() and cube.hide_get()
group.lineart_usage='EXCLUDE'
preview.update()
assert not other.hide_get() and cube.hide_get()
group.lineart_usage='INCLUDE'
mod.source_type='OBJECT'
mod.use_invert_collection=False
assert sync_now(p).regions and count(p,'Lines')
assert cube.hide_get()
p.settings.ink_enabled=False
tick()
assert not count(p,'Lines') and count(p,'Fill')
p.settings.ink_enabled=True
tick()
assert count(p,'Lines')
before=sync.get_status(p).sync_time_ms
for _ in range(3):
    tick()
assert sync.get_status(p).sync_time_ms==before
fake=SimpleNamespace(screen=SimpleNamespace(is_animation_playing=False),
                     window=SimpleNamespace(modal_operators=[SimpleNamespace(bl_idname="VIEW3D_OT_rotate")]))
assert sync._dragging(fake)
fake.screen.is_animation_playing=True
assert not sync._dragging(fake)
assert bpy.ops.art_line.remove()=={'FINISHED'}
assert not src.hide_render and not src.hide_get() and not cube.hide_get()
bpy.data.objects.remove(src,do_unlink=True)
bpy.data.objects.remove(other,do_unlink=True)
print('PASS object, collection, inverted collection, ink, clean preview and drag detection')

space.region_3d.view_perspective='PERSP'
p=generate(cube,'Stroke test')
s=p.settings
s.style_resample_spacing=.02
s.style_break_chance=.38
s.style_break_gap=.045
s.style_width_variation=.85
s.style_smooth=3
s.style_prevent_crossing=False
def world_lines(loc):
    cam.location=loc
    cam.rotation_euler=(-cam.location).to_track_quat('-Z','Y').to_euler()
    graph=sync_now(p)
    ref=[]
    _,strokes,_=a.fill._shape(graph,scene,s,reference_out=ref)
    result=a.style.finish_lines(np.vstack(strokes).ravel(), np.array(list(map(len,strokes))),s,coords=ref[0])
    items={}
    for part in a.style.point_slices(result.counts):
        xyz=result.positions.reshape(-1,3)[part]
        data=np.column_stack((xyz,result.radii[part]))
        if tuple(xyz[0].round(3)) > tuple(xyz[-1].round(3)):
            data=data[::-1]
        items[tuple(data[0,:3])]=data
    return items

for mode in ('WORLD','OBJECT'):
    s.style_jitter_space=mode
    ref=world_lines((7,-7,5))
    other=world_lines((5,-8,6))
    assert len(ref)>9 and len(ref)==len(other),(len(ref),len(other))
    for k in ref:
        nearest=min(other,key=lambda pt:np.linalg.norm(np.array(k)-pt))
        assert np.allclose(ref[k],other.pop(nearest),rtol=0,atol=1.e-5),k
print('PASS 3D gaps, smoothing and radii under camera orbit')
src=p.source_object
assert bpy.ops.art_line.remove()=={'FINISHED'}
bpy.data.objects.remove(src,do_unlink=True)
bpy.data.objects.remove(cube,do_unlink=True)
scene.render.resolution_x,scene.render.resolution_y=1200,440
scene.render.resolution_percentage=100
scene.view_settings.view_transform='Standard'
cam.location=(0,-8,0)
cam.rotation_euler=(-cam.location).to_track_quat('-Z','Y').to_euler()
cam.data.type,cam.data.ortho_scale='ORTHO',7.45
sun=scene.objects['Light']
sun.data.type='SUN'
sun.data.energy=1.
from mathutils import Vector
sun.rotation_euler=Vector((-.86,-.45,.62)).to_track_quat('Z','Y').to_euler()
items=[]
for x,normal,mode,name in ((-2.45,'FLAT','THRESHOLD','01 Flat'),
                           (0,'MESH','THRESHOLD','02 Smooth'),
                           (2.45,'SMOOTH','COVERAGE','03 Coverage')):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=24,ring_count=12,location=(x,0,0))
    mesh=ctx.object
    for f in mesh.data.polygons:
        f.use_smooth = normal!='SMOOTH'
    p=generate(mesh,name+' source')
    p.output_object.name=name
    items.append(p)
    assert p.light_gain == p.light_mix == p.shade_mix == 1
    assert p.shade_threshold == p.shade_factor == .5
    assert not hasattr(p,'shade_hue_shift')
    p.fill_color_source='FIXED'
    p.fill_default_color=(.96,.58,.25,1.)
    p.shade_enabled=True
    p.light_mode=mode
    p.shade_normals=normal
    p.settings.style_jitter=False
    p.settings.ink_enabled=False
    p.bake_together=True
    graph=sync_now(p)
    assert len(graph.regions)==2 and not count(p,'Lines')
    assert count(p,'Fill')==2
    print(name,len(graph.arcs),'edges',len(graph.regions),'regions')
assert len(sync.get_session(items[1]).graph.arcs)>len(sync.get_session(items[0]).graph.arcs)

def illuminated(p,power):
    sun.data.energy=power
    graph=sync_now(p)
    return graph.points.copy(), max(key[1][0] for key,_ in graph.regions)
assert scene.art_line_sync.refresh_mode=='RELEASE'
original_drag=sync._dragging
try:
    sync._dragging=lambda context: True
    for item in items:
        sync.get_session(item).pending=True
    sync._deferred_sync_timer()
    assert all(sync.get_session(q).pending for q in items)
    scene.art_line_sync.refresh_mode='FRAME'
    sync._deferred_sync_timer()
    assert not any(sync.get_session(q).pending for q in items)
    scene.art_line_sync.refresh_mode='RELEASE'
    for item in items:
        sync.get_session(item).pending=True
    sync._dragging=lambda context: False
    sync._deferred_sync_timer()
    assert not any(sync.get_session(q).pending for q in items)
finally:
    sync._dragging=original_drag
    scene.art_line_sync.refresh_mode='RELEASE'
print("PASS both refresh modes during drag and release")
before,low=illuminated(items[2],.2)
after,high=illuminated(items[2],3)
assert np.allclose(before,after) and high>low
print('PASS interpolated normals and power-independent coverage')
sun.data.energy=1.
for p in items:
    sync_now(p)
if '--example' in sys.argv:
    scene.name='Art Line 1.2'
    scene.render.filepath='//render/'
    space.region_3d.view_perspective='CAMERA'
    space.overlay.show_overlays=False
    space.shading.type='SOLID'
    space.shading.color_type='MATERIAL'
    space.shading.light='FLAT'
    space.show_region_ui=True
    bpy.ops.art_line.select(name='')
    preview.update()
    bpy.context.preferences.filepaths.save_version=0
    bpy.ops.wm.save_as_mainfile(filepath=str(Path('ArtLine-1.2-demo.blend').resolve()),
                                compress=True,relative_remap=False)
if '--render' in sys.argv:
    target=a.bake.bake(scene,1,1,items[0],include_others=True)
    assert len(target.objects)==4
    target.render.film_transparent=False
    target.render.filepath=str(Path('lighting-1.2.png').resolve())
    bpy.ops.render.render(scene=target.name,write_still=True)
    im=bpy.data.images.load(target.render.filepath)
    pix=np.array(im.pixels[:]).reshape(440,1200,4)
    # COVERAGE scales the lit color by exposure. Verify both actual
    # rendered RGB levels against the material colors in Standard/sRGB.
    for p,x in zip(items,(205,600,995)):
        rgb = np.array(sorted(key[1][:3] for key,_ in sync.get_session(p).graph.regions))
        expected = np.where(rgb <= .0031308, 12.92*rgb, 1.055*rgb**(1/2.4)-.055)
        band = pix[220,x-135:x+135,:3]
        assert np.ptp(expected[:,0]) > .1
        assert np.allclose([band.min(0),band.max(0)],expected,atol=.013), (band.min(0),band.max(0),expected)
    print('PASS rendered lighting comparison')
a.unregister()
