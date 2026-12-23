"""Regression coverage for multiple bindings, pausing, baking, and light bands."""
import bpy
import numpy as np
import sys
import tempfile
import zipfile
from pathlib import Path

if '--package' in sys.argv:
    sandbox = tempfile.TemporaryDirectory()
    with zipfile.ZipFile('art_line.zip') as archive:
        archive.extractall(Path(sandbox.name) / 'art_line')
    sys.path.insert(0, sandbox.name)
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import art_line as a
from art_line import sync, config, preview, palette
a.register()
C = bpy.context
scene = C.scene
cube = scene.objects['Cube']
cam = scene.camera


def make_source(name):
    obj = bpy.data.objects.new(name,bpy.data.grease_pencils.new(name))
    scene.collection.objects.link(obj)
    mod = obj.modifiers.new('Line Art','LINEART')
    mat = a.drawing_writer.ensure_stroke_material('Original')
    mod.target_layer = a.drawing_writer.ensure_layer(obj.data,'Lines').name
    a.drawing_writer.assign_material(obj,mat)
    mod.target_material,mod.source_type,mod.source_object = mat,'OBJECT',cube
    C.view_layer.update()
    return obj


def generate(src,fill=True):
    assert bpy.ops.art_line.generate(source_name=src.name,with_fill=fill) == {'FINISHED'}
    p = config.scene_props()
    assert p and p.output_object.select_get() and p.source_object == src
    assert src.hide_get() and p.fill_enabled == fill
    return p


def click(obj=None):
    assert bpy.ops.art_line.select(name=obj.name if obj else '') == {'FINISHED'}
    p = config.scene_props()
    assert (p.output_object if p else None) == obj


def tick():
    C.view_layer.update()
    sync._deferred_sync_timer()
    C.view_layer.update()


def points(obj):
    drawing = obj.data.layers['Lines'].frames[0].drawing
    return np.array([tuple(p.position) for s in drawing.strokes for p in s.points])


def colors(p):
    return {tuple(round(v,3) for v in key[1]) for key,_ in sync.get_session(p).graph.regions}


def refresh(p):
    C.view_layer.update()
    assert sync._try_sync(props=p,force=True), sync.get_status(p).message


src1,src2 = make_source('First'),make_source('Second')
first = generate(src1)
o1 = first.output_object
original = points(o1)
assert len(original)
second = generate(src2,False)
o2 = second.output_object
o2.name = "Ink two"
assert o1 != o2 and o1.data != o2.data and len(list(config.entries(scene))) == 2
assert len(points(o2)) > 0
assert o1.data.materials[0] != o2.data.materials[0]
first.line_color = (.8,.1,.1,1.)
second.line_color = (.1,.4,.8,1.)
tick()
for p in first,second:
    assert np.allclose(p.output_object.data.materials[0].grease_pencil.color,p.line_color)
click()
click(o2)
second.source_object = src1
tick()
assert src1.hide_get() and not src2.hide_get()
second.source_object = src2
tick()
assert src2.hide_get()
click(o1)
print('PASS independent data, materials, selection, rename, rebind, shared source')

scene.art_line_sync.realtime = False
tick()
assert src1.hide_viewport and src2.hide_viewport
last = [(sync.get_status(p).sync_time_ms,sync.get_status(p).sync_count) for p in (first,second)]
frozen = [points(o1),points(o2)]
for i in range(5):
    cam.location.x += .12
    cube.location.x += .05
    scene.frame_set(i+2)
    tick()
    assert not any(sync._needs_sync(p) for p in (first,second))
assert last == [(sync.get_status(p).sync_time_ms,sync.get_status(p).sync_count) for p in (first,second)]
for obj,old in zip((o1,o2),frozen):
    assert np.array_equal(points(obj),old)
a.bake.bake(scene,scene.frame_current,scene.frame_current,first)
new = points(o1)
assert len(new) and not np.array_equal(new,frozen[0]) and not scene.art_line_sync.realtime
assert np.array_equal(points(o2),frozen[1])
baked = next(s for s in bpy.data.scenes if s.get("art_line_bake"))
film = a.visibility.Camera(baked,baked.camera)
baked_obj = next(o for o in baked.objects if o.type=='GREASEPENCIL')
assert np.allclose(film.project(points(baked_obj))[0],
                   sync.get_session(first).graph.camera.project(new)[0],atol=.002)
