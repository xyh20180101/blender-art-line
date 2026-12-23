"""Verify both 3D spaces and the non-destructive clean view in Blender 5.2."""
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
from art_line import noise, preview
a.register()
scene = bpy.context.scene
cam = scene.camera
cube = bpy.data.objects['Cube']
source = bpy.data.objects.new('Source', bpy.data.grease_pencils.new('Source'))
scene.collection.objects.link(source)
mod = source.modifiers.new('Line Art','LINEART')
mat = a.drawing_writer.ensure_stroke_material('Original')
mod.target_layer = a.drawing_writer.ensure_layer(source.data,'Lines').name
a.drawing_writer.assign_material(source,mat)
mod.target_material, mod.source_type = mat, 'SCENE'
p = scene.art_line
p.source_object, p.fill_enabled = source, True
s = p.settings
s.style_jitter_amount, s.style_jitter_wavelength = .057, .57
s.style_resample_spacing = .022
s.line_width = .012
p.fill_color_source = 'FIXED'
p.fill_default_color = (.28,.66,.93,1)
scene.render.resolution_x, scene.render.resolution_y = 640,480
scene.render.resolution_percentage = 100
scene.view_settings.view_transform = 'Standard'
scene.render.film_transparent = True
bpy.context.view_layer.update()
assert bpy.ops.art_line.generate() == {'FINISHED'}
space = next(x.spaces.active for x in bpy.context.screen.areas if x.type=='VIEW_3D')
space.region_3d.view_perspective='CAMERA'
preview.update()
assert cube.hide_get() and space.show_object_viewport_mesh
assert source.hide_get()
assert not cube.hide_render and source.hide_render
preview.before_save()
assert space.show_object_viewport_mesh and not source.hide_get() and not cube.hide_get()
preview.after_save()
preview.update()
space.region_3d.view_perspective='PERSP'
preview.update()
assert source.hide_get() and space.show_object_viewport_mesh
space.region_3d.view_perspective='CAMERA'
space.show_object_viewport_mesh = False
preview.update()
p.clean_preview = False
preview.update()
assert not space.show_object_viewport_mesh
space.show_object_viewport_mesh = True
p.clean_preview = True
preview.update()


def samples(location):
    cam.location = location
    cam.rotation_euler = (-cam.location).to_track_quat('-Z','Y').to_euler()
    bpy.context.view_layer.update()
    assert a.sync._try_sync(force=True), a.sync.STATUS.message
    graph = a.sync.get_session().graph
    ink = [arc for arc in graph.arcs if arc.ink]
    assert len(ink)==9, (len(ink),location)
    _, shaped, reduced = a.fill._shape(graph,scene,s)
    assert not reduced, reduced
    curves = {}
    for edge,block in zip(ink,shaped):
        assert edge.frame.space is not None
        assert np.max(abs(abs(edge.world) - 1)) < .0001, edge.world
        if tuple(edge.world[0].round(3)) > tuple(edge.world[1].round(3)):
            block = block[::-1]
        key = tuple(edge.world.mean(axis=0).round(3))
        curves[key] = block
    return curves


for mode in ('OBJECT','WORLD'):
    s.style_jitter_space = mode
    before = samples((7,-7,5))
    after = samples((5,-8,6))
    assert len(before)==9 and before.keys()==after.keys()
    error = max(np.abs(before[k]-after[k]).max() for k in before)
    print('orbit',mode,'maximum world error', error)
    assert error < 2e-5
    scene.frame_set(20)
    frozen = samples((5,-8,6))
    assert all(np.allclose(frozen[k],after[k],atol=1e-5) for k in after)
    s.style_animate_jitter = True
    moving = samples((5,-8,6))
    assert max(np.max(abs(moving[k]-after[k])) for k in after) > .001
    s.style_animate_jitter = False
    scene.frame_set(1)

pts = np.array([[.22,.61,.04],[1.4,.02,3.13]])
transform = np.array([[0.,-2.,0.,4.],[.5,0.,0.,-2.],[0.,0.,3.,1.],[0.,0.,0.,1.]])
moved = pts @ transform[:3,:3].T + transform[:3,3]
def offset(world, mat, mode):
    return noise.displacement(world,[2],[a.style.EdgeFrame(noise.Space(mat))],mode,.42,12.,.2,0.)
