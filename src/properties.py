"""插件属性。

Scene.art_line_sync       -> ArtLineSyncSettings
Scene.art_line            -> ArtLineProperties
Scene.art_line.settings   -> ArtLineStyleSettings

风格参数一改，sync 里比较的 “参数签名” 就变了，
下一次 depsgraph 更新 / 视图重绘时就会立刻重算，不需要手动刷新。
"""

import bpy

from . import config


# 世界单位参数的默认值。
# 集中放在这里：operators 里 “用户还没改过就自动填一个” 的判断要用同一份数值，
# 两边各写一个数的话，改了默认值就会静默失配（自动填充直接失效）。
DEFAULT_LINE_WIDTH = 0.008
DEFAULT_SIMPLIFY_TOLERANCE = 0.02


# ============================================================
# 对象选择器
# ============================================================

def poll_source_object(self, obj):
    """数据源只允许选 Grease Pencil，而且不能是插件自己的输出对象。"""

    scene = self.id_data if isinstance(self.id_data, bpy.types.Scene) else bpy.context.scene
    return config.valid_source(obj, scene)


def _source_updated(self, context):
    # Deferring deletion avoids invalidating the RNA owner inside a UI callback.
    from . import sync
    sync.source_changed(self)


# 线宽 / 简化容差 都是世界单位，固定默认值在不同尺寸的模型上表现差别很大。
# 创建线条时按数据源算一次推荐值，用户之后可以随意改。

def _source_object(source_name):

    try:
        return config.resolve_object(source_name)
    except Exception:
        return None


def suggest_line_width(context, source_name):
    """按数据源尺寸推荐线宽（世界单位）。"""

    source = _source_object(source_name)

    if source is None:
        return None

    try:
        dimensions = list(source.dimensions)
    except Exception:
        return None

    size = max(dimensions) if dimensions else 0.0

    if size <= 0.0:
        return None

    return max(0.002, min(size * 0.006, 5.0))


def suggest_simplify_tolerance(context, source_name):
    """Keep corners and short strokes by default, including on sparse meshes."""
    source = _source_object(source_name)
    if source is None:
        return None
    from . import lineart_source
    try:
        spacing = lineart_source.median_point_spacing(lineart_source.get_source_drawing(source))
    except lineart_source.LineArtError:
        return None
    return min(DEFAULT_SIMPLIFY_TOLERANCE, spacing * .25) if spacing else None


def _realtime_updated(self, context):
    """切换 “实时更新”。

    注意：关掉它只是停止跟踪物体和摄像机，
    **艺术化参数依然是实时的** —— 拖滑块照样立刻生效。
    """

    from . import sync

    action = sync.resume if self.realtime else sync.stop
    for p in config.entries(self.id_data):
        action(p)


# ============================================================
# 颜色 / 材质
# ============================================================

def _restyle():
    """颜色 / 材质 / 视口显示这类改动，立刻应用到输出对象上。"""

    from . import sync

    try:
        sync.restyle(force=False)
    except Exception:
        pass


def _line_color_updated(self, context):
    """线条颜色：拖动时立刻改材质（不用重新算几何）。"""

    _restyle()


def _line_material_updated(self, context):
    """换线条材质：把面板颜色对齐成这个材质的颜色，再应用一次。"""

    material = self.line_material

    if material is not None:

        try:
            style = material.grease_pencil

            if style is not None:
                self.line_color = tuple(style.color)
            else:
                self.line_color = tuple(material.diffuse_color)
        except Exception:
            pass

    _restyle()


def _line_show_in_front_updated(self, context):
    """视口置顶开关。"""

    _restyle()


def _fill_updated(self, context):
    """填充 / 明暗参数改动：立刻重算（用的是缓存快照，不重新读源）。"""

    _restyle()


# ============================================================
# 风格参数
# ============================================================