click()
assert bpy.ops.art_line.refresh() == {'FINISHED'} and not scene.art_line_sync.realtime
assert not np.array_equal(points(o2),frozen[1])
assert src1.hide_viewport and src2.hide_viewport
assert config.scene_props() is None
click(o1)
scene.art_line_sync.realtime = True
tick()
assert not np.array_equal(points(o2),frozen[1])
assert not src2.hide_viewport and not src1.hide_viewport
o2_before = points(o2)
cube.location.x += .2
tick()
assert not np.array_equal(points(o2),o2_before)
assert not np.array_equal(new,points(o1))
print('PASS scene pause, shared movement, refresh and current frame bake')

first.fill_color_source = 'FIXED'
first.fill_default_color = (.75,.65,.4,1.)
first.shade_enabled = True
first.light_mix = .45
first.shade_mix = .8
lamp = scene.objects['Light']
lamp.hide_render = True
tick()
assert colors(first) == {(.75,.65,.4,1.)}, colors(first)
lamp.hide_render = False
lamp.data.type = 'SUN'
lamp.rotation_euler = (0,0,0)
lamp.data.energy = 1
lamp.data.color = (1.,.05,.05)
tick()
red = colors(first)
assert len(red)==2,red
lamp.data.color = (.05,.05,1.)
tick()
blue = colors(first)
assert len(blue)==2 and blue.isdisjoint(red), (blue,red)
lamp.data.energy = .1
tick()
assert len(colors(first))==1
lamp.data.energy = 1.
lamp.rotation_euler.x = 3.14159265
tick()
assert len(colors(first))==1
lamp.rotation_euler.x = 0
extra = []
for kind in ('POINT','SPOT','AREA'):
    data = bpy.data.lights.new(kind,kind)
    obj = bpy.data.objects.new(kind,data)
    scene.collection.objects.link(obj)
    obj.location = (cube.location.x,0,4)
    data.energy = 500
    data.color = (.1,1.,.1)
    extra.append(obj)
tick()
assert len(palette.lights()) == 4
assert colors(first) != blue
print('PASS scene lights, color, intensity, rotation, multi-light blend, no-light fallback')

click(o2)
second.source_object = None
tick()
assert len(list(config.entries(scene)))==1 and not src2.hide_get() and src1.hide_get()
assert config.scene_props() is None
third = generate(src1)
assert bpy.ops.art_line.remove()=={'FINISHED'}
assert src1.hide_get() and len(list(config.entries(scene))) == 1
click(o1)
assert bpy.ops.art_line.remove()=={'FINISHED'}
assert not src1.hide_get() and not list(config.entries(scene))
assert not sync._sessions
print('PASS clear, delete and last-user restoration')

src2.hide_set(True)
p = generate(src2,False)
assert bpy.ops.art_line.remove()=={'FINISHED'}
assert src2.hide_get()
src2.hide_set(False)
cam.data.type = 'PANO'
try:
    bpy.ops.art_line.generate(source_name=src1.name,with_fill=True)
except RuntimeError as error:
    assert "透视" in str(error), error
assert not list(config.entries(scene)) and not sync._sessions
assert not any(o.get(config.OUTPUT_MARKER) for o in scene.objects)
assert not src1.hide_get()
cam.data.type = 'PERSP'
print('PASS failed creation rollback and prehidden sources')

from types import SimpleNamespace
raw = SimpleNamespace(positions=np.array([-.5,-1.,1.,.5,-1.,1.],np.float32),
                      sizes=np.array([2]),cyclic=np.array([False]))
cache = a.edge_split.SplitGeometry()
a.edge_split.split_strokes(raw,cache,np.eye(4),[cube])
assert cache.unmatched == 1 and np.array_equal(cache.samples,raw.positions)
a.edge_split.split_strokes(raw,cache,np.eye(4),[cube])
assert not cache.rebuilt
print('PASS unmatched segment fallback and cache')

# Verify a clean event loop, then save and restore both paused outputs.
one = generate(src1)
two = generate(src2,False)
one.settings.style_seed = 14
two.settings.style_seed = 39
scene.art_line_sync.realtime = False
for _ in range(4):
    tick()
times = [sync.get_status(p).sync_time_ms for p in (one,two)]
for _ in range(6):
    tick()
