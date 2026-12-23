"""Art Line • 相机可见区域、共享手绘边界与 Grease Pencil 烘焙。"""

bl_info = {
    "name": "艺术线条 (Art Line)",
    "author": "art-line",
    "version": (1, 8, 0),
    "blender": (5, 2, 0),
    "location": "View3D > Sidebar > 艺术线条",
    "description": "将 Line Art（线条画）对象转换为随物体与摄像机实时更新的线条对象",
    "category": "Grease Pencil",
}


import importlib
import os as _os

import bpy

from . import config
from . import debug
from . import palette
from . import properties
from . import lineart_source
from . import edge_split
from . import style
from . import drawing_writer
from . import visibility, fill
from . import sync
from . import ui


# 开发时重新加载脚本，保证改完代码即时生效
if "bpy" in locals():

    importlib.reload(config)
    importlib.reload(palette)
    importlib.reload(properties)
    importlib.reload(lineart_source)
    importlib.reload(edge_split)
    importlib.reload(style)
    importlib.reload(drawing_writer)
    importlib.reload(debug)
    importlib.reload(visibility)
    importlib.reload(fill)
    importlib.reload(sync)
    importlib.reload(ui)


def check_syntax():
    """开发辅助：编译一遍所有 .py，把语法错误报出来。

    通过 importlib 按路径加载，所以即使某个模块 import 失败也能用。

    在 Blender 的脚本编辑器 / 控制台里执行：

        import src
        src.check_syntax()
    """

    import importlib.util
    import sys as _sys

    folder = _os.path.dirname(_os.path.abspath(__file__))
    package = __package__ or _os.path.basename(folder)

    if _os.path.dirname(folder) not in _sys.path:
        _sys.path.insert(0, _os.path.dirname(folder))

    problems = []
    checked = []
    saved = {}

    for filename in sorted(_os.listdir(folder)):

        # __init__.py 自己会 import 所有子模块，重复执行反而会互相打架
        if not filename.endswith(".py") or filename == "__init__.py":
            continue

        path = _os.path.join(folder, filename)

        checked.append(filename)

        try:
            with open(path, "rb") as handle:
                source = handle.read()

            compile(source, path, "exec")

            name = filename[:-3]

            # 用和真实导入一样的模块名，这样模块里的相对 import 才有效
            full_name = "{}.{}".format(package, name)

            saved[full_name] = _sys.modules.get(full_name)

            _sys.modules.pop(full_name, None)

            spec = importlib.util.spec_from_file_location(full_name, path)

            module = importlib.util.module_from_spec(spec)

            _sys.modules[full_name] = module

            spec.loader.exec_module(module)

        except SyntaxError as error:
            problems.append(
                "{}: 第 {} 行 语法错误: {}".format(filename, error.lineno, error.msg)
            )
        except Exception as error:
            problems.append(
                "{}: {}: {}".format(filename, type(error).__name__, error)
            )

    # 恢复原来的模块对象，否则同一个模块会出现两个实例（状态会分叉）
    for full_name, module in saved.items():

        if module is None:
            _sys.modules.pop(full_name, None)
        else:
            _sys.modules[full_name] = module

    if problems:

        print("[艺术线条] 检查未通过：")

        for problem in problems:
            print("   ", problem)
    else:
        print("[艺术线条] 检查通过（{} 个文件: {}）".format(
            len(checked), ", ".join(checked)
        ))

    return problems


# ============================================================
# 注册
# ============================================================

_modules = (
    properties,
    ui,
)


def register():


    for module in _modules:
        module.register()

    # 处理器常驻：用户先建好线条画对象再点生成，也能立刻进入实时状态
    sync.register_handlers()

    # 场景里已经有线条对象（比如关掉插件又打开、或者重新跑了这段脚本）
    # 就自动接管，别让用户卡在 “对象在、但没人管” 的状态
    sync.resume_from_scene()


def unregister():

    sync.release()
    sync.unregister_handlers()

    for module in reversed(_modules):
        module.unregister()


if __name__ == "__main__":
    register()