class ArtLineStyleSettings(bpy.types.PropertyGroup):
    """艺术化处理参数。"""

    # --------------------------------------------------------
    # 线宽
    # --------------------------------------------------------

    width_mode: bpy.props.EnumProperty(
        name="线宽模式",
        items=(('WORLD', "3D 空间", "固定世界空间半径，透视下近粗远细"),
               ('SCREEN', "屏幕", "按最终渲染像素设置直径，不随相机距离或焦距变化")),
        default='SCREEN',
    )

    screen_width: bpy.props.FloatProperty(
        name="屏幕线宽", description="最终渲染图中的基础直径，单位为像素",
        default=3., min=0., soft_max=20., max=1024., precision=2, step=10,
    )

    line_width: bpy.props.FloatProperty(
        name="基础线宽",
        description=(
            "输出线条的基础半径，世界单位。"
            "创建线条时按数据源尺寸自动取值"
        ),
        default=DEFAULT_LINE_WIDTH,
        min=0.0,
        soft_max=.05,
        precision=4,
        step=0.1,
    )

    style_width_variation: bpy.props.FloatProperty(
        name="线宽变化",
        description="沿线条的粗细起伏幅度，取基础线宽的比例",
        default=0.35,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )

    style_taper: bpy.props.FloatProperty(
        name="两端收尖",
        description=(
            "线条两端变细的程度，取基础线宽的比例。"
            "数值过大时线端会细于一像素，渲染成断续的虚线"
        ),
        default=0.3,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )

    # --------------------------------------------------------
    # 简化 / 平滑
    # --------------------------------------------------------

    style_simplify: bpy.props.BoolProperty(
        name="简化",
        description="处理前剔除源线条上过密的点",
        default=False,
    )

    style_simplify_tolerance: bpy.props.FloatProperty(
        name="简化容差",
        description=(
            "相邻保留点的最小间距，世界单位。"
            "创建线条时参考数据源点距，保留短边。"
            "数据源本身点数很少时不会有可见变化"
        ),
        default=DEFAULT_SIMPLIFY_TOLERANCE,
        min=0.0,
        soft_max=.05,
        precision=4,
        step=0.1,
    )

    style_smooth: bpy.props.IntProperty(
        name="平滑次数",
        description="保角平滑的迭代次数。转角超过保角阈值的点按拐点保留",
        default=1,
        min=0,
        soft_max=6,
        max=20,
    )

    style_smooth_strength: bpy.props.FloatProperty(
        name="平滑强度",
        description="每次平滑迭代的力度",
        default=0.8,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )

    style_smooth_corner_angle: bpy.props.FloatProperty(
        name="保角阈值",
        description="转角大于该角度（度）的点视为拐点，不平滑",
        default=70.0,
        min=0.0,
        max=180.0,
    )

    # --------------------------------------------------------
    # 手绘抖动
    # --------------------------------------------------------

    ink_enabled: bpy.props.BoolProperty(
        name="描边", description="控制墨线输出，关闭后仍沿同一套手绘边界生成填充",
        default=True,
    )

    style_jitter: bpy.props.BoolProperty(
        name="手绘抖动",
        description="沿线条施加低频连续偏移，形成波浪形弯曲",
        default=True,
    )

    style_prevent_crossing: bpy.props.BoolProperty(
        name="防交叉",
        description="启用填充后，随局部间距限制轮廓和内部棱线的扭曲，避免穿出色块。关闭后允许自由扭曲",
        default=True,
    )

    style_jitter_space: bpy.props.EnumProperty(
        name="笔触坐标",
        items=(
            ("OBJECT", "物体坐标", "按物体局部坐标采样，图案跟随物体移动和旋转"),
            ("WORLD", "世界坐标", "噪波固定在世界中，物体移动时穿过噪波场"),
        ),
        default="OBJECT",
    )

    style_jitter_amount: bpy.props.FloatProperty(
        name="抖动幅度",
        description="偏移的最大距离，世界单位",
        default=0.009,
        min=0.0,
        soft_max=.08,
        precision=4,
        step=0.1,
    )

    style_jitter_wavelength: bpy.props.FloatProperty(
        name="抖动波长",
        description=(
            "噪波尺度按三维空间长度计算，物体缩放不改变波长。"
            "数值越大波形越平缓，越小越密集"
        ),
        default=0.28,
        min=0.001,
        soft_min=0.02,
        soft_max=1.0,
        precision=4,
        step=0.1,
    )

    style_jitter_detail: bpy.props.FloatProperty(
        name="抖动细节",
        description="叠加在长波之上的高频噪声比例",
        default=0.4,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )

    style_width_frequency: bpy.props.FloatProperty(
        name="变化频率",
        description="沿三维坐标的粗细变化频率。数值越大，粗细变化越密集",
        default=1.4,
        min=0.01,
        soft_max=5.0,
    )

    style_animate_jitter: bpy.props.BoolProperty(
        name="随时间变化",
        description="让三维噪波随时间平滑变化。需先启用上方的手绘抖动",
        default=False,
    )

    style_jitter_speed: bpy.props.FloatProperty(
        name="变化速度",
        description="每秒过渡的噪波场数量，0 为静止",
        default=0.3,
        min=0.0,
        soft_max=2.0,
        precision=2,
    )

    style_jitter_frame_step: bpy.props.IntProperty(
        name="跳帧",
        description=(
            "波形更新的帧间隔。0 = 每帧更新，"
            "1 = 每 2 帧更新，2 = 每 3 帧更新"
        ),
        default=0,
        min=0,
        soft_max=5,
        max=24,
    )

    style_seed: bpy.props.FloatProperty(
        name="随机种子",
        description="抖动与线宽变化的图案编号，改变它即换一套图案",
        default=0.0,
        min=0.0,
        soft_max=100.0,
        step=100,
        precision=2,
    )

    # --------------------------------------------------------
    # 过滤
    # --------------------------------------------------------

    style_resample_spacing: bpy.props.FloatProperty(
        name="重采样间距",
        description=(
            "抖动与断线之前，将线条加密到的间距，世界单位。"
            "间距越小越细密。0 为不加密，单次最多新增约 100 万个点"
        ),
        default=0.05,
        min=0.0,
        soft_min=.005,
        soft_max=.12,
        precision=4,
        step=0.1,
    )

    style_min_length: bpy.props.FloatProperty(
        name="最短线长",
        description="丢弃长度小于该值（世界单位）的线条。0 为不过滤",
        default=0.0,
        min=0.0,
        soft_max=.2,
        precision=4,
        step=0.1,
    )

    # --------------------------------------------------------
    # 断线
    # --------------------------------------------------------

    style_break_ends: bpy.props.BoolProperty(
        name="仅在笔端断笔", default=False,
        description="仅从笔画起点或终点留白，保留连续曲线中间的笔触和完整填充",
    )
    style_end_probability: bpy.props.FloatProperty(
        name="笔端留白概率", default=.5, min=0., max=1., subtype='FACTOR',
    )

    style_break_chance: bpy.props.FloatProperty(
        name="断线间隔",
        description=(
            "平均每隔该长度（世界单位）产生一处断口。"
            "0 为不断线，数值越小断得越频繁"
        ),
        default=0.0,
        min=0.0,
        soft_max=1.5,
        precision=4,
        step=0.1,
    )

    style_break_gap: bpy.props.FloatProperty(
        name="断口长度",
        description="每处断口的长度，世界单位",
        default=0.035,
        min=0.0,
        soft_max=.15,
        precision=4,
        step=0.1,
    )

    max_points: bpy.props.IntProperty(
        name="点数上限",
        description="超过目标点数时自动抽稀，始终保留端点。0 为不额外抽稀",
        default=0,
        min=0,
        soft_max=200000,
    )

    # --------------------------------------------------------
    # 近粗远细
    # --------------------------------------------------------

    style_depth_width: bpy.props.BoolProperty(
        name="近粗远细",
        description="按到摄像机的距离缩放线宽",
        default=False,
    )

    style_depth_distance: bpy.props.FloatProperty(
        name="参考距离",
        description="超过该距离后使用远端比例",
        default=10.0,
        min=0.001,
        soft_max=40.0,
    )

    style_depth_near_scale: bpy.props.FloatProperty(
        name="近端比例",
        description="贴近摄像机时的线宽倍数",
        default=1.0,
        min=0.0,
        soft_max=2.0,
    )

    style_depth_far_scale: bpy.props.FloatProperty(
        name="远端比例",
        description="达到参考距离后的线宽倍数",
        default=0.4,
        min=0.0,
        soft_max=2.0,
    )