assert times == [sync.get_status(p).sync_time_ms for p in (one,two)]
old = points(two.output_object)
with tempfile.TemporaryDirectory() as root:
    path = str(Path(root)/'bindings.blend')
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=path,compress=True)
    bpy.ops.wm.open_mainfile(filepath=path)
    scene = bpy.context.scene
    tick()
    one,two = list(config.entries(scene))
    assert one.source_object.hide_get() and two.source_object.hide_get()
    assert one.settings.style_seed == 14 and two.settings.style_seed == 39
    assert not scene.art_line_sync.realtime and np.array_equal(points(two.output_object),old)
    assert sync.get_status(two).sync_count == 0
    assert sync.get_status(one).sync_count == 0
    disconnected = one.output_object
    bpy.data.objects.remove(one.source_object,do_unlink=True)
    tick()
    assert one.output_object == disconnected and not one.source_object
    one.source_object = two.source_object
    tick()
    assert sync.get_status(one).status=='OK'
    bpy.data.objects.remove(two.output_object,do_unlink=True)
    preview.poll()
    assert len(list(config.entries(scene)))==1 and one.source_object.hide_get()
    src = one.source_object
    bpy.data.objects.remove(disconnected,do_unlink=True)
    preview.poll()
    assert not sync._sessions and not src.hide_get()
print('PASS idle, save/reload, source loss and outliner deletion')

# Two independent Line Art sources and a shared sun. Bake paused frames together.
cube = bpy.data.objects['Cube']
cam = scene.camera
for obj in list(scene.objects):
    if obj.type in {'LIGHT','GREASEPENCIL'}:
        bpy.data.objects.remove(obj,do_unlink=True)
scene.frame_set(1)
scene.render.resolution_x,scene.render.resolution_y = 880,450
scene.render.resolution_percentage = 100
scene.view_settings.view_transform = 'Standard'
cam.data.type,cam.data.ortho_scale = 'ORTHO',7.7
cam.location = (0,-10,5.5)
cam.rotation_euler = (-cam.location).to_track_quat('-Z','Y').to_euler()
cube.location = (-1.78,0,0)
cube.rotation_euler.z = -.56
src = make_source('Box ink')
one = generate(src)
bpy.ops.mesh.primitive_cone_add(vertices=7,radius1=1.35,radius2=.72,depth=2.2,location=(1.77,0,0))
cube = bpy.context.object
src_b = make_source('Pot ink')
two = generate(src_b)
for p,base,ink in ((one,(.96,.59,.25,1),(.07,.034,.055,1)),
                   (two,(.36,.85,.73,1),(.01,.067,.095,1))):
    p.fill_color_source='FIXED'
    p.fill_default_color=base
    p.line_color=ink
    p.settings.style_jitter_amount=.045
    p.settings.style_jitter_wavelength=.53
    p.settings.style_resample_spacing=.035
    p.settings.line_width=.013
    p.shade_enabled=True
    p.shade_factor=.51
    p.shade_mix=.49
    p.light_mix=.065
    p.shade_threshold=.35
scene.art_line_sync.realtime=False

sun = bpy.data.objects.new('Sun',bpy.data.lights.new('Sun','SUN'))
scene.collection.objects.link(sun)
sun.data.energy=1.1
sun.data.color=(.46,.48,1.)
sun.rotation_euler=(.25,-.68,0.)
tick()
assert src.hide_viewport and src_b.hide_viewport
result = a.bake.bake(scene,1,2,two,include_others=True)
objects = [o for o in result.objects if o.type == 'GREASEPENCIL']
assert len(objects) == 2 and src.hide_viewport and src_b.hide_viewport
for obj in objects:
    assert len(obj.data.layers['Lines'].frames)==2
    assert all(len(f.drawing.strokes)>0 for f in obj.data.layers['Lines'].frames)
    assert all(len(f.drawing.strokes)>=2 for f in obj.data.layers['Fill'].frames)
assert len(colors(one))>=2 and len(colors(two))>=2
print("PASS combined paused bake of two visible outputs")
if '--render' in sys.argv:
    result.render.film_transparent = False
    result.world = bpy.data.worlds.new('Paper')
    result.world.color = (.88,.85,.78)
    result.render.filepath = str(Path("multi-light.png").resolve())
    bpy.ops.render.render(scene=result.name,write_still=True)
    im = bpy.data.images.load(result.render.filepath)
    pixels = np.array(im.pixels[:]).reshape(450,880,4)
    assert np.ptp(pixels[200,115:330,:3])>.18
    assert np.ptp(pixels[200,550:754,:3])>.18
a.unregister()