local = offset(pts,np.eye(4),'OBJECT')
basis = noise.Space(transform).basis
rotated = pts @ basis.T + transform[:3,3]
assert np.allclose(offset(rotated,transform,'OBJECT'),local @ basis.T)
assert np.allclose(offset(moved,transform,'OBJECT'),offset((moved-transform[:3,3]) @ basis,np.eye(4),'OBJECT') @ basis.T)
assert np.allclose(offset(pts,transform,'WORLD'),local)
assert not np.allclose(offset(moved,transform,'WORLD'),local)
assert not np.allclose(offset(pts+[0,0,.5],transform,'WORLD'),local)
print('PASS xyz and transformed object space')
if '--render' in sys.argv:
    scene.render.filepath = str(Path('camera-preview.png').resolve())
    bpy.ops.render.render(write_still=True)
    assert cube.visible_camera and not cube.hide_render and source.hide_render and mod.show_render
    im = bpy.data.images.load(scene.render.filepath)
    pixels = np.asarray(im.pixels[:]).reshape(480,640,4)
    assert pixels[240,340,3]>.99 and pixels[240,340,2]>pixels[240,340,0]
    # No original model color in the inward bends. Only blue fill, dark
    # line work, and transparent pixels should survive in the PNG.
    solid = pixels[:,:,3] > .99
    neutral = np.ptp(pixels[:,:,:3],axis=2) < .02
    assert not (solid & neutral & (pixels[:,:,0] > .08)).any()
    samples((7,-7,5))
p.fill_enabled = False
preview.update()
assert space.show_object_viewport_mesh and source.hide_get()
# With fill off the same noise is sampled on the matched 3D edges.
def lines_only(loc):
    cam.location = loc
    cam.rotation_euler = (-cam.location).to_track_quat('-Z','Y').to_euler()
    bpy.context.view_layer.update()
    assert a.sync._try_sync(force=True)
    drawing = p.output_object.data.layers["Lines"].frames[0].drawing
    result = {}
    for stroke in drawing.strokes:
        points = np.array([list(pt.position) for pt in stroke.points])
        result[tuple((points[0]+points[-1])/2)] = points
    return result
before = lines_only((7,-7,5))
after = lines_only((5,-8,6))
assert before.keys() == after.keys() and len(before)==9
assert all(np.allclose(before[k],after[k]) for k in before)
print("PASS stable stroke-only geometry")

# Exercise the registered panel with every foldout expanded, even in -b.
from types import SimpleNamespace
ui_icons = set(bpy.types.UILayout.bl_rna.functions['prop'].parameters['icon'].enum_items.keys())
class Layout:
    def __init__(self):
        self.shown = set()
    def row(self, **kw):
        return self
    column = row
    def panel(self, key, default_closed=False):
        return self, self
    def label(self, icon='NONE', **kw):
        assert icon in ui_icons, icon
    separator = label
    def prop(self, obj, name, **kw):
        self.label(**kw)
        assert name in obj.bl_rna.properties, name
        self.shown.add(name)
    def operator(self, name, **kw):
        self.label(**kw)
        group, op = name.split('.')
        assert getattr(getattr(bpy.ops,group),op).get_rna_type()
        return SimpleNamespace()

ctx = SimpleNamespace(scene=scene, view_layer=bpy.context.view_layer, space_data=space, active_object=p.output_object,mode="OBJECT")
p.settings.style_depth_width = p.shade_enabled = s.style_animate_jitter = True
s.style_break_chance = .2
for fill in (True, False):
    p.fill_enabled = fill
    for tab in ('INK','JITTER','COLOR','OUTPUT'):
        p.panel_tab = tab
        layout = Layout()
        a.ui.ART_PT_main.draw(SimpleNamespace(layout=layout),ctx)
        assert 'panel_tab' in layout.shown
        assert ('style_prevent_crossing' in layout.shown) == fill
        if tab == 'JITTER':
            assert 'style_jitter_frame_step' in layout.shown