# ============================================================
# 场景属性
# ============================================================

class ArtLineExcludedLight(bpy.types.PropertyGroup):
    lamp: bpy.props.PointerProperty(type=bpy.types.Object)


def _preview_updated(self, context):
    from . import sync
    for p in config.entries(self.id_data):
        if p.fill_enabled:
            sync.resume(p)


class ArtLineSyncSettings(bpy.types.PropertyGroup):
    quality: bpy.props.EnumProperty(
        name="预览质量", items=(
            ('FULL','完整','显示全部效果'),
            ('FAST','快速','预览时跳过物体间硬阴影和防交叉，保留填充和灯光分档'),
            ('INK','仅描边','预览时只计算描边，保留填充设置'),
        ), default='FULL', update=_preview_updated, options=set(),
    )

    refresh_mode: bpy.props.EnumProperty(
        name="刷新方式", items=(
            ('RELEASE','拖动结束刷新','相机拖动结束后再刷新，播放动画时正常更新'),
            ('FRAME','每帧刷新','拖动相机时也持续跟随场景更新，复杂场景可能较慢'),
        ), default='RELEASE',
    )

    realtime: bpy.props.BoolProperty(
        name="同步物体与摄像机",
        description=(
            "启用时线条跟随物体、摄像机与时间轴更新；"
            "禁用后形状冻结，风格参数仍然实时生效"
        ),
        default=True,
        update=_realtime_updated,
    )


