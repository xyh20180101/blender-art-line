"""Build a clean zip, run all Blender integration tests, then benchmark in isolation."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import shutil
import subprocess
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "art_line"
parser = argparse.ArgumentParser()
parser.add_argument("run")
parser.add_argument("--blender", default="blender")
parser.add_argument("--project", type=Path)
parser.add_argument("--jobs", type=int, default=3)
parser.add_argument("--test", nargs="*")
args = parser.parse_args()
out = ROOT / ".local" / args.run
out.mkdir(parents=True, exist_ok=True)

with zipfile.ZipFile(out/"art_line.zip","w",compression=zipfile.ZIP_DEFLATED) as z:
    for f in sorted(ADDON.iterdir()):
        if f.suffix in {".py",".md",".toml"}:
            if f.suffix==".py":
                compile(f.read_bytes(), str(f), "exec")
            z.write(f,f.name)

def run(test):
    t = time.perf_counter()
    flags = ["--package","--render","--extreme"]
    if test.stem=="bench":
        flags += [str(ROOT/".local"/"baseline")]
        if args.project:
            flags.append(str(args.project.resolve()))
    cmd = [args.blender,"-b","--factory-startup","--disable-autoexec","-t","6",
           "--python-exit-code","1","-P",str(test),"--",*flags]
    result = subprocess.run(cmd,cwd=out,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    (out/(test.stem+".log")).write_bytes(result.stdout)
    print(test.stem, result.returncode, "%.1fs"%(time.perf_counter()-t),flush=True)
    if result.returncode or test.stem=="bench":
        print(result.stdout.decode("utf8","replace")[-1300:],flush=True)
    return result.returncode==0

tests = sorted((ADDON/"tests").glob("test_*.py"))
if args.test is not None:
    tests = [f for f in tests if f.stem in args.test]
with ThreadPoolExecutor(max_workers=args.jobs) as pool:
    results = list(pool.map(run, tests))
if (ROOT/"tools/bench.py").exists() and args.test is None:
    results.append(run(ROOT/"tools/bench.py"))
if not all(results):
    raise SystemExit(1)
shutil.copyfile(out/"art_line.zip",ROOT/"art_line.zip")
print("PASS",args.run,len(results),flush=True)
