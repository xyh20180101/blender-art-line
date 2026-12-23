# Blender 实时矢量线条系统

## 目标

将现有“一次性提取线条 → 艺术化 → 生成线条对象”的脚本，改造成实时 LineArt 系统：

- 摄像机移动时实时更新
- 物体移动/旋转/变形时实时更新
- 时间轴播放时实时更新
- 3D Viewport 中实时预览
- 尽量避免创建/删除 Blender 对象
- 支持现有的线条提取与艺术化算法

---

## 整体架构

```text
                    Blender Scene
                         │
                         ▼
               Dependency Graph
                         │
          ┌──────────────┴──────────────┐
          ▼                             ▼
   Evaluated Objects                Active Camera
          │                             │
          └──────────────┬──────────────┘
                         ▼
                  Line Extraction
                         │
                         ▼
                 Artistic Processing
                         │
                         ▼
                  Line Cache / Data
                         │
                         ▼
              Viewport GPU Renderer
                         │
                         ▼
                  3D Viewport
```

---

## 1. Add-on

将现有 Python 脚本封装为 Blender Add-on。

主要模块：

```text
lineart_addon/
├── __init__.py
├── properties.py
├── operators.py
├── depsgraph.py
├── extractor.py
├── processor.py
├── cache.py
└── viewport.py
```

---

## 2. Dependency Graph

负责检测场景是否发生变化。

需要关注：

- Object Transform
- Mesh Geometry
- Modifier
- Armature / Shape Key
- Camera Transform
- Camera 参数

变化后触发 LineArt 更新。

```text
Scene Change
     │
     ▼
Dependency Graph
     │
     ├── 物体变化 ──→ 重新提取
     │
     └── 摄像机变化 ─→ 重新投影/裁剪
```

使用 Evaluated Object 获取当前帧真正参与计算的几何。

---

## 3. Line Extraction

将现有脚本中的：

```text
Mesh → 线条矢量数据
```

独立出来。

建议接口：

```python
lines = extractor.extract(
    evaluated_objects,
    camera,
    scene
)
```

输出尽量使用纯 Python / NumPy 数据，而不是立即创建 Blender Object。

例如：

```text
Line
 ├── points
 ├── normal
 ├── depth
 └── attributes
```

---

## 4. Artistic Processing

保留现有艺术化处理，并与 Blender API 解耦。

```python
lines = extract(...)
lines = simplify(lines)
lines = smooth(lines)
lines = jitter(lines)
lines = stylize(lines)
lines = filter(lines)
```

这样以后可以很方便增加：

- 手绘抖动
- 线宽变化
- 断线
- 简化
- 平滑
- 尖角
- 深度相关线宽
- 随机变化
- 风格化变形

---

## 5. Cache

不要每帧创建新的 Curve / Mesh。

建立缓存：

```text
Geometry Cache
Camera Cache
Line Cache
```

根据变化类型决定计算范围：

```text
仅摄像机变化
    → 重新投影/裁剪

物体 Transform 变化
    → 更新变换后的线条

Mesh / Modifier 变化
    → 重新提取线条

无相关变化
    → 直接使用 Cache
```

---

## 6. Viewport GPU Renderer

这是核心。

通过 Blender Viewport Draw Handler + GPU API：

```text
Line Data
    │
    ▼
GPU Buffer
    │
    ▼
GPU Shader
    │
    ▼
3D Viewport
```

不要把最终线条全部转换成 Blender Curve Object。

Viewport 中直接 GPU 绘制，可以避免大量：

```python
bpy.data.objects.new(...)
bpy.data.curves.new(...)
```

从而降低实时更新开销。

---

## 7. 更新循环

最终运行逻辑：

```text
Viewport Draw
      │
      ▼
检查 Scene / Camera / Object 状态
      │
      ├── 无变化 → 使用 Cache
      │
      └── 有变化
             │
             ▼
       更新 Line Data
             │
             ▼
       Artistic Processing
             │
             ▼
          GPU Buffer
             │
             ▼
       Viewport 绘制
```

时间轴播放时：

```text
Frame N
  ↓
更新
  ↓
GPU绘制

Frame N+1
  ↓
更新
  ↓
GPU绘制
```

---

## 8. 最终目标

最终用户体验应该类似：

```text
选中 LineArt
      ↓
指定需要描线的物体
      ↓
选择摄像机
      ↓
调整线条风格
      ↓
直接在 Viewport 中看到结果
      ↓
移动摄像机 / 物体
      ↓
线条实时变化
```

最终它不再是一个“生成线条的 Python 脚本”，而是一个独立的：

**实时三渲二矢量线条渲染器。**