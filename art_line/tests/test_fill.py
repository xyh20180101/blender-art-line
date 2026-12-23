"""Run with Blender 5.2 --background --factory-startup --python-exit-code 1 -P test_fill.py"""
import bpy
import os
import sys
import tempfile
import zipfile
import numpy as np
from pathlib import Path

if '--package' in sys.argv:
    sandbox = tempfile.TemporaryDirectory()
    with zipfile.ZipFile('art_line.zip') as archive:
        archive.extractall(Path(sandbox.name) / 'art_line')
    sys.path.insert(0, sandbox.name)
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import art_line as a
a.register()
s = bpy.context.scene
s.render.resolution_x, s.render.resolution_y, s.render.resolution_percentage = 960, 540, 100
s.view_settings.view_transform = 'Standard'
camera = s.camera
camera.location, camera.rotation_euler = (0,0,10), (0,0,0)
camera.data.type, camera.data.ortho_scale = 'ORTHO', 12
cube = bpy.data.objects['Cube']
cube.location = (2.2,0,0)
cube.scale = (1.65,1.5,.6)
cube.data.materials.clear()


def color(obj, value):
    mat = bpy.data.materials.new('Solid')
    mat.diffuse_color = (*value,1)
    if mat.node_tree:
        next(n for n in mat.node_tree.nodes if n.type=='BSDF_PRINCIPLED').inputs['Base Color'].default_value = (*value,1)
    obj.data.materials.append(mat)


def mesh(name, points, faces, offset, value):
    data = bpy.data.meshes.new(name)
    data.from_pydata([(x,y,0) for x,y in points], [], faces)
    obj = bpy.data.objects.new(name, data)
    s.collection.objects.link(obj)
    obj.location = offset
    color(obj, value)
    return obj


color(cube, (.12,.4,.58))
coral = (.94,.28,.19)
mint = (.2,.69,.49)
ring = mesh('Ring', [(r*x,r*y) for r in (1.4,.65)
                     for x,y in [(-1,-1),(1,-1),(1,1),(-1,1)]],
            [(i,(i+1)%4,(i+1)%4+4,i+4) for i in range(4)], (-3.55,0,0), mint)
front = mesh('Front', [(-1.3,-1),(.4,-1),(.4,.1),(1.3,.1),(1.3,1),(-1.3,1)],
             [list(range(6))], (.8,.08,2), coral)
obj = bpy.data.objects.new('Source', bpy.data.grease_pencils.new('Source'))
s.collection.objects.link(obj)
m = obj.modifiers.new('Line Art','LINEART')
mat = a.drawing_writer.ensure_stroke_material()
m.target_layer = a.drawing_writer.ensure_layer(obj.data,'Lines').name
a.drawing_writer.assign_material(obj,mat)
m.target_material, m.source_type = mat, 'SCENE'
m.use_crease = False
p = s.art_line
p.source_object, p.fill_enabled = obj, True
p.settings.style_jitter_amount = .046
p.settings.style_jitter_wavelength = .48
p.settings.line_width = .022
p.line_color = (.033,.022,.045,1)
bpy.context.view_layer.update()
assert bpy.ops.art_line.generate() == {'FINISHED'}
out = p.output_object
print('first', a.sync.STATUS.__dict__)
g = a.sync.get_session(p).graph
print('regions', [(label, list(map(len,loops))) for label,loops in g.regions])
print('arcs', len(g.arcs),sum(e.ink for e in g.arcs),sum(e.border and not e.ink for e in g.arcs))
assert len(g.regions) == 3
assert sorted(len(ls) for _,ls in g.regions) == [1,1,2]
r = a.fill.draw(g,s,p.settings)
assert len(r.loops)==4
assert len(set(i for i,_,_ in r.loops)) == 3
assert all(e.ink for e in g.arcs if e.border)
# Every boundary sample must also occur in a stroke including the concave notch.
ink = set(map(tuple,r.lines.positions.reshape(-1,3).round(5)))
for _,_,loop in r.loops:
    assert set(map(tuple,loop.round(5))).issubset(ink)
common = set()
for i,(_,_,loop) in enumerate(r.loops):
    for _,_,other in r.loops[i+1:]:
        common.update(set(map(tuple,loop)) & set(map(tuple,other)))
assert len(common)>20
p.settings.style_break_chance = .35
broken = a.fill.draw(g,s,p.settings)
assert len(broken.lines.positions) < len(r.lines.positions)
for (_,_,x),(_,_,y) in zip(r.loops,broken.loops):
    assert np.array_equal(x,y)
