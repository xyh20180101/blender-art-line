[返回首页](../README.md) · [计算管线](architecture.md)

# 构建与测试

## 从源码生成安装包

需要 Blender 5.2 或更高版本，以及可从终端调用的 Python 3。以下命令在仓库根目录执行，假设 `blender` 已加入 PATH。若未加入，请将 `--blender` 后的值换成 Blender 可执行文件的完整路径。

```sh
python tools/check.py package --blender blender --test test_kernels
blender -b --factory-startup --command extension validate art_line.zip
```

第一条命令会构建扩展并运行一组数值测试。成功后，安装包位于仓库根目录的 `art_line.zip`。第二条命令校验扩展包。随后按[安装说明](quick-start.md)在 Blender 中启用。

## 仓库结构

| 路径 | 内容 |
| --- | --- |
| [src/](../src/) | 扩展入口、运行模块、清单 |
| [src/tests/](../src/tests/) | Blender 后台集成测试和测试加载器 |
| [tools/check.py](../tools/check.py) | 打包、运行测试、汇总退出状态 |
| [tools/bench.py](../tools/bench.py) | 几何数据、渲染图与性能对照 |
| [docs/](./) | 使用与开发文档 |
| `.local/` | 本地测试结果和日志，Git 忽略 |

构建脚本把 `src/` 顶层的 Python 模块与清单直接放进压缩包根目录。源码目录名为 `src`，扩展标识仍为 `art_line`。测试加载器按这个标识导入源码或解压后的扩展。不要改写 `bpy.ops.art_line` 或已有场景的属性名。

## 运行单项测试

直接加载源码可快速检查填充、孔洞、遮挡和相机裁剪。

```sh
blender -b --factory-startup --python-exit-code 1 -P src/tests/test_fill.py
```

要验证实际安装包，可指定一组测试名。名称与 [测试目录](../src/tests/) 下的文件名对应，不含 `.py` 后缀。

```sh
python tools/check.py preview-check --blender blender --test test_preview test_camera test_overlap
```

## 完整回归

在一份已确认正确的源码上建立基线，再运行待验证的源码。两次运行使用同一版本的 Blender、同一组参数，并保留第一次生成的 `.local/baseline/`。

```sh
python tools/check.py baseline --blender blender
python tools/check.py verify --blender blender
```

运行名对应 `.local/` 下的子目录。第二次使用不同名称，避免覆盖基线。运行时可用 `--jobs 1` 顺序执行，降低并行渲染占用。失败时先查看对应的 `test_*.log` 或 `bench.log`。

未指定 `--test` 时，脚本先运行全部集成测试，再执行基准测试。检查范围包括多输出遮挡、笔触与线宽、灯光和阴影、景深、预览切换、保存重开、烘焙与取消。压力场景使用 96 个网格和 4 个输出，移动相机 4 次并记录更新耗时中位数。

如需对照自己的工程，在**两次命令**中都加上相同的 `--project "path/to/scene.blend"`。该工程应有场景相机，并且列表中的第一个 Art Line 已绑定有效来源、启用填充且可见。脚本在独立后台进程中读取工程，测试相机移动、屏幕线宽、预览切换和第 41 至 43 帧的合并烘焙，不回写源工程。

## 如何判定结果

- 几何数组的键和结构必须对应。数值比较使用绝对误差上限 `1e-6`，不使用相对误差。
- 渲染图按 Blender 解码后的像素逐项比较，忽略 PNG 元数据。景深的两帧必须同时匹配同一套参考图。
- 性能数据仅用于同机、同场景对照。计时不包含 Blender 启动、文件加载和界面绘制。
