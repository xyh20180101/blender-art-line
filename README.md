# Art Line · 艺术线条

Art Line 是一款面向 **Blender 5.2+** 的手绘动画扩展。它把相机看到的三维网格转换成可编辑的 Grease Pencil 线稿和色块，适合制作手绘风格的 PV 和短片。

- **描边与填充共用轮廓**，线条抖动时色块跟随变形。
- **按场景灯光上色**，支持多灯混色、两档明暗和物体间硬阴影。
- **分层制作动画**，支持独立设置多个 Art Line、跟随相机景深、逐帧烘焙到透明背景的二维场景。

## 开始使用

在 Blender 偏好设置中从磁盘安装 `art_line.zip`，启用「艺术线条」。在 3D 视图按 **N**，打开「艺术线条」并点击「添加 Art Line」，选择带 Line Art 修改器的蜡笔对象。

[安装与第一幅画面](docs/quick-start.md) · [从源码打包](docs/development.md)

## 使用指南

[对象管理与预览](docs/scene.md) · [描边与抖动](docs/strokes.md) · [填充与灯光](docs/lighting.md) · [景深与动画输出](docs/output.md)

## 开发

[计算管线](docs/architecture.md) · [构建与测试](docs/development.md) · [扩展清单](src/blender_manifest.toml)

**1.8.0** · GPL-3.0-or-later