p.settings.style_break_chance = 0
assert out.data.layers.keys() == ['Fill','Lines']
front.keyframe_insert(data_path="location",frame=1)
front.location.x = 1.6
front.keyframe_insert(data_path="location",frame=2)
s.frame_set(1)
t = a.bake.bake(s,1,2)
assert s.frame_current == 1
gp = next(o.data for o in t.objects if o.type == 'GREASEPENCIL')
assert all(len(l.frames)==2 for l in gp.layers)
assert len(gp.layers['Fill'].frames[1].drawing.strokes)==4
assert len(t.objects)==2 and t.render.film_transparent
print('bake ok')
assert len(gp.layers['Lines'].frames[0].drawing.strokes) > 0
assert len(gp.layers['Lines'].frames[1].drawing.strokes) > 0
if '--render' in sys.argv:
    t.render.filepath = os.path.abspath('shared-boundaries.png')
    bpy.ops.render.render(scene=t.name,write_still=True)
    im = bpy.data.images.load(t.render.filepath)
    data = np.array(im.pixels[:]).reshape(540,960,4)
    assert data[232:300,536:655,3].min()>.98
    assert data[270,196,3] == 0 and data[270,105,3] > .99
    assert data[270,550,0] > data[270,550,2] and data[270,700,0] < data[270,700,2]
    print('render pixels ok')
# Camera crop and source restriction
camera.data.shift_x = .48
bpy.context.view_layer.update()
def refresh():
    bpy.context.view_layer.update()
    assert a.sync._try_sync(force=True, props=p), a.sync.STATUS.message
    return a.sync.get_session(p).graph
g = refresh()
assert all(label[0] != list(a.visibility.sources(s,obj)[1]).index(ring) for label,_ in g.regions)
assert any(e.frame is None for e in g.arcs)
camera.data.shift_x = 0
m.source_type, m.source_object = 'OBJECT', cube
g = refresh()
assert len(g.regions)==1
assert all(e.border or e.ink for e in g.arcs)
m.source_type = 'SCENE'
camera.data.type = 'PERSP'
camera.location = (1.2,-3,13)
camera.rotation_euler = ((-camera.location).to_track_quat('-Z','Y')).to_euler()
p.shade_enabled = True
g = refresh()
assert len(g.regions)>=3
print('perspective',a.sync.STATUS.__dict__)
p.fill_enabled = False
refresh()
assert 'Fill' not in out.data.layers
p.fill_enabled = True
refresh()
assert out.data.layers.keys()==['Fill','Lines']
print('PASS shared edges, hole, occlusion, break, bake, camera clipping, source selection, perspective and toggling')




# Move completely outside the gate then back. The previous drawing must disappear.
camera.data.shift_x = 3
g = refresh()
assert not g.regions and not g.arcs
assert all(not l.frames[0].drawing.strokes for l in out.data.layers)
camera.data.shift_x = 0
refresh()
bpy.context.view_layer.update()
for i in range(3):
    a.sync._try_sync()
    bpy.context.view_layer.update()
print('cache', a.sync.STATUS.sync_count)
assert not a.sync._try_sync()
assert bpy.ops.art_line.remove() == {'FINISHED'}
assert p.output_object is None
p.source_object, p.fill_enabled = obj, True
assert bpy.ops.art_line.generate() == {'FINISHED'}
print('PASS empty frame, cache, recreate')

# A complex curved silhouette with self-occlusion and camera clipping.
for ob in (ring, front, cube):
    bpy.data.objects.remove(ob, do_unlink=True)
bpy.ops.mesh.primitive_monkey_add()
head = bpy.context.object
color(head, (.91,.51,.3))
camera.location = (0,-5.4,1)
camera.rotation_euler = (-camera.location).to_track_quat('-Z','Y').to_euler()
p.shade_enabled = False
p.settings.style_jitter_amount = .014
p.settings.line_width = .009
p.settings.style_resample_spacing = .022
for i in range(8):
    head.rotation_euler.z = i*.24
    graph = refresh()
    assert len(graph.regions) == 1
    assert all(e.ink or e.frame is None for e in graph.arcs if e.border)
    assert np.isfinite(graph.points).all()
print('PASS eight rotated views')
a.unregister()

if '--example' in sys.argv:
    bpy.context.window.scene = t
    bpy.data.scenes.remove(s)
    t.render.filepath = '//render/'
    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            area.spaces.active.region_3d.view_perspective = 'CAMERA'
            area.spaces.active.shading.color_type = 'MATERIAL'
            area.spaces.active.overlay.show_overlays = False
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath('ArtLine-2D.blend'),compress=True)
