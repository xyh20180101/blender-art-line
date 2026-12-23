"""Compare array kernels with the original, scalar 1.7 geometry rules."""
from pathlib import Path
import sys
import tempfile
import zipfile
import bpy
import numpy as np

if '--package' in sys.argv:
    sandbox = tempfile.TemporaryDirectory()
    with zipfile.ZipFile('art_line.zip') as z:
        z.extractall(Path(sandbox.name)/'art_line')
    sys.path.insert(0,sandbox.name)
else:
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from art_line.visibility import Camera, EPS
from art_line import kernels

def reference_clip(camera, world):
    """Clip to camera depth and image before CDT. Keep endpoint depths."""
    z = camera.project(world)[1]
    lo, hi = 0., 1.
    if abs(z[1] - z[0]) > 1e-12:
        t = (np.array([camera.near, camera.far]) - z[0]) / (z[1] - z[0])
        lo, hi = max(lo, min(t)), min(hi, max(t))
        if hi <= lo:
            return None
    elif not camera.near - 1e-8 <= z[0] <= camera.far + 1e-8:
        return None
    clipped = world[0] + np.array([[lo], [hi]]) * (world[1] - world[0])
    xy, depth = camera.project(clipped)
    delta = xy[1] - xy[0]
    lo, hi = 0., 1.
    for x, d, size in zip(xy[0], delta, camera.size):
        if abs(d) < 1e-10:
            if x < 0 or x > size:
                return None
            continue
        t, u = -x / d, (size - x) / d
        lo, hi = max(lo, min(t,u)), min(hi, max(t,u))
    if hi <= lo or np.linalg.norm(delta) * (hi - lo) < EPS:
        return None
    return xy[0] + np.array([[lo], [hi]]) * delta, xy, depth, clipped

scene=bpy.context.scene
rng=np.random.default_rng(1123)
for mode in ('PERSP','ORTHO'):
    scene.camera.data.type=mode
    camera=Camera(scene,scene.camera)
    data=rng.normal(size=(6000,2,3))*12.
    data[::5,1]=data[::5,0]
    xy=np.array([[0.,0.],[0.,camera.size[1]],camera.size,[camera.size[0],0.]])
    rim=np.array([camera.unproject(xy,depth) for depth in
                  (camera.near, camera.near-.01, camera.far, camera.far+1.,2.)])
    data=np.vstack((data, rim.reshape(-1,2,3)))
    for data in (data,data.astype(np.float32)):
        indexes,*values=kernels.clip_segments(data,camera.origin,camera.axes,camera.persp,
            camera.near,camera.far,camera.low,camera.scale,camera.size,EPS)
        expected={i:clip for i,line in enumerate(data)
                  if (clip:=reference_clip(camera,line)) is not None}
        assert indexes.tolist()==list(expected)
        for received,ref in zip(values,zip(*expected.values())):
            np.testing.assert_allclose(received,ref,atol=1.e-10,rtol=0)
        print("PASS clipping",mode,len(expected))

# Candidate enumeration must never omit touching boxes or fixed obstacles.
from art_line import guard
for n in (1,5,1024):
    intervals=rng.integers(0,100,size=(n,2))
    low,high=intervals.min(1),intervals.max(1)
    found=np.zeros((n,n),bool)
    for i,j in guard._overlap(low,high):
        found[i,j]=found[j,i]=True
    expected=(low[:,None]<=high) & (high[:,None]>=low)
    np.fill_diagonal(expected,False)
    np.testing.assert_array_equal(found,expected)
print('PASS guard sweep, coincident endpoints and batching')

# Composite occluder trees must exclude the receiver even for a ray
# starting on its own surface. Compare with independent per-object queries.
from art_line import shadows
casters=[]
for i in range(40):
    pts=rng.normal(size=(12,3))*.25+rng.uniform(-2,2,size=3)
    casters.append(shadows.Caster(i,pts,np.arange(12).reshape(-1,3)))
occlusion=shadows.Occlusion(casters)
assert occlusion.groups
for i in range(500):
    owner=i%len(casters)
    point=casters[owner].points[:3].mean(0)
    ray=rng.normal(size=3)
    ray/=np.linalg.norm(ray)
    distance=1.e30 if i%2 else 2.
    expected=any(c.owner!=owner and c.tree.ray_cast(point,ray,distance)[2] is not None
                 for c in casters)
    assert occlusion.blocked(owner,point,ray,distance)==expected
print('PASS grouped rays, receiver exclusion and finite distance')
