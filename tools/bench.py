"""Black-box performance and output comparisons for the packaged extension."""
from pathlib import Path
import sys
import tempfile
import time
import statistics
import zipfile
import bpy
import numpy as np

base = Path(sys.argv[sys.argv.index('--extreme')+1])
reference = base == Path.cwd()
sandbox = tempfile.TemporaryDirectory()
with zipfile.ZipFile('art_line.zip') as z:
    z.extractall(Path(sandbox.name)/'art_line')
sys.path.insert(0,sandbox.name)
import art_line as a
a.register()
ctx=bpy.context

def measure(label,fn,n=3):
    values=[]
    for i in range(n):
        t=time.perf_counter()
        fn(i)
        values.append(round(1000*(time.perf_counter()-t),2))
    print(label,statistics.median(values),values,flush=True)

def verify(scene,label):
    fields={}
    for obj in scene.objects:
        if obj.type!='GREASEPENCIL' or not (obj.get('art_line_output') or obj.get('art_line_baked_data')):
            continue
        fields[obj.name]=np.array(obj.matrix_world)
        for layer in obj.data.layers:
            for f in layer.frames:
                d=f.drawing
                key=f'{obj.name}-{layer.name}-{f.frame_number}'
                fields[key]=np.array([len(c.points) for c in d.strokes])
                for name,field,size,kind in [('position','vector',3,'f'),('radius','value',1,'f'),('material_index','value',1,'i'),('fill_id','value',1,'i')]:
                    attr=d.attributes.get(name)
                    if attr:
                        arr=np.empty(len(attr.data)*size,kind)
                        attr.data.foreach_get(field,arr)
                        if name=='material_index':
                            arr=np.array([tuple(obj.data.materials[i].grease_pencil.fill_color) for i in arr])
                        fields[key+name]=arr
    assert fields, label
    np.savez(label+'.npz',**fields)
    with np.load(base/(label+'.npz')) as expected:
        assert set(expected.files)==set(fields)
        for key,val in fields.items():
            np.testing.assert_allclose(val,expected[key],rtol=0,atol=1.e-6,err_msg=label+key)
    print(label,len(fields),'arrays OK',flush=True)

def tick():
    ctx.view_layer.update()
    a.sync._deferred_sync_timer()
    ctx.view_layer.update()
    for p in a.config.entries(ctx.scene):
        status=a.sync.get_status(p)
        assert status.status=='OK',status.message

def camera(i):
    ctx.scene.camera.location.x=origin+(.08 if i%2==0 else 0.)
    tick()

def many():
    s=ctx.scene
    s.camera.location=(0,0,18)
    s.camera.rotation_euler=(0,0,0)
    cube=s.objects['Cube']
    groups=[bpy.data.collections.new('Set') for i in range(4)]
    for g in groups:
        s.collection.children.link(g)
    for j in range(96):
        obj=cube.copy()
        groups[j%4].objects.link(obj)
        obj.location=(.8*(j%12-5.5),.8*(j//12-3.5),.08*(j%3))
        obj.scale=(.23,)*3
    bpy.data.objects.remove(cube,do_unlink=True)
    for g in groups:
        src=bpy.data.objects.new('Line',bpy.data.grease_pencils.new('Line'))
        s.collection.objects.link(src)
        mod=src.modifiers.new('Lines','LINEART')
        mat=a.drawing_writer.ensure_stroke_material('Ink')
        a.drawing_writer.assign_material(src,mat)
        mod.target_layer=a.drawing_writer.ensure_layer(src.data,'Lines').name
        mod.target_material,mod.source_type,mod.source_collection=mat,'COLLECTION',g
        ctx.view_layer.update()
        assert bpy.ops.art_line.generate(source_name=src.name,with_fill=True)=={'FINISHED'}
        p=a.config.scene_props()
        p.shade_enabled=p.shadow_enabled=True
        p.settings.style_jitter=True
        p.settings.style_prevent_crossing=True
    tick()
    return s

scene=many()
origin=scene.camera.location.x
measure('96 meshes 4 outputs',camera,4)
verify(scene,'many')
if len(sys.argv)>sys.argv.index('--extreme')+2:
    bpy.ops.wm.open_mainfile(filepath=sys.argv[-1],load_ui=False,use_scripts=False)
    scene=ctx.scene
    origin=scene.camera.location.x
    items=list(a.config.entries(scene))
    a.preview.poll()
    tick()
    measure('camera',camera,4)
    verify(scene,'held')
    first=items[0]
    start=time.perf_counter()
    result=a.bake.bake(scene,41,43,first,True)
    print('bake 3',round(1000*(time.perf_counter()-start)),flush=True)
    verify(result,'baked')
    tick()
    def width(i):
        first.settings.screen_width=2.3+.1*(i%2)
        tick()
    measure('width',width,4)
    verify(scene,'width')
    mode=scene.art_line_sync
    if hasattr(mode,'quality'):
        for value in ('FAST','INK'):
            mode.quality=value
            tick()
            measure(value,camera,4)
        mode.quality='FULL'
        tick()
        verify(scene,'width')
a.unregister()
# Compare linear byte channels decoded by Blender, excluding PNG metadata.
for path in sorted(base.glob('*.png')):
    def pixels(f):
        im=bpy.data.images.load(str(f.resolve()),check_existing=False)
        data=np.empty(len(im.pixels),np.float32)
        im.pixels.foreach_get(data)
        bpy.data.images.remove(im)
        return data
    err=abs(pixels(path)-pixels(Path(path.name)))
    assert err.size and err.max()<.5/255,(path.name,err.max(),np.count_nonzero(err))
print('PNG identical',len(list(base.glob('*.png'))))
