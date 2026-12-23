"""Load either src/ or the packaged extension under its actual Blender ID."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import zipfile


def load_addon():
    if "--package" in sys.argv:
        with zipfile.ZipFile("art_line.zip") as archive:
            archive.extractall(_sandbox.name)
        root = Path(_sandbox.name)
    else:
        root = Path(__file__).resolve().parents[1]

    spec = importlib.util.spec_from_file_location("art_line", root / "__init__.py")
    addon = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = addon
    spec.loader.exec_module(addon)
    return addon


# Keep the extracted package available for imports for the whole test process.
if "--package" in sys.argv:
    _sandbox = tempfile.TemporaryDirectory()