p.settings.style_depth_width = p.shade_enabled = s.style_animate_jitter = False
s.style_break_chance = 0
p.fill_enabled = True
bpy.ops.art_line.select(name='')
ctx.active_object = None
layout = Layout()
a.ui.ART_PT_main.draw(SimpleNamespace(layout=layout),ctx)
assert layout.shown == {'realtime','refresh_mode'}, layout.shown
assert bpy.ops.art_line.select(name=p.output_object.name)=={'FINISHED'}
print('PASS sidebar controls')
assert s.bl_rna.properties['style_jitter_amount'].soft_max < .15
# A typed spacing far below the slider range must respect the point budget.
dense, sizes = a.style.resample(np.array([0,0,0,2,0,0],np.float32),
                                np.array([2],np.int32), 1e-10, maximum=100)
assert sizes.tolist() == [101] and np.allclose(dense[-3:],(2,0,0))
a.style.break_strokes(dense, sizes, 1e-10, .01)
print('PASS extreme numeric input')
assert s.style_prevent_crossing
s.style_jitter_space = 'OBJECT'
s.style_resample_spacing = .045


def check_cube(x, h):
    cam.location = (x,-8,h)
    cam.rotation_euler = (-cam.location).to_track_quat('-Z','Y').to_euler()
    bpy.context.view_layer.update()
    assert a.sync._try_sync(force=True), a.sync.STATUS.message
    g = a.sync.get_session().graph
    curves, _, reduced = a.fill._shape(g,scene,s)
    (_, (ring,)), = g.regions
    loop = np.vstack([(curves[e] if e in curves else curves[e[::-1]][::-1])[:-1]
                      for e in ring])
    u,v = loop.T
    r,t = np.roll(loop,1,axis=0).T
    outside = 0
    screen = {}
    for arc in g.arcs:
        if not arc.ink:
            continue
        path = curves[arc.nodes]
        if not arc.border:
            # Independent even-odd test at every internal vertex and midpoint.
            samples = np.vstack((path[1:-1], (path[1:]+path[:-1])*.5))
            px,py = samples.T[:,:,None]
            hits = ((v>py)!=(t>py)) & (px<(r-u)*(py-v)/(t-v+1e-20)+u)
            outside += int(((hits.sum(axis=1)%2)==0).sum())
        if tuple(arc.world[0].round(3)) > tuple(arc.world[1].round(3)):
            path = path[::-1]
        screen[tuple(arc.world.mean(axis=0).round(3))] = path*640/2048
    return outside, reduced, screen


s.style_jitter_amount, s.style_jitter_wavelength = .15, 1.95
s.style_prevent_crossing = False
outside, reduced, _ = check_cube(1.05,1.6)
assert outside > 0 and reduced == 0, (outside,reduced)
s.style_prevent_crossing = True
assert a.sync._try_sync(), 'switch must invalidate the cached style'
assert a.sync.STATUS.reduced > 0
assert check_cube(1.05,1.6)[0] == 0
left, right = [check_cube(x,1.05)[2] for x in (.949755859375,.9498046875)]
assert left.keys() == right.keys()
jump = max(np.linalg.norm(left[k]-right[k],axis=1).max() for k in left)
assert jump < .05, jump
print('PASS extreme toggle and camera continuity, maximum pixel delta',jump)
cases = 0
for amp, wl in ((.15,1.95),(.3,.3),(.08,.7)):
    s.style_jitter_amount, s.style_jitter_wavelength = amp, wl
    for x in (.7,.96,1.001,1.005,1.01,1.05,1.2,1.45,1.7,2.1,2.5):
        for h in (.7,1.003,1.05,1.35,1.6,3.5):
            outside, _, _ = check_cube(x,h)
            assert not outside, (amp,wl,x,h,outside)
            cases += 1
print('PASS protected internal curves', cases)

if '--extreme' in sys.argv:
    scene.render.film_transparent = False
    bg = scene.world.node_tree.nodes.get('Background')
    if bg:
        bg.inputs[0].default_value = (.35,.35,.35,1.)
    cam.data.lens = 76
    s.style_jitter_amount, s.style_jitter_wavelength = .15, 1.95
    for switch, name in ((False,'guard-off'),(True,'guard-on')):
        s.style_prevent_crossing = switch
        check_cube(1.3,1.6)
        scene.render.filepath = str(Path(name+'.png').resolve())
        bpy.ops.render.render(write_still=True)

a.unregister()
print('PASS clean preview and restoration')