class ArtLineProperties(bpy.types.PropertyGroup):
    """挂在 Scene 上的插件主属性。"""

    panel_tab: bpy.props.EnumProperty(
        name="设置",
        items=(
            ("INK", "描边", "颜色、线宽、收尖和断笔"),
            ("JITTER", "抖动", "三维噪波、时间变化、平滑和采样"),
            ("COLOR", "填充", "固有色与明暗分档"),
            ("OUTPUT", "输出", "烘焙到独立的二维场景"),
        ),
        default="INK", options={"SKIP_SAVE"},
    )

    bake_together: bpy.props.BoolProperty(
        name="合并烘焙其他可见填充",
        description="将场景中其他开启填充、视口可见且允许渲染的 Art Line 一起烘焙到同一场景，保留独立对象",
        default=False,
    )

    source_object: bpy.props.PointerProperty(
        name="线条画对象",
        description="指定带线条画修改器的蜡笔对象。点击 × 会删除当前 Art Line 输出，保留源线稿",
        type=bpy.types.Object,
        poll=poll_source_object, update=_source_updated,
    )

    output_object: bpy.props.PointerProperty(
        name="输出对象",
        description="实时生成的线条对象",
        type=bpy.types.Object,
    )

    output_name: bpy.props.StringProperty(
        name="输出对象名",
        description="输出对象的名称",
        default=config.DEFAULT_OUTPUT_NAME,
    )

    # --------------------------------------------------------
    # 颜色 / 材质
    # --------------------------------------------------------

    line_color: bpy.props.FloatVectorProperty(
        name="线条颜色",
        description=(
            "描边颜色，写入材质的 Grease Pencil 描边色"
            "（material.grease_pencil.color），不使用节点树颜色"
        ),
        subtype="COLOR",
        size=4,
        min=0.0,
        max=1.0,
        default=(0.0, 0.0, 0.0, 1.0),
        update=_line_color_updated,
    )

    line_material: bpy.props.PointerProperty(
        name="描边材质模板",
        description=(
            "拷贝所选材质作为当前输出专用的描边材质，留空时创建默认材质"
        ),
        type=bpy.types.Material,
        update=_line_material_updated,
    )

    line_show_in_front: bpy.props.BoolProperty(
        name="视口置顶",
        description=(
            "在 3D 视口中始终绘制在模型之上。"
            "视口会对笔画做深度测试，紧贴模型表面的笔画会被模型遮挡；"
            "渲染不受此影响"
        ),
        default=True,
        update=_line_show_in_front_updated,
    )

    # --------------------------------------------------------
    # 填充与上色
    #
    # 填充与描边共享可见区域的边（见 docs/architecture.md）。
    # 参数改动会走和风格参数同一条 “签名变化就重算” 的路。
    # --------------------------------------------------------

    fill_enabled: bpy.props.BoolProperty(
        name="填充",
        description=(
            "按抖动后的线条填充内部区域。"
            "填充边界取线条中心线，接缝由描边盖住，因此不受线宽与断口影响"
        ),
        default=False,
        update=_fill_updated,
    )

    clean_preview: bpy.props.BoolProperty(
        name="隐藏原模型",
        description=("相机视图中仅隐藏当前输出对应的源网格。"
                     "同一视图层的窗口共用隐藏状态，退出相机视图后恢复"),
        default=True,
    )

    fill_color_source: bpy.props.EnumProperty(
        name="颜色来源",
        description=(
            "材质：从模型材质读取固有色（需要材质里的固有色是常量）；"
            "固定色：全部区域使用同一个颜色"
        ),
        items=(
            ("MATERIAL", "材质固有色", "从模型材质读取固有色"),
            ("FIXED", "固定颜色", "全部区域使用统一颜色"),
        ),
        default="MATERIAL",
        update=_fill_updated,
    )

    fill_default_color: bpy.props.FloatVectorProperty(
        name="填充颜色",
        description="固定颜色模式的颜色；材质取不到固有色时也用它兜底",
        subtype="COLOR",
        size=4,
        min=0.0,
        max=1.0,
        default=(0.8, 0.8, 0.8, 1.0),
        update=_fill_updated,
    )

    excluded_lights: bpy.props.CollectionProperty(type=ArtLineExcludedLight)
    dof_enabled: bpy.props.BoolProperty(
        name="跟随摄像机景深", default=True,
        description="源场景 F12 和烘焙合成都跟随源相机景深。每个 Art Line 使用一个深度，关闭后本层保持清晰")
    dof_strength: bpy.props.FloatProperty(
        name="景深强度倍率", default=1., min=0., soft_max=5., max=100.)
    dof_limit: bpy.props.FloatProperty(
        name="最大模糊半径", default=64., min=0., soft_max=128., max=512., subtype='PIXEL')
    dof_reference: bpy.props.PointerProperty(
        name="深度参考", type=bpy.types.Object,
        description="取指定物体原点的相机轴向深度，留空自动取源网格包围盒中心")

    shade_enabled: bpy.props.BoolProperty(
        name="灯光影响", description="根据当前视图层灯光和面法线进行两档上色，无灯时保留填充色",
        default=False, update=_fill_updated,
    )
    shadow_enabled: bpy.props.BoolProperty(
        name="物体间硬阴影", default=False,
        description="将其他网格的投影绘制到当前填充。按灯光中心计算，增加同步耗时，无自身投影",
    )
    shadow_mix: bpy.props.FloatProperty(
        name="阴影混色", description="0 使用接收物的填充色，1 乘以被遮挡灯光的综合色",
        default=1., min=0., max=1., subtype='FACTOR',
    )
    shadow_factor: bpy.props.FloatProperty(
        name="阴影亮度", default=.35, min=0., max=1., subtype='FACTOR',
    )
    light_gain: bpy.props.FloatProperty(
        name="光照增益", description="缩放所有灯光的贡献，不修改原灯光",
        default=1., min=0., soft_max=4., max=1000., precision=3,
    )
    light_mode: bpy.props.EnumProperty(
        name="亮部计算",items=(
            ('THRESHOLD','亮度阈值','按漫反射光照强度划分亮暗'),
            ('COVERAGE','最大覆盖','所有正面且在灯光照射范围内的区域为亮部，功率控制亮面亮度'),
        ), default='THRESHOLD',
    )
    shade_normals: bpy.props.EnumProperty(
        name="明暗法线", items=(
            ('MESH','跟随网格','使用网格自身的平滑着色与锐边'),
            ('SMOOTH','平滑','按顶点法线插值，在面内生成明暗分界'),
            ('FLAT','平面','每个原始多边形只计算一次受光'),
        ), default='MESH',
    )
    shade_threshold: bpy.props.FloatProperty(
        name="明暗阈值", description="受光强度达到此值的面归入亮部，越高则暗部越多",
        default=.5, min=0., soft_max=1., max=100., precision=3,
    )
    shade_mix: bpy.props.FloatProperty(
        name="暗部混色", description="暗部按固有色乘灯光色的比例。白光保留原色",
        default=1., min=0., max=1., subtype="FACTOR",
    )
    light_mix: bpy.props.FloatProperty(
        name="亮部混色", description="亮部按固有色乘灯光色的比例。设为 1 时只反射灯光中已有的颜色通道",
        default=1., min=0., max=1., subtype="FACTOR",
    )

    shade_factor: bpy.props.FloatProperty(
        name="暗部亮度",
        description="混色后调整暗部亮度，使用自定义色带时由色带决定亮度",
        default=0.5,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )

    # 内部存储；外部统一通过 settings 属性访问（会按需创建）
    style_settings: bpy.props.PointerProperty(
        name="风格",
        type=ArtLineStyleSettings,
    )

    @property
    def settings(self):
        """风格参数（永远不会是 None）。

        注意：PropertyGroup 的嵌套 PointerProperty 如果是 None，
        直接读它下面的属性会抛 AttributeError，
        所以这里统一做一个兜底。
        """

        settings = self.style_settings

        if settings is None:
            settings = ArtLineStyleSettings()

        return settings

    @settings.setter
    def settings(self, value):

        self.style_settings = value

    revision: bpy.props.IntProperty(
        name="参数版本",
        description=(
            "参数变化计数器（同步器也会直接比较参数签名，"
            "这个字段留给脚本 / 外部调用触发重算）"
        ),
        default=0,
    )

# ============================================================
# 注册
# ============================================================

classes = (
    ArtLineStyleSettings,
    ArtLineExcludedLight,
    ArtLineSyncSettings,
    ArtLineProperties,
)


def register():

    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.Scene.art_line_sync = bpy.props.PointerProperty(type=ArtLineSyncSettings)
    bpy.types.Scene.art_lines = bpy.props.CollectionProperty(type=ArtLineProperties)
    bpy.types.Scene.art_line_target = bpy.props.PointerProperty(
        type=bpy.types.Object, name="线条画", poll=poll_source_object, options={'SKIP_SAVE'})
    bpy.types.Scene.art_line = bpy.props.PointerProperty(
        type=ArtLineProperties,
    )


def unregister():

    try:
        del bpy.types.Scene.art_line_target
        del bpy.types.Scene.art_line_sync
        del bpy.types.Scene.art_lines
        del bpy.types.Scene.art_line
    except Exception:
        pass

    for cls in reversed(classes):

        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
