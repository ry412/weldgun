"""焊枪自动摆放算法服务（单文件版）。

统一入口 run(data)：C# 通过 pythonnet 直接调用，本地测试也走它。
  - data = 完整 JSON 字符串（'{' 开头）→ 线上运行：纯计算，返回结果 JSON 字符串；
  - data = 「算法传入.json」文件路径    → 本地测试：打印过程信息，
    结果 JSON 保存到数据同级的 weldgun_run/。

离线预热（千把级枪库必备）：python weldgun.py preheat 算法传入.json [缓存目录] [进程数]
  提前把全枪库的切片轮廓并行算入磁盘缓存，正式运行全部命中——命中时连枪 STL
  都不加载（几何统计随缓存读出），枪库初始化从「每把数秒」降到毫秒级。

C# 侧（pythonnet）用法：
  dynamic wg = Python.Import("weldgun");
  string resultJson = wg.run(inputJson);   // inputJson 为测试数据序列化字符串

线上输出契约（run 返回的 JSON 字符串，统一信封结构——字段恒存在，C# 强类型友好）：
  {"status": "ok | partial | error",      # 汇总：任一序 error → error；
                                          # 否则任一序 partial → partial；否则 ok
   "results": {"<工序ID>": {"status": "ok | partial | error",
                            "result": {"placements": {"<焊点id>": {"gun": "<枪型号>",
                                                                   "transform": [行主序 4×4，16 数]}},
                                       "uncovered_points": [...]},  # 仅 partial 时出现
                            "error": null | {"code", "message"}}},  # 单序失败时非空
   "error": null | {"code", "message"}}   # 整体级错误（JSON 解析/契约校验），此时 results={}
  message 恒为字符串；transform：枪体 STL 系 → 钣金世界系，C# 直接应用即可。
  工序间错误隔离：一序失败只影响该序，其他序照常返回。
  （可行性掩码、分组、耗时等诊断信息只在本地测试的控制台打印，不进线上输出。）

模块地图：
  ContractIO         契约层：JSON 输入校验 / 输出序列化
  SubsetContext      焊点局部子集查询上下文
  PartIndex          钣金空间索引
  GunGeometry        枪体几何：标定、包络、切片轮廓
  Transforms         位姿变换
  FeasibilityEngine  可行性引擎：姿态掩码矩阵
  MaskOps            掩码统计工具
  SelectionSolver    选型求解：最小集合覆盖 + 打分（单序）
  GlobalSelectionSolver 多序全局选型：全线总枪数最小的集合覆盖（位掩码
                     精确搜索 + 贪心兜底，预算 global_budget→global_budget_max）
  PlacementSolver    分组与摆向优化
  VizExporter        可视化导出（定位 STL + 三视角 PNG，仅本地测试）
  Pipeline           任务流水线分发
  Adapter            C#「算法传入.json」→ 契约适配

约定（默认值，待 C#/设计师确认后可改配置，不改代码）：
- 单位：mm
- 规范系：原点 = 两电极中点（焊点接触处），+Z = 接近轴（电极连线方向，指向长臂侧）；
  头部方向：C 枪 = +Z（头在长臂之上，沿接近轴），X 枪 = +X（垂直接近轴）
- 枪体标定：calibration.rotation（3×3 纯旋转，枪体系 → 规范系），Adapter 按枪型填入
- 焊点法向：上游提供未定向法向，由地面法向定号（无地面法向时按输入方向直接使用）
- 钣金：同一工序的全部 STL 拼接为一个网格参与干涉检测（不布尔并集，只拼面片）
- 安全间隙：clearance_mm（默认 10mm）在离线预热时并入膨胀焊枪网格；
  正式运行仅将膨胀枪轮廓与原始钣金做定长射线求交，不膨胀钣金子集
- 枪轮廓离线预处理：枪条目可带 npz_path（C# 原始数据里叫「焊枪切片路径」，
  旧名字段「NPZ路径」兼容）——
  直接读离线切好的轮廓（npz 内嵌参数签名，与当前参数不符自动回退实时切片），
  跳过 STL 加载与切片；过渡期另有固定目录机制（顶部 GUN_NPZ_DIR）
- 枪型硬优先：法向与地面法向无向夹角 ≤30° 的焊点先检 C，否则先检 X；
  偏好枪型全部失败才回退另一枪型，枪型优先于枪数，回退后仍可合枪
- X 枪双姿态与人工操作约束：正放及绕局部 X 翻转180°的倒放分别做360°检测，
  正倒放均执行枪头与地面法向90°限制。喉深或喉宽≥350mm 的大 X 默认再按
  焊点法向30°限制；根级 JSON「是否允许大型X枪竖直摆放」为 true 时解除该限制。
  无地面法向时不启用地面角度过滤；C/special 不开放倒放位段
- 枪库漏斗（大枪库效率，funnel_enabled 开关，默认开）：
  等价类分桶（同枪型内喉深/喉宽按 gun_class_tol_mm 取整，代表先行、后备递补；
  静臂高度不参与等价类划分）
  + 共享检查序（小枪优先、偏好枪型整组先行）+ 逐点早停（找到 funnel_top_k 把可行枪
  即停）+ 单序选型失败先定向补齐高潜力枪、再自动加倍加深（最坏退化为全量扫描）；
  枪几何懒加载
- 多序全局选型（≥2 个 full_pipeline 工序时入口自动启用，见 Pipeline.run_multi）：
  各序独立可行性 → 逐序初选 → 跨序候选同步轮（任一序看中的枪在其余序全部
  焊点补检，必跑）→ 全局集合覆盖（全线总枪数最小，预算 global_budget →
  global_budget_max 逐档放宽，每序 max_guns 上限取消、允许 4+0 分布）→
  仍超预算/有未覆盖点时各序漏斗 top_k 加倍（封顶 funnel_top_k_max）并再同步
  重解；单序/含非 full_pipeline 任务走原逐序复用池路径，行为不变
- 可视化（仅本地测试）：每个焊点导出 定位后焊枪 STL（导 UG 对照）+ 三视角 PNG
  （钣金子集/焊枪真实网格/碰撞轮廓线段叠加），存 weldgun_run/viz_*/
"""
from __future__ import annotations

import gc
import hashlib
import html
import itertools
import json
import multiprocessing as mp
import os
import pickle
import re
import sys
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import trimesh
import open3d as o3d
from scipy import ndimage
from scipy.spatial import cKDTree
from sklearn.cluster import DBSCAN

TIP_EXEMPT_R = 20.0   # 电极接触区豁免半径 mm（xy 径向，params.tip_exempt_mm 可覆盖）
TIP_EXEMPT_Z = 12.0   # 豁免区 Z 向半高 mm（params.tip_exempt_z_mm 可覆盖）：
                      # 只在电极尖端附近豁免。旧版是沿 Z 轴的无限圆柱，电极杆/臂根
                      # 轮廓会被整段丢掉——短臂/长臂穿薄板漏检的主因之一

# 全方向初筛中心线模型：语义与盒式线框相反——初筛线段严格位于枪体内部
# 深处（距表面 ≥ max(COARSE_INSET, δ)），钣金命中中心线 = 已穿透枪体 = 必干涉，
# 该方向直接判非法、不打精细射线；初筛通过的方向才做二轮精细复核。
# 初筛绝不会误杀合法方向（线在实体内，命中即真实穿透）；漏初筛只是多打
# 精细射线，不影响正确性。每方向初筛代价 ≈ (COARSE_LINES×COARSE_LEVELS
# + COARSE_CROSS)×COARSE_BOXES + 3×noncritical_boxes ≈ 200 条射线。
# 关键区分簇用面心 kd 二分，每簇 PCA 中带面铺三维网格线束：带面法向
# COARSE_LEVELS 层 × 带面内轴 COARSE_LINES 条纵线 + 中带面 COARSE_CROSS
# 条横线（钣金切面与带面的交线无论走向、无论浅穿哪一层都会碰上网格）；
# 非关键区每分段 2 纵 1 横单层。STL 不封闭时占用查询失效 → 自动退回纯
# 精细检测（安全退化）。0 = 关闭初筛（每方向都打精细轮廓射线）
COARSE_BOXES = 12
COARSE_INSET = 3.0    # 中心线距枪体表面的最小深度 mm：≥ 切片间距 δ 保证
                      # 初筛命中的穿透深度必被精细轮廓检出（不会误剔除）
COARSE_LINES = 4      # 每簇每层带面的纵向网格线条数（带面内轴等距）
COARSE_LEVELS = 3     # 每簇带面法向的层数（等距分位，浅层穿透也能兜住）
COARSE_CROSS = 3      # 每簇中带面横向网格线条数（与纵向交叉，堵纵向平行漏缝）

# 精细轮廓动态重排：每把枪在本进程内累计完成 N 个「含精细方向的格子」后，
# 按各线段的实际条件命中率稳定降序重排。顺序不写 NPZ、不进可行性缓存，
# 多进程 worker 各自学习；N 可试 2/4/8，0 = 关闭重排（仍保留分块提前退出）。
FINE_REORDER_EVERY_CELLS = 4
# 本地新旧精细路径抽样双跑：0 = 关闭；N > 0 = 首个及其后每 N 个含精细方向
# 的格子，用原「全量轮廓一次检测」重算并逐方向断言一致。双跑不计入性能统计。
FINE_DUAL_RUN_SAMPLE = 0

# 单序选型失败后的定向补检：依次扩大高潜力候选枪数量，每轮补检后重试选型；
# 全部失败再回退原 top_k 均匀加深。多序全局模式仍由原跨序同步/加深流程处理。
CANDIDATE_DEEPEN_LIMITS = (8, 16, 32)

# 主方案定枪后的替换候选：按实际分配的原枪分组，每组最多返回十把
# 「同枪型、三维尺寸不小于原枪、尺寸增量尽量小」的可行候选。
REPLACEMENT_CANDIDATE_LIMIT = 10

# ============ 全局开关 ============
# 逐焊点可摆放焊枪调试：默认关闭。开启后在诊断阶段打印并写入 debug JSON；
# 只列已检测且掩码非零的枪，未检测格仍是未知，不能解释为不可摆放。
DEBUG_POINT_FEASIBLE_GUNS = False

# 可视化总开关（仅本地测试生效，线上 run() 从不出图）。
# 出图是逐焊点 matplotlib 渲染，大钣金下耗时可能超过计算；当前为漏检排查
# 临时开启，排查结束后改回 False。线上 run() 始终不出图。
VIZ_ENABLED = True

# 边缘导引 2D 俯视图开关（仅本地测试生效）：钣金投影轮廓 + 焊点 +
# 朝外导引箭头，一张 PNG/工序，开销很小（栅格图，不渲染 3D），默认开。
GUIDE_VIZ_ENABLED = True

# 边缘导引功能总开关（选型导引偏好 + 摆向导引奖励 + 朝外方向 + 2D 俯视图）。
# False = 整个 2D 方向功能不生效，行为与该功能加入前完全一致（排查对照用）
GUIDE_ENABLED = True

# 简化后枪体轮廓导出目录（排查轮廓简化质量用）：每把已加载的枪导出
#   {枪id}_contour.obj  线框 OBJ（v+l 元素），可与原始 STL 在 MeshLab/Blender
#                       里叠加对比——轮廓应紧贴枪体表面、无缺失部位
#   {枪id}_contour.png  XY/XZ/YZ 三视图线框，快速肉眼核对
# 坐标均为规范系（原点=电极中点，+Z=接近轴）。空字符串 = 不导出。
# 默认关闭：逐把已加载枪导出 OBJ+三视图 PNG 是隐藏耗时大头（曾占 180s 总耗时
# 中的 ~130s），仅在排查轮廓简化质量时临时改回 "./gun_contours"
GUN_CONTOUR_DUMP_DIR = ""

# 【过渡期机制】离线预处理轮廓文件的固定目录：Adapter 给每把枪填
# npz_path = <该目录>/<枪id>.npz（文件存在才填）；JSON 枪条目自带
# 「焊枪切片路径」（二开线上字段，旧名「NPZ路径」兼容）时优先用 JSON 的。
# 默认 ./gun_npz，与离线预处理脚本 weldgun_preheat.py 的默认输出目录一致——
# 本地跑完脚本即生效。
# 待二开在 JSON 输入里稳定提供切片路径后，把本常量改为 "" 即彻底关闭固定路径读取。
GUN_NPZ_DIR = "./gun_npz"
# 枪型硬优先：焊点法向与地面法向夹角 ≤30°（点积绝对值 ≥ cos30°）→ 先检 C 枪
# （C 枪摆放时两电极垂直地面）；其余先检 X 枪。偏好枪型全部失败才允许回退，
# 该逐点资格限制优先于枪数；回退后仍可在单序/多序选型中合枪。
_PREFER_C_DOT = float(np.cos(np.radians(30.0)))
# X 枪双姿态与人工操作约束：正放之外，允许绕规范系局部 X 轴翻转 180°；
# 大 X 枪按焊点法向与地面法向的无向夹角判定，不再使用局部 Y 轴。
# 夹角 >30° 时，该点上的大 X 正放/倒放全部排除；≤30° 才继续检查枪头及碰撞。
X_LARGE_DIMENSION_MM = 350.0
X_LARGE_MAX_NORMAL_ANGLE_DEG = 30.0
X_HEAD_MAX_GROUND_ANGLE_DEG = 90.0
_X_LARGE_MIN_ABS_NORMAL_DOT = float(np.cos(np.radians(X_LARGE_MAX_NORMAL_ANGLE_DEG)))
_X_HEAD_MIN_UP_DOT = float(np.cos(np.radians(X_HEAD_MAX_GROUND_ANGLE_DEG)))
_X_ANGLE_EPS = 1e-9


# =====================================================================
# 契约层（原 contract.py）
# =====================================================================

@dataclass
class WeldPoint:
    id: int
    position: list[float]                # [x, y, z] mm
    normal: list[float]                  # 上游提供的未定向法向（正负由地面法向定）


@dataclass
class GunSpec:
    id: str
    kind: str                             # "C" / "X" / "special"
    throat_depth: float                   # 喉深 mm
    throat_width: float                   # 喉宽 mm
    short_arm: float                      # 短臂距离 mm
    stl_path: Optional[str] = None        # 枪体 STL（必填；缺失在校验期报错）
    # 离线预处理的轮廓 npz（可选，weldgun_preheat.py 生成）：提供且参数签名
    # 匹配时直接读轮廓+几何统计，跳过 STL 加载与切片；签名不符/文件缺失
    # 回退实时切片并打印警告
    npz_path: Optional[str] = None
    # 标定：枪体系 → 规范系。rotation 为 3×3 纯旋转（首选）；tip_offset 为接触点平移
    calibration: dict = field(default_factory=lambda: {"tip_offset": [0, 0, 0],
                                                       "rotation": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]})
    priority: float = 1.0                 # 通用性优先级（越大越常用），选型打分用


@dataclass
class Params:
    clearance_mm: float = 10.0  # 枪-钣金安全间隙：离线预热时沿外向法向膨胀
                                # 焊枪网格并重新切片；正式运行使用原始钣金。
                                # 安全间隙调大时需同步检查 tip_exempt_mm，防电极侧误报
    directions: int = 36            # 细方向数（摆角分辨率 = 360°/directions；
                                    # 设计曾确认 72=5°/向，现试验 36=10°/向，
                                    # 窄合法窗检出能力随之下降）
    coarse_directions: int = 12     # 粗方向数：选型/漏斗先用粗采样（30°/向），
                                    # 必须整除 directions，否则退化为单级全方向
    refine_legal_max: int = 2       # 粗掩码合法方向数 ≤ 该值的格子自动加密到
                                    # 全方向（窄合法窗会被粗采样漏掉，是
                                    # 「明显有解却排不出」的一类来源）
    slice_step_mm: float = 3.0      # 切片间距 δ；漏检上界 = δ/2 的浅穿透。
                                    # 降精度提速试验：原 2.0，效果不好回退
    contour_segs_budget: int = 10000  # 单枪轮廓线段数预算：超出时稀疏经线网
                                      # （采样间距 ×2/×4/×8，上限 8×δ）。
                                      # 只动经线、不动 DP 容差——纬线简化偏差
                                      # 恒定 ≤ contour_tol_mm。经线过稀会扩大
                                      # 直接穿透及近水平钣金间隙的漏检风险，慎用或设 0
                                      # 0 = 不设预算（恢复旧行为）
    fine_chunk_size: int = 2048       # 精细轮廓每块线段数：方向组逐块检测，当前块
                                      # 命中的方向立即淘汰，不再发射后续块射线。
                                      # 只改调度顺序，不改线段集合与命中语义。
    tail_margin_mm: float = 25.0    # 球形尾部切除余量：距电极中点的 3D 距离超过
                                    # r_max + 2×clearance + 15 + tol + 该余量 的
                                    # 枪体部位任何摆姿都进不了钣金子集球，
                                    # 直接切除零风险（原理见 _region_split_contours）
    noncritical_boxes: int = 4      # 关键区外（头部/尾部）的建模方式：头部干涉
                                    # 钣金有实际案例，不能整体无视——0 = 直接丢弃；
                                    # N ≥ 1 = 沿枪体生长主轴等分 N 段，每段一个
                                    # AABB 盒（12 棱边 + 12 面对角线）保守包围：
                                    # 比单一大盒贴合枪体、误报少；只误报不漏检
    contour_tol_mm: float = 0.1     # 轮廓 DP 合并容差：轮廓与真实表面偏差 ≤ 该值。
                                    # 不额外扩大安全间隙，≤0.1mm 轮廓内缩
                                    # 不补偿，风险可忽略
    tip_exempt_mm: float = TIP_EXEMPT_R   # 电极接触区豁免半径（xy 径向）
    tip_exempt_z_mm: float = TIP_EXEMPT_Z # 豁免区 Z 向半高（枪侧轮廓）
    subset_share_mm: float = 300.0        # 相近焊点共享局部子集的距离阈值（0=不共享）
    workers: int = 1
    max_guns: int = 3             # 单序选型的枪数上限；多序全局模式（run_multi）
                                  # 下取消该上限，由全局预算接管（允许 4+0 分布）
    global_budget: int = 3        # 多序全局选型：全线总枪数目标预算（各序合计）。
                                  # 从该值起逐档放宽到 global_budget_max，
                                  # 第一档能全覆盖即定案
    global_budget_max: int = 5    # 多序预算自动放宽上限（如 3→4→5）；超过仍
                                  # 盖不住/超预算 → 各序漏斗加深（top_k 加倍，
                                  # 封顶 funnel_top_k_max）+ 跨序再同步后重解
    funnel_top_k_max: int = 8     # 多序全局模式下漏斗加深封顶（首轮=funnel_top_k；
                                  # 单序模式不设此限，加深到队列穷尽为止）
    funnel_enabled: bool = True   # 枪库漏斗总开关：等价类去重 + 逐点早停 + 渐进加深；
                                  # 选型失败时最坏仍会加深到全量扫描，不误报不可覆盖
    funnel_top_k: int = 4        # 枪库漏斗：每焊点找到 K 把可行枪即停（选型失败自动加倍
                                 # 加深，最坏退化为全量扫描，不误报不可覆盖）
    gun_class_tol_mm: float = 15.0  # 枪库等价类分桶容差：只在同枪型内比较喉深/喉宽，
                                    # 按该容差取整归桶；静臂高度不参与等价类划分
    group_alpha: float = 1.0              # 分组：空间距离权重
    group_beta: float = 40.0              # 分组：法向夹角权重（mm 等效）
    group_eps: float = 120.0              # DBSCAN 邻域半径（mm，特征归一化后）
    cache_dir: str = "./cache"
    guide_cone_deg: float = 30.0    # 边缘导引锥半角：摆向与钣金边缘朝外方向
                                    # 夹角 ≤ 该值视为"沿导引方向"，选型/摆向给优先
    guide_grid_mm: float = 2.0      # 俯视图栅格边长（mm）；栅格过密自动放粗
    guide_hole_mm: float = 500.0    # 内部空缺保留阈值：空缺的 u/v 两个方向跨度
                                    # 都 ≥ 该值才算有效边界（能摆下数把焊枪的
                                    # 大开口），否则填掉不参与边界计算
    guide_smooth_mm: float = 100.0  # 轮廓简化尺度：窄于该值的凹陷（含与外侧
                                    # 连通的小海湾）填平、窄凸出/薄边削掉，
                                    # 只留大致轮廓；0 = 不平滑
    guide_bonus_mm: float = 50.0    # 摆向聚类时"沿导引方向"的奖励（mm 等效，
                                    # 只用来打破近似平局——聚类差异大于该值时
                                    # 仍以聚类为准，即"聚类优先"）
    verify_final: bool = False      # 已停用：仅为兼容旧 JSON 输入保留，不参与计算
    allow_large_x_vertical: bool = False  # 大型 X 枪竖直摆放例外；true 仅解除大 X
                                          # 焊点法向30°限制，枪头90°和碰撞规则不变


@dataclass
class TaskInput:
    task: str                             # full_pipeline / feasibility_only / select_only
    part: dict                            # {"stl_paths": [同序全部钣金 STL...], "sha256": 可空}
    guns: list[GunSpec]
    weld_points: list[WeldPoint]
    params: Params
    constraints: dict = field(default_factory=dict)  # 用户硬约束：groups / fixed 等
    ground_normal: list | None = None     # 地面法向(真实坐标系,朝上指)；姿态择优用,可空
    ground_point: list | None = None      # 「焊枪允许的最低点」：地面平面上一点，可空


class ContractError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


class ContractIO:
    """JSON 输入输出契约：与 C# 侧约定的数据格式在此集中定义与校验。
    运输方式（JSON 文件 / 其他）变化时，本契约不变。"""

    @staticmethod
    def sha256_file(path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def sha256_files(paths: list[str]) -> str:
        """多文件联合哈希：逐文件 sha256 按顺序拼接后再哈希（同序多钣金）。"""
        return hashlib.sha256("|".join(ContractIO.sha256_file(p)
                                       for p in paths).encode()).hexdigest()

    @staticmethod
    def load_input(path: str) -> TaskInput:
        with open(path, "r", encoding="utf-8") as f:
            return ContractIO.parse_input(json.load(f))

    @staticmethod
    def parse_input(raw: dict) -> TaskInput:
        errors = ContractIO.validate(raw)
        if errors:
            raise ContractError(errors)
        ground_point = raw.get("ground_point")
        if isinstance(ground_point, dict):
            ground_point = [ground_point["X"], ground_point["Y"], ground_point["Z"]]
        if ground_point is not None:
            ground_point = [float(v) for v in ground_point]
        return TaskInput(
            task=raw["task"],
            part=raw["part"],
            guns=[GunSpec(**g) for g in raw["guns"]],
            weld_points=[WeldPoint(**w) for w in raw["weld_points"]],
            params=Params(**raw["params"]),
            constraints=raw.get("constraints", {}),
            ground_normal=raw.get("ground_normal"),
            ground_point=ground_point,
        )

    @staticmethod
    def validate(raw: dict) -> list[str]:
        errs = []
        if raw.get("task") not in ("full_pipeline", "feasibility_only", "select_only"):
            errs.append(f"未知 task: {raw.get('task')}")
        part = raw.get("part", {})
        stls = part.get("stl_paths") or []
        if not stls:
            errs.append("钣金 STL 列表为空（part.stl_paths）")
        for stl in stls:
            if not os.path.isfile(stl):
                errs.append(f"钣金 STL 不存在: {stl}")
        if part.get("sha256") and stls and all(os.path.isfile(s) for s in stls):
            if ContractIO.sha256_files(stls) != part["sha256"]:
                errs.append("钣金 STL 哈希不匹配（文件可能已被覆盖）")
        if not raw.get("guns"):
            errs.append("枪库为空")
        for g in raw.get("guns", []):
            gstl = g.get("stl_path")
            if not gstl or not os.path.isfile(gstl):
                errs.append(f"焊枪 {g.get('id')} 的 STL 不存在: {gstl}")
            gnpz = g.get("npz_path")
            if gnpz and not os.path.isfile(gnpz):
                errs.append(f"焊枪 {g.get('id')} 的轮廓文件不存在: {gnpz}")
        for i, w in enumerate(raw.get("weld_points", [])):
            if "position" not in w or len(w["position"]) != 3:
                errs.append(f"焊点[{i}] 缺少 position")
            n = w.get("normal")
            if n is None or len(n) != 3:
                errs.append(f"焊点[{i}] 缺少 normal（3 维）")
            elif np.linalg.norm(np.asarray(n, dtype=float)) < 1e-9:
                errs.append(f"焊点[{i}] normal 是零向量")
        if not raw.get("weld_points"):
            errs.append("焊点列表为空")
        gn = raw.get("ground_normal")
        if gn is not None:
            try:
                gn_arr = np.asarray(gn, dtype=float)
                if gn_arr.shape != (3,) or not np.isfinite(gn_arr).all():
                    errs.append("地面法向 ground_normal 应为 3 个有限数值")
                elif np.linalg.norm(gn_arr) < 1e-9:
                    errs.append("地面法向 ground_normal 是零向量")
            except (TypeError, ValueError):
                errs.append("地面法向 ground_normal 应为 3 个有限数值")
        gp = raw.get("ground_point")
        if gp is not None:
            if gn is None:
                errs.append("提供地面点 ground_point 时必须同时提供地面法向 ground_normal")
            try:
                if isinstance(gp, dict):
                    gp = [gp["X"], gp["Y"], gp["Z"]]
                gp_arr = np.asarray(gp, dtype=float)
                if gp_arr.shape != (3,) or not np.isfinite(gp_arr).all():
                    errs.append("地面点 ground_point 应为 3 个有限数值")
            except (KeyError, TypeError, ValueError):
                errs.append("地面点 ground_point 应为 {X,Y,Z} 或 3 个有限数值")
        return errs

    @staticmethod
    def make_output(task: str, status: str, result: dict,
                    diagnostics: dict | None = None, timing: dict | None = None,
                    error: dict | None = None) -> dict:
        return {
            "task": task,
            "status": status,             # ok / partial / error
            "result": result,
            "diagnostics": diagnostics or {},
            "timing": timing or {},
            "error": error,
        }

    @staticmethod
    def save_output_atomic(path: str, payload: dict) -> None:
        """先写临时文件再改名，避免 C# 读到写了一半的 JSON。"""
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    @staticmethod
    def slim(out: dict) -> dict:
        """提炼 C# 二开需要的最小契约：每个焊点的枪型号 + 摆放矩阵。
        诊断与计时不写入文件（本地测试在控制台打印）。"""
        res = out.get("result") or {}
        placements = {}
        for pid, T in (res.get("transforms") or {}).items():
            placements[str(pid)] = {"gun": (res.get("assignment") or {}).get(str(pid)),
                                    "transform": T}
        slim_res = {"placements": placements}
        if res.get("uncovered_points"):
            slim_res["uncovered_points"] = res["uncovered_points"]
        if res.get("message"):
            slim_res["message"] = res["message"]
        if "recommendations" in res:
            slim_res["recommendations"] = res["recommendations"]
        memory_summary = (out.get("diagnostics") or {}).get("memory_summary")
        if memory_summary:
            # 线上只保留轻量摘要；完整阶段表、worker 表和时间序列仅写本地报告。
            slim_res["memory_summary"] = {
                k: memory_summary.get(k) for k in (
                    "scope", "duration_s", "sample_count", "final_rss_mb",
                    "process_peak_rss_mb", "max_rss_stage", "max_rss_stage_mb",
                    "worker_count", "worker_peak_max_mb")
            }
        return {"status": out.get("status"),
                "result": slim_res,
                "error": out.get("error")}


# =====================================================================
# 几何服务
# 对上层只暴露两个能力：局部子集、枪体几何（变换/包络/切片轮廓）。
# 干涉判定：离线膨胀焊枪网格并生成初筛/精细轮廓，正式运行与原始钣金
# 局部子集做定长射线求交；命中统一表示穿透或安全间隙不足。
# =====================================================================

class _AABBTree:
    """三角面 AABB 二叉树：用于提取焊点局部钣金子集。

    不再用「面心 KDTree + 全局最大面片半径」取子集。后者会被单个超大
    三角面放大所有查询半径，并一次返回大量无效邻居；这里按节点包围盒
    遍历，只返回真正与查询区域相交的候选面片，且不构造全量邻居列表。
    """

    _LEAF_SIZE = 32
    _CHUNK = 200_000

    def __init__(self, tri_min: np.ndarray, tri_max: np.ndarray,
                 centers: np.ndarray, radii: np.ndarray):
        self.tri_min = np.asarray(tri_min, dtype=float)
        self.tri_max = np.asarray(tri_max, dtype=float)
        self.centers = np.asarray(centers, dtype=float)
        self.radii = np.asarray(radii, dtype=float)
        n = len(self.centers)
        left: list[int] = []
        right: list[int] = []
        starts: list[int] = []
        counts: list[int] = []
        order_parts: list[np.ndarray] = []
        ordered_size = 0

        def build(idx: np.ndarray) -> int:
            nonlocal ordered_size
            node = len(left)
            left.append(-1)
            right.append(-1)
            starts.append(-1)
            counts.append(-1)
            if len(idx) <= self._LEAF_SIZE:
                starts[node] = ordered_size
                counts[node] = len(idx)
                order_parts.append(idx)
                ordered_size += len(idx)
                return node
            c = self.centers[idx]
            span = c.max(axis=0) - c.min(axis=0)
            axis = int(np.argmax(span))
            if span[axis] <= 1e-12:       # 面心全同，继续二分不会收敛
                starts[node] = ordered_size
                counts[node] = len(idx)
                order_parts.append(idx)
                ordered_size += len(idx)
                return node
            mid = len(idx) // 2
            values = c[:, axis]
            part = np.argpartition(values, mid)
            li = build(idx[part[:mid]])
            ri = build(idx[part[mid:]])
            left[node], right[node] = li, ri
            return node

        if n:
            build(np.arange(n, dtype=np.int64))
        self._left = np.asarray(left, dtype=np.int32)
        self._right = np.asarray(right, dtype=np.int32)
        self._starts = np.asarray(starts, dtype=np.int64)
        self._counts = np.asarray(counts, dtype=np.int64)
        self._order = (np.concatenate(order_parts) if order_parts else
                       np.zeros(0, dtype=np.int64))
        self._node_min = np.zeros((len(left), 3), dtype=float)
        self._node_max = np.zeros((len(left), 3), dtype=float)
        for node in range(len(left) - 1, -1, -1):
            if self._counts[node] >= 0:
                idx = self._order[self._starts[node]:
                                  self._starts[node] + self._counts[node]]
                self._node_min[node] = self.tri_min[idx].min(axis=0)
                self._node_max[node] = self.tri_max[idx].max(axis=0)
            else:
                li, ri = self._left[node], self._right[node]
                self._node_min[node] = np.minimum(self._node_min[li],
                                                  self._node_min[ri])
                self._node_max[node] = np.maximum(self._node_max[li],
                                                  self._node_max[ri])

    @classmethod
    def from_mesh(cls, vertices: np.ndarray, faces: np.ndarray):
        """分块计算面心、逐面半径和 AABB，避免驻留完整 triangles 临时数组。"""
        v = np.asarray(vertices)
        f = np.asarray(faces)
        n = len(f)
        centers = np.empty((n, 3), dtype=float)
        radii = np.zeros(n, dtype=float)
        tri_min = np.empty((n, 3), dtype=float)
        tri_max = np.empty((n, 3), dtype=float)
        for s in range(0, n, cls._CHUNK):
            tv = v[f[s:s + cls._CHUNK]].astype(np.float64)
            c = tv.mean(axis=1)
            centers[s:s + cls._CHUNK] = c
            radii[s:s + cls._CHUNK] = np.sqrt(
                ((tv - c[:, None, :]) ** 2).sum(axis=2)).max(axis=1)
            tri_min[s:s + cls._CHUNK] = tv.min(axis=1)
            tri_max[s:s + cls._CHUNK] = tv.max(axis=1)
        return cls(tri_min, tri_max, centers, radii)

    def query_aabb(self, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
        """返回 AABB 与查询盒相交的面片索引；结果是精确候选、无全量扫描。"""
        if not len(self._order):
            return np.zeros(0, dtype=np.int64)
        lo = np.asarray(lo, dtype=float)
        hi = np.asarray(hi, dtype=float)
        stack = [0]
        out: list[np.ndarray] = []
        while stack:
            node = stack.pop()
            if (np.any(self._node_max[node] < lo)
                    or np.any(self._node_min[node] > hi)):
                continue
            count = self._counts[node]
            if count >= 0:
                start = self._starts[node]
                out.append(self._order[start:start + count])
            else:
                stack.append(self._left[node])
                stack.append(self._right[node])
        if not out:
            return np.zeros(0, dtype=np.int64)
        idx = np.concatenate(out)
        keep = np.all(self.tri_max[idx] >= lo, axis=1) & np.all(
            self.tri_min[idx] <= hi, axis=1)
        return idx[keep]

    def query_sphere(self, point: np.ndarray, radius: float) -> np.ndarray:
        """返回 AABB 与球相交的面片；大三角面不依赖面心是否落入球内。"""
        if not len(self._order) or radius < 0:
            return np.zeros(0, dtype=np.int64)
        p = np.asarray(point, dtype=float)
        r2 = float(radius) ** 2
        stack = [0]
        out: list[np.ndarray] = []
        while stack:
            node = stack.pop()
            nearest = np.clip(p, self._node_min[node], self._node_max[node])
            if float(((nearest - p) ** 2).sum()) > r2:
                continue
            count = self._counts[node]
            if count >= 0:
                start = self._starts[node]
                out.append(self._order[start:start + count])
            else:
                stack.append(self._left[node])
                stack.append(self._right[node])
        if not out:
            return np.zeros(0, dtype=np.int64)
        idx = np.concatenate(out)
        nearest = np.clip(p[None, :], self.tri_min[idx], self.tri_max[idx])
        keep = ((nearest - p[None, :]) ** 2).sum(axis=1) <= r2
        return idx[keep]


class SubsetContext:
    """焊点局部原始钣金子集；安全间隙已离线并入焊枪碰撞轮廓。"""

    def __init__(self, subset: trimesh.Trimesh):
        self.subset = subset
        if len(subset.faces) > 0:
            self.scene = _make_closest_scene(
                np.asarray(subset.vertices, dtype=float),
                np.asarray(subset.faces))
        else:
            self.scene = None


class PartIndex:
    """钣金空间索引：同序面片拼接后建立逐三角面 AABB 树。"""

    # 分块大小：大网格（几十万面）统计/建索引时分块，限制临时内存峰值
    _CHUNK = 200_000

    def __init__(self, stl_paths: list[str]):
        # 同序多块钣金直接拼接成三角面片集合——干涉查询（取子集/射线求交）
        # 只需要面片集合，不做布尔并集：快且无鲁棒性风险。
        # process=False：不合并顶点——射线求交不依赖共享顶点；不连续导出的
        # 大网格（多体顶点直接拷贝拼接）做顶点合并会制造多份全尺寸临时数组，
        # 是大钣金下内存峰值的最大来源之一
        meshes = [trimesh.load(p, force="mesh", process=False) for p in stl_paths]
        mesh = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0]
        # 顶点按 float32 驻留（内存优化：主数组直接减半——多序批次下各序引擎
        # 全程同时驻留，省的是进程峰值；射线求交/距离在 open3d 侧本就转
        # float32，语义等价，坐标精度 ~0.001mm@1m 量级，远小于工艺容差）。
        # 注意：清洗/面心/face_pad 的数值判定仍按块临时上转换 float64 计算，
        # 与旧版逐位一致——float32 下退化面阈值 1e-12 会低于分辨率
        v = np.asarray(mesh.vertices, dtype=np.float32)
        f = np.asarray(mesh.faces)
        n_orig = len(f)

        # ---- 网格清洗：真正移除零面积退化面与含非法坐标(NaN/Inf)的面 ----
        # 不连续导出的 STL（多体网格直接拷贝进一个 mesh）常带这类垃圾面：
        # 零面积面会干扰距离/求交稳定性，NaN 顶点会毒化 Open3D 与 AABB 索引
        drop_degen = np.zeros(n_orig, dtype=bool)
        for s in range(0, n_orig, self._CHUNK):
            tv = v[f[s:s + self._CHUNK]].astype(np.float64)
            cr = np.cross(tv[:, 1] - tv[:, 0], tv[:, 2] - tv[:, 0])
            drop_degen[s:s + self._CHUNK] = (cr * cr).sum(axis=1) <= 1e-12
        v_ok = np.isfinite(v).all(axis=1)
        drop_nan = (~v_ok[f].all(axis=1)) if n_orig else np.zeros(0, dtype=bool)
        drop = drop_degen | drop_nan
        if drop.any():
            mesh.update_faces(~drop)
            mesh.remove_unreferenced_vertices()
            v = np.asarray(mesh.vertices, dtype=np.float32)
            f = np.asarray(mesh.faces)
        # 不驻留 trimesh 网格本体；AABB 树分块建立，保留逐面半径仅供边缘导引。
        del mesh, meshes
        self._vertices = v
        self._faces = f
        self._bvh = _AABBTree.from_mesh(v, f)
        self.tri_centers = self._bvh.centers
        self.face_pad = float(self._bvh.radii.max()) if len(f) else 0.0
        self.centroid = self.tri_centers.mean(axis=0) if len(f) else np.zeros(3)

    def local_subset(self, point: np.ndarray, radius: float,
                     exempt_r: float = 0.0,
                     exempt_points: np.ndarray | None = None,
                     candidate_indices: np.ndarray | None = None,
                     return_indices: bool = False):
        """提取球包络相交的三角面；可复用首次查询索引派生带豁免子集。

        AABB 与球相交即保留，因此大三角面不会因面心在球外而漏取，也不再
        用全局 face_pad 放大查询。candidate_indices 非空时跳过重复树查询。
        """
        idx = (self._bvh.query_sphere(point, radius) if candidate_indices is None
               else np.asarray(candidate_indices, dtype=np.int64).copy())
        # 接触区豁免保持原口径：按面心到簇内各焊点的距离过滤；逐点计算，
        # 不构造 (焊点数 × 面片数) 大矩阵。
        if len(idx) and exempt_r > 0:
            centers_q = (np.asarray(exempt_points, dtype=float).reshape(-1, 3)
                         if exempt_points is not None
                         else np.asarray(point).reshape(1, 3))
            c = self.tri_centers[idx]
            keep = np.ones(len(idx), dtype=bool)
            for q in centers_q:
                keep &= (np.linalg.norm(c - q, axis=1) > exempt_r)
            idx = idx[keep]
        if len(idx) == 0:
            sub = trimesh.Trimesh(vertices=np.zeros((0, 3)),
                                  faces=np.zeros((0, 3), dtype=int),
                                  process=False)
            return (sub, idx) if return_indices else sub
        # 手动裁剪并重映射顶点，不做 watertight/边拓扑检查。
        sel = self._faces[idx]
        uniq, inv = np.unique(sel.reshape(-1), return_inverse=True)
        sub = trimesh.Trimesh(vertices=self._vertices[uniq],
                              faces=inv.reshape(-1, 3), process=False)
        return (sub, idx) if return_indices else sub













def _point_mesh_dist_bruteforce(mesh: trimesh.Trimesh, pts: np.ndarray) -> np.ndarray:
    """旧版点板距算法：逐点遍历全部三角面，仅作 BVH 异常时的安全回退。
    诊断用：焊点应贴在钣金表面上（距离≈0），距离过大说明坐标系/工序配对有误。"""
    if len(mesh.faces) == 0:
        return np.full(len(pts), np.inf)
    tri = mesh.triangles                       # (F,3,3)
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    ab, ac, bc = b - a, c - a, c - b
    n = np.cross(ab, ac)
    nl = np.linalg.norm(n, axis=1)
    okf = nl > 1e-12
    n[okf] /= nl[okf, None]
    d00 = np.einsum("ij,ij->i", ab, ab)
    d01 = np.einsum("ij,ij->i", ab, ac)
    d11 = np.einsum("ij,ij->i", ac, ac)
    den = d00 * d11 - d01 * d01

    def seg_dist2(p: np.ndarray, s: np.ndarray, e: np.ndarray) -> np.ndarray:
        se = e - s
        L2 = np.einsum("ij,ij->i", se, se)
        t = np.zeros(len(s))
        m = L2 > 1e-24
        t[m] = np.clip(np.einsum("ij,ij->i", (p - s)[m], se[m]) / L2[m], 0.0, 1.0)
        q = s + t[:, None] * se
        return ((p - q) ** 2).sum(axis=1)

    out = np.empty(len(pts))
    for i, p in enumerate(pts):
        v2 = p - a
        d20 = np.einsum("ij,ij->i", v2, ab)
        d21 = np.einsum("ij,ij->i", v2, ac)
        m = np.abs(den) > 1e-24
        u = np.zeros(len(tri))
        v = np.zeros(len(tri))
        u[m] = (d11[m] * d20[m] - d01[m] * d21[m]) / den[m]
        v[m] = (d00[m] * d21[m] - d01[m] * d20[m]) / den[m]
        inside = m & (u >= 0) & (v >= 0) & (u + v <= 1)
        d2 = np.minimum.reduce([seg_dist2(p, a, b), seg_dist2(p, b, c),
                                seg_dist2(p, c, a)])
        # 投影落在面内时，垂直距离就是最近距离（必 ≤ 棱边距离）
        d2[inside] = (np.abs(np.einsum("ij,ij->i", v2, n)) ** 2)[inside]
        out[i] = float(np.sqrt(d2.min()))
    return out


def _point_mesh_dist(mesh: trimesh.Trimesh, pts: np.ndarray) -> np.ndarray:
    """点到网格表面的最近距离：一次 BVH 构建 + 整簇点批量查询。

    旧版逐点遍历全部三角面，复杂度约为 O(点数×面数)，大子集下会主导初始化。
    Open3D compute_distance 同样查询点到最近三角面的无符号距离，不改变诊断语义；
    float32 的微小数值误差对「点板距是否超过 20mm」的自检没有影响。
    BVH 构建失败时回退旧算法，保证诊断不会拖垮正式流程。
    """
    if len(mesh.faces) == 0:
        return np.full(len(pts), np.inf)
    if len(pts) == 0:
        return np.zeros(0, dtype=float)
    try:
        scene = _make_closest_scene(np.asarray(mesh.vertices, dtype=float),
                                    np.asarray(mesh.faces))
        q = o3d.core.Tensor(np.asarray(pts, dtype=np.float32))
        return scene.compute_distance(q).numpy().astype(float)
    except Exception as ex:
        print(f"提示：点板距 BVH 查询失败（{ex}），回退逐面精确计算")
        return _point_mesh_dist_bruteforce(mesh, pts)


def _process_memory_mb() -> tuple[float | None, float | None]:
    """返回当前进程 (工作集 RSS, 峰值 RSS)，单位 MB；不支持的平台返回 None。

    仅使用标准库：Windows 走 GetProcessMemoryInfo，Linux 读 /proc/self/status。
    这是整个 Python/C# 宿主进程的内存，不是某一子集对象的精确占用；RSS 增量
    还会受分配器和其他阶段影响，适合看量级与持续增长，不宜当作精确对象大小。
    """
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class _Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD),
                            ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t),
                            ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]

            counters = _Counters()
            counters.cb = ctypes.sizeof(_Counters)

            # 显式声明 64 位句柄、参数及返回类型。ctypes 默认把
            # GetCurrentProcess 的返回值当作 32 位 int，部分 64 位 Windows
            # 环境会因此调用失败并静默返回 None。
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel32.GetCurrentProcess.argtypes = []
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_Counters),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

            process_handle = kernel32.GetCurrentProcess()
            ok = psapi.GetProcessMemoryInfo(
                process_handle,
                ctypes.byref(counters),
                counters.cb,
            )
            if not ok:
                print(f"GetProcessMemoryInfo 调用失败，Win32 错误码：{ctypes.get_last_error()}")
                return None, None
            return (counters.WorkingSetSize / (1024.0 ** 2),
                    counters.PeakWorkingSetSize / (1024.0 ** 2))
        rss_kb = peak_kb = None
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss_kb = float(line.split()[1])
                elif line.startswith("VmHWM:"):
                    peak_kb = float(line.split()[1])
        return ((rss_kb / 1024.0 if rss_kb is not None else None),
                (peak_kb / 1024.0 if peak_kb is not None else None))
    except Exception:
        return None, None


# 内存记录只读操作系统 RSS，不启用 tracemalloc（无法覆盖 Open3D/C++ 分配，
# 且全量 Python 跟踪会明显拖慢主计算）。0.5s 一次采样，阶段首尾另各记一次。
MEMORY_SAMPLE_INTERVAL_S = 0.5
_CURRENT_MEMORY_PROFILER: ContextVar = ContextVar(
    "weldgun_memory_profiler", default=None)


def _memory_worker_snapshot(role: str, stage: str, started: float) -> dict:
    rss, peak = _process_memory_mb()
    return {
        "pid": os.getpid(), "role": role, "stage": stage,
        "duration_s": max(0.0, time.perf_counter() - started),
        "rss_mb": rss, "peak_rss_mb": peak,
    }


def _memory_add_worker_stats(stats) -> None:
    profiler = _CURRENT_MEMORY_PROFILER.get()
    if profiler is not None and stats:
        profiler.add_workers(stats)


@contextmanager
def _memory_stage(name: str):
    """无活动记录器时零行为开销；有记录器时标记当前算法阶段。"""
    profiler = _CURRENT_MEMORY_PROFILER.get()
    if profiler is None:
        yield
    else:
        with profiler.stage(name):
            yield


class MemoryProfiler:
    """低开销 RSS 时间序列 + 阶段汇总 + 独立 worker 峰值记录。

    RSS 是整个宿主进程工作集，不是某个 Python 对象的精确大小；后台采样峰值
    只能归属到采样时所处阶段。worker 的 HWM 是各进程自启动以来的峰值，不能
    直接相加当成系统同一时刻的峰值。
    """

    def __init__(self, name: str, interval: float = MEMORY_SAMPLE_INTERVAL_S):
        self.name = str(name)
        self.interval = max(0.1, float(interval))
        self.started = time.perf_counter()
        self.samples: list[dict] = []
        self.stages: dict[str, dict] = {}
        self.workers: dict[tuple[int, str], dict] = {}
        self._current_stage: str | None = None
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._final_rss = self._final_peak = None

    def start(self):
        self._sample("开始")
        self._thread = threading.Thread(target=self._loop,
                                        name="weldgun-memory-sampler", daemon=True)
        self._thread.start()
        return self

    def _loop(self):
        while not self._stop_event.wait(self.interval):
            self._sample()

    def _sample(self, stage: str | None = None, readings=None):
        with self._lock:
            stage_name = stage or self._current_stage or "未标记阶段"
            elapsed = time.perf_counter() - self.started
        # 阶段首尾已经读过 RSS 时直接复用，避免同一时刻重复打开 /proc 或
        # 调用 GetProcessMemoryInfo；后台周期采样仍实时读取。
        rss, peak = readings if readings is not None else _process_memory_mb()
        with self._lock:
            self.samples.append({
                "t_s": round(elapsed, 3),
                "rss_mb": round(rss, 3) if rss is not None else None,
                "process_peak_rss_mb": round(peak, 3) if peak is not None else None,
                "stage": stage_name,
            })
            rec = self.stages.get(stage_name)
            if rec is not None:
                if rss is not None:
                    rec["max_sample_rss_mb"] = max(rec["max_sample_rss_mb"], rss)
                if peak is not None:
                    rec["process_peak_rss_mb"] = max(rec["process_peak_rss_mb"], peak)

    @contextmanager
    def stage(self, name: str):
        started = time.perf_counter()
        rss_before, peak_before = _process_memory_mb()
        with self._lock:
            previous = self._current_stage
            self._current_stage = name
            rec = self.stages.get(name)
            if rec is None:
                rec = {
                    "stage": name, "calls": 0, "duration_s": 0.0,
                    "rss_start_mb": rss_before, "rss_end_mb": rss_before,
                    "rss_delta_mb": 0.0,
                    "max_sample_rss_mb": rss_before if rss_before is not None else 0.0,
                    "process_peak_rss_mb": peak_before if peak_before is not None else 0.0,
                }
                self.stages[name] = rec
            rec["calls"] += 1
        self._sample(name, (rss_before, peak_before))
        try:
            yield
        finally:
            duration = time.perf_counter() - started
            rss_after, peak_after = _process_memory_mb()
            with self._lock:
                rec = self.stages[name]
                rec["duration_s"] += duration
                rec["rss_end_mb"] = rss_after
                if rss_before is not None and rss_after is not None:
                    rec["rss_delta_mb"] += rss_after - rss_before
                if rss_after is not None:
                    rec["max_sample_rss_mb"] = max(rec["max_sample_rss_mb"], rss_after)
                if peak_after is not None:
                    rec["process_peak_rss_mb"] = max(rec["process_peak_rss_mb"], peak_after)
            self._sample(name, (rss_after, peak_after))
            with self._lock:
                self._current_stage = previous

    def add_workers(self, stats) -> None:
        with self._lock:
            for item in stats:
                if not item:
                    continue
                key = (int(item.get("pid") or 0), str(item.get("role") or "worker"))
                rec = self.workers.get(key)
                if rec is None:
                    rec = {"pid": key[0], "role": key[1], "calls": 0,
                           "duration_s": 0.0, "rss_mb": None,
                           "peak_rss_mb": None, "stages": set()}
                    self.workers[key] = rec
                rec["calls"] += 1
                rec["duration_s"] += float(item.get("duration_s") or 0.0)
                if item.get("rss_mb") is not None:
                    rec["rss_mb"] = float(item["rss_mb"])
                if item.get("peak_rss_mb") is not None:
                    old = rec["peak_rss_mb"]
                    rec["peak_rss_mb"] = max(old or 0.0, float(item["peak_rss_mb"]))
                if item.get("stage"):
                    rec["stages"].add(str(item["stage"]))

    def stop(self) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, self.interval * 3))
        self._sample("结束")
        self._final_rss, self._final_peak = _process_memory_mb()

    @staticmethod
    def _rounded(value, digits=1):
        return round(float(value), digits) if value is not None else None

    def summary(self) -> dict:
        with self._lock:
            stages = []
            for rec in self.stages.values():
                stages.append({
                    "stage": rec["stage"], "calls": rec["calls"],
                    "duration_s": self._rounded(rec["duration_s"], 3),
                    "rss_start_mb": self._rounded(rec["rss_start_mb"]),
                    "rss_end_mb": self._rounded(rec["rss_end_mb"]),
                    "rss_delta_mb": self._rounded(rec["rss_delta_mb"]),
                    "max_sample_rss_mb": self._rounded(rec["max_sample_rss_mb"]),
                    "process_peak_rss_mb": self._rounded(rec["process_peak_rss_mb"]),
                })
            workers = []
            for rec in self.workers.values():
                workers.append({
                    "pid": rec["pid"], "role": rec["role"], "calls": rec["calls"],
                    "duration_s": self._rounded(rec["duration_s"], 3),
                    "rss_mb": self._rounded(rec["rss_mb"]),
                    "peak_rss_mb": self._rounded(rec["peak_rss_mb"]),
                    "stages": sorted(rec["stages"]),
                })
            sampled_peaks = [s["process_peak_rss_mb"] for s in self.samples
                             if s.get("process_peak_rss_mb") is not None]
            process_peak = max(sampled_peaks + ([self._final_peak]
                                                if self._final_peak is not None else []),
                               default=None)
            top = max((s for s in stages if s["max_sample_rss_mb"] is not None),
                      key=lambda s: s["max_sample_rss_mb"], default=None)
            worker_peak = max((w["peak_rss_mb"] for w in workers
                               if w["peak_rss_mb"] is not None), default=None)
            return {
                "scope": self.name,
                "duration_s": self._rounded(time.perf_counter() - self.started, 3),
                "sample_count": len(self.samples),
                "sample_interval_s": self.interval,
                "final_rss_mb": self._rounded(self._final_rss),
                "process_peak_rss_mb": self._rounded(process_peak),
                "max_rss_stage": top["stage"] if top else None,
                "max_rss_stage_mb": top["max_sample_rss_mb"] if top else None,
                "worker_count": len(workers),
                "worker_peak_max_mb": self._rounded(worker_peak),
                "stages": stages,
                "workers": workers,
            }

    def report(self) -> dict:
        with self._lock:
            samples = list(self.samples)
        return {
            "version": 1,
            "notes": [
                "RSS 为整个进程工作集，不等于某个 Python 对象的精确大小。",
                "阶段最大值为该阶段采样及首尾标记中的最大 RSS；瞬时尖峰可能落在两次采样之间。",
                "process_peak_rss_mb 是进程自启动以来 HWM，不能直接解释为某阶段新增内存。",
                "各 worker 峰值属于不同进程，不可直接相加视为系统同一时刻峰值。",
            ],
            "summary": self.summary(),
            "samples": samples,
        }

    def export(self, out_dir: str, name: str | None = None) -> dict:
        os.makedirs(out_dir, exist_ok=True)
        safe = re.sub(r"[^\w\-.一-龥]+", "_", str(name or self.name)) or "batch"
        report = self.report()
        json_path = os.path.join(out_dir, f"memory_{safe}.json")
        html_path = os.path.join(out_dir, f"memory_{safe}.html")
        ContractIO.save_output_atomic(json_path, report)
        with open(html_path + ".tmp", "w", encoding="utf-8") as f:
            f.write(self._html(report))
        os.replace(html_path + ".tmp", html_path)
        return {"json": json_path, "html": html_path}

    def _html(self, report: dict) -> str:
        """自包含 SVG 报告，不引入 matplotlib，也不给计算进程增加绘图依赖。"""
        summary = report["summary"]
        samples = report["samples"]
        usable = [s for s in samples if s.get("rss_mb") is not None]
        if len(usable) > 2400:               # 控制 HTML 体积，JSON 仍保留全量
            indices = np.linspace(0, len(usable) - 1, 2400).astype(int)
            usable = [usable[i] for i in indices]
        width, height = 1200, 330
        left, right, top, bottom = 72, 24, 28, 48
        chart_w, chart_h = width - left - right, height - top - bottom
        if usable:
            t_max = max(float(usable[-1]["t_s"]), 1e-6)
            values = [float(s["rss_mb"]) for s in usable]
            lo, hi = min(values), max(values)
            pad = max((hi - lo) * 0.08, 1.0)
            lo, hi = max(0.0, lo - pad), hi + pad
            points = []
            for s in usable:
                x = left + float(s["t_s"]) / t_max * chart_w
                y = top + (hi - float(s["rss_mb"])) / max(hi - lo, 1e-9) * chart_h
                points.append(f"{x:.1f},{y:.1f}")
            polyline = " ".join(points)
            labels = (f"<text x='{left}' y='18'>RSS {lo:.1f}～{hi:.1f} MB；"
                      f"横轴 0～{t_max:.1f}s（阶段明细见下表）</text>")
        else:
            polyline = ""
            labels = "<text x='72' y='18'>当前平台无法读取 RSS</text>"
        stage_rows = []
        for s in sorted(summary["stages"],
                        key=lambda x: x["max_sample_rss_mb"] or 0.0, reverse=True):
            stage_rows.append(
                "<tr>" + "".join(f"<td>{v}</td>" for v in [
                    html.escape(s["stage"]), s["calls"], s["duration_s"],
                    s["rss_start_mb"], s["rss_end_mb"], s["rss_delta_mb"],
                    s["max_sample_rss_mb"], s["process_peak_rss_mb"]]) + "</tr>")
        worker_rows = []
        for w in sorted(summary["workers"],
                        key=lambda x: x["peak_rss_mb"] or 0.0, reverse=True):
            worker_rows.append(
                f"<tr><td>{w['pid']}</td><td>{html.escape(w['role'])}</td>"
                f"<td>{html.escape('、'.join(w['stages']))}</td><td>{w['calls']}</td>"
                f"<td>{w['duration_s']}</td><td>{w['rss_mb']}</td>"
                f"<td>{w['peak_rss_mb']}</td></tr>")
        notes = "".join(f"<li>{html.escape(n)}</li>" for n in report["notes"])
        return f"""<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>
<title>焊枪算法内存记录 - {html.escape(self.name)}</title><style>
body{{font-family:'Microsoft YaHei','Noto Sans CJK SC',sans-serif;margin:24px;color:#172033;background:#f6f8fb}}
h1{{font-size:24px}}h2{{font-size:18px;margin-top:26px}}.cards{{display:flex;gap:12px;flex-wrap:wrap}}
.card{{background:white;border-radius:8px;padding:12px 18px;box-shadow:0 1px 5px #dce2ea;min-width:160px}}
.card b{{display:block;font-size:22px;color:#185a9d;margin-top:4px}}.chart{{background:white;padding:10px;border-radius:8px}}
table{{border-collapse:collapse;background:white;width:100%;font-size:13px}}th,td{{border:1px solid #dce2ea;padding:6px 8px;text-align:right}}
th{{background:#eaf0f7}}td:first-child,th:first-child{{text-align:left}}.note{{color:#556274;font-size:13px;max-width:1100px}}
</style></head><body><h1>焊枪算法内存记录：{html.escape(self.name)}</h1>
<div class='cards'><div class='card'>进程峰值 RSS<b>{summary['process_peak_rss_mb']} MB</b></div>
<div class='card'>采样最高阶段<b>{html.escape(str(summary['max_rss_stage']))}<br>{summary['max_rss_stage_mb']} MB</b></div>
<div class='card'>结束 RSS<b>{summary['final_rss_mb']} MB</b></div>
<div class='card'>worker 最大单进程峰值<b>{summary['worker_peak_max_mb']} MB</b></div>
<div class='card'>采样<b>{summary['sample_count']} 次 / {summary['duration_s']}s</b></div></div>
<h2>主进程 RSS 时间序列</h2><div class='chart'><svg width='{width}' height='{height}' viewBox='0 0 {width} {height}'>
{labels}<rect x='{left}' y='{top}' width='{chart_w}' height='{chart_h}' fill='#fbfcfe' stroke='#cbd5e1'/>
<polyline points='{polyline}' fill='none' stroke='#1976c9' stroke-width='2'/></svg></div>
<h2>阶段内存与耗时（按阶段最大采样 RSS 排序）</h2><table><tr><th>阶段</th><th>调用</th><th>耗时s</th><th>开始RSS</th><th>结束RSS</th><th>驻留增量MB</th><th>阶段最大RSS</th><th>进程HWM</th></tr>{''.join(stage_rows)}</table>
<h2>并行子进程（独立记录）</h2><table><tr><th>PID</th><th>角色</th><th>阶段</th><th>返回次数</th><th>累计耗时s</th><th>最后RSS MB</th><th>进程HWM MB</th></tr>{''.join(worker_rows) or '<tr><td colspan=7>无子进程记录</td></tr>'}</table>
<ul class='note'>{notes}</ul></body></html>"""


class EdgeGuide2D:
    """钣金俯视图边缘导引场：把整副钣金投影到 ⊥地面法向 的 2D 平面（俯视图），
    栅格化后做距离变换——每个焊点取「到投影边界最近的方向」，该方向近似
    垂直于钣金边界、指向钣金外侧。枪身沿此方向探出钣金之外，干涉通常最少，
    故用作选型与摆向的软偏好（非硬约束，不改变合法性判定）。

    实现：顶点+面心撒点 → 闭运算补撒点缝隙 → 轮廓简化（大圆盘闭+开运算，
    拉平窄凹陷/凸出与外侧连通的小海湾，EDT 等价实现）→ 内部空缺筛选
    （u/v 跨度都够大的开口才保留为边界，小孔填成实体）→ 欧氏距离变换
    （带最近背景像素索引，O(N) 一次算完全场）。钣金上足够大的开口（如
    天窗）同样是"边界外"，导引方向会指向最近的可探出区域——这正是期望行为。
    耗时 ≈ 一次栅格化 + 一次 EDT，百万元素级网格亚秒完成，远轻于 3D 渲染。
    """

    # 栅格元素数上限：超出自动放粗网格（EDT 内存 ≈ 元素数 × 28B）
    _MAX_CELLS = 25_000_000

    def __init__(self, part: PartIndex, ground_normal: np.ndarray,
                 grid_mm: float = 2.0, margin_mm: float = 50.0,
                 hole_mm: float = 500.0, smooth_mm: float = 500.0):
        g = np.asarray(ground_normal, dtype=float)
        g = g / np.linalg.norm(g)
        self.g = g
        # 俯视图平面正交基（g 为法向；取与 g 最不平行的坐标轴构造）
        a = np.array([1.0, 0.0, 0.0]) if abs(g[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        self.u = np.cross(g, a)
        self.u /= np.linalg.norm(self.u)
        self.v = np.cross(g, self.u)
        # 顶点 + 面心一起撒点：面心给粗网格内部补密度，顶点给边界定轮廓
        pts = np.vstack([part._vertices, part.tri_centers])
        pu, pv = pts @ self.u, pts @ self.v
        # 边距必须 ≥ 平滑半径：闭运算的膨胀会把钣金外扩 R，边距不够会切边失真
        margin = max(float(margin_mm), float(smooth_mm) / 2 + 2 * float(grid_mm))
        self.ou = float(pu.min()) - margin
        self.ov = float(pv.min()) - margin
        span_u = float(pu.max()) - self.ou
        span_v = float(pv.max()) - self.ov
        grid_mm = float(grid_mm)
        # 自动放粗：栅格超上限时按比例加大格距
        need = (span_u / grid_mm + 3) * (span_v / grid_mm + 3)
        if need > self._MAX_CELLS:
            grid_mm *= np.sqrt(need / self._MAX_CELLS)
        self.grid_mm = grid_mm
        # 平滑半径（像素）：窄于 2R≈smooth_mm 的凹陷/凸出都会被拉平。
        # 必须放在栅格放粗之后换算——R 是像素数，格距变了 R 跟着变
        R = float(smooth_mm) / 2.0 / grid_mm if smooth_mm > 0 else 0.0
        W = int(np.ceil(span_u / grid_mm)) + 3
        H = int(np.ceil(span_v / grid_mm)) + 3
        occ = np.zeros((H, W), dtype=bool)
        iu = np.clip(((pu - self.ou) / grid_mm).astype(np.int64) + 1, 0, W - 1)
        iv = np.clip(((pv - self.ov) / grid_mm).astype(np.int64) + 1, 0, H - 1)
        occ[iv, iu] = True
        # 闭运算补撒点缝隙：粗网格面片大时缝隙大。迭代数按面片尺度估计并封顶，
        # 防止超大面片（如整片地板一个三角）把特征抹掉
        it = int(np.clip(np.ceil(part.face_pad / grid_mm), 1, 8))
        occ = ndimage.binary_closing(occ, iterations=it)
        self.occ_raw = occ            # 简化前轮廓：判定"点是否落在钣金上"用
        # ---- 轮廓简化：大圆盘闭+开运算，只留大致轮廓 ----
        # 闭 = 膨胀R再腐蚀R：填平窄于 smooth_mm 的凹陷/缺口（含与外侧连通的
        # 小海湾——用户要求这类"和外侧连接的小块"也闭合）；
        # 开 = 腐蚀R再膨胀R：削掉窄于 smooth_mm 的凸出/薄边。
        # 用 EDT 等价实现（膨胀=背景距离≤R，腐蚀=背景距离>R），4 次 EDT 完成，
        # 严格欧氏圆盘度量，比逐次 3×3 膨胀快两个量级
        if R >= 1.0:
            occ = ndimage.distance_transform_edt(~occ) <= R    # 膨胀
            occ = ndimage.distance_transform_edt(~occ) > R     # 腐蚀（闭完成）
            occ = ndimage.distance_transform_edt(~occ) > R     # 腐蚀
            occ = ndimage.distance_transform_edt(~occ) <= R    # 膨胀（开完成）
            if not occ.any():                 # 钣金整体比平滑尺度还薄，被抹光了
                occ = self.occ_raw            # → 回退到简化前轮廓
        # ---- 内部空缺筛选：小孔填掉，只留足够大的开口作为边界 ----
        # 背景连通域标记：与图框连通的背景 = 钣金外部（不动）；不连通的是
        # 内部空缺，u/v 两个方向跨度都 ≥ hole_mm 才保留（能摆下数把焊枪的
        # 大开口，如天窗/门框洞），其余填成实体——否则导引方向会被工艺孔、
        # 减重孔等小孔吸走，指向并没有探出钣金的位置
        lab, _ = ndimage.label(~occ)
        border = set(np.unique(np.concatenate(
            [lab[0], lab[-1], lab[:, 0], lab[:, -1]])).tolist()) - {0}
        self.n_holes_filled = 0
        self.n_holes_kept = 0
        for lid, sli in enumerate(ndimage.find_objects(lab), start=1):
            if sli is None or lid in border:
                continue
            sv = (sli[0].stop - sli[0].start) * grid_mm   # v 方向跨度 (mm)
            su = (sli[1].stop - sli[1].start) * grid_mm   # u 方向跨度 (mm)
            if sv >= hole_mm and su >= hole_mm:
                self.n_holes_kept += 1                    # 大开口：保留为边界
            else:
                blk = lab[sli]
                occ[sli][blk == lid] = True               # 小空缺：填成实体
                self.n_holes_filled += 1
        self.occ = occ
        # 距离变换：每个前景像素 → 最近背景（钣金外）像素的距离与坐标。
        # indices[i,j] 即 (i,j) 最近的背景像素坐标，方向 = 背景 - 前景 = 朝外
        self.dist, self.inds = ndimage.distance_transform_edt(
            occ, return_indices=True)
        # 逆变换（背景 → 最近前景）：被开运算削掉的薄边/凸出上的焊点，
        # 用「最近保留像素 → 点」的方向兜底，仍给出朝外导引
        self.dist_inv, self.inds_inv = ndimage.distance_transform_edt(
            ~occ, return_indices=True)

    def query(self, pos: np.ndarray) -> tuple[np.ndarray | None, float]:
        """焊点 3D 坐标 → (朝外单位向量(3D, ⊥g) 或 None, 到边界距离 mm)。
        三层判定：简化后轮廓内 → 朝最近边界外；
        被平滑削掉的薄边/凸出上（简化前轮廓内）→ 沿「最近保留钣金 → 点」朝外；
        简化前轮廓也不在 → 点不在钣金上，返回 None（交由调用方回退）。"""
        cu = (float(pos @ self.u) - self.ou) / self.grid_mm + 1
        cv = (float(pos @ self.v) - self.ov) / self.grid_mm + 1
        H, W = self.occ.shape
        iu = int(np.clip(round(cu), 0, W - 1))
        iv = int(np.clip(round(cv), 0, H - 1))
        if self.occ[iv, iu]:
            bu = float(self.inds[1, iv, iu])
            bv = float(self.inds[0, iv, iu])
            d2 = np.array([bu - cu, bv - cv])          # 指向最近边界外
            dist = float(self.dist[iv, iu] * self.grid_mm)
        elif self.occ_raw[iv, iu]:
            fu = float(self.inds_inv[1, iv, iu])
            fv = float(self.inds_inv[0, iv, iu])
            d2 = np.array([cu - fu, cv - fv])          # 从保留钣金指向点（朝外）
            dist = float(self.dist_inv[iv, iu] * self.grid_mm)
        else:
            return None, float("nan")
        n2 = float(np.linalg.norm(d2))
        if n2 < 1e-9:
            return None, 0.0
        d2 /= n2
        return d2[0] * self.u + d2[1] * self.v, dist

    def render(self, path: str, points: list,
               guide_dirs: list[np.ndarray | None],
               edge_dist: np.ndarray, cone_deg: float) -> None:
        """2D 俯视导引图：简化前轮廓（浅灰，被削掉/填掉的差异可见）+
        简化后轮廓（深灰，导引实际使用的边界）+ 焊点（橙） + 朝外导引箭头
        （红，长度∝到边界距离）。刻意轻量：栅格图直接下采样显示，一次一张，
        不做任何 3D 渲染。"""
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        try:
            matplotlib.rcParams["font.sans-serif"] = [
                "Noto Sans CJK SC", "SimHei", "Microsoft YaHei", "sans-serif"]
            matplotlib.rcParams["axes.unicode_minus"] = False
        except Exception:
            pass
        gm = self.grid_mm
        H, W = self.occ.shape
        step = max(1, int(max(H, W) // 1200))
        raw = self.occ_raw[::step, ::step]
        fin = self.occ[::step, ::step]
        img = np.ones((*fin.shape, 3))
        img[raw] = (0.78, 0.81, 0.85)      # 简化前（浅灰）
        img[fin] = (0.35, 0.38, 0.42)      # 简化后（深灰，导引用的边界）
        extent = [self.ou - gm, self.ou - gm + W * gm,
                  self.ov - gm, self.ov - gm + H * gm]
        fig, ax = plt.subplots(figsize=(11, 8), dpi=100)
        ax.imshow(img, origin="lower", extent=extent,
                  interpolation="nearest")
        n_guided = 0
        for (pid, pos, _), gd, dist in zip(points, guide_dirs, edge_dist):
            pu, pv = float(pos @ self.u), float(pos @ self.v)
            ax.scatter([pu], [pv], c="orange", s=45, zorder=3,
                       edgecolors="k", linewidths=0.5)
            ax.annotate(str(pid), (pu, pv), fontsize=7, zorder=5,
                        xytext=(4, 4), textcoords="offset points")
            if gd is not None:
                n_guided += 1
                L = float(np.clip(dist, 30.0, 200.0))   # 箭头长∝边缘距离，截断防爆
                ax.arrow(pu, pv, float(gd @ self.u) * L, float(gd @ self.v) * L,
                         head_width=max(6.0, 0.05 * L), color="red", zorder=4,
                         length_includes_head=True)
        ax.set_aspect("equal")
        ax.set_xlabel("u (mm)")
        ax.set_ylabel("v (mm)")
        ax.set_title(f"钣金俯视图边缘导引：{n_guided}/{len(points)} 点有朝外方向，"
                     f"导引锥 ±{cone_deg:.0f}°（深灰=简化后轮廓，浅灰=被平滑掉的细节，"
                     f"箭头长∝到边界距离）")
        fig.tight_layout()
        fig.savefig(path)
        plt.close(fig)


def _zplane_segments_xy(vertices: np.ndarray, faces: np.ndarray,
                        heights: np.ndarray) -> list[np.ndarray]:
    """z 分桶批量切片：每层只处理横跨该层的三角面，不再每层全网格扫描。

    面 f 横跨高度 h ⟺ zmin < h < zmax（严格不等，贴层面属测度零，δ 级容差内忽略）。
    预处理把 (面,层) 隶属关系排序摊开，之后逐层取向量化的三角面-平面求交。
    返回每层一组 xy 线段 [(K,2,2), ...]（z 恒定，最后装配时补回）。
    """
    z = vertices[:, 2]
    fz = z[faces]
    zmin, zmax = fz.min(axis=1), fz.max(axis=1)
    lo = np.searchsorted(heights, zmin, side="right")   # h > zmin
    hi = np.searchsorted(heights, zmax, side="left")    # h < zmax
    counts = np.clip(hi - lo, 0, None)
    starts = np.cumsum(counts) - counts
    total = int(counts.sum())
    layers_out: list[np.ndarray] = [np.zeros((0, 2, 2))] * len(heights)
    if total == 0:
        return layers_out
    face_rep = np.repeat(np.arange(len(faces)), counts)
    layer_rep = (np.repeat(lo, counts)
                 + (np.arange(total) - np.repeat(starts, counts)))
    order = np.argsort(layer_rep, kind="stable")
    face_sorted, layer_sorted = face_rep[order], layer_rep[order]
    lb = np.searchsorted(layer_sorted, np.arange(len(heights)), side="left")
    rb = np.searchsorted(layer_sorted, np.arange(len(heights)), side="right")
    edges = ((0, 1), (1, 2), (2, 0))
    for li in range(len(heights)):
        cand = face_sorted[lb[li]:rb[li]]
        if len(cand) == 0:
            continue
        h = heights[li]
        fv = vertices[faces[cand]]                     # (M,3,3)
        below = fv[..., 2] < h
        fid_all, pts_all = [], []
        for e0, e1 in edges:                           # XOR 法则取横跨边
            cr = below[:, e0] ^ below[:, e1]
            if not cr.any():
                continue
            a, b = fv[cr, e0], fv[cr, e1]
            t = (h - a[:, 2]) / (b[:, 2] - a[:, 2])
            fid_all.append(np.flatnonzero(cr))
            pts_all.append(a[:, :2] + t[:, None] * (b[:, :2] - a[:, :2]))
        if not fid_all:
            continue
        fid = np.concatenate(fid_all)
        pts = np.vstack(pts_all)
        o = np.argsort(fid, kind="stable")             # 按面归并，每面恰 2 交点
        sf, sp = fid[o], pts[o]
        cnt = np.bincount(sf, minlength=len(cand))
        keep = cnt[sf] == 2                            # 退化面(顶点贴面)只出 1 点,丢弃
        layers_out[li] = sp[keep].reshape(-1, 2, 2)
    return layers_out


def _chain_layer_segments(segs_xy: np.ndarray, z: float) -> list[tuple[np.ndarray, bool]]:
    """把一层的散乱线段按端点链接成折线（端点量化到 1e-5mm 吸浮点噪声）。

    数组化实现：端点 key → 整数顶点 id → CSR 邻接；度数=2 的顶点（流形截面占
    绝大多数）走纯跳转表，分支/端点才扫描邻接。比 dict 版快约一个量级。
    返回 [(3D 折线点列, 是否闭环)]；闭环折线首尾点重复（与 _simplify_ring 约定一致）。
    """
    K = len(segs_xy)
    if K == 0:
        return []
    q = 1e5                                          # 量化: 1/1e-5 mm
    key2 = np.round(segs_xy * q).astype(np.int64).reshape(-1, 2)
    uk, uid = np.unique(key2, axis=0, return_inverse=True)
    nv = len(uk)
    ep_seg = np.arange(K).repeat(2)                  # 每个端点属于哪段
    ep_end = np.tile(np.arange(2), K)                # 该端是段的哪一头
    order = np.argsort(uid, kind="stable")
    uid_s = uid[order]
    es = ep_seg[order].tolist()                      # CSR 邻接(转 list 走 Python int 更快)
    ee = ep_end[order].tolist()
    vs = np.searchsorted(uid_s, np.arange(nv)).tolist()
    ve = np.searchsorted(uid_s, np.arange(nv), side="right").tolist()
    # 度数=2 顶点的跳转表: vpair[v] = (段a, 段b)
    e1 = [-1] * nv
    e2 = [-1] * nv
    for v_ in range(nv):
        if ve[v_] - vs[v_] == 2:
            e1[v_] = es[vs[v_]]
            e2[v_] = es[vs[v_] + 1]
    uid_l = uid.tolist()
    seg_pts = segs_xy                                # (K,2,2) numpy 行访问
    from collections import deque
    used = [False] * K
    chains: list[tuple[np.ndarray, bool]] = []
    for s0 in range(K):
        if used[s0]:
            continue
        used[s0] = True
        chain = deque((seg_pts[s0, 0], seg_pts[s0, 1]))
        cur_seg, cur_end = s0, 1                     # ---- 向前延伸
        while True:
            v = uid_l[2 * cur_seg + cur_end]
            if e2[v] >= 0:                           # deg==2 快速路径
                ns = e2[v] if e1[v] == cur_seg else e1[v]
                if used[ns]:
                    break
                ne = 0 if uid_l[2 * ns] == v else 1
            else:                                    # 分支/端点: 扫邻接找未用段
                ns = -1
                for j in range(vs[v], ve[v]):
                    if not used[es[j]]:
                        ns, ne = es[j], ee[j]
                        break
                if ns < 0:
                    break
            used[ns] = True
            chain.append(seg_pts[ns, 1 - ne])
            cur_seg, cur_end = ns, 1 - ne
        cur_seg, cur_end = s0, 0                     # ---- 向后延伸
        while True:
            v = uid_l[2 * cur_seg + cur_end]
            if e2[v] >= 0:
                ns = e2[v] if e1[v] == cur_seg else e1[v]
                if used[ns]:
                    break
                ne = 0 if uid_l[2 * ns] == v else 1
            else:
                ns = -1
                for j in range(vs[v], ve[v]):
                    if not used[es[j]]:
                        ns, ne = es[j], ee[j]
                        break
                if ns < 0:
                    break
            used[ns] = True
            chain.appendleft(seg_pts[ns, ne])
            cur_seg, cur_end = ns, ne
        pts = np.asarray(chain)
        closed = (len(pts) > 2
                  and np.array_equal(np.round(pts[0] * q).astype(np.int64),
                                     np.round(pts[-1] * q).astype(np.int64)))
        pts3 = np.column_stack([pts, np.full(len(pts), z)])
        chains.append((pts3, closed))
    return chains


def _ring_resample_points(pts: np.ndarray, closed: bool, ds: float) -> np.ndarray:
    """沿折线按弧长步长 ds 均匀补点（原折点必保留），供相邻层经线配对用。
    经线网密度 ≈ 层距 × ds：尺度 ≥ 层距+ds 的钣金面片无论落在哪两层之间
    都必然压到至少一条经线。"""
    if len(pts) < 2:
        return pts
    p = np.vstack([pts, pts[:1]]) if closed else pts
    d = np.linalg.norm(np.diff(p, axis=0), axis=1)
    ok = d > 1e-12
    if not ok.all():                         # 折叠点去重，防弧长奇异
        p = np.vstack([p[0], p[1:][ok]])
        d = d[ok]
    L = float(d.sum())
    if L <= ds or len(p) < 2:
        return pts
    n_extra = int(L // ds)
    if n_extra <= 0:
        return pts
    s_arc = np.concatenate([[0.0], np.cumsum(d)])
    targets = np.arange(1, n_extra + 1) * (L / (n_extra + 1))
    all_s = np.unique(np.concatenate([s_arc, targets]))
    out = np.empty((len(all_s), 3))
    for k in range(3):
        out[:, k] = np.interp(all_s, s_arc, p[:, k])
    return out


def _make_closest_scene(vertices: np.ndarray, faces: np.ndarray):
    """枪面最近点查询场景（open3d BVH）：经线弦贴面细分用。"""
    sc = o3d.t.geometry.RaycastingScene()
    sc.add_triangles(
        o3d.core.Tensor(np.asarray(vertices, dtype=np.float32)),
        o3d.core.Tensor(np.asarray(faces, dtype=np.uint32)))
    return sc


def _surface_refine_chords(chords: list[tuple[np.ndarray, np.ndarray]],
                           scene, tol: float, max_depth: int = 5
                           ) -> list[tuple[np.ndarray, np.ndarray]]:
    """把偏离真实枪面的经线弦二分为贴面折线（消除凹面假命中/凸面漏检）。

    经线是相邻层环点的配对弦，是直线：凹面（C 枪喉部内角、槽根圆角等）处
    弦会浮出真实表面之外——钣金凹腔里枪体贴着喉部工作时，浮出的弦碰到
    钣金就把合法方向误判成非法；凸面处弦内缩则是漏检。逐层二分：弦中点
    到枪面的最近点 Q 的偏差 > tol 就以 Q 为折点分裂，收敛后折线与真实
    表面偏差 ≤ tol（与纬线 DP 同量级，0.1mm）。
    深度耗尽仍超差的弦保留（保守：宁可误报不漏检；多发生在最近点跳到
    相邻特征的病态情况，极少见）。批量查询：每层递归一次 BVH 调用。
    """
    work = [(np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64))
            for a, b in chords]
    out: list[tuple[np.ndarray, np.ndarray]] = []
    depth = 0
    while work and depth < max_depth:
        mids = np.array([(a + b) * 0.5 for a, b in work], dtype=np.float32)
        q = scene.compute_closest_points(
            o3d.core.Tensor(mids))["points"].numpy().astype(np.float64)
        dev = np.linalg.norm(q - mids, axis=1)
        nxt: list[tuple[np.ndarray, np.ndarray]] = []
        for (a, b), qi, di in zip(work, q, dev):
            if di <= tol:
                out.append((a, b))
            else:
                nxt.append((a, qi))
                nxt.append((qi, b))
        work = nxt
        depth += 1
    out.extend(work)
    return out


def _meridian_segments(rings_a: list[tuple[np.ndarray, bool]],
                       rings_b: list[tuple[np.ndarray, bool]],
                       ds: float, max_match: float,
                       scene=None, tol: float = 0.1
                       ) -> list[tuple[np.ndarray, np.ndarray]]:
    """相邻两切片层之间的经线（跨层轴向）线段：环按 ds 弧长补点后双向最近点配对。

    纬线（水平切片轮廓）与法向 ∥ 接近轴的钣金面平行——臂杆从钣金中间穿过时
    两者零交点，是纯纬线模型的结构性盲区。经线跨越层间缝隙：钣金水平面片
    无论落在哪两层之间都会被经线网兜住（同层 xy 最近点配对 ≈ 沿曲面母线，
    配对距离上限 max_match 防止跨部件拉弦造成保守误报）。
    scene 非空时对配对弦做贴面细分：凹腔处的直弦浮出真实表面会假命中钣金
    （喉部内角贴着钣金工作时是主要误报源），细分后折线贴面、偏差 ≤ tol。
    """
    if not rings_a or not rings_b:
        return []
    A = np.vstack([_ring_resample_points(p, c, ds) for p, c in rings_a])
    B = np.vstack([_ring_resample_points(p, c, ds) for p, c in rings_b])
    tree_b = cKDTree(B[:, :2])
    tree_a = cKDTree(A[:, :2])
    q = 1e4                                  # 端点量化 0.1µm，去重(a→b 与 b→a 的重复对)
    seen: set[tuple] = set()
    segs: list[tuple[np.ndarray, np.ndarray]] = []

    def _add(p: np.ndarray, t: np.ndarray, dd: float) -> None:
        if dd > max_match:
            return
        kp = tuple(np.round(p * q).astype(np.int64))
        kt = tuple(np.round(t * q).astype(np.int64))
        key = (kp, kt) if kp <= kt else (kt, kp)
        if key in seen or kp == kt:
            return
        seen.add(key)
        segs.append((p, t))

    d1, i1 = tree_b.query(A[:, :2])          # 下层每个点 → 上层最近点
    for k in range(len(A)):
        _add(A[k], B[i1[k]], float(d1[k]))
    d2, i2 = tree_a.query(B[:, :2])          # 上层每个点 → 下层最近点（扩张截面兜底）
    for k in range(len(B)):
        _add(B[k], A[i2[k]], float(d2[k]))
    if scene is not None and segs:
        segs = _surface_refine_chords(segs, scene, tol)
    return segs


def _contour_segments_zbucket(vertices: np.ndarray, faces: np.ndarray, step: float,
                              tol: float = 0.1,
                              mer_ds: float | None = None
                              ) -> list[tuple[np.ndarray, np.ndarray]]:
    """自研切片管线：z 分桶求交 -> 端点链接成折线 -> DP 共线合并 -> 纬线段
    -> 相邻层间补经线段（贴面细分校正）-> 线段对列表。
    faces 可传子集（关键区域精密切片时只传该区域的面，零拷贝）。
    mer_ds = 经线沿环采样间距（默认 = step）；段数预算超限时放大它稀疏化经线网。
    纬线与经线共同承担膨胀焊枪与原始钣金求交；近水平钣金尤其依赖跨层经线，
    预算触发经线稀疏时会扩大线网盲区，不能视为无损性能优化。
    注意 max_match 始终钉在 3×step：配对距离上限若随 mer_ds 放大，
    跨层长弦会切入曲面内部（内缩无补偿），反而引入漏检风险。"""
    if mer_ds is None:
        mer_ds = step
    v = np.asarray(vertices, dtype=float)
    f = np.asarray(faces)
    if len(f) == 0:
        return []
    z0, z1 = v[:, 2].min(), v[:, 2].max()
    heights = np.arange(z0 + step / 2, z1, step)
    if len(heights) == 0:
        return []
    layers = _zplane_segments_xy(v, f, heights)
    segs: list[tuple[np.ndarray, np.ndarray]] = []
    layer_rings: list[list[tuple[np.ndarray, bool]]] = []   # 每层简化环，经线配对用
    for li, segs_xy in enumerate(layers):
        rings: list[tuple[np.ndarray, bool]] = []
        if len(segs_xy):
            for pts3, closed in _chain_layer_segments(segs_xy, float(heights[li])):
                if len(pts3) < 2:
                    continue
                if closed:
                    pts = _simplify_ring(pts3[:-1], closed=True, tol=tol)
                    for i in range(len(pts)):
                        segs.append((pts[i], pts[(i + 1) % len(pts)]))
                    rings.append((pts, True))
                else:
                    pts = _simplify_ring(pts3, closed=False, tol=tol)
                    for i in range(len(pts) - 1):
                        segs.append((pts[i], pts[i + 1]))
                    rings.append((pts, False))
        layer_rings.append(rings)
    scene = None
    if any(layer_rings[li] and layer_rings[li + 1]
           for li in range(len(layer_rings) - 1)):
        # 经线贴面细分的最近点查询场景：仅存在跨层环时构建（BVH 一次构建，
        # 细分查询全部复用）；faces 传入的是关键区子集时场景也建在子集上
        scene = _make_closest_scene(v, f)
    for li in range(len(layer_rings) - 1):   # 经线：堵纬线 ∥ 水平钣金的盲区
        segs += _meridian_segments(layer_rings[li], layer_rings[li + 1],
                                   ds=mer_ds, max_match=3.0 * step,
                                   scene=scene, tol=tol)
    return segs


def _box_wireframe(lo: np.ndarray, hi: np.ndarray, diag: str = "all"
                   ) -> list[tuple[np.ndarray, np.ndarray]]:
    """单个 AABB 的线框段：12 棱边 + 对角线（diag 控制数量）。

    diag="all"：每面 2 条对角线（共 24 段）——精细模型非关键盒用；
    diag="large"：只给面积最大的一对面加对角线（共 16 段）——备用
    （初筛盒式方案的遗产，现初筛已改中心线语义，不再需要盒线框）。
    纯棱边会漏「穿过盒面中部」的小碎片（面内交线不碰任何棱边），对角线
    兜底；平面穿闭合盒必穿棱，故保守性的硬保证在 12 条棱上。
    盒 ⊇ 内部真实几何：只会误报碰撞、不漏检。"""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    c = [np.array(p, dtype=float) for p in
         [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
          (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]]
    edges = [(0, 1), (1, 2), (2, 3), (3, 0),
             (4, 5), (5, 6), (6, 7), (7, 4),
             (0, 4), (1, 5), (2, 6), (3, 7)]
    # 三对面：(底,顶) 面积 dx*dy，(前,后) dx*dz，(左,右) dy*dz
    face_pairs = [[(0, 1, 2, 3), (4, 5, 6, 7)],
                  [(0, 1, 5, 4), (2, 3, 7, 6)],
                  [(1, 2, 6, 5), (0, 3, 7, 4)]]
    if diag == "large":
        areas = [abs(x1 - x0) * abs(y1 - y0),
                 abs(x1 - x0) * abs(z1 - z0),
                 abs(y1 - y0) * abs(z1 - z0)]
        face_pairs = [face_pairs[int(np.argmax(areas))]]
    segs = [(c[a], c[b]) for a, b in edges]
    for pair in face_pairs:
        for f0, f1, f2, f3 in pair:
            segs.append((c[f0], c[f2]))
            segs.append((c[f1], c[f3]))
    return segs


def _multi_box_wireframe(vertices: np.ndarray, faces: np.ndarray,
                         axis: int, n_boxes: int, diag: str = "all"
                         ) -> list[tuple[np.ndarray, np.ndarray]]:
    """非关键区多盒建模：面片按面心的主轴坐标等宽分 N 桶，每桶取顶点 AABB。

    桶内每个三角形都完整落在自己的盒内（三角形 ⊂ 其顶点 AABB），盒族对
    非关键区表面覆盖无遗漏；沿枪体生长主轴分段后各段截面分开取盒，比
    单一大盒贴合枪体、保守误报明显少。n_boxes=1 退化为单 AABB。
    diag 透传 _box_wireframe（精细模型固定用默认 "all"）。"""
    if len(faces) == 0:
        return []
    if n_boxes <= 1:
        return _box_wireframe(vertices.min(axis=0), vertices.max(axis=0),
                              diag=diag)
    fc = vertices[faces].mean(axis=1)[:, axis]
    a0, a1 = float(fc.min()), float(fc.max())
    w = (a1 - a0) / n_boxes
    if w < 1e-9:
        return _box_wireframe(vertices.min(axis=0), vertices.max(axis=0),
                              diag=diag)
    idx = np.clip(((fc - a0) / w).astype(int), 0, n_boxes - 1)
    segs: list[tuple[np.ndarray, np.ndarray]] = []
    for k in range(n_boxes):
        fk = faces[idx == k]
        if len(fk) == 0:
            continue
        vk = vertices[np.unique(fk)]
        segs += _box_wireframe(vk.min(axis=0), vk.max(axis=0), diag=diag)
    return segs


def _region_face_split(v: np.ndarray, f: np.ndarray,
                       split: list[tuple[int, float | None, float | None]],
                       r_never: float | None
                       ) -> tuple[np.ndarray, np.ndarray, int]:
    """关键/非关键面片划分（精细切片与初筛中心线共用同一划分，保证两者同源）：
    返回 (关键面掩码 crit_f, 盒式建模面掩码 box_f, 盒主轴 box_axis)。
    crit_f：有顶点在关键区（喉部约束 ∩ 球形切除内）的面 → 精密切片；
    box_f：完全出关键区但仍有顶点在球内的面（头部/尾部主体）→ 盒式包围；
    完全出球的面任何摆姿都碰不到钣金（尾部切除原理），不建模。"""
    crit_v = np.ones(len(v), dtype=bool)
    box_axis = 2                            # 兜底主轴；split 有上界约束时取其轴
    for axis, lo, hi in split:
        if lo is not None:
            crit_v &= v[:, axis] >= lo
        if hi is not None:
            crit_v &= v[:, axis] <= hi
            box_axis = axis                 # 喉部约束轴 = 枪体生长主轴
    in_sphere = np.ones(len(v), dtype=bool)
    if r_never is not None:
        in_sphere = (v * v).sum(axis=1) <= r_never * r_never
        crit_v &= in_sphere
    crit_f = crit_v[f].any(axis=1)
    box_f = ~crit_f & in_sphere[f].any(axis=1)
    return crit_f, box_f, box_axis


def _region_split_contours(mesh: trimesh.Trimesh, step: float,
                           split: list[tuple[int, float | None, float | None]],
                           tol: float = 0.1,
                           mer_ds: float | None = None,
                           r_never: float | None = None,
                           n_boxes: int = 0
                           ) -> list[tuple[np.ndarray, np.ndarray]]:
    """关键/非关键区域分割建模：
    - 关键区：z 分桶精密切片
    - 非关键区（所有顶点都在关键区之外的面）：n_boxes=0 直接丢弃；
      n_boxes≥1 沿主轴等分 N 段盒式保守包围（头部干涉钣金有实际案例，
      不能整体无视；多盒比单一大 AABB 贴合、误报少）
    关键区 = 喉部约束（轴向区间列表，见 _critical_region）∩ 球形尾部切除内：
    - split：喉部约束。C 枪 z ≤ 喉宽-静臂高度；X 枪 x ≤ 喉深。
      跨界面归关键区。
    - r_never：球形尾部切除。钣金子集是以焊点为球心、半径
      r_max+clearance+15 的球；摆放时电极中点对准焊点、摆姿仅绕接近轴
      旋转（保持各点到原点距离不变）——3D 距离超过 r_never 的枪体部位
      任何摆角下都进不了子集球，不可能碰撞，直接丢弃零风险。
    split 为空时不加喉部约束（special 枪），球形切除仍生效。"""
    v = np.asarray(mesh.vertices, dtype=float)
    f = np.asarray(mesh.faces)
    if len(f) == 0:
        return []
    crit_f, box_f, box_axis = _region_face_split(v, f, split, r_never)
    if crit_f.all():                        # 整枪都在关键区
        return _contour_segments_zbucket(v, f, step, tol, mer_ds)
    segs = _contour_segments_zbucket(v, f[crit_f], step, tol, mer_ds)
    if n_boxes > 0 and box_f.any():
        segs += _multi_box_wireframe(v, f[box_f], box_axis, n_boxes)
    return segs


def _kd_split_groups(fc: np.ndarray, n_boxes: int) -> list[np.ndarray]:
    """面心 kd 二分（最长轴、中位切）成 ≤n_boxes 簇，返回 fc 行号索引组。

    中位切保证两侧面片数均衡；退化簇（面心全同）标记不可再分。"""
    if len(fc) == 0 or n_boxes <= 0:
        return []
    groups = [np.arange(len(fc))]
    can_split = [True]
    while len(groups) < n_boxes:
        bi, bext = -1, 1e-9
        for i, gi in enumerate(groups):
            if not can_split[i] or len(gi) < 2:
                continue
            c = fc[gi]
            ext = float((c.max(axis=0) - c.min(axis=0)).max())
            if ext > bext:
                bi, bext = i, ext
        if bi < 0:
            break
        gi = groups[bi]
        c = fc[gi]
        ax = int(np.argmax(c.max(axis=0) - c.min(axis=0)))
        med = float(np.median(c[:, ax]))
        left = gi[c[:, ax] <= med]
        right = gi[c[:, ax] > med]
        if len(left) == 0 or len(right) == 0:
            can_split[bi] = False
            continue
        groups[bi] = left
        groups.append(right)
        can_split[bi] = True
        can_split.append(True)
    return groups


def _inside_deep(gun_scene, pts: np.ndarray, inset: float) -> np.ndarray:
    """采样点「在枪体实体内 且 距枪面 ≥ inset」掩码。

    occupancy 查内外（非封闭 STL 结果不可靠——表现为全外/近乎全外，
    调用方拿不到任何中心线，该枪自动退回纯精细检测，安全退化）；
    compute_distance 是到最近枪面的无符号距离，实体内即穿透深度。"""
    q = o3d.core.Tensor(pts.astype(np.float32))
    occ = gun_scene.compute_occupancy(q).numpy() > 0.5
    dist = gun_scene.compute_distance(q).numpy()
    return occ & (dist >= inset)


def _valid_center_run(pa: np.ndarray, pb: np.ndarray, gun_scene,
                      inset: float, exempt_r: float, exempt_z: float,
                      ds: float = 1.0
                      ) -> tuple[np.ndarray, np.ndarray] | None:
    """候选线段 pa→pb：按 ds 采样，逐点要求 ① 在枪体实体内 ② 距枪面 ≥ inset
    （≥ δ：初筛命中 = 钣金穿透 ≥ δ，精细轮廓必检出，不会误剔除合法方向）
    ③ 不在电极豁免块内；返回最长连续有效段（过短返回 None）。

    任一点不合格即掐断——宁可少线（漏初筛只是多打精细射线），不可留外线
    （线在枪体外会误杀合法方向）。"""
    n = max(8, int(np.linalg.norm(pb - pa) / ds) + 1)
    ts = np.linspace(0.0, 1.0, n)
    pts = pa[None, :] * (1.0 - ts[:, None]) + pb[None, :] * ts[:, None]
    ok = _inside_deep(gun_scene, pts, inset)
    ok &= ~((np.hypot(pts[:, 0], pts[:, 1]) <= exempt_r)
            & (np.abs(pts[:, 2]) <= exempt_z))
    best, cur = None, None                      # 最长连续有效段 [start, end)
    for i, good in enumerate(ok):
        if good and cur is None:
            cur = i
        elif not good and cur is not None:
            if best is None or i - cur > best[1] - best[0]:
                best = (cur, i)
            cur = None
    if cur is not None and (best is None or n - cur > best[1] - best[0]):
        best = (cur, n)
    if best is None:
        return None
    a, b = pts[best[0]], pts[best[1] - 1]
    if np.linalg.norm(b - a) < max(5.0, 3.0 * ds):
        return None
    return a, b


def _cluster_centerlines(vk: np.ndarray, gun_scene, inset: float,
                         exempt_r: float, exempt_z: float,
                         n_long: int, n_cross: int = 0, n_levels: int = 1,
                         ds: float = 1.0
                         ) -> list[tuple[np.ndarray, np.ndarray]]:
    """单簇三维网格中心线：簇顶点 PCA → 延伸轴 e1、带面内轴 e2、带面法向 e3
    （即用户方案里"XZ 中心线在三维展成几个面"的带面，再多层铺开）。

    网格结构：e3 的 n_levels 个等距层 × 每层 e2 的 n_long 个等距位置沿 e1
    拉纵线 + e3 中位层上 e1 的 n_cross 个等距位置沿 e2 拉横线——钣金切面
    无论走向、无论浅穿哪一层都会碰上至少一条网格线；每条候选线经
    _valid_center_run 验证，只留严格位于枪体内部深处、避开豁免块的最长段
    （薄壁处高层/低层线会被 inset 验掉，自动稀疏化，不留外线）。"""
    if len(vk) < 4:
        return []
    cen = vk.mean(axis=0)
    X = vk - cen
    try:
        _, E = np.linalg.eigh(np.cov(X.T))
    except np.linalg.LinAlgError:
        return []
    e1, e2, e3 = E[:, 2], E[:, 1], E[:, 0]
    p1, p2, p3 = X @ e1, X @ e2, X @ e3
    lo1, hi1 = np.percentile(p1, [5.0, 95.0])   # 掐头去尾，避开尖端毛刺
    lo2, hi2 = np.percentile(p2, [5.0, 95.0])
    lo3, hi3 = np.percentile(p3, [5.0, 95.0])
    m3 = float(np.median(p3))
    out: list[tuple[np.ndarray, np.ndarray]] = []
    for lv3 in np.linspace(lo3, hi3, max(1, n_levels) + 2)[1:-1]:
        for off2 in np.linspace(lo2, hi2, max(1, n_long) + 2)[1:-1]:
            r = _valid_center_run(cen + e1 * lo1 + e2 * off2 + e3 * lv3,
                                  cen + e1 * hi1 + e2 * off2 + e3 * lv3,
                                  gun_scene, inset, exempt_r, exempt_z, ds)
            if r is not None:
                out.append(r)
    for off1 in np.linspace(lo1, hi1, max(1, n_cross) + 2)[1:-1]:
        r = _valid_center_run(cen + e1 * off1 + e2 * lo2 + e3 * m3,
                              cen + e1 * off1 + e2 * hi2 + e3 * m3,
                              gun_scene, inset, exempt_r, exempt_z, ds)
        if r is not None:
            out.append(r)
    return out


def _coarse_centerlines(v: np.ndarray, f: np.ndarray, gun_scene,
                        split: list[tuple[int, float | None, float | None]],
                        r_never: float | None,
                        exempt_r: float, exempt_z: float,
                        n_clusters: int, tail_boxes: int, inset: float
                        ) -> list[tuple[np.ndarray, np.ndarray]]:
    """全方向初筛中心线模型（与盒式线框语义相反）：

    线段全部位于枪体内部深处（距枪面 ≥ inset ≥ δ）→ 钣金命中中心线
    = 已穿透枪体 = 必干涉，该方向直接判非法、不打精细射线；
    初筛通过的方向才二轮精细复核。盒式方案要求盒 ⊇ 枪体（保守超集），
    本方案只要求 线 ⊂ 枪体内部（保守子集）——开放线条天然满足，
    喉部开口、豁免区都不受影响。

    关键区：面心 kd 分簇（沿用盒式分簇），每簇 PCA 带面三维网格
    （COARSE_LEVELS 层 × 纵 COARSE_LINES + 中带面横 COARSE_CROSS）；
    非关键区：主轴等宽分段，每段 2 纵 1 横单层。
    完全落在电极豁免区内的面不参与成簇：精细模型在该区内的线段本来就不
    参与判定（_assemble_segments 豁免），豁免块内的采样点也在
    _valid_center_run 里被逐点剔除。"""
    if len(f) == 0 or n_clusters <= 0:
        return []
    crit_f, box_f, box_axis = _region_face_split(v, f, split, r_never)
    in_exempt = ((np.hypot(v[:, 0], v[:, 1]) <= exempt_r)
                 & (np.abs(v[:, 2]) <= exempt_z))
    crit_f = crit_f & ~in_exempt[f].all(axis=1)
    segs: list[tuple[np.ndarray, np.ndarray]] = []
    fcrit = f[crit_f]
    if len(fcrit):
        fc = v[fcrit].mean(axis=1)
        for gi in _kd_split_groups(fc, n_clusters):
            vk = v[np.unique(fcrit[gi])]
            segs += _cluster_centerlines(vk, gun_scene, inset,
                                         exempt_r, exempt_z,
                                         COARSE_LINES, COARSE_CROSS,
                                         COARSE_LEVELS)
    if tail_boxes > 0 and box_f.any():
        fb = f[box_f]
        fca = v[fb].mean(axis=1)[:, box_axis]
        a0, a1 = float(fca.min()), float(fca.max())
        w = (a1 - a0) / tail_boxes
        if w > 1e-9:
            idx = np.clip(((fca - a0) / w).astype(int), 0, tail_boxes - 1)
            for k in range(tail_boxes):
                fk = fb[idx == k]
                if len(fk) == 0:
                    continue
                vk = v[np.unique(fk)]
                segs += _cluster_centerlines(vk, gun_scene, inset,
                                             exempt_r, exempt_z, 2, 1)
    return segs


def _adaptive_contours(mesh: trimesh.Trimesh, step: float,
                       split: list[tuple[int, float | None, float | None]],
                       tol: float,
                       budget: int, r_never: float | None = None,
                       n_boxes: int = 0
                       ) -> list[tuple[np.ndarray, np.ndarray]]:
    """带段数预算的轮廓构建：超预算时只稀疏经线网（采样间距 ×2/×4/×8）。

    段数大头是经线（相邻层环逐点双向配对）。DP 容差 tol 全程不变，
    只放大经线采样间距。当前穿透与安全间隙统一使用膨胀焊枪线段与原始
    钣金求交，经线稀疏会扩大线网盲区；介意漏检风险可把预算设 0。
    """
    segs = _region_split_contours(mesh, step, split, tol, r_never=r_never,
                                  n_boxes=n_boxes)
    k = 1
    while budget > 0 and len(segs) > budget and k < 8:
        k *= 2
        segs = _region_split_contours(mesh, step, split, tol,
                                      mer_ds=step * k, r_never=r_never,
                                      n_boxes=n_boxes)
    return segs


def _offset_segments_by_original_normals(segs: list[tuple[np.ndarray, np.ndarray]],
                                         original_mesh: trimesh.Trimesh,
                                         clearance: float, chunk: int = 20_000
                                         ) -> list[tuple[np.ndarray, np.ndarray]]:
    """按原始焊接网格的最近顶点法向偏移端点，保持原始拓扑和段数。

    最近面投影会在棱边处投到错误的相邻面；这里与 _inflate_gun_mesh 使用
    相同的顶点焊接/外向法向规则，偏移向量有明确的一一对应关系。
    """
    if not segs or clearance <= 0:
        return segs
    support = original_mesh.copy()
    support.merge_vertices()
    if support.is_watertight and float(support.volume) < 0:
        support.invert()
    vn = np.nan_to_num(np.asarray(support.vertex_normals, dtype=float))
    norm = np.linalg.norm(vn, axis=1)
    valid = norm > 1e-12
    vn[valid] /= norm[valid, None]
    offsets = vn * float(clearance)
    tree = cKDTree(np.asarray(support.vertices, dtype=float))
    a = np.asarray([p0 for p0, _ in segs], dtype=float)
    b = np.asarray([p1 for _, p1 in segs], dtype=float)
    out_a = np.empty_like(a)
    out_b = np.empty_like(b)
    for start in range(0, len(a), chunk):
        stop = min(start + chunk, len(a))
        _, ia = tree.query(a[start:stop])
        _, ib = tree.query(b[start:stop])
        out_a[start:stop] = a[start:stop] + offsets[ia]
        out_b[start:stop] = b[start:stop] + offsets[ib]
    return [(out_a[i], out_b[i]) for i in range(len(out_a))]


def _collision_contours(original_mesh: trimesh.Trimesh,
                        collision_mesh: trimesh.Trimesh,
                        step: float, split: list,
                        tol: float, budget: int, r_never: float,
                        n_boxes: int, clearance: float):
    """生成膨胀焊枪轮廓，同时把精细段数稳定在原始焊枪量级。

    clearance>0 时，关键区在原始网格切片并应用原有经线预算，再按原始
    顶点法向偏移；非关键区仍使用少量膨胀 AABB 线框。clearance=0 走原路径。
    """
    if clearance <= 0:
        return _adaptive_contours(original_mesh, step, split, tol, budget,
                                  r_never, n_boxes)
    base = _adaptive_contours(original_mesh, step, split, tol, budget,
                              r_never, n_boxes=0)
    segs = _offset_segments_by_original_normals(base, original_mesh, clearance)
    if n_boxes > 0:
        v = np.asarray(collision_mesh.vertices, dtype=float)
        f = np.asarray(collision_mesh.faces)
        _, box_f, box_axis = _region_face_split(v, f, split, r_never)
        if box_f.any():
            segs += _multi_box_wireframe(v, f[box_f], box_axis, n_boxes)
    return segs


def _critical_region(kind: str, throat_depth: float, throat_width: float,
                     short_arm: float = 0.0
                     ) -> list[tuple[int, float | None, float | None]]:
    """关键区约束列表 [(轴, 下界, 上界)]，全部满足才算关键顶点；None 界 = 不限。

    C 枪：z ≤ 喉宽 - 静臂高度——喉宽沿 +Z（电极压紧轴）量，喉宽扣掉静臂
    高度以上是动臂+变压器主体，永不接近钣金 → 非关键（旧版误用 x 轴，
    实际 C 枪主体沿 +Z 生长，x 分割等于没分，导致整枪精密切片、段数爆炸）。
    X 枪：x ≤ 喉深（喉深沿 +X 头轴量，后部枪体非关键），不加 z 约束。
    其余（special/缺尺寸）不加喉部约束，仅受球形尾部切除约束。"""
    out: list[tuple[int, float | None, float | None]] = []
    if kind == "C" and throat_width > 0:
        out.append((2, None,
                    float(throat_width) - max(float(short_arm), 0.0)))
    elif kind == "X" and throat_depth > 0:
        out.append((0, None, float(throat_depth)))
    return out


def _calib_matrix(calib: dict) -> np.ndarray:
    """由标定字典构造 枪体系→规范系 的 4x4 变换（GunGeometry 与切片 worker 共用）。"""
    T = np.eye(4)
    calib = calib or {}
    tip = np.asarray(calib.get("tip_offset", [0, 0, 0]), dtype=float)
    if "rotation" in calib:
        R = np.asarray(calib["rotation"], dtype=float).reshape(3, 3)
    elif "axis" in calib:
        axis = np.asarray(calib["axis"], dtype=float)
        R = Transforms.rotation_to(axis / np.linalg.norm(axis),
                                   np.array([0, 0, 1.0]))[:3, :3]
    else:
        R = np.eye(3)
    T[:3, :3] = R
    T[:3, 3] = -R @ tip
    return T


def _contour_params_meta(step: float, exempt_r: float, exempt_z: float,
                         tol: float, budget: int, clearance: float,
                         tail_margin: float, n_boxes: int) -> str:
    """npz 内嵌参数签名：按路径直接加载 npz 时绕过了缓存键，靠它防止
    「参数已改、轮廓照旧」的静默错配（与 _contour_cache_key 同口径）。"""
    return (f"step={step}|exempt={exempt_r},{exempt_z}|tol={tol}"
            f"|budget={budget}|tail={clearance},{tail_margin}"
            f"|box={n_boxes}|cb={COARSE_BOXES}|ci={COARSE_INSET}"
            f"|cl={COARSE_LINES},{COARSE_LEVELS},{COARSE_CROSS}"
            f"|gun_inflate={clearance}|v21")


def _contour_cache_key(stl_path: str, t_calib: np.ndarray, step: float,
                       cache_dir: str | None,
                       split: list = (),
                       exempt_r: float = TIP_EXEMPT_R,
                       exempt_z: float = TIP_EXEMPT_Z,
                       tol: float = 0.1, budget: int = 0,
                       clearance: float = 0.0, tail_margin: float = 0.0,
                       n_boxes: int = 0) -> str | None:
    """轮廓缓存路径：键 = (STL大小+mtime, δ, 标定矩阵, 喉部分割规则, 豁免参数,
    DP 合并容差, 段数预算, 球形尾部切除参数, 非关键区建模方式, 算法版本)。
    不用全文 SHA：枪库几十把枪每把几十上百 MB，每次启动全量哈希就要几十秒。
    v11 = C 枪关键区改为 z ≤ 喉宽-静臂高度 + 非关键区默认直接丢弃。
    v12 = 经线弦贴面细分（消除凹腔处假命中），同参数下轮廓内容变化。
    v13 = 非关键区建模升级为分段盒式（n_boxes 盒数入键）。
    v14 = 新增初筛线框（关键区 kd 盒，COARSE_BOXES 入键），npz 多 cs/cd/cl。
    v15 = 初筛盒瘦身（kd 盒 8→4、对角线只留最大一对面，24→16 段/盒）。
    v16 = 初筛语义反转为中心线剔除（线 ⊂ 枪体内部，命中=必干涉）。
    v17 = 初筛中心线加密：中带面 纵5×横3 网格 + 分簇 4→8。
    v18 = 中心线三维网格化：带面法向 3 层 + 分簇 8→12（≈200 条/方向）。
    v19 = 移除最终复核采样点 vp；初筛全部密度参数进入签名。
    v20 = 安全间隙并入离线膨胀焊枪网格，轮廓按原始枪体映射电极豁免。
    v21 = 原始拓扑切片后按原始顶点法向偏移，避免膨胀褶皱导致段数爆炸。"""
    if not cache_dir:
        return None
    try:
        st = os.stat(stl_path)
        fid = f"{st.st_size}:{st.st_mtime:.0f}"
    except OSError:
        fid = ContractIO.sha256_file(stl_path)
    raw = (fid + f"|{step}|" + t_calib.tobytes().hex()
           + f"|split={split}" + f"|exempt={exempt_r},{exempt_z}"
           + f"|tol={tol}" + f"|budget={budget}"
           + f"|tail={clearance},{tail_margin}" + f"|box={n_boxes}"
           + f"|cb={COARSE_BOXES}|ci={COARSE_INSET}"
           + f"|cl={COARSE_LINES},{COARSE_LEVELS},{COARSE_CROSS}"
           + f"|gun_inflate={clearance}|v21")
    return os.path.join(
        cache_dir, f"contour_{hashlib.sha256(raw.encode()).hexdigest()[:20]}.npz")


def _assemble_segments(segs: list[tuple[np.ndarray, np.ndarray]],
                       exempt_r: float = TIP_EXEMPT_R,
                       exempt_z: float = TIP_EXEMPT_Z
                       ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """线段对列表 -> (起点, 单位方向, 长度)，含电极接触区豁免过滤：
    两端都落在「xy 半径 ≤ exempt_r 且 |z| ≤ exempt_z」的电极尖端豁免块内的
    线段不参与判定（电极贴板是工作状态）。
    注意必须有 Z 向限制：无限圆柱会把电极杆/臂根部的轮廓整段丢掉，
    导致短臂/长臂穿过薄钣金漏检。"""
    if not segs:
        return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0)
    s = np.array([p0 for p0, p1 in segs])
    v = np.array([p1 - p0 for p0, p1 in segs])
    if exempt_r > 0 and exempt_z > 0:
        r0 = np.hypot(s[:, 0], s[:, 1])
        r1 = np.hypot(s[:, 0] + v[:, 0], s[:, 1] + v[:, 1])
        z0, z1 = s[:, 2], s[:, 2] + v[:, 2]
        keep_r = ~((r0 <= exempt_r) & (r1 <= exempt_r)
                   & (np.abs(z0) <= exempt_z) & (np.abs(z1) <= exempt_z))
        s, v = s[keep_r], v[keep_r]
    l = np.linalg.norm(v, axis=1)
    ok = l > 1e-9
    return s[ok], v[ok] / l[ok, None], l[ok]


def _inflate_gun_mesh(mesh: trimesh.Trimesh, clearance: float) -> trimesh.Trimesh:
    """离线生成焊枪碰撞代理：原始网格沿外向顶点法向膨胀 clearance。

    仅处理单把焊枪，发生在预热或轮廓缓存未命中时；原始网格继续用于几何
    统计、最终变换和电极豁免映射。封闭网格先按有向体积修正整体法向方向。
    """
    if clearance <= 0:
        return mesh
    inflated = mesh.copy()
    # STL 常为三角汤；若不先焊接顶点，各面独立偏移会产生裂缝，膨胀后的
    # 顶盖/侧壁甚至可能完全没有切片。此拓扑处理只发生在离线预处理。
    inflated.merge_vertices()
    if inflated.is_watertight and float(inflated.volume) < 0:
        inflated.invert()
    vn = np.nan_to_num(np.asarray(inflated.vertex_normals, dtype=float))
    norm = np.linalg.norm(vn, axis=1)
    valid = norm > 1e-12
    if not valid.any():
        raise ValueError("焊枪网格没有有效顶点法向，无法生成膨胀碰撞代理")
    vn[valid] /= norm[valid, None]
    vertices = np.asarray(inflated.vertices, dtype=float)
    inflated.vertices = vertices + vn * float(clearance)
    return inflated


def _assemble_inflated_segments(segs: list[tuple[np.ndarray, np.ndarray]],
                                original_scene, exempt_r: float,
                                exempt_z: float, clearance: float):
    """装配膨胀轮廓，并按端点在原始枪体上的最近点恢复电极工作豁免。

    不能直接用膨胀后的坐标判断豁免，否则相当于把枪侧豁免区也扩大
    clearance。最近点查询只发生在离线预热/冷缓存切片，不进入正式检测。
    """
    s, d, l = _assemble_segments(segs, 0.0, 0.0)
    if clearance <= 0 or exempt_r <= 0 or exempt_z <= 0 or not len(l):
        return s, d, l
    e = s + d * l[:, None]
    endpoints = np.vstack([s, e]).astype(np.float32)
    closest = original_scene.compute_closest_points(
        o3d.core.Tensor(endpoints))["points"].numpy()
    a, b = closest[:len(s)], closest[len(s):]
    in_a = (np.hypot(a[:, 0], a[:, 1]) <= exempt_r) & (np.abs(a[:, 2]) <= exempt_z)
    in_b = (np.hypot(b[:, 0], b[:, 1]) <= exempt_r) & (np.abs(b[:, 2]) <= exempt_z)
    keep = ~(in_a & in_b)
    return s[keep], d[keep], l[keep]


class GunGeometry:
    """枪体几何：标定到规范系、扫掠包络半径 R_max、手柄中心、切片轮廓。"""

    def __init__(self, spec: GunSpec):
        self.spec = spec
        # 头部方向（规范系）：C=+Z（沿接近轴）、X=+X（约定见 CALIB_ROT 注释）；
        # special/未知枪型按 +Z 兜底，避免姿态择优阶段因键缺失崩溃
        self.head_local = _gun_head_local(spec.kind)
        # 标定：真实枪 STL 系 → 规范系（原点=两电极中点，+Z=接近轴即电极连线方向）
        # rotation：3×3 纯旋转（首选，滚转基准唯一确定）；
        # axis：仅指定接近轴（旧形式，滚转基准由最小旋转隐式决定，过渡兼容用）
        # 合成枪本身就在规范系生成，t_calib 恒等，不应用 calibration。
        self.t_calib = np.eye(4)
        if spec.stl_path:
            self.t_calib = _calib_matrix(spec.calibration)
        else:
            # 契约校验已拦截缺失 STL，这里是兜底
            raise ContractError([f"焊枪 {spec.id} 缺少 stl_path"])
        # 网格懒加载：轮廓缓存命中时统计量(r_max/质心等)随缓存读出，
        # 全程不碰 STL——枪库大 STL 加载是初始化主要耗时之一
        self._mesh: trimesh.Trimesh | None = None
        self.r_max = 0.0
        self.z_range = (0.0, 0.0)
        self.bbox = ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0])
        self.centroid = [0.0, 0.0, 0.0]
        self.handle_local = np.zeros(3)
        # 切片轮廓线段（build_contours 填充）
        self.seg_start = np.zeros((0, 3))
        self.seg_dir = np.zeros((0, 3))
        self.seg_len = np.zeros(0)
        # 全方向初筛中心线（严格位于枪体内部深处；命中=必干涉直接剔除，
        # 通过才二轮精细复核；空 = 不做初筛，逐方向直接精细检测）
        self.coarse_start = np.zeros((0, 3))
        self.coarse_dir = np.zeros((0, 3))
        self.coarse_len = np.zeros(0)

    def _ensure_mesh(self) -> trimesh.Trimesh:
        """按需加载网格并刷新几何统计（r_max/z_range/bbox/质心/手柄中心）。
        轻量加载：不合并顶点。切片/半径计算都不依赖共享顶点
        （链接端点量化吸附），省去顶点合并的耗时与内存峰值。"""
        if self._mesh is None:
            mesh = trimesh.load(self.spec.stl_path, force="mesh", process=False)
            mesh.apply_transform(self.t_calib)
            v = mesh.vertices
            # 扫掠包络半径：枪体所有顶点到 Z 轴距离的最大值（绕 Z 任意旋转不越界）
            self.r_max = float(np.hypot(v[:, 0], v[:, 1]).max())
            self.z_range = (float(v[:, 2].min()), float(v[:, 2].max()))
            # 规范系包围盒与质心：枪型约定体检用（头部应位于头轴正侧）
            self.bbox = (v.min(axis=0).tolist(), v.max(axis=0).tolist())
            self.centroid = v.mean(axis=0).tolist()
            # 手柄中心暂无真枪数据，取 z 最大处的包围盒中心（待真枪到位后标定）
            b = mesh.bounds
            self.handle_local = np.array([(b[0][0] + b[1][0]) / 2,
                                          (b[0][1] + b[1][1]) / 2, b[1][2]])
            self._mesh = mesh
        return self._mesh

    def release_mesh(self) -> None:
        """切片完成后释放网格：任何时刻主进程只驻留一把枪的网格。"""
        self._mesh = None

    def critical_region(self) -> list[tuple[int, float | None, float | None]]:
        """关键区约束列表（规则见 _critical_region）。
        关键区(喉部约束 ∩ 球形切除内)是真正能碰到钣金的部位，精密切片；
        非关键区轮廓复杂但可能干涉（头部有实际案例），分段盒式保守建模。"""
        return _critical_region(self.spec.kind, self.spec.throat_depth,
                                self.spec.throat_width, self.spec.short_arm)

    def tail_cut_radius(self, clearance: float, tol: float,
                        margin: float) -> float:
        """球形尾部切除半径：超过此 3D 距离的枪体部位任何摆姿都碰不到钣金。
        r_max + 2×clearance + 15 + tol + margin：
        - r_max + clearance + 15 = 钣金子集球半径（见引擎 subsets 构建）；
        - 再加一份 clearance + 轮廓容差 = 离线焊枪膨胀与 DP 偏差余量。"""
        return self.r_max + 2.0 * clearance + 15.0 + tol + margin

    def contour_cache_path(self, step: float, cache_dir: str | None,
                           exempt_r: float = TIP_EXEMPT_R,
                           exempt_z: float = TIP_EXEMPT_Z,
                           tol: float = 0.1, budget: int = 0,
                           clearance: float = 0.0,
                           tail_margin: float = 0.0,
                           n_boxes: int = 0) -> str | None:
        """轮廓缓存路径（规则见 _contour_cache_key）。"""
        return _contour_cache_key(self.spec.stl_path, self.t_calib, step, cache_dir,
                                  self.critical_region(), exempt_r, exempt_z, tol,
                                  budget, clearance, tail_margin, n_boxes)

    def _load_contour_npz(self, path: str,
                          expect_meta: str | None = None) -> bool:
        """从 npz 读轮廓+几何统计（命中即不碰 STL）。expect_meta 非空时校验
        参数签名；缺统计字段（旧版缓存）/签名不符/文件损坏一律返回 False，
        由调用方回退重新切片。"""
        try:
            d = np.load(path)
            if "r_max" not in d:         # v10 起缓存附带几何统计：命中则不碰 STL
                return False
            if expect_meta is not None and str(d["meta"]) != expect_meta:
                return False
            self.seg_start, self.seg_dir, self.seg_len = d["s"], d["d"], d["l"]
            if "cl" in d:                # v14 起缓存附带初筛线段（v16 起为中心线）
                self.coarse_start, self.coarse_dir, self.coarse_len = \
                    d["cs"], d["cd"], d["cl"]
            self.r_max = float(d["r_max"])
            self.z_range = (float(d["z_range"][0]), float(d["z_range"][1]))
            self.bbox = (d["bbox"][0].tolist(), d["bbox"][1].tolist())
            self.centroid = d["centroid"].tolist()
            self.handle_local = d["handle"]
            return True
        except Exception:
            return False

    def build_contours(self, step: float, cache_dir: str | None = None,
                       exempt_r: float = TIP_EXEMPT_R,
                       exempt_z: float = TIP_EXEMPT_Z,
                       tol: float = 0.1, budget: int = 0,
                       clearance: float = 0.0, tail_margin: float = 0.0,
                       n_boxes: int = 0) -> None:
        """沿规范系 +Z 每 δ 切片提取外轮廓线段（slice 碰撞模式用）。

        主路径是自研 z 分桶切片（每层只处理横跨该层的面）+ 端点链接 + DP 合并，
        致密 STL 截线从几十万微段合并到几百条；相交测试仍是精确的（线段-三角面）。
        tol 是 DP 合并容差：轮廓偏差 ≤ tol（0.1mm 级，不额外扩大间隙）。
        budget 是段数预算：超限时只稀疏经线网（见 _adaptive_contours），
        tol 恒定不变。n_boxes 是非关键区盒数（0=丢弃）。
        加载优先级：契约 npz_path（离线预处理，签名校验）→ 磁盘缓存 → 实时切片。
        异常时回退 trimesh section_multiplane 管线。结果按缓存键落盘。
        """
        if self.spec.npz_path:
            # 离线预处理轮廓直读：必须过参数签名校验——npz 是按路径指定的，
            # 绕过了缓存键的自动失效，签名不符 = 用旧参数切的，绝不能用
            meta = _contour_params_meta(step, exempt_r, exempt_z, tol, budget,
                                        clearance, tail_margin, n_boxes)
            if not os.path.isfile(self.spec.npz_path):
                print(f"⚠ 枪 {self.spec.id} 指定的轮廓文件不存在: "
                      f"{self.spec.npz_path}（回退实时切片）")
            elif self._load_contour_npz(self.spec.npz_path, meta):
                return
            else:
                print(f"⚠ 枪 {self.spec.id} 的轮廓文件与当前参数不符或已损坏: "
                      f"{self.spec.npz_path}（回退实时切片——"
                      f"请用 weldgun_preheat.py 重新生成）")
        cache_key = self.contour_cache_path(step, cache_dir, exempt_r, exempt_z, tol,
                                            budget, clearance, tail_margin, n_boxes)
        if cache_key and os.path.isfile(cache_key):
            # 缓存键本身已含全部参数（键即签名），无需再校验 meta
            if self._load_contour_npz(cache_key):
                return
        mesh = self._ensure_mesh()
        collision_mesh = _inflate_gun_mesh(mesh, clearance)
        original_scene = (_make_closest_scene(np.asarray(mesh.vertices, dtype=float),
                                              np.asarray(mesh.faces))
                          if clearance > 0 else None)
        split = self.critical_region()
        r_never = self.tail_cut_radius(clearance, tol, tail_margin)
        cv = np.asarray(collision_mesh.vertices, dtype=float)
        cf = np.asarray(collision_mesh.faces)
        gun_scene = _make_closest_scene(cv, cf)
        segs: list[tuple[np.ndarray, np.ndarray]] = []
        try:
            segs = _collision_contours(mesh, collision_mesh, step, split,
                                       tol, budget, r_never, n_boxes, clearance)
        except Exception:
            segs = []
        if not segs:                       # 自研路径异常/空结果 → 原始枪切片后投影
            ov = np.asarray(mesh.vertices)
            heights = np.arange(ov[:, 2].min() + step / 2, ov[:, 2].max(), step)
            paths = mesh.section_multiplane(
                [0.0, 0.0, 0.0], [0.0, 0.0, 1.0], heights)
            fb_rings: list[list[tuple[np.ndarray, bool]]] = []
            for path in paths:
                rings_p: list[tuple[np.ndarray, bool]] = []
                if path is not None:
                    if path.vertices.shape[1] == 2:  # 部分 trimesh 版本返回 Path2D
                        path = path.to_3D()          # 用其元数据里的变换抬回 3D
                    for ent in path.entities:
                        pts = np.asarray(ent.discrete(path.vertices), dtype=float)
                        if len(pts) < 2:
                            continue
                        closed = np.linalg.norm(pts[0] - pts[-1]) < 1e-6
                        if closed:
                            pts = _simplify_ring(pts[:-1], closed=True, tol=tol)
                            for i in range(len(pts)):
                                segs.append((pts[i], pts[(i + 1) % len(pts)]))
                        else:
                            pts = _simplify_ring(pts, closed=False, tol=tol)
                            for i in range(len(pts) - 1):
                                segs.append((pts[i], pts[i + 1]))
                        rings_p.append((pts, closed))
                fb_rings.append(rings_p)
            for li in range(len(fb_rings) - 1):      # 经线（同主路径，堵纬线盲区）
                segs += _meridian_segments(fb_rings[li], fb_rings[li + 1],
                                           ds=step, max_match=3.0 * step)
            if clearance > 0:
                segs = _offset_segments_by_original_normals(segs, mesh, clearance)
        if not segs:
            return
        self.seg_start, self.seg_dir, self.seg_len = _assemble_inflated_segments(
            segs, original_scene, exempt_r, exempt_z, clearance)
        # 初筛中心线与精细轮廓均来自同一把膨胀焊枪，运行时无需额外间隙阶段。
        csegs = _coarse_centerlines(cv, cf, gun_scene,
                                    split, r_never, exempt_r, exempt_z,
                                    COARSE_BOXES, n_boxes,
                                    max(COARSE_INSET, step))
        self.coarse_start, self.coarse_dir, self.coarse_len = _assemble_inflated_segments(
            csegs, original_scene, exempt_r, exempt_z, clearance)
        if cache_key:
            os.makedirs(cache_dir, exist_ok=True)
            with open(cache_key + ".tmp", "wb") as f:
                # 附带原始枪几何统计、v21 参数签名及膨胀枪初筛中心线。
                np.savez(f, s=self.seg_start, d=self.seg_dir, l=self.seg_len,
                         cs=self.coarse_start, cd=self.coarse_dir,
                         cl=self.coarse_len,
                         r_max=np.float64(self.r_max),
                         z_range=np.asarray(self.z_range),
                         bbox=np.asarray(self.bbox),
                         centroid=np.asarray(self.centroid),
                         handle=np.asarray(self.handle_local),
                         meta=np.str_(_contour_params_meta(
                             step, exempt_r, exempt_z, tol, budget,
                             clearance, tail_margin, n_boxes)))
            os.replace(cache_key + ".tmp", cache_key)


def _dp_mark(points: np.ndarray, tol: float, keep: np.ndarray) -> None:
    """Douglas-Peucker（迭代栈实现，防深递归）：标记开链上必须保留的点。
    保证合并折线到原折线的豪斯多夫距离 ≤ tol，不会丢真实角点。"""
    n = len(points)
    keep[0] = keep[n - 1] = True
    stack = [(0, n - 1)]
    while stack:
        i0, i1 = stack.pop()
        if i1 <= i0 + 1:
            continue
        a, b = points[i0], points[i1]
        e = b - a
        L2 = float(e @ e)
        seg = points[i0 + 1:i1]
        if L2 < 1e-24:
            d = np.linalg.norm(seg - a, axis=1)
        else:
            # 到**线段**（非无限直线）的距离：投影参数夹紧到 [0,1]。
            # 截面环首尾不完全闭合被判成开链时，中间点会落在首末点连线的
            # 延长线上——直线距离≈0 会把 10mm 长的链塌缩成 0.3mm 线段。
            t = np.clip(((seg - a) @ e) / L2, 0.0, 1.0)
            d = np.linalg.norm(seg - (a + t[:, None] * e), axis=1)
        k = int(np.argmax(d))
        if d[k] > tol:
            j = i0 + 1 + k
            keep[j] = True
            stack.append((i0, j))
            stack.append((j, i1))


def _simplify_ring(pts: np.ndarray, closed: bool, tol: float) -> np.ndarray:
    """共线点合并（Douglas-Peucker）。致密 STL 的切片截线是几千个共线微段，
    合并后只剩真实棱边顶点。闭环先按相距最远点对拆成两条开链再各自 DP。
    （旧的迭代剔除在角点邻点紧贴时会误删角点——弦太短则偏离量失真，
    正方形截面会丢角，轮廓失真可达几十毫米。）"""
    n = len(pts)
    if n < 4:
        return pts
    if closed:
        k = int(np.argmax(((pts - pts[0]) ** 2).sum(axis=1)))   # 离 0 最远点
        if k == 0 or k == n - 1:                                # 退化：无有效拆分点
            return pts
        chain1 = pts[:k + 1]                                    # 0..k
        chain2 = np.vstack([pts[k:], pts[:1]])                  # k..n-1,0
        k1 = np.zeros(len(chain1), dtype=bool)
        k2 = np.zeros(len(chain2), dtype=bool)
        _dp_mark(chain1, tol, k1)
        _dp_mark(chain2, tol, k2)
        idx = np.where(k1)[0].tolist()                          # 含 0 和 k
        idx += [k + i for i in np.where(k2)[0].tolist()
                if 0 < i < len(chain2) - 1]                     # 连接点 k 与 0 不重复
        if len(idx) < 3:                                        # 退化共线环，原样返回
            return pts
        return pts[np.asarray(idx, dtype=int)]
    keep = np.zeros(n, dtype=bool)
    _dp_mark(pts, tol, keep)
    return pts[keep]


class Transforms:
    """位姿变换。"""

    @staticmethod
    def rotation_to(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
        """把单位向量 src 旋转到 dst 的 4x4 变换（最小旋转）。"""
        src = src / np.linalg.norm(src)
        dst = dst / np.linalg.norm(dst)
        axis = np.cross(src, dst)
        la = np.linalg.norm(axis)
        if la < 1e-12:
            m = np.eye(4)
            if src @ dst < 0:                      # 反向：绕任意垂直轴转 180°
                perp = np.cross(src, [1, 0, 0])
                if np.linalg.norm(perp) < 1e-9:
                    perp = np.cross(src, [0, 1, 0])
                m[:3, :3] = -np.eye(3) + 2 * np.outer(perp, perp) / (perp @ perp)
            return m
        axis /= la
        angle = np.arccos(np.clip(src @ dst, -1, 1))
        return trimesh.transformations.rotation_matrix(angle, axis)

    @staticmethod
    def gun_transform(position: np.ndarray, normal: np.ndarray, theta: float,
                      flipped: bool = False) -> np.ndarray:
        """焊点摆放变换：Z 对齐法向 → 绕法向转 θ → 可选倒放 → 平移。

        flipped=True 仅用于 X 枪：绕规范系局部 X 轴翻转 180°，使局部
        Y/Z 同时反向、X 不变。翻转围绕电极中点（规范系原点）进行，
        因而焊点位置不变；最终矩阵完整包含该翻转，无需扩大角度范围。
        """
        align = Transforms.rotation_to(np.array([0, 0, 1.0]), normal)
        spin = trimesh.transformations.rotation_matrix(theta, normal)
        m = np.eye(4)
        m[:3, 3] = position
        base = m @ spin @ align
        if not flipped:
            return base
        flip = np.eye(4)
        flip[1, 1] = -1.0
        flip[2, 2] = -1.0
        return base @ flip

# =====================================================================
# 可行性引擎（原 feasibility.py）
# 逐（焊点 x 枪型 x 方向）检测，产出姿态掩码矩阵（Python 大整数，bit k=方向 k 合法）。
# - 两级方向检测（A1）：粗方向（默认 24）全量扫供选型；粗掩码稀疏的格子
#   自动加密到全方向（默认 72，即 5°/向），防窄合法窗被粗采样漏掉；
#   定枪后分配格统一加密，摆向输出精度 = 360°/directions
# - X 枪正放/倒放双位段均执行局部+X枪头90°限制；大X再叠加焊点法向30°限制
# - 每个焊点只取一次局部子集（半径 = 枪库最大 R_max + clearance + 轮廓容差）
# - 格子级并行（multiprocessing）：格子内方向串行
# - 磁盘缓存：键 = (钣金哈希, 枪库指纹, 地面法向, clearance, 方向分级参数,
#   切片间距, 轮廓容差, 焊点)
# =====================================================================

class MaskOps:
    """姿态掩码统计工具（Python 大整数位掩码）。"""

    @staticmethod
    def popcount(m: int) -> int:
        return bin(int(m)).count("1")

    @staticmethod
    def max_arc(m: int, n_dir: int) -> int:
        """最长连续合法弧；X 枪正放/倒放两个方向环分别计算后取较大者。

        n_dir 始终是每个姿态族的方向数，不是 X 枪两组方向的总数。
        旧格式只有低位正放掩码，也可按同一逻辑兼容计算。
        """
        def _arc(bits: int) -> int:
            if bits == 0:
                return 0
            seq = [(bits >> k) & 1 for k in range(n_dir)]
            best = cur = 0
            for b in seq + seq:
                cur = cur + 1 if b else 0
                best = max(best, cur)
            return min(best, n_dir)

        value = int(m)
        branch_mask = (1 << n_dir) - 1
        return max(_arc(value & branch_mask),
                   _arc((value >> n_dir) & branch_mask))


def _slice_gun_save(stl_path: str, calib: dict, step: float,
                    split: list[tuple[int, float | None, float | None]],
                    exempt_r: float, exempt_z: float,
                    tol: float, budget: int, clearance: float,
                    tail_margin: float, n_boxes: int,
                    out_path: str | None) -> tuple[int, int]:
    """轻量加载一把枪 → 分区切片 → 写 npz（轮廓+几何统计+参数签名），返回段数。

    两个调用方共用此核心：引擎多进程预切片（out_path = 缓存键路径）与
    离线预处理脚本 weldgun_preheat.py（out_path = <目录>/<枪id>.npz）。
    process=False 跳过顶点合并——切片不依赖共享顶点（链接端点量化吸附），
    省去顶点合并的内存峰值，多进程并发时内存压力降一档。
    npz 附带几何统计（r_max/质心等）：命中加载时不再加载 STL；
    附带参数签名 meta：按路径直读时校验，防止「参数已改、轮廓照旧」；
    附带初筛中心线 cs/cd/cl（位于枪体内部深处的 PCA 中带面线束：关键区
    kd 分簇 + 非关键区分段轴线，同一 mesh、同一关键区划分、同一豁免口径，
    与精细轮廓严格同源）；
    返回 (精细段数, 初筛段数)。"""
    mesh = trimesh.load(stl_path, force="mesh", process=False)
    t_calib = _calib_matrix(calib)
    mesh.apply_transform(t_calib)
    v = mesh.vertices
    r_max = float(np.hypot(v[:, 0], v[:, 1]).max())     # 原始枪包络，子集半径再加一次 clearance
    r_never = r_max + 2.0 * clearance + 15.0 + tol + tail_margin
    collision_mesh = _inflate_gun_mesh(mesh, clearance)
    cv = np.asarray(collision_mesh.vertices, dtype=float)
    cf = np.asarray(collision_mesh.faces)
    original_scene = _make_closest_scene(np.asarray(v, dtype=float),
                                         np.asarray(mesh.faces)) if clearance > 0 else None
    gun_scene = _make_closest_scene(cv, cf)
    segs = _collision_contours(mesh, collision_mesh, step, split,
                               tol, budget, r_never, n_boxes, clearance)
    s, d, l = _assemble_inflated_segments(
        segs, original_scene, exempt_r, exempt_z, clearance)
    csegs = _coarse_centerlines(cv, cf, gun_scene,
                                split, r_never, exempt_r, exempt_z,
                                COARSE_BOXES, n_boxes,
                                max(COARSE_INSET, step))
    cs, cd, cl = _assemble_inflated_segments(
        csegs, original_scene, exempt_r, exempt_z, clearance)
    if out_path and len(s):
        b = mesh.bounds
        handle = [(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2, b[1][2]]
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path + ".tmp", "wb") as f:
            np.savez(f, s=s, d=d, l=l,
                     cs=cs, cd=cd, cl=cl,
                     r_max=np.float64(r_max),
                     z_range=np.asarray([v[:, 2].min(), v[:, 2].max()]),
                     bbox=np.asarray([v.min(axis=0), v.max(axis=0)]),
                     centroid=v.mean(axis=0),
                     handle=np.asarray(handle),
                     meta=np.str_(_contour_params_meta(
                         step, exempt_r, exempt_z, tol, budget,
                         clearance, tail_margin, n_boxes)))
        os.replace(out_path + ".tmp", out_path)
    return len(s), len(cl)


def _build_contours_worker(stl_path: str, calib: dict, step: float,
                           cache_dir: str,
                           split: list[tuple[int, float | None, float | None]],
                           exempt_r: float = TIP_EXEMPT_R,
                           exempt_z: float = TIP_EXEMPT_Z,
                           tol: float = 0.1, budget: int = 0,
                           clearance: float = 0.0, tail_margin: float = 0.0,
                           n_boxes: int = 0) -> tuple[int, int]:
    """多进程切片 worker：算缓存键路径后走 _slice_gun_save。
    返回 (精细段数, 初筛段数)；worker 内串行处理、每把枪的网格用完即释放，
    内存峰值 ≈ 单枪。"""
    ckey = _contour_cache_key(stl_path, _calib_matrix(calib), step, cache_dir,
                              split, exempt_r, exempt_z, tol, budget,
                              clearance, tail_margin, n_boxes)
    return _slice_gun_save(stl_path, calib, step, split, exempt_r, exempt_z,
                           tol, budget, clearance, tail_margin, n_boxes, ckey)


def _build_contours_profiled_worker(args: tuple):
    """正式运行并行预切片：保持原返回段数，同时带回该 worker 的独立 RSS/HWM。"""
    started = time.perf_counter()
    counts = _build_contours_worker(*args)
    return counts, _memory_worker_snapshot("预切片worker", "焊枪轮廓切片", started)


def _preheat_worker(args: tuple) -> tuple[str, tuple[int, int], str | None]:
    """预热切片 worker 包装：单枪失败不拖垮整批，错误带回主进程汇总。
    返回 (stl_path, 段数, 错误信息|None)。模块级函数：multiprocessing 按
    模块路径 pickle 引用。"""
    try:
        return args[0], _build_contours_worker(*args), None
    except Exception:
        return args[0], -1, traceback.format_exc(limit=3)


def _dump_gun_contours(guns: list, out_dir: str) -> None:
    """导出简化后的枪体轮廓线段（排查轮廓简化质量用）。

    每把枪两个文件：
    - OBJ 线框（v + l 元素）：拖进 MeshLab/Blender 与原始 STL 叠加，
      检查膨胀碰撞代理是否完整；与原始表面存在 clearance 级偏差是预期，
      但不得出现缺臂、断裂或异常内缩；
    - 三视图 PNG：XY 俯视 / XZ 前视 / YZ 侧视线框，快速肉眼核对。
    坐标均为规范系（原点=电极中点，+Z=接近轴），与 STL 叠加前注意原始
    STL 需先应用该枪的标定矩阵（OBJ 注释里写了枪 id 与段数）。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    try:
        matplotlib.rcParams["font.sans-serif"] = [
            "Noto Sans CJK SC", "SimHei", "Microsoft YaHei", "sans-serif"]
        matplotlib.rcParams["axes.unicode_minus"] = False
    except Exception:
        pass
    os.makedirs(out_dir, exist_ok=True)
    n_dumped = 0
    for g in guns:
        s, d, l = g.seg_start, g.seg_dir, g.seg_len
        e = s + d * l[:, None]
        cs, cd, cl = g.coarse_start, g.coarse_dir, g.coarse_len
        ce = cs + cd * cl[:, None]
        fid = re.sub(r"[^\w\-.]+", "_", str(g.spec.id))
        stl_name = os.path.basename(g.spec.stl_path or "")
        header = (f"# gun={g.spec.id} kind={g.spec.kind} segs={len(s)} "
                  f"stl={stl_name}")
        with open(os.path.join(out_dir, f"{fid}_contour.obj"), "w") as f:
            f.write(header + "\n")
            for i in range(len(s)):
                f.write(f"v {s[i, 0]:.4f} {s[i, 1]:.4f} {s[i, 2]:.4f}\n"
                        f"v {e[i, 0]:.4f} {e[i, 1]:.4f} {e[i, 2]:.4f}\n")
            for i in range(len(s)):
                f.write(f"l {2 * i + 1} {2 * i + 2}\n")
        if len(cs):                      # 初筛中心线单独一个 OBJ，可叠加看嵌入深度
            with open(os.path.join(out_dir, f"{fid}_coarse.obj"), "w") as f:
                f.write(f"# coarse centerlines (初筛中心线) gun={g.spec.id} "
                        f"segs={len(cs)}\n")
                for i in range(len(cs)):
                    f.write(f"v {cs[i, 0]:.4f} {cs[i, 1]:.4f} {cs[i, 2]:.4f}\n"
                            f"v {ce[i, 0]:.4f} {ce[i, 1]:.4f} {ce[i, 2]:.4f}\n")
                for i in range(len(cs)):
                    f.write(f"l {2 * i + 1} {2 * i + 2}\n")
        if not len(s):
            continue
        fig, axes = plt.subplots(1, 3, figsize=(18, 6))
        for ax, (a, b, name) in zip(
                axes, [(0, 1, "XY 俯视"), (0, 2, "XZ 前视"), (1, 2, "YZ 侧视")]):
            ax.add_collection(LineCollection(
                np.stack([s[:, [a, b]], e[:, [a, b]]], axis=1),
                colors="0.2", linewidths=0.5))
            if len(cs):                  # 初筛中心线（红）应全部位于枪体内部
                                       # （被精细轮廓（黑）围住，且离轮廓 ≥ inset）
                ax.add_collection(LineCollection(
                    np.stack([cs[:, [a, b]], ce[:, [a, b]]], axis=1),
                    colors="red", linewidths=0.8, alpha=0.7))
            ax.autoscale()
            ax.set_aspect("equal")
            ax.set_title(name)
        fig.suptitle(f"{g.spec.id} ({g.spec.kind})  精细={len(s)} 段 "
                     f"初筛={len(cs)} 段  stl={stl_name}")
        fig.tight_layout()
        fig.savefig(os.path.join(out_dir, f"{fid}_contour.png"), dpi=110)
        plt.close(fig)
        n_dumped += 1
    print(f"枪轮廓已导出: {out_dir}（{len(guns)} 把枪 / {n_dumped} 张图，"
          f"黑=精细轮廓 红=初筛中心线（应嵌入枪体内部），OBJ 可与原始 STL 叠加对比）")


class GunIndex:
    """枪库索引：等价类分桶（纯 spec 尺寸，无需加载 STL）+ 共享检查序。

    - 等价类：同枪型内仅按 (喉深, 喉宽) 以 tol 取整归桶，静臂高度不参与
      划分；类内代表 = (喉深+喉宽) 最小者，其余为后备（代表失败才试）。
    - 检查序：全体代表按 (喉深+喉宽, 序号) 升序；每点先排完全部偏好枪型，
      再排其他枪型。只有偏好枪型整组检查完仍无合法枪时才开放其他枪型；
      已有合法偏好枪时，其他枪型不参与该点选型，枪型优先于枪数。
    """

    def __init__(self, specs: list[GunSpec], tol: float,
                 pref_kinds: list[str | None]):
        self.specs = specs
        buckets: dict[tuple, list[int]] = {}
        if tol <= 0:
            # 漏斗关闭：每把枪独立成类（无压缩、无后备），检查序 = 全体枪按尺寸升序
            for gi, s in enumerate(specs):
                buckets[(s.kind, gi)] = [gi]
        else:
            tol = max(float(tol), 1e-6)
            for gi, s in enumerate(specs):
                key = (s.kind, round(s.throat_depth / tol),
                       round(s.throat_width / tol))
                buckets.setdefault(key, []).append(gi)
        self.backups_of: dict[int, list[int]] = {}
        reps = []
        for members in buckets.values():
            members.sort(key=lambda gi: (specs[gi].throat_depth
                                         + specs[gi].throat_width, gi))
            reps.append(members[0])
            self.backups_of[members[0]] = members[1:]
        reps.sort(key=lambda gi: (specs[gi].throat_depth + specs[gi].throat_width, gi))
        self.reps = reps
        self.n_classes = len(reps)
        by_kind: dict[str, list[int]] = {}
        for gi in reps:
            by_kind.setdefault(specs[gi].kind, []).append(gi)
        self._by_kind = by_kind
        self._pref = pref_kinds

    def queue(self, pi: int) -> list[int]:
        """该点的代表检查序：偏好枪型整组在前，其他枪型按全局尺寸序在后。
        无偏好或偏好枪型不在枪库时使用全局序，保证所有等价类仍可被检查到。"""
        pref = self._pref[pi] if pi < len(self._pref) else None
        if pref is None or pref not in self._by_kind:
            return list(self.reps)
        return (list(self._by_kind[pref])
                + [gi for gi in self.reps if self.specs[gi].kind != pref])


@dataclass
class _FineOrderState:
    """单把枪在当前进程内的精细线段采样统计；数组顺序随轮廓同步重排。"""
    cast_count: np.ndarray
    hit_count: np.ndarray
    cells_since_reorder: int = 0


class FeasibilityEngine:
    def __init__(self, inp: TaskInput):
        # 初始化分段计时：只测耗时，不参与算法判定；由 Pipeline._begin 合入 timing。
        self.init_timing: dict[str, float] = {}
        self.worker_memory_stats: list[dict] = []
        self.inp = inp
        t_init = time.perf_counter()
        with _memory_stage("钣金加载与AABB索引"):
            self.part = PartIndex(inp.part["stl_paths"])
        self.init_timing["init_part_index_s"] = time.perf_counter() - t_init
        self.clearance = inp.params.clearance_mm
        self.n_dir = inp.params.directions
        # 两级方向检测（A1）：粗采样供选型，稀疏格/分配格再加密到全方向。
        # 粗方向数必须整除细方向数，否则退化为单级（全部按细方向检）
        cd = int(inp.params.coarse_directions)
        if cd >= self.n_dir or self.n_dir % cd != 0:
            cd = self.n_dir
        self.coarse_dir = cd
        self.coarse_ratio = self.n_dir // cd
        # 法向：上游提供未定向法向——归一化后按地面法向定号
        # （真实坐标系朝上指；未提供地面法向时按输入方向直接使用）
        gn_ref = (np.asarray(inp.ground_normal, dtype=float)
                  if inp.ground_normal is not None else None)
        self.points = []
        for w in inp.weld_points:
            pos = np.asarray(w.position, dtype=float)
            n = np.asarray(w.normal, dtype=float)
            n = n / np.linalg.norm(n)
            if gn_ref is not None and float(n @ gn_ref) < 0.0:
                n = -n
            self.points.append((w.id, pos, n))

        self.ground_normal = (None if gn_ref is None else
                              gn_ref / np.linalg.norm(gn_ref))
        if inp.ground_point is not None and self.ground_normal is None:
            raise ValueError("ground_point 必须与 ground_normal 同时提供")
        self.ground_point = (None if inp.ground_point is None else
                             np.asarray(inp.ground_point, dtype=float))
        self.allow_large_x_vertical = bool(inp.params.allow_large_x_vertical)
        # 地面约束只在字段存在时分配这些缓存；线段是直线，检查两个端点即可
        # 保证整条线段位于地面允许侧。缓存按枪复用，避免逐姿态拼接轮廓。
        self._ground_endpoint_cache: dict[int, np.ndarray] = {}
        self._ground_pose_keep: dict[tuple[int, int], int] = {}
        # 同一焊点的姿态矩阵与枪型无关，跨焊枪、初筛和精细分块复用。
        self._pose_transform_cache: dict[tuple[int, int], np.ndarray] = {}

        # ---- 姿态硬约束预剔除表（检测前过滤，不发射无效方向射线）----
        # 掩码位段：低位 [0,n_dir) = 正放；高位 [n_dir,2*n_dir) = X 枪倒放。
        # 保留原有 X 枪局部 +X 枪头不倒置逻辑，但阈值改为严格90°：正倒放均要求
        # X_world·地面法向 >= 0。倒放绕局部 X 翻转，不改变该点积，两个位段可共用
        # 枪头方向位段。大 X 先按焊点法向与地面法向的无向30°限制整点过滤；
        # 该判定与摆角、正倒放无关。C/special 只开放正放。
        # 无地面法向时与旧逻辑一致，不启用上述地面角度过滤。
        # 从此引擎掩码 = 姿态硬约束 ∧ 碰撞，可行性缓存键必须包含地面法向。
        self._pose_keep: dict[tuple[int, int], int] = {}
        if self.ground_normal is not None:
            gnn = self.ground_normal
            step = 2 * np.pi / self.n_dir
            cos_t = np.cos(np.arange(self.n_dir) * step)
            sin_t = np.sin(np.arange(self.n_dir) * step)
            z_unit = np.array([0.0, 0.0, 1.0])
            x_unit = np.array([1.0, 0.0, 0.0])
            normal_full = (1 << self.n_dir) - 1

            def _rotated_axis(align, axis, n):
                a = align @ axis
                cna = np.cross(n, a)
                ndna = n * float(n @ a)
                return (a[None] * cos_t[:, None] + cna[None] * sin_t[:, None]
                        + ndna[None] * (1.0 - cos_t)[:, None])

            for i, (_, _, n) in enumerate(self.points):
                for gi, spec in enumerate(inp.guns):
                    if spec.kind != "X":
                        self._pose_keep[(i, gi)] = normal_full
                        continue
                    if (self._is_large_x(spec)
                            and not self.allow_large_x_vertical
                            and abs(float(n @ gnn))
                            < _X_LARGE_MIN_ABS_NORMAL_DOT - _X_ANGLE_EPS):
                        self._pose_keep[(i, gi)] = 0
                        continue
                    align = Transforms.rotation_to(z_unit, n)[:3, :3]
                    head_world = _rotated_axis(align, x_unit, n)
                    head_ok = (head_world @ gnn
                               >= _X_HEAD_MIN_UP_DOT - _X_ANGLE_EPS)
                    keep_k = np.flatnonzero(head_ok)
                    branch = 0
                    for k in keep_k:
                        branch |= 1 << int(k)
                    self._pose_keep[(i, gi)] = branch | (branch << self.n_dir)

        # ---- 枪库索引 + 懒加载（上千把枪时全量加载/全矩阵检测不可行） ----
        # 等价类分桶 + 代表先行 + 逐点早停（漏斗）+ 选型失败自动加深。
        # 只预载代表枪（等价类数通常远小于枪数）；后备枪按需懒加载。
        if gn_ref is not None:
            gnn = gn_ref / np.linalg.norm(gn_ref)
            pref_kinds = ["C" if abs(float(p[2] @ gnn)) >= _PREFER_C_DOT else "X"
                          for p in self.points]
        else:
            pref_kinds = [None] * len(self.points)
        self.pref_kinds = pref_kinds
        self.gun_specs = list(inp.guns)
        # 漏斗关闭时等价类容差取 0：每枪独立成类，全量检测
        class_tol = (inp.params.gun_class_tol_mm if inp.params.funnel_enabled else 0.0)
        self.gun_index = GunIndex(self.gun_specs, class_tol, pref_kinds)
        G = len(self.gun_specs)
        self.guns: list[GunGeometry | None] = [None] * G   # 懒加载槽位
        rep_set = set(self.gun_index.reps)
        # 先做并行预切片(在加载枪网格之前!): worker 进程各自轻量加载+切片+写缓存,
        # 主进程不驻留任何枪网格。在线模式 workers=1(pythonnet 下不能 spawn),自动保持串行。
        t_gun = time.perf_counter()
        if inp.params.workers > 1 and len(rep_set) > 1:
            step_c, cdir = inp.params.slice_step_mm, inp.params.cache_dir
            tol_c = inp.params.contour_tol_mm
            budget_c = inp.params.contour_segs_budget
            clr_c = inp.params.clearance_mm
            tail_c = inp.params.tail_margin_mm
            box_c = inp.params.noncritical_boxes
            gun_meta = [(self.gun_specs[gi].stl_path, self.gun_specs[gi].calibration,
                         _critical_region(self.gun_specs[gi].kind,
                                          self.gun_specs[gi].throat_depth,
                                          self.gun_specs[gi].throat_width,
                                          self.gun_specs[gi].short_arm))
                        for gi in sorted(rep_set)
                        # 带离线轮廓 npz 的枪无需预切片：_gun 直接读 npz
                        if not self.gun_specs[gi].npz_path]
            er, ez = inp.params.tip_exempt_mm, inp.params.tip_exempt_z_mm
            cold = [(p, c, sx) for p, c, sx in gun_meta
                    if (k := _contour_cache_key(p, _calib_matrix(c), step_c,
                                                cdir, sx, er, ez, tol_c,
                                                budget_c, clr_c, tail_c,
                                                box_c)) is None
                    or not os.path.isfile(k)]
            if len(cold) > 1:
                import multiprocessing as mp
                args = [(p, c, step_c, cdir, sx, er, ez, tol_c, budget_c,
                         clr_c, tail_c, box_c) for p, c, sx in cold]
                # 进程复用（勿加 maxtasksperchild=1）：spawn 进程每重启一次就要
                # 重新 import open3d/trimesh 等（数秒），15 把枪 = 15 次冷启动，
                # 比切片本身还慢。worker 内串行处理、每把枪的网格用完即释放，
                # 内存峰值 ≈ 单枪，无需换进程。
                # 必须用 spawn: fork 子进程继承父进程(大钣金)内存页,
                # Python 引用计数写入触发写时复制,几个子进程就把内存复制爆
                try:
                    ctx = mp.get_context("spawn")
                    with ctx.Pool(min(len(cold), inp.params.workers, 4)) as pool:
                        with _memory_stage("焊枪并行预切片"):
                            results = pool.starmap(_build_contours_profiled_worker, args)
                        self.worker_memory_stats.extend(stat for _, stat in results)
                        _memory_add_worker_stats(self.worker_memory_stats)
                except Exception as ex:
                    # 并行失败由 build_contours 串行兜底，但必须留痕——
                    # 静默回退会让切片慢的原因永远无法定位
                    print(f"⚠ 并行预切片失败（{ex}），回退串行切片")
        self.init_timing["init_gun_preslice_s"] = time.perf_counter() - t_gun
        # 预载代表枪: 加载 -> 算包络 -> 建轮廓(命中缓存则不碰网格) -> 释放网格。
        # 任何时刻主进程只驻留一把枪的网格。995 把枪 NPZ 全覆盖时，这段应主要
        # 是逐把读取 NPZ；若仍很大，说明有枪回退到了实时切片或磁盘读取很慢。
        t_gun = time.perf_counter()
        with _memory_stage("焊枪轮廓加载"):
            for gi in sorted(rep_set):
                self._gun(gi)
        self.init_timing["init_gun_load_s"] = time.perf_counter() - t_gun
        # 漏斗状态（compute_funnel 惰性初始化；缓存恢复时填充）
        self.masks: np.ndarray | None = None
        self.checked: np.ndarray | None = None       # 已检测格（掩码为 0 也算已检）
        self.queue_pos: np.ndarray | None = None     # 每点检查队列位置（加深续走）
        self.feas_count: np.ndarray | None = None    # 每点已找到的可行枪数
        self.cells_checked = 0
        self.cells_refined = 0                     # A1 第二级：加密到全方向的格数
        # 初筛（中心线）遥测：_eval_dirs 累计，diagnostics["coarse_screen"] 输出
        self.stat_coarse_rays = 0       # 初筛射线数（Σ 方向数×中心线段数）
        self.stat_fine_rays = 0         # 分块提前退出后的实际精细射线数
        self.stat_fine_rays_no_exit = 0 # 保留初筛、但不提前退出所需精细射线数
        self.stat_fine_rays_hypo = 0    # 若不初筛的精细射线数（Σ 方向数×轮廓段数）
        self.stat_dirs = 0              # 检测方向总数
        self.stat_coarse_kill = 0       # 膨胀枪初筛与原始钣金相交的方向数
        self.stat_fine_hit = 0          # 膨胀枪精细轮廓与原始钣金相交的方向数
        self.stat_no_coarse = 0         # 无中心线退回纯精细的格子数
        self.stat_fine_early_exit = 0   # 在末块前命中、确实省去后续块的方向数
        self.stat_fine_block_calls = 0  # Open3D 精细分块调用次数
        self.stat_fine_reorders = 0     # 本进程内动态重排次数
        # 首命中块分布：第 1/2/3/4 块、第 5~8 块、第 9 块及以后。
        self.stat_fine_first_hit_blocks = [0] * 6
        # 每枪独立的条件命中率统计；lazy 创建，绝不写盘或跨进程共享。
        self._fine_order_state: dict[int, _FineOrderState] = {}
        self._fine_cells_seen = 0
        self.fine_dual_run = {"cells_compared": 0, "directions_compared": 0}
        self.funnel_rounds = 0
        self.candidate_deepen_rounds = 0       # 定向补检轮数（8/16/32 枪）
        self.candidate_deepen_cells = 0        # 定向补检实际新增格数
        self.candidate_deepen_gun_rounds = 0   # 各轮候选枪数之和
        self.gun_time = np.zeros(G)                  # 逐枪累计耗时（串行路径诊断用）
        self._big_ctx: dict[int, tuple[float, SubsetContext]] = {}
        t_subset = time.perf_counter()
        # 子集半径按代表枪的包络上限取；后备枪更大时走 _big_ctx 逐格兜底
        self.subset_gun_capacity = (max(self._gun(gi).r_max for gi in rep_set)
                                    if rep_set else 0.0)
        r_max = self.subset_gun_capacity + self.clearance + 15.0  # 余量防面片中心漏取
        # 相近焊点共享局部子集（一个簇只取一次子集、只建一次场景）：
        # 贪心聚类，簇半径 = r_max + 簇内散布；簇内每点的电极豁免区各自生效
        share = inp.params.subset_share_mm
        clusters: list[list[int]] = []
        centers: list[np.ndarray] = []
        for i, (_, pos, _) in enumerate(self.points):
            for ci, c in enumerate(centers):
                if np.linalg.norm(pos - c) <= share:
                    clusters[ci].append(i)
                    break
            else:
                clusters.append([i])
                centers.append(pos.copy())
        self.subsets: list[SubsetContext] = []
        self.point_cluster: list[int] = [0] * len(self.points)
        self.point_part_dist = np.full(len(self.points), np.inf)
        self.subset_cluster_stats: list[dict] = []
        for key in ("init_subset_extract_s", "init_point_distance_s",
                    "init_subset_context_s"):
            self.init_timing[key] = 0.0
        for ci, members in enumerate(clusters):
            mem_before, _ = _process_memory_mb()
            pts = np.array([self.points[i][1] for i in members])
            center = pts.mean(axis=0)
            radius = r_max + float(np.linalg.norm(pts - center, axis=1).max())

            # ① 无豁免子集：只用于「焊点-钣金表面距离」自检。
            t_part = time.perf_counter()
            with _memory_stage("钣金子集提取"):
                sub_full, full_idx = self.part.local_subset(
                    center, radius, return_indices=True)
            extract_s = time.perf_counter() - t_part

            # ② 点板距：BVH 一次构建、整簇批量查询，不再逐点扫描全部三角面。
            t_part = time.perf_counter()
            with _memory_stage("焊点-钣金距离"):
                for i, dd in zip(members, _point_mesh_dist(sub_full, pts)):
                    self.point_part_dist[i] = dd
            distance_s = time.perf_counter() - t_part
            self.init_timing["init_point_distance_s"] += distance_s

            # ③ 实际参与干涉检测的带豁免子集。
            t_part = time.perf_counter()
            with _memory_stage("钣金子集提取"):
                sub = self.part.local_subset(center, radius,
                                             exempt_r=inp.params.tip_exempt_mm,
                                             exempt_points=pts,
                                             candidate_indices=full_idx)
            extract_s += time.perf_counter() - t_part
            self.init_timing["init_subset_extract_s"] += extract_s

            # ④ 安全间隙已离线并入焊枪网格；钣金保持原始几何，直接建场景。
            t_part = time.perf_counter()
            with _memory_stage("钣金子集Open3D场景"):
                self.subsets.append(SubsetContext(sub))
            context_s = time.perf_counter() - t_part
            self.init_timing["init_subset_context_s"] += context_s
            for i in members:
                self.point_cluster[i] = ci

            mem_after, mem_peak = _process_memory_mb()
            self.subset_cluster_stats.append({
                "cluster": ci,
                "point_ids": [self.points[i][0] for i in members],
                "radius_mm": round(float(radius), 3),
                "full_faces": int(len(sub_full.faces)),
                "subset_faces": int(len(sub.faces)),
                "extract_s": round(extract_s, 4),
                "point_distance_s": round(distance_s, 4),
                "context_s": round(context_s, 4),
                "total_s": round(extract_s + distance_s + context_s, 4),
                "rss_before_mb": (round(mem_before, 1)
                                  if mem_before is not None else None),
                "rss_after_mb": (round(mem_after, 1)
                                 if mem_after is not None else None),
                "rss_delta_mb": (round(mem_after - mem_before, 1)
                                 if mem_before is not None and mem_after is not None
                                 else None),
                "process_peak_rss_mb": (round(mem_peak, 1)
                                        if mem_peak is not None else None),
            })
        self.init_timing["init_subset_s"] = time.perf_counter() - t_subset

        # ---- 钣金俯视图边缘导引场（软导引，不影响合法性）----
        # 每点一个朝外方向（垂直最近边界指向钣金外），选型偏好「该方向锥内有
        # 合法位」的枪，摆向聚类打平时优先锥内方向。无地面法向时跳过。
        self.guide: EdgeGuide2D | None = None
        self.guide_dirs: list[np.ndarray | None] = [None] * len(self.points)
        self.guide_dist = np.full(len(self.points), np.nan)
        self.guide_cos = float(np.cos(np.radians(inp.params.guide_cone_deg)))
        self._body_local: dict[int, np.ndarray | None] = {}   # 枪体质心方向缓存
        self._cone_cache: dict[tuple[int, int], int] = {}     # (点,枪)→锥内方向掩码
        t_guide = time.perf_counter()
        if GUIDE_ENABLED and gn_ref is not None:
            try:
                with _memory_stage("边缘导引场构建"):
                    self.guide = EdgeGuide2D(self.part, gn_ref,
                                             inp.params.guide_grid_mm,
                                             hole_mm=inp.params.guide_hole_mm,
                                             smooth_mm=inp.params.guide_smooth_mm)
                    for i, (_, pos, _) in enumerate(self.points):
                        d, dist = self.guide.query(pos)
                        self.guide_dirs[i] = d
                        self.guide_dist[i] = dist
            except Exception as e:
                self.guide = None
                print(f"提示：边缘导引场构建失败（{e}），回退为质心径向朝外")
        self.init_timing["init_guide_build_s"] = time.perf_counter() - t_guide

        # ---- 健全性自检：让「静默全合法」无处藏身 ----
        # 「全方向合法」除正常情况外的来源：钣金子集为空 / 枪轮廓为空，
        # 过去两条路都静默放行。这里把可能导致漏检的数据问题提前点名。
        t_checks = time.perf_counter()
        self.warnings: list[str] = []
        self.suspect_cells: list[tuple] = []   # (焊点id, 枪id, 原因)，由 _eval_dirs 填
        # 1) 焊点应贴在钣金表面上：距离过大 → 坐标系/工序配对错了
        if not len(self.part.tri_centers):
            self.warnings.append("钣金网格为空（STL 无有效面片）——一切检测都会判合法")
        far_thr = max(20.0, 3 * self.clearance)
        far = [(self.points[i][0], round(float(d), 1))
               for i, d in enumerate(self.point_part_dist)
               if d > far_thr]
        if far:
            self.warnings.append(
                f"有 {len(far)} 个焊点离钣金表面超过 {far_thr:.0f}mm"
                f"（疑似坐标系/工序配对错误）: {far[:8]}"
                + (" …" if len(far) > 8 else ""))
        # 2) 枪体几何体检：轮廓为空 / 包络半径与喉深喉宽量级不符（STL 单位错？标定错？）
        for gi in sorted(rep_set):
            gg = self.guns[gi]
            if gg is None:
                continue
            spec = gg.spec
            if len(gg.seg_len) == 0:
                self.warnings.append(
                    f"枪 {spec.id} 切片轮廓为空——该枪所有方向都会判合法（不碰任何东西），"
                    f"检查 STL 是否可读、单位是否为 mm")
            ref = max(spec.throat_depth, spec.throat_width, 1.0)
            if not (0.05 * ref <= gg.r_max <= 20.0 * ref):
                self.warnings.append(
                    f"枪 {spec.id} 包络半径 {gg.r_max:.2f}mm 与喉深 {spec.throat_depth:.0f}/"
                    f"喉宽 {spec.throat_width:.0f} 量级不符（STL 单位或标定可能有误）")
        for w in self.warnings:
            print("⚠ " + w)
        self.init_timing["init_self_check_s"] = time.perf_counter() - t_checks

    # ---------- 枪几何懒加载 ----------

    def _gun(self, gi: int) -> GunGeometry:
        gg = self.guns[gi]
        if gg is None:
            gg = GunGeometry(self.gun_specs[gi])
            gg.build_contours(self.inp.params.slice_step_mm,
                              self.inp.params.cache_dir,
                              self.inp.params.tip_exempt_mm,
                              self.inp.params.tip_exempt_z_mm,
                              self.inp.params.contour_tol_mm,
                              self.inp.params.contour_segs_budget,
                              self.inp.params.clearance_mm,
                              self.inp.params.tail_margin_mm,
                              self.inp.params.noncritical_boxes)
            gg.release_mesh()
            self.guns[gi] = gg
        return gg

    # ---------- 边缘导引锥（选型/摆向的软偏好） ----------

    def _gun_body_local(self, gi: int) -> np.ndarray | None:
        """规范系内枪体方向（xy 平面单位向量）：取枪体质心水平投影。
        C 枪脊柱在 +X 侧、X 枪配重在头侧——用质心而非枪型硬编码，对任意
        枪型/标定都成立。质心贴轴（对称枪）时无导引意义，返回 None。"""
        if gi in self._body_local:
            return self._body_local[gi]
        body = np.asarray(self._gun(gi).centroid, dtype=float)[:2]
        nb = float(np.linalg.norm(body))
        out = (np.array([body[0] / nb, body[1] / nb, 0.0]) if nb > 1e-6 else None)
        self._body_local[gi] = out
        return out

    def in_guide_cone(self, pi: int, gi: int, theta: float,
                      flipped: bool = False) -> bool:
        """指定正放/倒放及摆角下，枪体水平方向是否落在该点导引锥内。"""
        if self.guide is None or self.guide_dirs[pi] is None:
            return False
        bl = self._gun_body_local(gi)
        if bl is None:
            return False
        _, pos, n = self.points[pi]
        M = Transforms.gun_transform(pos, n, theta, flipped=flipped)
        d = M[:3, :3] @ bl
        d = d - (d @ self.guide.g) * self.guide.g     # 投影到俯视图平面
        nd = float(np.linalg.norm(d))
        return nd > 1e-9 and float(d @ self.guide_dirs[pi]) / nd >= self.guide_cos

    def guide_cone_mask(self, pi: int, gi: int) -> int:
        """正放/倒放各方向的导引锥位掩码（位段与可行性掩码一致）。
        无导引（无地面法向/点在投影外/枪质心贴轴/锥内无方向）时，该枪
        允许的姿态族返回全 1——即不约束，退化为纯碰撞合法性。"""
        key = (pi, gi)
        hit = self._cone_cache.get(key)
        if hit is not None:
            return hit
        full = self._all_pose_mask(gi)
        if self.guide is None or self.guide_dirs[pi] is None:
            self._cone_cache[key] = full
            return full
        step = 2 * np.pi / self.n_dir
        bits = 0
        branches = (0, 1) if self.gun_specs[gi].kind == "X" else (0,)
        for branch in branches:
            for k in range(self.n_dir):
                if self.in_guide_cone(pi, gi, k * step, flipped=bool(branch)):
                    bits |= 1 << (branch * self.n_dir + k)
        self._cone_cache[key] = bits or full      # 锥内无方向 = 不约束（兜底）
        return self._cone_cache[key]


    # ---------- 单格检测 ----------

    def _ctx_for(self, pi: int, gun: GunGeometry) -> SubsetContext:
        """该格的查询上下文：枪包络在共享子集容量内用子集，否则按枪现取大子集
        （后备枪可能比代表枪大——懒加载下子集半径按代表枪包络上限取的）。"""
        if gun.r_max <= self.subset_gun_capacity:
            return self.subsets[self.point_cluster[pi]]
        need = gun.r_max + self.clearance + 15.0
        got = self._big_ctx.get(pi)
        if got is None or got[0] < need:
            _, pos, _ = self.points[pi]
            with _memory_stage("大枪钣金子集提取"):
                sub = self.part.local_subset(pos, need,
                                             exempt_r=self.inp.params.tip_exempt_mm,
                                             exempt_points=np.asarray(pos).reshape(1, 3))
            with _memory_stage("大枪钣金子集Open3D场景"):
                got = (need, SubsetContext(sub))
            self._big_ctx[pi] = got
        return got[1]

    def _fine_state(self, gi: int, S: int) -> _FineOrderState:
        """取本进程、本枪的轮廓统计；只在第一次进入精细检测时分配。"""
        st = self._fine_order_state.get(gi)
        if st is None or len(st.cast_count) != S:
            st = _FineOrderState(np.zeros(S, dtype=np.uint32),
                                 np.zeros(S, dtype=np.uint32))
            self._fine_order_state[gi] = st
        return st

    def _reorder_fine(self, gi: int, gun: GunGeometry,
                      st: _FineOrderState) -> None:
        """按实际条件命中率稳定降序重排；未检测线段保留在已证低命中段之前。

        提前退出后未执行的线段没有新的观测，cast_count 不增加，因此不会
        被误当成「未命中」。稳定排序保证同分段保持当前相对顺序。
        """
        score = ((st.hit_count.astype(np.float64) + 0.5)
                 / (st.cast_count.astype(np.float64) + 1.0))
        order = np.argsort(-score, kind="stable")
        gun.seg_start = gun.seg_start[order]
        gun.seg_dir = gun.seg_dir[order]
        gun.seg_len = gun.seg_len[order]
        st.hit_count = st.hit_count[order]
        st.cast_count = st.cast_count[order]
        st.cells_since_reorder = 0
        self.stat_fine_reorders += 1

    def _pose_transform(self, pi: int, pose_index: int) -> np.ndarray:
        """返回缓存姿态矩阵；只在某焊点首次使用某方向时计算一次。"""
        key = (pi, int(pose_index))
        cached = self._pose_transform_cache.get(key)
        if cached is None:
            _, pos, n = self.points[pi]
            branch, k = divmod(int(pose_index), self.n_dir)
            cached = Transforms.gun_transform(
                pos, n, k * (2 * np.pi / self.n_dir), flipped=bool(branch))
            self._pose_transform_cache[key] = cached
        return cached

    def _eval_dirs(self, pi: int, gi: int, dir_indices: list[int]) -> np.ndarray:
        """返回逐方向非法掩码：膨胀焊枪轮廓与原始钣金做定长射线求交。

        clearance 已在离线预热时并入焊枪网格，因此命中同时覆盖直接穿透和
        安全间隙不足，不执行钣金膨胀或候选三角面距离计算。初筛线束、精细
        分块、提前退出和动态重排保持原样；姿态矩阵跨焊枪及分块缓存。
        """
        gun = self._gun(gi)
        ctx = self._ctx_for(pi, gun)
        S = len(gun.seg_len)
        D = len(dir_indices)
        if D == 0:
            return np.zeros(0, dtype=bool)
        if ctx.scene is None or S == 0:
            # 静默放行是 全方向假合法 的唯一来源——必须留痕
            why = ("钣金子集为空（焊点与钣金不在同一坐标系？工序配对错？）"
                   if ctx.scene is None else
                   "枪体轮廓为空（切片失败，或全部被电极豁免区吞掉——查 STL 单位）")
            self.suspect_cells.append((self.points[pi][0], self.gun_specs[gi].id, why))
            return np.zeros(D, dtype=bool)

        def _cast_matrix(seg_s, seg_d, seg_l, ks) -> np.ndarray:
            """返回 [方向, 线段] 命中矩阵；初筛与精细共用同一射线构造规则。"""
            rays = np.empty((len(ks) * len(seg_l), 6), dtype=np.float32)
            ns = len(seg_l)
            for j, pose_index in enumerate(ks):
                T = self._pose_transform(pi, pose_index)
                R, tr = T[:3, :3], T[:3, 3]
                rays[j * ns:(j + 1) * ns, :3] = seg_s @ R.T + tr
                rays[j * ns:(j + 1) * ns, 3:] = seg_d @ R.T
            t_hit = ctx.scene.cast_rays(o3d.core.Tensor(rays))["t_hit"].numpy()
            hit = t_hit <= np.tile(seg_l, len(ks)) + 1e-3
            return hit.reshape(len(ks), ns)

        def _cast(seg_s, seg_d, seg_l, ks) -> np.ndarray:
            return _cast_matrix(seg_s, seg_d, seg_l, ks).any(axis=1)

        def _fine_chunked(ks: list[int]) -> np.ndarray:
            """新精细路径；射线统计只记实际发射量，不记被提前退出的部分。"""
            st = self._fine_state(gi, S)
            out = np.zeros(len(ks), dtype=bool)
            active = np.arange(len(ks), dtype=np.int32)
            chunk = max(1, int(self.inp.params.fine_chunk_size))
            self.stat_fine_rays_no_exit += len(ks) * S
            for bi, start in enumerate(range(0, S, chunk)):
                if len(active) == 0:
                    break
                stop = min(start + chunk, S)
                block_ks = [ks[j] for j in active]
                hit_m = _cast_matrix(gun.seg_start[start:stop],
                                     gun.seg_dir[start:stop],
                                     gun.seg_len[start:stop], block_ks)
                n_active, n_seg = len(active), stop - start
                self.stat_fine_rays += n_active * n_seg
                self.stat_fine_block_calls += 1
                # 条件命中率只统计实际执行的观测：每条线段每方向一次 cast，
                # 命中数按段汇总；提前退出后未检测的后续段完全不计数。
                st.cast_count[start:stop] += np.uint32(n_active)
                st.hit_count[start:stop] += hit_m.sum(
                    axis=0, dtype=np.uint64).astype(np.uint32)
                hit_dirs = hit_m.any(axis=1)
                n_hit = int(hit_dirs.sum())
                if n_hit:
                    out[active[hit_dirs]] = True
                    bucket = bi if bi < 4 else (4 if bi < 8 else 5)
                    self.stat_fine_first_hit_blocks[bucket] += n_hit
                    if stop < S:
                        self.stat_fine_early_exit += n_hit
                    active = active[~hit_dirs]

            # 本地抽样双跑：参考路径仍是原来的「全量 S 一次检测、逐方向 any」。
            # 它不改变计数、不更新命中率，也不触发额外重排，只比较逐方向掩码。
            self._fine_cells_seen += 1
            dual_n = int(FINE_DUAL_RUN_SAMPLE)
            if dual_n > 0 and (self._fine_cells_seen - 1) % dual_n == 0:
                reference = _cast(gun.seg_start, gun.seg_dir, gun.seg_len, ks)
                self.fine_dual_run["cells_compared"] += 1
                self.fine_dual_run["directions_compared"] += len(ks)
                if not np.array_equal(out, reference):
                    bad = np.flatnonzero(out != reference)
                    bad_dirs = [int(ks[j]) for j in bad]
                    raise RuntimeError(
                        f"精细分块双跑掩码不一致：焊点 {self.points[pi][0]}，"
                        f"枪 {self.gun_specs[gi].id}，方向 {bad_dirs}")

            st.cells_since_reorder += 1
            every = int(FINE_REORDER_EVERY_CELLS)
            if every > 0 and st.cells_since_reorder >= every:
                self._reorder_fine(gi, gun, st)
            return out

        C = len(gun.coarse_len)
        self.stat_dirs += D
        self.stat_fine_rays_hypo += D * S
        out = np.zeros(D, dtype=bool)
        if C > 0:
            hit_c = _cast(gun.coarse_start, gun.coarse_dir,
                          gun.coarse_len, dir_indices)
            out[hit_c] = True                       # 膨胀枪命中原始钣金 = 穿透或间隙不足
            jt = np.flatnonzero(~hit_c)
            self.stat_coarse_rays += D * C
            self.stat_coarse_kill += int(hit_c.sum())
        else:
            self.stat_no_coarse += 1
            jt = np.arange(D, dtype=np.int32)

        if len(jt):
            fine_hit = _fine_chunked([dir_indices[j] for j in jt])
            out[jt] = fine_hit
            self.stat_fine_hit += int(fine_hit.sum())
        return out

    def _screen_stats(self) -> tuple:
        """初筛/精细遥测快照（进程池 worker 用：快照差值随结果带回主进程）。"""
        return (self.stat_coarse_rays, self.stat_fine_rays,
                self.stat_fine_rays_hypo, self.stat_dirs,
                self.stat_coarse_kill, self.stat_fine_hit,
                self.stat_no_coarse, self.stat_fine_rays_no_exit,
                self.stat_fine_early_exit, self.stat_fine_block_calls,
                self.stat_fine_reorders, *self.stat_fine_first_hit_blocks)

    def _add_screen_stats(self, s: tuple) -> None:
        self.stat_coarse_rays += s[0]
        self.stat_fine_rays += s[1]
        self.stat_fine_rays_hypo += s[2]
        self.stat_dirs += s[3]
        self.stat_coarse_kill += s[4]
        self.stat_fine_hit += s[5]
        self.stat_no_coarse += s[6]
        self.stat_fine_rays_no_exit += s[7]
        self.stat_fine_early_exit += s[8]
        self.stat_fine_block_calls += s[9]
        self.stat_fine_reorders += s[10]
        for i in range(6):
            self.stat_fine_first_hit_blocks[i] += s[11 + i]

    @staticmethod
    def _is_large_x(spec: GunSpec) -> bool:
        """喉深或喉宽任一达到阈值即为大 X 枪。"""
        return (spec.kind == "X"
                and (float(spec.throat_depth) >= X_LARGE_DIMENSION_MM
                     or float(spec.throat_width) >= X_LARGE_DIMENSION_MM))

    def _all_pose_mask(self, gi: int) -> int:
        """不考虑姿态硬约束时，该枪允许的姿态族及全部方向位。"""
        normal = (1 << self.n_dir) - 1
        if self.gun_specs[gi].kind == "X":
            return normal | (normal << self.n_dir)
        return normal

    def _ground_allowed(self, gi: int, M: np.ndarray) -> bool:
        """地面半空间硬约束：(p-ground_point)·unit_normal >= -eps。

        精细轮廓与初筛中心线的每条线段都检查两个端点；半空间是凸集，因此
        端点合法即可保证整段不穿过地面。r_max 先做常数时间包络判定，地面
        明显远离整把枪时不必遍历轮廓，避免给常规工况增加可观耗时。
        """
        if self.ground_point is None:
            return True
        gun = self._gun(gi)
        R, tr = M[:3, :3], M[:3, 3]
        base = float((tr - self.ground_point) @ self.ground_normal)
        eps = 1e-5
        if base - float(gun.r_max) >= -eps:
            return True
        if base + float(gun.r_max) < -eps:
            return False
        points = self._ground_endpoint_cache.get(gi)
        if points is None:
            arrays = []
            if len(gun.seg_len):
                arrays.extend((gun.seg_start,
                               gun.seg_start + gun.seg_dir * gun.seg_len[:, None]))
            if len(gun.coarse_len):
                arrays.extend((gun.coarse_start,
                               gun.coarse_start + gun.coarse_dir * gun.coarse_len[:, None]))
            points = (np.concatenate(arrays).astype(np.float64, copy=False)
                      if arrays else np.zeros((0, 3), dtype=float))
            self._ground_endpoint_cache[gi] = points
        if not len(points):
            return True
        axis_local = R.T @ self.ground_normal
        return bool((points @ axis_local).min() + base >= -eps)

    def _pruned_pose_mask(self, pi: int, gi: int) -> int:
        """姿态角度规则 ∧ 可选地面半空间；地面过滤结果按（点×枪）缓存。"""
        base = self._pose_keep.get((pi, gi), self._all_pose_mask(gi))
        if self.ground_point is None or base == 0:
            return base
        key = (pi, gi)
        cached = self._ground_pose_keep.get(key)
        if cached is not None:
            return cached
        keep = 0
        for pose_index in range(2 * self.n_dir):
            if not ((base >> pose_index) & 1):
                continue
            if self._ground_allowed(gi, self._pose_transform(pi, pose_index)):
                keep |= 1 << pose_index
        self._ground_pose_keep[key] = keep
        return keep

    def pose_allowed(self, pi: int, gi: int, theta: float,
                     flipped: bool = False) -> bool:
        """姿态硬约束：枪头/大X角度规则 + 可选地面半空间，全枪型生效。"""
        spec = self.gun_specs[gi]
        if spec.kind != "X" and flipped:
            return False
        if self.ground_normal is None:
            return True                 # 契约保证此时也不会有 ground_point
        # 非 X 枪仅在确有地面点时才需要构造矩阵，保持原路径无额外开销。
        if spec.kind != "X" and self.ground_point is None:
            return True
        _, pos, n = self.points[pi]
        M = Transforms.gun_transform(pos, n, theta, flipped=flipped)
        if not self._ground_allowed(gi, M):
            return False
        if spec.kind != "X":
            return True
        x_world = M[:3, :3] @ np.array([1.0, 0.0, 0.0])
        if float(x_world @ self.ground_normal) < _X_HEAD_MIN_UP_DOT - _X_ANGLE_EPS:
            return False
        if not self._is_large_x(spec) or self.allow_large_x_vertical:
            return True
        return bool(abs(float(n @ self.ground_normal))
                    >= _X_LARGE_MIN_ABS_NORMAL_DOT - _X_ANGLE_EPS)

    def check_cell(self, pi: int, gi: int, full: bool = False,
                   prune: bool = True) -> int:
        """返回该（焊点×枪）的正放/倒放姿态掩码（Python 大整数）。

        每个姿态族均有 n_dir 位：低位正放、高位倒放；非 X 枪高位恒为 0。
        full=False 时两个姿态族都按 coarse_ratio 抽稀，full=True 检全部允许姿态。
        prune=True 应用枪头90°及大 X 的焊点法向30°等硬约束；prune=False 仅用于诊断，
        返回对应姿态族的纯碰撞掩码。"""
        keep = (self._all_pose_mask(gi) if not prune else
                self._pruned_pose_mask(pi, gi))
        ratio = 1 if full else self.coarse_ratio
        idx = []
        for branch in range(2):
            offset = branch * self.n_dir
            idx.extend(offset + k for k in range(0, self.n_dir, ratio)
                       if (keep >> (offset + k)) & 1)
        hit = self._eval_dirs(pi, gi, idx)
        mask = 0
        for k, h in zip(idx, hit):
            if not h:
                mask |= 1 << k
        return mask

# ---------- 漏斗检测（等价类代表先行 + 逐点早停 + 可加深） ----------

    def _funnel_init_state(self):
        P, G = len(self.points), len(self.gun_specs)
        if self.masks is None:
            # object 数组存 Python 大整数：72 向掩码超 64 位，uint16 装不下
            self.masks = np.zeros((P, G), dtype=object)
            self.checked = np.zeros((P, G), dtype=bool)
            self.refined = np.zeros((P, G), dtype=bool)   # 已加密到全方向的格
            self.queue_pos = np.zeros(P, dtype=np.int32)
            self.feas_count = np.zeros(P, dtype=np.int32)

    def compute_funnel(self, top_k: int) -> np.ndarray:
        """逐点按共享检查序检测（粗方向）；每点累计找到 top_k 把可行枪即停。
        可重复调用（top_k 加倍）：队列从上次位置续走，已检格不重复检测。
        收尾自动加密粗掩码稀疏的格子（A1 第二级）。"""
        self._funnel_init_state()
        t0 = time.perf_counter()
        workers = self.inp.params.workers
        with _memory_stage("可行性漏斗检测"):
            if workers > 1 and len(self.points) > 1:
                self._compute_funnel_par(top_k, workers)
            else:
                for pi in range(len(self.points)):
                    self._check_point_funnel(pi, top_k)
        with _memory_stage("稀疏候选全向加密"):
            self.refine_sparse_cells()
        self.funnel_rounds += 1
        self.last_timing = time.perf_counter() - t0
        return self.masks

    def refine_sparse_cells(self) -> int:
        """粗掩码合法方向数 ≤ refine_legal_max 的已检格子，补做全方向检测。

        粗采样会漏掉窄合法窗（22.5° 间隔下几度的窗口整个漏检）——这是
        「明显有解却排不出」的一类来源。加密只发生在余量差的格子上，
        是 72 向精度的主要花费点，也是主要收益点。

        门控：粗方向下已找到可行枪的点整行跳过——选型有粗掩码就够，
        最终分配的那一格由第三级（选型后）加密到全方向供摆向使用，
        且细掩码 ⊇ 粗掩码（粗检过的方向在细检中结果一致），不会颠覆
        选型结论。只有「一把枪都没找到」的点才值得逐格加密捞窄窗。"""
        if self.coarse_ratio == 1 or self.masks is None:
            return 0
        thr = int(self.inp.params.refine_legal_max)
        n = 0
        for pi in range(len(self.points)):
            checked_gi = np.flatnonzero(self.checked[pi])
            if any(int(self.masks[pi, gi]) != 0 for gi in checked_gi):
                continue                        # 该点已有可行枪：不加密
            for gi in checked_gi:
                if self.refined[pi, gi]:
                    continue
                if MaskOps.popcount(int(self.masks[pi, gi])) <= thr:
                    t = time.perf_counter()
                    self.masks[pi, gi] = self.check_cell(pi, int(gi), full=True)
                    self.gun_time[int(gi)] += time.perf_counter() - t
                    n += 1
                self.refined[pi, gi] = True
        self.cells_refined += n
        return n

    def _preferred_kind_exhausted(self, pi: int) -> bool:
        """该点的偏好枪型代表队列是否已走完；走完时同桶后备也已逐一试过。"""
        pk = self.pref_kinds[pi]
        if not pk or pk not in self.gun_index._by_kind:
            return True
        if self.queue_pos is None:
            return False
        return int(self.queue_pos[pi]) >= len(self.gun_index._by_kind[pk])

    def _has_preferred_legal(self, pi: int) -> bool:
        pk = self.pref_kinds[pi]
        if not pk or self.masks is None or self.checked is None:
            return False
        return any(spec.kind == pk and self.checked[pi, gi]
                   and int(self.masks[pi, gi]) != 0
                   for gi, spec in enumerate(self.gun_specs))

    def _cell_allowed_for_selection(self, pi: int, gi: int) -> bool:
        """逐点枪型硬优先：偏好枪可用时禁止另一枪型；偏好整组失败才回退。"""
        pk = self.pref_kinds[pi]
        if not pk or self.gun_specs[gi].kind == pk:
            return True
        if self._has_preferred_legal(pi):
            return False
        return self._preferred_kind_exhausted(pi)

    def selection_legal_mask(self) -> np.ndarray:
        """返回选型可用的合法格，不改写碰撞掩码及缓存中的原始检测结果。"""
        self._funnel_init_state()
        legal = (self.masks != 0) & self.checked
        for pi, pk in enumerate(self.pref_kinds):
            if not pk:
                continue
            pref = np.fromiter((spec.kind == pk for spec in self.gun_specs),
                               dtype=bool, count=len(self.gun_specs))
            if not pref.any():
                continue
            pref_legal = legal[pi] & pref
            # 已有合法偏好枪，或偏好枪尚未全部检查完：另一枪型均不可用于本点。
            if pref_legal.any() or not self._preferred_kind_exhausted(pi):
                legal[pi] = pref_legal
        return legal

    def _check_point_funnel(self, pi: int, top_k: int):
        queue = self.gun_index.queue(pi)
        pos = int(self.queue_pos[pi])
        while self.feas_count[pi] < top_k and pos < len(queue):
            gi = queue[pos]
            pos += 1
            # 新队列中其他枪型全部位于偏好枪型之后；一旦偏好枪已有合法解，
            # 不得为了减少枪数继续引入另一枪型，本点检查到此结束。
            if (self.pref_kinds[pi]
                    and self.gun_specs[gi].kind != self.pref_kinds[pi]
                    and self._has_preferred_legal(pi)):
                pos = len(queue)
                break
            if self._check_cell_cached(pi, gi) != 0:
                self.feas_count[pi] += 1
                continue
            # 代表失败：试同桶后备（喉深/喉宽相近，个别点可能只差这一档）
            for bj in self.gun_index.backups_of.get(gi, ()):
                if self._check_cell_cached(pi, bj) != 0:
                    self.feas_count[pi] += 1
                    break
        self.queue_pos[pi] = pos

    def _check_cell_cached(self, pi: int, gi: int) -> int:
        if not self.checked[pi, gi]:
            t = time.perf_counter()
            self.masks[pi, gi] = self.check_cell(pi, gi)
            self.checked[pi, gi] = True
            self.cells_checked += 1
            self.gun_time[gi] += time.perf_counter() - t
        return int(self.masks[pi, gi])

    def complete_promising_candidates(self, limit: int,
                                      priority_gun_ids: set[str] | None = None,
                                      reuse_gun_ids: set[str] | None = None) -> int:
        """选型失败后，优先补齐少量高潜力枪在未检焊点上的格子。

        候选必须已经在至少一个焊点上确认合法。排序首先看覆盖上限
        （已确认合法点数 + 未检点数），再看是否属于当前部分方案、已确认覆盖数、
        跨序复用和尺寸。未检格只表示未知，绝不当成非法或合法参与求解。

        返回实际新增检测格数。queue_pos/feas_count 仍只描述原均匀队列：定向
        补检只是增加可见格，避免后续队列经过这些枪时重复累计 feasible 数。
        """
        self._funnel_init_state()
        priority_gun_ids = priority_gun_ids or set()
        reuse_gun_ids = reuse_gun_ids or set()
        legal = self.selection_legal_mask()
        known = legal.sum(axis=0)
        unknown = (~self.checked).sum(axis=0)
        upper = known + unknown
        candidates = [gi for gi in range(len(self.gun_specs))
                      if known[gi] > 0 and unknown[gi] > 0]
        if not candidates:
            return 0

        def _rank(gi: int):
            spec = self.gun_specs[gi]
            return (int(upper[gi]), spec.id in priority_gun_ids,
                    int(known[gi]), spec.id in reuse_gun_ids,
                    -(spec.throat_depth + spec.throat_width), -gi)

        candidates.sort(key=_rank, reverse=True)
        chosen = candidates[:max(1, int(limit))]
        before = self.cells_checked
        for gi in chosen:
            # 已检格由 _check_cell_cached 去重；只补当前枪尚未见过的焊点。
            for pi in np.flatnonzero(~self.checked[:, gi]):
                if not self._cell_allowed_for_selection(int(pi), gi):
                    continue
                self._check_cell_cached(int(pi), gi)
        added = self.cells_checked - before
        self.candidate_deepen_rounds += 1
        self.candidate_deepen_cells += added
        self.candidate_deepen_gun_rounds += len(chosen)
        return added

    def funnel_exhausted(self) -> bool:
        """True = 所有点的检查队列都已走完（继续加深也不会有新候选）。

        注意不能按"已找到 top_k 把"判停：已达标的点若队列没走完，其后面的
        通用枪可能正是选型缺的那把——选型失败时这些点也要继续加深。"""
        return all(self.queue_pos[pi] >= len(self.gun_index.queue(pi))
                   for pi in range(len(self.points)))

    def _compute_funnel_par(self, top_k: int, workers: int):
        """点集交错分块；worker 各自懒加载（只加载自己点检到的枪），行不相交。"""
        P = len(self.points)
        chunks = [list(range(i, P, workers)) for i in range(workers)]
        args = [(rows, top_k, self.masks.copy(), self.checked.copy(),
                 self.queue_pos.copy(), self.feas_count.copy())
                for rows in chunks if rows]
        # spawn：父进程已持有 open3d/TBB 状态时 fork 会死锁；spawn 干净重建
        ctx = mp.get_context("spawn")
        with ctx.Pool(workers, initializer=_pool_funnel_init,
                      initargs=(self.inp,)) as pool:
            for rows, m, c, q, f, cc, ss, mem in pool.imap_unordered(
                    _pool_funnel_chunk, args):
                self.masks[rows] = m[rows]
                self.checked[rows] = c[rows]
                self.queue_pos[rows] = q[rows]
                self.feas_count[rows] = f[rows]
                self.cells_checked += cc
                self._add_screen_stats(ss)
                self.worker_memory_stats.append(mem)
                _memory_add_worker_stats([mem])

    # ---------- 缓存 ----------

    @staticmethod
    def gunlib_fingerprint(guns: list[GunSpec]) -> str:
        # 尺寸+修改时间+标定矩阵：枪 STL 被替换或标定约定调整（如 X 枪 180° 翻转）
        # 时缓存自动失效，又避免每次哈希大文件。
        # npz 路径+大小+mtime 也要入指纹：离线轮廓文件被替换（重切）后
        # 可行性矩阵必须作废重算
        def _npz_sig(g: GunSpec) -> str:
            p = g.npz_path
            if p and os.path.isfile(p):
                st = os.stat(p)
                return f"{p}:{st.st_size}:{st.st_mtime:.0f}"
            return ""
        raw = ";".join(f"{g.id}:{g.throat_depth},{g.throat_width},{g.short_arm}"
                       f":{os.path.getsize(g.stl_path)}:{os.path.getmtime(g.stl_path):.0f}"
                       f":{np.asarray(g.calibration['rotation'], dtype=float).tobytes().hex()}"
                       f":npz={_npz_sig(g)}"
                       for g in guns)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def cache_key(self) -> str:
        # 焊点位置+法向必须参与缓存键：同一钣金+枪库换一批焊点/法向，旧矩阵作废
        pts_raw = ";".join(f"{p[0]}:{','.join(f'{x:.3f}' for x in p[1])}"
                           f":{','.join(f'{x:.3f}' for x in p[2])}"
                           for p in self.points)
        pts_hash = hashlib.sha256(pts_raw.encode()).hexdigest()[:16]
        # 注意：必须先算 part_hash 再拼接——「a or b + c」中 + 优先级高于 or，
        # 不拆开会变成「有 sha256 时缓存键只剩钣金哈希」，不同焊点/枪库共用缓存
        part_hash = (self.inp.part.get("sha256")
                     or ContractIO.sha256_files(self.inp.part["stl_paths"]))
        # 地面法向必须入键：姿态预剔除后引擎掩码 = 姿态硬约束 ∧ 碰撞。
        gn_raw = ("none" if self.inp.ground_normal is None else
                  ",".join(f"{float(x):.4f}" for x in self.inp.ground_normal))
        gp_raw = ("none" if self.inp.ground_point is None else
                  ",".join(f"{float(x):.4f}" for x in self.inp.ground_point))
        raw = (part_hash
               + "|" + self.gunlib_fingerprint(self.inp.guns)
               + f"|{self.clearance}|{self.n_dir}"
               + f"|{self.coarse_dir}|{self.inp.params.refine_legal_max}"
               + f"|{self.inp.params.slice_step_mm}"
               + f"|{self.inp.params.contour_tol_mm}"
               + f"|budget={self.inp.params.contour_segs_budget}"
               + f"|tail_margin={self.inp.params.tail_margin_mm}"
               + f"|subset_share={self.inp.params.subset_share_mm}"
               + "|collision=gun-inflated-projected-contours-v1"
               + f"|cv=19"               # v19=可选地面半空间 + 原始钣金轮廓检测
               + "|xpose=normal-flipped-head90-normal30-v5"
               + "|ground=halfspace-all-contour-endpoints-v1"
               + f"|allow_large_x_vertical={self.allow_large_x_vertical}"
               + f"|box={self.inp.params.noncritical_boxes}"
               # cb（初筛分簇数）不入键：初筛只做剪枝不改判定，掩码与初筛
               # 参数无关——调中心线密度不应让全部可行性掩码重算
               + f"|{self.inp.params.tip_exempt_mm}|{self.inp.params.tip_exempt_z_mm}"
               + f"|{self.inp.params.gun_class_tol_mm}"   # 检查序依赖分桶容差
               + "|gclass=kind-depth-width-v3"           # 偏好枪型整组先行，v2 队列缓存作废
               + f"|gn={gn_raw}"
               + f"|gp={gp_raw}"
               + "|" + pts_hash)
        return hashlib.sha256(raw.encode()).hexdigest()[:24]

    def load_or_compute_funnel(self) -> tuple[np.ndarray, bool]:
        """读缓存恢复漏斗状态（含已检格/加密格/队列位置，可直接续走加深）；
        未命中按 params.funnel_top_k 做首轮检测。
        缓存的是「姿态硬约束 ∧ 碰撞」双位段掩码（姿态预剔除在检测时生效）。"""
        self._funnel_init_state()
        path = os.path.join(self.inp.params.cache_dir, f"feas_{self.cache_key()}.pkl")
        if os.path.isfile(path):
            with _memory_stage("可行性缓存读取"):
                with open(path, "rb") as f:
                    cached = pickle.load(f)
            if (isinstance(cached, dict) and cached.get("version") == 9
                    and cached["masks"].shape == self.masks.shape):
                self.masks = cached["masks"]
                self.checked = cached["checked"]
                self.refined = cached.get("refined",
                                          np.zeros_like(self.checked))
                self.queue_pos = cached["queue_pos"]
                self.feas_count = cached["feas_count"]
                self.refine_sparse_cells()       # 阈值/分级参数调过也可补齐加密
                return self.masks, True
        self.compute_funnel(self.inp.params.funnel_top_k)
        return self.masks, False

    def save_cache(self):
        """漏斗结束后落盘（含加深与加密后的状态）。"""
        os.makedirs(self.inp.params.cache_dir, exist_ok=True)
        path = os.path.join(self.inp.params.cache_dir, f"feas_{self.cache_key()}.pkl")
        tmp = path + ".tmp"
        with _memory_stage("可行性缓存写入"):
            with open(tmp, "wb") as f:
                pickle.dump({"version": 9, "masks": self.masks, "checked": self.checked,
                             "refined": self.refined,
                             "queue_pos": self.queue_pos, "feas_count": self.feas_count}, f)
            os.replace(tmp, path)

    def recheck_upright_lost(self, max_per_kind: int = 1) -> list:
        """诊断：全灭点里「纯碰撞有解、但被姿态硬约束全部排除」的点。

        姿态预剔除后引擎不再存纯碰撞掩码，该信息只能靠复检还原：对每个
        全灭点，每枪型取尺寸最小的一把枪做全姿态、不剔除的复检（每点
        ≤2 格）；有纯碰撞合法方向即说明是被姿态规则排除的。"""
        if not self._pose_keep or self.masks is None:
            return []
        order: dict[str, list[int]] = {}
        for gi, s in sorted(enumerate(self.gun_specs),
                            key=lambda t: (t[1].throat_depth + t[1].throat_width)):
            order.setdefault(s.kind, []).append(gi)
        reps = [gi for gs in order.values() for gi in gs[:max_per_kind]]
        lost = []
        for pi, (pid, _, _) in enumerate(self.points):
            if (self.masks[pi] != 0).any():
                continue
            for gi in reps:
                if self.check_cell(pi, gi, full=True, prune=False) != 0:
                    lost.append(pid)
                    break
        return lost


# ---------- 进程池（spawn 上下文，子进程经 initializer 干净重建引擎） ----------
# 必须是模块级函数：multiprocessing 按模块路径 pickle 引用

_pool_engine: FeasibilityEngine | None = None


def _pool_funnel_init(inp: TaskInput):
    global _pool_engine
    _pool_engine = FeasibilityEngine(inp)


def _pool_funnel_chunk(args):
    started = time.perf_counter()
    rows, top_k, masks, checked, queue_pos, feas_count = args
    e = _pool_engine
    e._funnel_init_state()
    e.masks, e.checked = masks, checked
    e.queue_pos, e.feas_count = queue_pos, feas_count
    s0 = e._screen_stats()          # 快照差值带回：同 worker 跨 chunk 不累加重复
    c0 = e.cells_checked            # 检测格数同样按差值汇总，避免重复计数
    for pi in rows:
        e._check_point_funnel(pi, top_k)
    s1 = e._screen_stats()
    delta = tuple(b - a for a, b in zip(s0, s1))
    mem = _memory_worker_snapshot("可行性worker", "可行性漏斗检测", started)
    return (rows, e.masks, e.checked, e.queue_pos, e.feas_count,
            e.cells_checked - c0, delta, mem)


# =====================================================================
# 选型求解器（原 selection.py）
# 输入可行性矩阵 masks[P, G]，输出枪型集合 + 焊点分配 + 未覆盖点。
# 求解：单枪/双枪/三枪全部枚举为候选（突破最小枪数限制——枪型匹配优先于枪数，
#       焊点方向混杂时允许用 2 把枪换取各点枪型合适）。
# 打分：枪型匹配数（法向与地面法向夹角 <30° 的点偏好 C 枪、其余偏好通用的 X 枪）
#       → 枪数少（枪型匹配相同时少配枪）
#       → 多序复用数（其他工序已选中的枪优先，全线枪型种类最少化）
#       → 尺寸优先（喉深+喉宽库内归一化总和，小枪优先）
#       → 合法方向数（短板优先）→ 最长连续弧长 → 参数居中 → 通用枪优先。
# =====================================================================

class SelectionSolver:

    @staticmethod
    def _greedy_cover(la: np.ndarray, active: np.ndarray, masks: np.ndarray,
                      guns: list[GunSpec], legal: np.ndarray, n_dir: int,
                      limit: int, preferred_kinds=None, guide_cone_fn=None,
                      reuse_ids=None) -> tuple[list[int], np.ndarray]:
        """最多 limit 把枪的增量覆盖；每步先 maximizes 新增覆盖，再按原评分破平。"""
        covered = np.zeros(masks.shape[0], dtype=bool)
        chosen: list[int] = []
        for _ in range(max(0, int(limit))):
            gains = (la & ~covered[:, None]).sum(axis=0)
            if gains.size == 0 or gains.max() == 0:
                break
            tied = np.flatnonzero(gains == gains.max())
            if len(tied) > 1:
                tied = np.asarray(sorted(
                    tied,
                    key=lambda a: SelectionSolver._score(
                        (int(active[a]),), masks, guns, legal, n_dir,
                        preferred_kinds, guide_cone_fn, reuse_ids)[0],
                    reverse=True))
            best = int(tied[0])
            chosen.append(int(active[best]))
            covered |= la[:, best]
        return chosen, covered

    @staticmethod
    def _recommendation(sol, masks: np.ndarray, guns: list[GunSpec],
                        legal: np.ndarray, n_dir: int, point_ids=None,
                        preferred_kinds=None, guide_cone_fn=None,
                        include_assignment: bool = False) -> dict:
        """用户推荐项。完整方案只列枪组，避免大量方案的重复分配撑爆输出。"""
        sol = tuple(sol)
        covered = np.zeros(masks.shape[0], dtype=bool)
        for gi in sol:
            covered |= legal[:, gi]
        key = (lambda r: str(point_ids[r])) if point_ids else (lambda r: str(r))
        uncovered = [key(r) for r in range(masks.shape[0]) if not covered[r]]
        out = {
            "status": "partial" if uncovered else "ok",
            "selected_guns": [guns[g].id for g in sol],
            "coverage_count": int(covered.sum()),
            "uncovered_points": uncovered,
        }
        if include_assignment:
            amap = SelectionSolver.assign_points(
                sol, masks, legal, n_dir, guns, preferred_kinds, guide_cone_fn)
            out["assignment"] = {key(r): guns[gi].id for r, gi in amap.items()}
            out["covered_points"] = [key(r) for r in range(masks.shape[0]) if covered[r]]
        return out

    @staticmethod
    def solve(masks: np.ndarray, guns: list[GunSpec],
              max_guns: int = 3, n_dir: int = 16,
              point_ids: list[int] | None = None,
              preferred_kinds: list[str | None] | None = None,
              guide_cone_fn=None,
              reuse_ids: set[str] | None = None,
              legal_mask: np.ndarray | None = None) -> dict:
        """preferred_kinds：每点的偏好枪型（"C"/"X"/None），由法向与地面法向夹角决定。
        guide_cone_fn(pi, gi) -> int：该（点×枪）落在钣金边缘导引锥内的方向掩码
        （FeasibilityEngine.guide_cone_mask；无导引场时传 None）。
        reuse_ids：其他工序已选中的枪 id 集合——多序场景下复用枪加分
        （只影响打分，不改变覆盖约束；None/空集 = 无此偏好）。
        legal_mask：逐点枪型硬优先后的可选格；None 时退化为 masks != 0。"""
        P, G = masks.shape
        legal = masks != 0 if legal_mask is None else legal_mask  # [P, G] bool
        uncovered = [i for i in range(P) if not legal[i].any()]

        # 稀疏化：只在活跃枪（至少对一个点合法）上枚举组合——
        # 漏斗剪枝/大枪库下活跃枪远少于 G，组合枚举量从 C(G,2) 降到 C(A,2)
        active = np.flatnonzero(legal.any(axis=0))
        la = legal[:, active]
        A = len(active)

        solutions = []
        # 单枪/双枪/三枪全部枚举为候选，再统一评分：全覆盖是硬条件，
        # 枪型匹配是第一优先级，匹配相同时枪数更少者优先，可为凑枪型多配枪。
        for a in range(A):
            if la[:, a].all():
                solutions.append((int(active[a]),))
        if max_guns >= 2 and A >= 2:
            for x, y in itertools.combinations(range(A), 2):
                if (la[:, x] | la[:, y]).all():
                    solutions.append((int(active[x]), int(active[y])))
        if max_guns >= 3 and A >= 3:
            uncovered_mask = np.ones(P, dtype=bool)
            chosen = []
            for _ in range(max_guns):
                gains = (la & uncovered_mask[:, None]).sum(axis=0)
                if gains.size == 0 or gains.max() == 0:
                    break                      # 剩余点谁都盖不住；避免重复选同一把枪
                best = int(np.argmax(gains))
                chosen.append(best)
                uncovered_mask &= ~la[:, best]
                if not uncovered_mask.any():
                    break
            if not uncovered_mask.any():
                solutions.append(tuple(int(active[i]) for i in chosen))
                # 枚举全部三元组（活跃枪大时组合爆炸，跳过枚举只留贪心解）
                if A <= 120:
                    for tri in itertools.combinations(range(A), 3):
                        cover = la[:, tri[0]] | la[:, tri[1]] | la[:, tri[2]]
                        if cover.all():
                            solutions.append(tuple(int(active[i]) for i in tri))
        if not solutions:
            # 无法全覆盖 ≠ 一把都摆不上：贪心选「覆盖增量最大」的枪（最多
            # max_guns 把），能摆的点照常给出选型+分配，摆不了的进
            # uncovered_points——下游 ok/partial 都会输出完整摆放结果，
            # 不会出现 partial 就一把枪都不摆的情况
            key = (lambda r: str(point_ids[r])) if point_ids else (lambda r: str(r))
            greedy, covered = SelectionSolver._greedy_cover(
                la, active, masks, guns, legal, n_dir, max_guns,
                preferred_kinds, guide_cone_fn, reuse_ids)
            # 主解仍受 max_guns 限制；用户推荐独立搜索最多十把，尽可能多覆盖。
            recommended_guns, _ = SelectionSolver._greedy_cover(
                la, active, masks, guns, legal, n_dir, 10,
                preferred_kinds, guide_cone_fn, reuse_ids)
            recommendations = ([SelectionSolver._recommendation(
                recommended_guns, masks, guns, legal, n_dir, point_ids,
                preferred_kinds, guide_cone_fn, include_assignment=True)]
                if recommended_guns else [])
            if not greedy:
                return {"status": "infeasible",
                        "uncovered_points": [key(i) for i in uncovered],
                        "recommendations": recommendations,
                        "message": f"{max_guns} 把枪无法覆盖全部焊点，需人工指定特殊枪"}
            assignment = SelectionSolver.assign_points(
                tuple(greedy), masks, legal, n_dir, guns, preferred_kinds,
                guide_cone_fn)
            uncovered_out = [key(r) for r in range(P) if r not in assignment]
            return {
                "status": "partial",
                "selected_guns": [guns[g].id for g in greedy],
                "assignment": {key(r): guns[gi].id for r, gi in assignment.items()},
                "uncovered_points": uncovered_out,
                "recommendations": recommendations,
                "message": (f"{len(uncovered_out)} 个焊点在当前枪库/限制下摆不出，"
                            f"其余 {len(assignment)} 个已照常输出摆放；"
                            f"未覆盖点需人工处理或特殊枪"),
            }

        # 贪心解可能与枚举解重复；按枪集合去重但保留首次出现顺序，主解评分不变。
        unique_solutions = []
        seen_solutions = set()
        for sol in solutions:
            signature = tuple(sorted(sol))
            if signature not in seen_solutions:
                seen_solutions.add(signature)
                unique_solutions.append(sol)
        scored = sorted(((SelectionSolver._score(sol, masks, guns, legal, n_dir,
                                                 preferred_kinds, guide_cone_fn,
                                                 reuse_ids), sol)
                         for sol in unique_solutions), key=lambda x: x[0][0], reverse=True)
        best_score, best_sol = scored[0]
        assignment = SelectionSolver.assign_points(best_sol, masks, legal, n_dir,
                                                   guns, preferred_kinds,
                                                   guide_cone_fn)
        key = (lambda r: str(point_ids[r])) if point_ids else (lambda r: str(r))
        recommendations = []
        for rank, (_, sol) in enumerate(scored, start=1):
            rec = SelectionSolver._recommendation(
                sol, masks, guns, legal, n_dir, point_ids,
                preferred_kinds, guide_cone_fn, include_assignment=False)
            rec["rank"] = rank
            rec["is_primary"] = sol == best_sol
            recommendations.append(rec)
        return {
            "status": "ok",
            "selected_guns": [guns[g].id for g in best_sol],
            "n_alternative_solutions": len(unique_solutions) - 1,
            "recommendations": recommendations,
            "score": best_score[0],
            "assignment": {key(r): guns[gi].id for r, gi in assignment.items()},
            "uncovered_points": [point_ids[i] if point_ids else i for i in uncovered],
        }

    @staticmethod
    def _score(sol, masks, guns, legal, n_dir, preferred_kinds=None,
               guide_cone_fn=None, reuse_ids=None):
        """打分：返回可比较元组（越大越好）。

        reuse_ids：其他工序已选中的枪 id 集合——方案内复用枪把数，
        排在 kind_match、枪数之后：先满足枪型偏好，再少配枪，最后才比较
        跨序复用；None/空集 = 无此偏好。"""
        P = masks.shape[0]
        # 每个焊点取组内余量最大枪的掩码
        slack = np.zeros(P)
        arcs = np.zeros(P)
        for p in range(P):
            best_m = max((int(masks[p, g]) for g in sol if legal[p, g]),
                         key=lambda m: (MaskOps.popcount(m), MaskOps.max_arc(m, n_dir)),
                         default=0)
            slack[p] = MaskOps.popcount(best_m)
            arcs[p] = MaskOps.max_arc(best_m, n_dir)
        min_slack = slack.min()                  # 短板原则：最差点决定余量
        min_arc = arcs.min()
        # 参数居中：所选枪三特征在库内归一化位置距 0.5 的偏差（越小越好）
        lib = np.array([[g.throat_depth, g.throat_width, g.short_arm] for g in guns])
        span = np.maximum(lib.max(axis=0) - lib.min(axis=0), 1e-9)
        center_dev = 0.0
        for g in sol:
            pos = (np.array([guns[g].throat_depth, guns[g].throat_width, guns[g].short_arm])
                   - lib.min(axis=0)) / span
            center_dev += np.abs(pos - 0.5).sum()
        priority = sum(guns[g].priority for g in sol)
        # 尺寸优先：所选枪喉深+喉宽的库内归一化总和，越小越优先——
        # 先用小枪，小枪干涉/够不到再逐级换大的
        span_dw = np.maximum(lib[:, :2].max(axis=0) - lib[:, :2].min(axis=0), 1e-9)
        lo_dw = lib[:, :2].min(axis=0)
        size = 0.0
        for g in sol:
            pos_dw = (np.array([guns[g].throat_depth, guns[g].throat_width]) - lo_dw) / span_dw
            size += float(pos_dw.sum())
        # 枪型偏好：方案内「偏好枪型可合法覆盖」的焊点数，越多越好（软偏好）
        kind_match = 0
        if preferred_kinds:
            for p in range(P):
                pk = preferred_kinds[p]
                if pk and any(legal[p, g] and guns[g].kind == pk for g in sol):
                    kind_match += 1
        # 多序复用：方案内已被其他工序选中的枪把数，越多越好（软偏好，
        # 只影响打分、不改变覆盖约束）——全线枪型种类最少化，减少换枪/备枪
        reuse = 0
        if reuse_ids:
            reuse = sum(1 for g in sol if guns[g].id in reuse_ids)
        # 边缘导引偏好：方案内「至少一把枪有合法方向落在钣金朝外导引锥内」的
        # 焊点数（枪身探出钣金边缘，干涉与工装冲突最少）。排在枪数之后：
        # 不为凑导引多配枪，同枪数方案里优先导相容的
        guide_match = 0
        if guide_cone_fn is not None:
            for p in range(P):
                if any(legal[p, g]
                       and (int(masks[p, g]) & guide_cone_fn(p, g))
                       for g in sol):
                    guide_match += 1
        return ((kind_match, -len(sol), reuse, guide_match, -size, min_slack,
                 min_arc, -center_dev, priority),)

    @staticmethod
    def assign_points(sol, masks, legal, n_dir, guns=None,
                      preferred_kinds=None, guide_cone_fn=None) -> dict[int, int]:
        """每个焊点分配所选枪中余量最大的一把；有枪型偏好时先在偏好枪型里挑，
        其次优先有导引锥内合法方向的枪。"""
        out = {}
        for p in range(masks.shape[0]):
            cands = [g for g in sol if legal[p, g]]
            if cands and guns is not None and preferred_kinds and preferred_kinds[p]:
                pref = [g for g in cands if guns[g].kind == preferred_kinds[p]]
                if pref:
                    cands = pref
            if cands and guide_cone_fn is not None:
                gc = [g for g in cands if int(masks[p, g]) & guide_cone_fn(p, g)]
                if gc:
                    cands = gc
            if cands:
                out[p] = max(cands, key=lambda g: (MaskOps.popcount(int(masks[p, g])),
                                                   MaskOps.max_arc(int(masks[p, g]), n_dir)))
        return out


# =====================================================================
# 多序全局选型（全局集合覆盖）
# 各序可行性相互独立算完后，把「选哪几把枪」从逐序决策升级为全局决策：
# 全线总枪数最小化（预算 global_budget → global_budget_max 逐档放宽），
# 次目标 = 枪型匹配/导引/尺寸/余量的跨序聚合。零外部依赖（位掩码搜索），
# pythonnet 嵌入式环境可直接运行。
# =====================================================================

class GlobalSelectionSolver:
    """多序全局集合覆盖选型。

    - 覆盖单元 = （序 × 焊点），全体拼成一个 Python 大整数位掩码空间；
    - 枪按 id 跨序认同：同一把枪在各序的「已检且可行」格取并集 = 覆盖集；
    - 只在已检格上求解：未检格 = 未知 = 不可用（候选可见性由漏斗 +
      跨序候选同步轮保证，见 Pipeline.run_multi）；
    - 主目标 min 总枪数：预算 budget_lo → budget_hi 逐档精确搜索
      （DFS + 下界剪枝 + 节点预算保护），第一档能全覆盖即定案；
      全部预算失败 → 贪心 + 冗余剔除给出最小已知覆盖（over_budget=True）；
    - 任何枪都盖不住的点（当前可见范围内无可行枪）列入未覆盖，
      是否加深检测由上层（run_multi）决定。"""

    _NODE_BUDGET = 300_000   # 单档精确搜索节点上限：超出视为该档无精确解，
                             # 防活跃枪多时组合爆炸（贪心兜底始终可用）

    @staticmethod
    def solve(engines: list, budget_lo: int, budget_hi: int) -> dict:
        offsets: list[int] = []
        total = 0
        for e in engines:
            offsets.append(total)
            total += len(e.points)
        full = (1 << total) - 1

        # 各序先应用逐点枪型硬优先，再做跨序合枪；原始检测掩码保持不变。
        legal_by_engine = [e.selection_legal_mask() for e in engines]
        # 每把枪（按 id）的全局覆盖位掩码；covered_any = 当前可见的可覆盖范围
        cover: dict[str, int] = {}
        covered_any = 0
        for si, e in enumerate(engines):
            off = offsets[si]
            e._funnel_init_state()
            for gi, spec in enumerate(e.gun_specs):
                bits = 0
                for p in range(len(e.points)):
                    if legal_by_engine[si][p, gi]:
                        bits |= 1 << (off + p)
                if bits:
                    cover[spec.id] = cover.get(spec.id, 0) | bits
                    covered_any |= bits
        target = full & covered_any
        # 候选枪按覆盖点数降序（DFS 与贪心都收益于大头在前）
        guns = sorted(cover, key=lambda g: (-MaskOps.popcount(cover[g]), g))

        def secondary_score(ids: list):
            """次目标聚合（越大越好）：枪型匹配 → 导引锥相容 → 尺寸小 →
            短板余量 → 最长连续弧 → 参数居中 → 优先级。
            只在主目标（枪数）相同的解之间比较。"""
            kind_match = 0
            guide_match = 0
            min_slack = 1 << 30
            min_arc = 1 << 30
            for si, e in enumerate(engines):
                id2gi = {sp.id: gi for gi, sp in enumerate(e.gun_specs)}
                gis = [id2gi[g] for g in ids if g in id2gi]
                for p in range(len(e.points)):
                    legal = [gi for gi in gis if legal_by_engine[si][p, gi]]
                    if not legal:
                        continue
                    bm = max((int(e.masks[p, gi]) for gi in legal),
                             key=lambda m: (MaskOps.popcount(m),
                                            MaskOps.max_arc(m, e.n_dir)))
                    min_slack = min(min_slack, MaskOps.popcount(bm))
                    min_arc = min(min_arc, MaskOps.max_arc(bm, e.n_dir))
                    pk = e.pref_kinds[p]
                    if pk and any(e.gun_specs[gi].kind == pk for gi in legal):
                        kind_match += 1
                    if e.guide is not None and any(
                            int(e.masks[p, gi]) & e.guide_cone_mask(p, gi)
                            for gi in legal):
                        guide_match += 1
            # 尺寸/居中/优先级按去重后的全局集合统计；多序共用同一枪库，
            # 库内归一化取首序枪库即可
            lib = np.array([[g.throat_depth, g.throat_width, g.short_arm]
                            for g in engines[0].gun_specs])
            span = np.maximum(lib.max(axis=0) - lib.min(axis=0), 1e-9)
            lo = lib.min(axis=0)
            spec_by_id = {g.id: g for g in engines[0].gun_specs}
            size = 0.0
            center_dev = 0.0
            priority = 0
            for gid in ids:
                sp = spec_by_id.get(gid)
                if sp is None:
                    continue
                posn = (np.array([sp.throat_depth, sp.throat_width,
                                  sp.short_arm]) - lo) / span
                size += float(posn[:2].sum())
                center_dev += float(np.abs(posn - 0.5).sum())
                priority += sp.priority
            return (kind_match, guide_match, -size, min_slack, min_arc,
                    -center_dev, priority)

        nodes = [0]
        best = None          # ((-len, score), ids)：当前最优精确解
        found: dict[tuple[str, ...], list] = {}  # 当前预算档发现的全部去重有效枪组

        def dfs(start: int, chosen: list, covered: int, B: int) -> None:
            nonlocal best
            if len(chosen) == B:
                return
            nodes[0] += 1
            if nodes[0] > GlobalSelectionSolver._NODE_BUDGET:
                return
            left = target & ~covered
            max_gain = 0
            for j in range(start, len(guns)):
                gain = MaskOps.popcount(cover[guns[j]] & left)
                if gain > max_gain:
                    max_gain = gain
            # 下界剪枝：剩余位置全按当前最大增益也盖不完 → 该分支无解
            if max_gain == 0 or MaskOps.popcount(left) > max_gain * (B - len(chosen)):
                return
            for j in range(start, len(guns)):
                gid = guns[j]
                if not (cover[gid] & left):
                    continue
                chosen.append(gid)
                nc = covered | cover[gid]
                if (nc & target) == target:
                    found.setdefault(tuple(sorted(chosen)), list(chosen))
                    sc = secondary_score(chosen)
                    key = (-len(chosen), sc)
                    if best is None or key > best[0]:
                        best = (key, list(chosen))
                else:
                    dfs(j + 1, chosen, nc, B)
                chosen.pop()

        def exact(B: int):
            nonlocal best
            best = None
            found.clear()
            nodes[0] = 0
            if B <= 0 or not guns:
                return None
            dfs(0, [], 0, B)
            return best[1] if best else None

        def union_of(ids: list) -> int:
            c = 0
            for g in ids:
                c |= cover[g]
            return c

        def greedy(limit: int | None = None) -> list:
            """增量覆盖贪心；limit=None 覆盖全部可覆盖点，否则最多 limit 把。"""
            uncovered = target
            sol = []
            while uncovered and (limit is None or len(sol) < limit):
                best_gid, best_gain = None, 0
                for gid in guns:        # 同增益时取覆盖大者（guns 已降序）
                    gain = MaskOps.popcount(cover[gid] & uncovered)
                    if gain > best_gain:
                        best_gid, best_gain = gid, gain
                if best_gid is None:
                    break
                sol.append(best_gid)
                uncovered &= ~cover[best_gid]
            return sol

        def assemble(ids: list, over_budget: bool, budget_used) -> dict:
            """全局集合 → 逐序分配（复用单序 assign_points：偏好枪型优先、
            导引锥优先、余量最大），并给出逐序未覆盖点。"""
            assignments: dict[int, dict] = {}
            uncovered: dict[int, list] = {}
            for si, e in enumerate(engines):
                id2gi = {sp.id: gi for gi, sp in enumerate(e.gun_specs)}
                gis = tuple(id2gi[g] for g in ids if g in id2gi)
                amap = (SelectionSolver.assign_points(
                            gis, e.masks, legal_by_engine[si], e.n_dir, e.gun_specs,
                            e.pref_kinds,
                            e.guide_cone_mask if e.guide is not None else None)
                        if gis else {})
                assignments[si] = amap
                uncovered[si] = [p for p in range(len(e.points)) if p not in amap]
            return {
                "status": "partial" if any(uncovered.values()) else "ok",
                "gun_ids": sorted(ids),
                "size": len(ids),
                "budget_used": budget_used,
                "over_budget": over_budget,
                "assignments": assignments,
                "uncovered": uncovered,
            }

        def attach_recommendations(result: dict) -> dict:
            """全局用户推荐：全覆盖列出本档搜索发现的所有枪组；部分覆盖给十枪组合。"""
            primary = list(result["gun_ids"])
            if result["status"] == "ok":
                ordered = [primary]
                primary_key = tuple(sorted(primary))
                ordered.extend(ids for key, ids in found.items() if key != primary_key)
                recs = []
                for rank, ids in enumerate(ordered, start=1):
                    recs.append({
                        "status": "ok",
                        "scope": "global",
                        "selected_guns": sorted(ids),
                        "gun_ids": sorted(ids),
                        "coverage_count": MaskOps.popcount(union_of(ids) & full),
                        "rank": rank,
                        "is_primary": sorted(ids) == sorted(primary),
                    })
                result["recommendations"] = recs
            else:
                ids = greedy(limit=10)
                if ids:
                    rec = assemble(ids, over_budget=len(ids) > budget_hi,
                                   budget_used=None)
                    rec["selected_guns"] = sorted(ids)
                    rec["coverage_count"] = MaskOps.popcount(union_of(ids) & full)
                    rec["scope"] = "global"
                    rec["is_primary"] = sorted(ids) == sorted(primary)
                    result["recommendations"] = [rec]
                else:
                    result["recommendations"] = []
            return result

        for B in range(max(1, budget_lo), budget_hi + 1):
            ids = exact(B)
            if ids is not None:
                return attach_recommendations(
                    assemble(ids, over_budget=False, budget_used=B))
        # 精确搜索全线失败（预算太小或节点预算耗尽）：贪心 + 冗余剔除
        ids = greedy()
        changed = True
        while changed:
            changed = False
            for gid in list(ids):
                rest = [g for g in ids if g != gid]
                if (union_of(rest) & target) == target:
                    ids = rest
                    changed = True
        return attach_recommendations(
            assemble(ids, over_budget=len(ids) > budget_hi, budget_used=None))


# =====================================================================
# 分组与摆向优化（原 placement.py）
# - 分组：DBSCAN，特征 = alpha*位置 + beta*法向；用户硬约束优先
# - 组内方向分配：在各自合法方向集内选 θ，最小化手柄中心两两距离（贪心迭代）
# - 朝外约束：候选 θ 先过滤——手柄中心须比焊点更远离钣金质心（水平径向）
# - 连续细化：±步长内取使手柄最聚拢的连续角度
#   （原型不做干涉复核——正式版需补一次复核，见风险清单）
# =====================================================================

# 朝上优先带：保留原摆向逻辑，在90°枪头硬约束之上继续优先最朝上的候选。
_UP_BAND_TOL = 0.13

# 头部（变压器/复杂区）在规范系中的方向：C=+Z，X=+X。
# X 枪头轴用于90°硬约束、朝上优先和朝外择优；大 X 另叠加焊点法向30°规则。
# special/未知枪型暂无头部标定字段，按 C 枪 +Z 兜底。
_GUN_HEAD_DEFAULT = np.array([0.0, 0.0, 1.0])
_GUN_HEAD_LOCAL = {"C": np.array([0.0, 0.0, 1.0]),
                   "X": np.array([1.0, 0.0, 0.0])}


def _gun_head_local(kind: str) -> np.ndarray:
    """枪型 → 规范系头部方向；special/未知枪型按 +Z 兜底。"""
    return _GUN_HEAD_LOCAL.get(kind, _GUN_HEAD_DEFAULT)


class PlacementSolver:

    @staticmethod
    def group_points(engine: FeasibilityEngine, assignment: dict[int, int],
                     constraints: dict, alpha: float, beta: float, eps: float) -> dict[int, int]:
        """返回 {point_row: group_id}。assignment 未覆盖的行自动成独立组。"""
        P = len(engine.points)
        pos = np.array([p[1] for p in engine.points])
        nrm = np.array([p[2] for p in engine.points])
        feats = np.hstack([alpha * pos, beta * nrm])
        labels = DBSCAN(eps=eps, min_samples=2).fit_predict(feats)   # -1 = 离群

        # 用户硬约束：must_link 组覆盖算法分组
        groups: dict[int, int] = {}
        for i, lb in enumerate(labels):
            groups[i] = int(lb)
        next_gid = int(labels.max()) + 1
        for user_group in constraints.get("groups", []):
            ids = [engine.points.index(p) for p in engine.points
                   if p[0] in user_group] if user_group else []
            for i in ids:
                groups[i] = next_gid
            if ids:
                next_gid += 1
        for i in range(P):                       # 离群点各自独立成组
            if groups[i] == -1:
                groups[i] = next_gid
                next_gid += 1
        return groups

    @staticmethod
    def solve_orientations(engine: FeasibilityEngine, masks: np.ndarray,
                           assignment: dict[int, int], groups: dict[int, int],
                           ground_normal=None) -> tuple[dict, dict]:
        """逐组在正放/倒放合法候选中选姿态，返回 (角度表, 倒放标志表)。

        硬约束已在掩码中生效：X 枪正倒放均要求局部 +X 与地面法向夹角≤90°，
        大 X 另受焊点法向与地面法向无向30°限制。摆向阶段保留原不倒置双保险和朝上优先带；
        正放仅作精确平局软优先，其余依次为手柄朝外、头靠外、分组聚拢。
        """
        n_dir = engine.n_dir
        step = 2 * np.pi / n_dir
        outward = PlacementSolver._outward_dirs(engine)
        g = None
        if ground_normal is not None:
            gv = np.asarray(ground_normal, dtype=float)
            ng = np.linalg.norm(gv)
            if ng > 1e-9:
                g = gv / ng
        result = {}
        flipped_result = {}

        by_group: dict[int, list[int]] = {}
        for p, grp in groups.items():
            if p in assignment:
                by_group.setdefault(grp, []).append(p)

        for gid, members in by_group.items():
            cands = {}
            for p in members:
                gi = assignment[p]
                gun: GunGeometry = engine._gun(gi)
                m = int(masks[p, gi])
                ok = []
                # 低位正放、高位倒放；非 X 枪高位天然为 0。同一硬约束函数
                # 再兜底一次，防止缓存/调用方把不合格姿态送入摆向阶段。
                for pose_index in range(2 * n_dir):
                    if not ((m >> pose_index) & 1):
                        continue
                    branch, k = divmod(pose_index, n_dir)
                    flipped = bool(branch)
                    theta = k * step
                    if not engine.pose_allowed(p, gi, theta, flipped):
                        continue
                    ok.append((pose_index, *PlacementSolver._handle_and_up(
                        engine, gun, p, theta, g, outward[p], flipped)))
                if g is not None and ok:
                    # 原不倒置双保险：这里直接执行90°硬约束，不再保留非法兜底。
                    ok = [c for c in ok
                          if c[2] >= _X_HEAD_MIN_UP_DOT - _X_ANGLE_EPS]
                if g is not None and ok:
                    # 原朝上优先带：合法候选中继续优先最接近最朝上的姿态。
                    up_max = max(c[2] for c in ok)
                    band = [c for c in ok if c[2] >= up_max - _UP_BAND_TOL]
                    if band:
                        ok = band
                # 手柄朝外、头靠外仍为后续兜底式软过滤。
                if ok:
                    # 手柄朝外：手柄比焊点更远离钣金质心（水平径向）
                    dots = [(c[1][:2] - engine.points[p][1][:2]) @ outward[p] for c in ok]
                    if max(dots) > 0:
                        ok = [c for c, d in zip(ok, dots) if d > 0]
                if g is not None and ok:
                    # 头靠外：头部基本水平（横放工况）且存在明显朝外的候选时，
                    # 剔除头朝钣金内侧的（用户：头部通常靠外，即在钣金外侧）
                    ho_max = max(c[3] for c in ok)
                    if ho_max > 0.1:
                        out_ok = [c for c in ok if c[3] > 0.0]
                        if out_ok:
                            ok = out_ok
                if not ok:
                    raise RuntimeError(
                        f"焊点 {engine.points[p][0]} 的入选枪 {gun.spec.id} "
                        "在摆向阶段无满足硬约束的合法姿态")
                cands[p] = ok

            # 贪心迭代：3 轮足够小分组收敛。
            # 导引奖励：候选方向落在该点边缘导引锥内时，聚类距离上减去
            # guide_bonus_mm（mm 等效）——只打破近似平局；聚类差异大于该值
            # 时仍以聚类为准（用户约定：聚类优先于导引）
            w = (float(engine.inp.params.guide_bonus_mm)
                 if engine.guide is not None else 0.0)
            cone = ({p: engine.guide_cone_mask(p, assignment[p]) for p in members}
                    if w > 0 else {})
            chosen = {p: cands[p][0] for p in members}
            for _ in range(3):
                centroid = np.mean([c[1] for c in chosen.values()], axis=0)
                for p in members:
                    cb = cone.get(p, 0)
                    chosen[p] = min(cands[p], key=lambda c: (
                        np.linalg.norm(c[1] - centroid) - w * ((cb >> c[0]) & 1),
                        c[0] >= n_dir))       # 精确平局时正放优先，不对倒放硬剔除

            # 连续细化只在原姿态族的连续合法弧内进行，正放与倒放绝不跨弧。
            # 每个细角度都重新执行枪头90°、大X焊点法向30°硬约束及原朝上带保护。
            fine = np.linspace(-step, step, 9)
            for p in members:
                pose0, _, up0, _ = chosen[p]
                gi = assignment[p]
                gun = engine._gun(gi)
                branch, dir0 = divmod(pose0, n_dir)
                flipped = bool(branch)
                full_mask = int(masks[p, gi])
                branch_mask = ((full_mask >> (branch * n_dir))
                               & ((1 << n_dir) - 1))
                lo = hi = 0.0                   # 含 dir0 的合法弧相对半宽（弧度）
                if branch_mask != (1 << n_dir) - 1:
                    k = dir0
                    while ((branch_mask >> ((k - 1) % n_dir)) & 1
                           and dir0 - k < n_dir):
                        k -= 1
                    lo = (k - dir0) * step
                    k = dir0
                    while ((branch_mask >> ((k + 1) % n_dir)) & 1
                           and k - dir0 < n_dir):
                        k += 1
                    hi = (k - dir0) * step
                others = [c[1] for q, c in chosen.items() if q != p]
                target = np.mean(others, axis=0) if others else chosen[p][1]
                best_d, best_t = np.inf, dir0 * step
                for dt in fine:
                    if not (lo - 1e-9 <= dt <= hi + 1e-9):
                        continue                 # 细化不得出本姿态族合法弧
                    theta = dir0 * step + dt
                    if not engine.pose_allowed(p, gi, theta, flipped):
                        continue                 # 枪头90°和大X焊点法向30°均为硬约束
                    h, up, ho = PlacementSolver._handle_and_up(
                        engine, gun, p, theta, g, outward[p], flipped)
                    if g is not None and up < up0 - _UP_BAND_TOL:
                        continue                 # 恢复旧逻辑：细化不得掉出朝上带
                    d = np.linalg.norm(h - target)
                    if w > 0 and engine.in_guide_cone(p, gi, theta, flipped):
                        d -= w                   # 细化同样给导引锥内方向奖励
                    if d < best_d:
                        best_d, best_t = d, theta
                h, up, ho = PlacementSolver._handle_and_up(
                    engine, gun, p, best_t, g, outward[p], flipped)
                chosen[p] = (pose0, h, up, ho)
                pid = engine.points[p][0]
                result[pid] = float(np.degrees(best_t) % 360)
                flipped_result[pid] = flipped
        return result, flipped_result

    @staticmethod
    def _handle_and_up(engine, gun: GunGeometry, p: int, theta: float,
                       g, out_xy, flipped: bool = False
                       ) -> tuple[np.ndarray, float, float]:
        """手柄中心世界坐标 + 头部朝上度 + 头部朝外度；包含 X 枪倒放。"""
        _, pos, n = engine.points[p]
        m = Transforms.gun_transform(pos, n, theta, flipped=flipped)
        h = (m[:3, :3] @ gun.handle_local) + m[:3, 3]
        up = ho = 0.0
        if g is not None:
            hw = m[:3, :3] @ gun.head_local
            up = float(hw @ g)
            ho = float(hw[:2] @ out_xy)
        return h, up, ho

    @staticmethod
    def _outward_dirs(engine: FeasibilityEngine) -> dict[int, np.ndarray]:
        """每点的"朝外"方向（2D 水平）：优先用钣金俯视图边缘导引场
        （垂直于最近边界朝外，凹腔/边缘/孔边都准确）；导引不可用
        （无地面法向/点落在投影外）的点回退为背离钣金质心的径向。"""
        c = engine.part.centroid[:2]
        out = {}
        for i, (_, pos, _) in enumerate(engine.points):
            gd = engine.guide_dirs[i] if engine.guide is not None else None
            if gd is not None:
                v2 = np.array([gd[0], gd[1]])
                n2 = np.linalg.norm(v2)
                if n2 > 1e-9:
                    out[i] = v2 / n2
                    continue
            v = pos[:2] - c
            n = np.linalg.norm(v)
            out[i] = v / n if n > 1e-9 else np.array([1.0, 0.0])
        return out


# =====================================================================
# =====================================================================
# 可视化导出（仅本地测试触发：排查「干涉没检测到」）
# 本地漏检诊断：每个入选焊点输出四视角 PNG + diagnosis JSON + index.html。
# 灰=主动钣金，橙=豁免钣金，蓝=初筛中心线，绿=未命中精细轮廓，
# 红=最终输出角命中主动钣金，品红=命中豁免钣金。仅本地 viz_dir 触发。
# =====================================================================

class VizExporter:
    """摆放结果可视化导出：只读引擎已有数据（轮廓/子集/场景），不影响计算。"""

    @staticmethod
    def export(engine: FeasibilityEngine, assignment: dict[int, int],
               thetas: dict[str, float], up_scores: dict[str, float],
               out_dir: str, flipped: dict | None = None) -> list[str]:
        os.makedirs(out_dir, exist_ok=True)
        flipped = flipped or {}
        written: list[str] = []
        entries = []
        id2row = {p[0]: i for i, p in enumerate(engine.points)}
        wire_cache: dict[int, np.ndarray] = {}   # 同一子集簇的焊点共享同一份钣金线框
        for pid_s, deg in sorted(thetas.items(), key=lambda kv: int(kv[0])):
            pid = int(pid_s)
            pi = id2row[pid]
            gi = assignment[pi]
            is_flipped = bool(flipped.get(pid, flipped.get(pid_s, False)))
            png_p, stats = VizExporter._export_point(engine, pi, gi, float(deg),
                                                     out_dir, wire_cache, is_flipped)
            written.append(png_p)
            entries.append({"pid": pid, "gun": engine.gun_specs[gi].id,
                            "deg": round(float(deg), 1),
                            "mode": "倒放" if is_flipped else "正放",
                            "up": up_scores.get(pid_s),
                            "png": os.path.basename(png_p), **stats})
        index_p = os.path.join(out_dir, "index.html")
        with open(index_p, "w", encoding="utf-8") as f:
            f.write(VizExporter._index_html(entries))
        written.append(index_p)
        return written

    @staticmethod
    def _exempt_subset(engine: FeasibilityEngine, pi: int, gun: GunGeometry):
        """重建该格被电极豁免剔除的钣金，仅用于本地漏检诊断。

        主引擎不保留这些面片，避免增加常驻内存。这里按初始化时的同一球半径、
        同一簇焊点和同一面心距离规则重算；返回 (豁免子网格, 球内总面数)。
        """
        _, pos, _ = engine.points[pi]
        if gun.r_max <= engine.subset_gun_capacity:
            ci = engine.point_cluster[pi]
            members = [i for i, c in enumerate(engine.point_cluster) if c == ci]
            pts = np.array([engine.points[i][1] for i in members])
            center = pts.mean(axis=0)
            radius = (engine.subset_gun_capacity + engine.clearance + 15.0
                      + float(np.linalg.norm(pts - center, axis=1).max()))
            exempt_points = pts
        else:
            center = pos
            radius = gun.r_max + engine.clearance + 15.0
            exempt_points = np.asarray(pos).reshape(1, 3)
        full_idx = engine.part._bvh.query_sphere(center, radius)
        if not len(full_idx) or engine.inp.params.tip_exempt_mm <= 0:
            empty = engine.part.local_subset(pos, 0.0,
                                             candidate_indices=np.zeros(0, dtype=int))
            return empty, len(full_idx)
        keep = np.ones(len(full_idx), dtype=bool)
        centers = engine.part.tri_centers[full_idx]
        for q in exempt_points:
            keep &= (np.linalg.norm(centers - q, axis=1)
                     > engine.inp.params.tip_exempt_mm)
        exempt_idx = full_idx[~keep]
        sub = engine.part.local_subset(pos, 0.0, candidate_indices=exempt_idx)
        return sub, len(full_idx)

    @staticmethod
    def _export_point(engine: FeasibilityEngine, pi: int, gi: int, deg: float,
                      out_dir: str, wire_cache: dict, flipped: bool = False):
        pid, pos, n = engine.points[pi]
        spec = engine.gun_specs[gi]
        gun = engine._gun(gi)
        M = Transforms.gun_transform(pos, n, np.radians(deg), flipped=flipped)
        R, tr = M[:3, :3], M[:3, 3]
        seg_s = gun.seg_start @ R.T + tr
        seg_d = gun.seg_dir @ R.T
        seg_e = seg_s + seg_d * gun.seg_len[:, None]
        if len(gun.coarse_len):
            coarse_s = gun.coarse_start @ R.T + tr
            coarse_e = coarse_s + (gun.coarse_dir @ R.T) * gun.coarse_len[:, None]
            coarse = np.stack([coarse_s, coarse_e], axis=1)
        else:
            coarse = np.zeros((0, 2, 3))
        rays = (np.concatenate([seg_s, seg_d], axis=1).astype(np.float32)
                if len(seg_s) else np.zeros((0, 6), dtype=np.float32))

        # 最终输出角重新求交：命中参与检测的钣金，说明最终角未被主流程复核，
        # 或可行性缓存/轮廓与当前运行不一致。
        ctx = engine._ctx_for(pi, gun)
        if ctx.scene is not None and len(rays):
            t_hit = ctx.scene.cast_rays(o3d.core.Tensor(rays))["t_hit"].numpy()
            hit = t_hit <= gun.seg_len + 1e-3
        else:
            hit = np.zeros(len(seg_s), dtype=bool)

        # 对豁免钣金再跑一次相同射线；命中而 active 未命中，直接指向豁免漏检。
        exempt_sub, full_faces = VizExporter._exempt_subset(engine, pi, gun)
        exempt_hit = np.zeros(len(seg_s), dtype=bool)
        if len(exempt_sub.faces) and len(rays):
            exempt_scene = _make_closest_scene(
                np.asarray(exempt_sub.vertices, dtype=float),
                np.asarray(exempt_sub.faces))
            t_hit = exempt_scene.cast_rays(o3d.core.Tensor(rays))["t_hit"].numpy()
            exempt_hit = t_hit <= gun.seg_len + 1e-3

        if hit.any():
            diagnosis = "最终输出角命中参与检测的钣金：优先查连续角度细化未复核或缓存错配"
        elif exempt_hit.any():
            diagnosis = "最终输出角仅命中豁免钣金：电极/共享焊点豁免导致漏检"
        else:
            diagnosis = "膨胀轮廓未命中：若原始STL仍穿板，查切片线网、非关键区线框或原始STL与缓存轮廓错配"
        gn = engine.ground_normal
        head = M[:3, :3] @ gun.head_local
        stats = {
            "subset_faces": int(len(ctx.subset.faces)),
            "full_subset_faces": int(full_faces),
            "exempt_faces": int(len(exempt_sub.faces)),
            "segs": int(len(seg_s)),
            "segs_hit": int(hit.sum()),
            "exempt_segs_hit": int(exempt_hit.sum()),
            "dist": round(float(engine.point_part_dist[pi]), 1),
            "normal_ground_dot": (round(float(n @ gn), 6) if gn is not None else None),
            "head_ground_dot": (round(float(head @ gn), 6) if gn is not None else None),
            "large_x": bool(engine._is_large_x(spec)),
            "allow_large_x_vertical": bool(engine.allow_large_x_vertical),
            "diagnosis": diagnosis,
        }
        report = {"point": pid, "gun": spec.id, "angle_deg": float(deg),
                  "flipped": bool(flipped), "ground_normal": (gn.tolist() if gn is not None else None),
                  **stats}
        report_name = f"pt{pid}_{spec.id}_diagnosis.json"
        with open(os.path.join(out_dir, report_name), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        stats["report"] = report_name
        png_p = os.path.join(out_dir, f"pt{pid}_{spec.id}.png")
        VizExporter._render_png(png_p, pid, spec.id, deg, engine, pi, pos, n,
                                ctx.subset, exempt_sub, gun.r_max, seg_s, seg_e,
                                hit, exempt_hit, coarse, wire_cache, flipped, stats)
        return png_p, stats

    # 线框抽稀上限：排查漏检只需看清钣金大概轮廓，8000 条边足够；
    # 大钣金（几十万面子集）下 4 万条 × 3 视角的 matplotlib 3D 渲染
    # 是可视化的主要耗时，降到 8000 出图约快 5 倍
    _WIRE_MAX = 8000
    # 每个焊点的图片只显示以其为中心、X/Y/Z 各 ±100 mm 的局部区域。
    # 此范围仅裁剪绘图内容，不改变碰撞检测所用的钣金子集和射线。
    _RANGE_MM = 100.0

    @staticmethod
    def _render_png(path: str, pid: int, gun_id: str, deg: float,
                    engine, pi: int, pos: np.ndarray, n: np.ndarray,
                    sub, exempt_sub, gun_rmax: float, seg_s, seg_e, hit,
                    exempt_hit, coarse, wire_cache: dict, flipped: bool,
                    stats: dict) -> None:
        """四视角漏检诊断：立体 / XY / XZ / YZ，并区分主动与豁免钣金。"""
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from mpl_toolkits.mplot3d.art3d import Line3DCollection
        try:
            from matplotlib import font_manager
            installed = {f.name for f in font_manager.fontManager.ttflist}
            for fname in ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
                          "WenQuanYi Micro Hei", "PingFang SC"):
                if fname in installed:
                    plt.rcParams["font.sans-serif"] = [fname, "DejaVu Sans"]
                    plt.rcParams["axes.unicode_minus"] = False
                    break
        except Exception:
            pass

        range_mm = float(VizExporter._RANGE_MM)
        lower = np.asarray(pos, dtype=float) - range_mm
        upper = np.asarray(pos, dtype=float) + range_mm

        def mesh_wire(mesh, cache_key=None):
            """仅生成显示窗口内的钣金线框，返回 (线框, 窗口内面数)。"""
            empty = (np.zeros((0, 2, 3)), 0)
            if mesh is None or not len(mesh.faces):
                return empty
            if cache_key is not None and cache_key in wire_cache:
                return wire_cache[cache_key]
            vertices = np.asarray(mesh.vertices)
            faces = np.asarray(mesh.faces)
            # 先按面心裁剪，再计算 edges_unique，避免为整个大子集生成边索引。
            centers = (vertices[faces[:, 0]] + vertices[faces[:, 1]]
                       + vertices[faces[:, 2]]) / 3.0
            faces = faces[np.all((centers >= lower) & (centers <= upper), axis=1)]
            if not len(faces):
                if cache_key is not None:
                    wire_cache[cache_key] = empty
                return empty
            visible = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
            eu = visible.edges_unique
            if len(eu) > VizExporter._WIRE_MAX:
                eu = eu[np.linspace(0, len(eu) - 1,
                                    VizExporter._WIRE_MAX).astype(int)]
            result = (vertices[eu], int(len(faces)))
            if cache_key is not None:
                wire_cache[cache_key] = result
            return result

        def near_window(segments):
            """保留线段 AABB 与显示窗口相交的线；精确边界由坐标轴裁剪。"""
            if not len(segments):
                return np.zeros(0, dtype=bool)
            lo = np.minimum(segments[:, 0], segments[:, 1])
            hi = np.maximum(segments[:, 0], segments[:, 1])
            return np.all((hi >= lower) & (lo <= upper), axis=1)

        # 同一钣金子集可能服务一簇焊点，缓存键必须包含焊点，不能复用其他点的裁剪结果。
        wire, nf = mesh_wire(sub, (id(sub), pi) if sub is not None else None)
        exempt_wire, nfe = mesh_wire(exempt_sub)
        segs_full = (np.stack([seg_s, seg_e], axis=1) if len(seg_s)
                     else np.zeros((0, 2, 3)))
        seg_keep = near_window(segs_full)
        segs_all = segs_full[seg_keep]
        coarse = coarse[near_window(coarse)]
        ok = (~(hit | exempt_hit))[seg_keep]
        hit_draw = hit[seg_keep]
        exempt_draw = exempt_hit[seg_keep]

        def draw(ax, elev, azim, title):
            if len(wire):
                ax.add_collection3d(Line3DCollection(
                    wire, colors=(0.55, 0.58, 0.62, 0.42), linewidths=0.3))
            if len(exempt_wire):
                ax.add_collection3d(Line3DCollection(
                    exempt_wire, colors=(1.0, 0.45, 0.05, 0.70), linewidths=0.65))
            if len(coarse):
                ax.add_collection3d(Line3DCollection(
                    coarse, colors=(0.15, 0.35, 0.95, 0.30), linewidths=0.35))
            if len(segs_all):
                if ok.any():
                    ax.add_collection3d(Line3DCollection(
                        segs_all[ok], colors=(0.12, 0.67, 0.33, 0.85), linewidths=0.7))
                if exempt_draw.any():
                    ax.add_collection3d(Line3DCollection(
                        segs_all[exempt_draw], colors=(0.85, 0.05, 0.75, 1.0), linewidths=1.6))
                if hit_draw.any():
                    ax.add_collection3d(Line3DCollection(
                        segs_all[hit_draw], colors=(0.93, 0.07, 0.07, 1.0), linewidths=1.8))
            ax.scatter(*pos, color="orange", s=50, depthshade=False)
            ax.quiver(*pos, *n, length=60.0, color="orange")
            ax.set_xlim(lower[0], upper[0])
            ax.set_ylim(lower[1], upper[1])
            ax.set_zlim(lower[2], upper[2])
            try:
                ax.set_box_aspect((1, 1, 1))
            except Exception:
                pass
            ax.view_init(elev=elev, azim=azim)
            ax.set_title(title, fontsize=9)

        fig = plt.figure(figsize=(15, 10), dpi=110)
        for k, (elev, azim, name) in enumerate([
                (20, -60, "立体视角"), (89.9, -90, "俯视 (XY)"),
                (0, -90, "侧视 (XZ)"), (0, 0, "侧视 (YZ)")]):
            ax = fig.add_subplot(2, 2, k + 1, projection="3d")
            draw(ax, elev, azim, name)
        alarm = ("  ⚠最终角主动命中！" if hit.any() else
                 "  ⚠最终角命中豁免区！" if exempt_hit.any() else "")
        fig.suptitle(
            f"焊点 {pid} | 枪 {gun_id} | {'倒放' if flipped else '正放'} | 摆角 {deg:.2f}° | "
            f"显示范围：各轴 ±{range_mm:g} mm\n"
            f"视野内主动钣金 {nf} 面 | 视野内豁免钣金 {nfe} 面 | "
            f"轮廓 {len(seg_s)} 段 | 主动命中 {int(hit.sum())} | 豁免命中 {int(exempt_hit.sum())}"
            f"{alarm}\n{stats['diagnosis']}", fontsize=11)
        fig.text(0.5, 0.015,
                 "灰=参与检测钣金  橙=豁免钣金  蓝=初筛中心线  "
                 "绿=未命中轮廓  红=主动命中  品红=豁免命中",
                 ha="center", fontsize=10)
        fig.tight_layout(rect=[0, 0.035, 1, 0.94])
        fig.savefig(path)
        plt.close(fig)

    @staticmethod
    def _index_html(entries: list[dict]) -> str:
        rows = []
        for e in entries:
            up = f"{e['up']:.2f}" if isinstance(e.get("up"), (int, float)) else "-"
            rows.append(
                f"<tr><td>{e['pid']}</td><td>{e['gun']}</td><td>{e['mode']}</td>"
                f"<td>{e['deg']}°</td><td>{up}</td>"
                f"<td>{e['segs_hit']}/{e['segs']}</td>"
                f"<td>{e['exempt_segs_hit']}</td><td>{e['subset_faces']}</td>"
                f"<td>{e['exempt_faces']}</td><td>{e['dist']}</td>"
                f"<td>{e['diagnosis']} <a href='{e['report']}'>JSON</a></td>"
                f"<td><a href='{e['png']}'><img src='{e['png']}' width='560'></a></td></tr>")
        return ("<!doctype html><html><head><meta charset='utf-8'>"
                "<title>焊枪摆放漏检诊断</title></head><body>"
                "<h3>焊枪摆放漏检诊断</h3>"
                "<p>灰=参与检测钣金；橙=豁免钣金；蓝=初筛中心线；绿=未命中轮廓；"
                "红=最终角命中参与检测钣金；品红=最终角命中豁免钣金。</p>"
                "<p><b>判读：</b>红色&gt;0＝最终输出角未被正确复核或缓存错配；"
                "红色=0且品红&gt;0＝豁免区域漏检；两者均=0但原始STL仍穿板＝"
                "切片线网/非关键区包围盒线框盲区，或原始STL与NPZ轮廓不一致。</p>"
                "<table border='1' cellspacing='0' cellpadding='4'>"
                "<tr><th>焊点</th><th>枪型</th><th>姿态</th><th>摆角</th><th>头部朝上度</th>"
                "<th>主动命中/轮廓段</th><th>豁免命中段</th><th>主动面数</th>"
                "<th>豁免面数</th><th>点板距mm</th><th>诊断</th><th>图</th></tr>"
                + "".join(rows) + "</table></body></html>")

# =====================================================================
# 任务流水线（原 pipeline.py）：按 task 类型分发，输出 output.json 契约
# =====================================================================

class Pipeline:

    @staticmethod
    def _build_replacement_candidates(engine: FeasibilityEngine, sel: dict,
                                      limit: int = REPLACEMENT_CANDIDATE_LIMIT) -> dict:
        """主分配完成后，按实际选用的原枪分组生成替换候选。

        候选必须与原枪同类型，喉深、喉宽、短臂均不小于原枪，且至少一项更大；
        按三维尺寸总增量从小到大检查，尽量满足“相似，只是更大一些”。每把
        候选记录实际覆盖的原组焊点；只有 group_complete=True 才能整组替换。
        没有被任何返回候选覆盖的焊点不进入候选覆盖集合，不参与整组替换判断。

        已检格直接复用，未检格沿用现有姿态预剔除、粗方向、初筛和精细分块；
        每组找到 limit 把至少覆盖一个组内焊点的候选即停止。结果中的
        recommendations 简化为 {原枪型号: [可直接整组替换的候选型号...]}；
        覆盖范围、尺寸增量和排除点等详情仅放在本地诊断 details 中。
        主方案的枪组、分配和评分均不改变。
        """
        assignment = sel.get("assignment") or {}
        id2pi = {str(pid): pi for pi, (pid, _, _) in enumerate(engine.points)}
        id2gi = {spec.id: gi for gi, spec in enumerate(engine.gun_specs)}
        grouped: dict[str, list[int]] = {}
        for pid, gid in assignment.items():
            pi = id2pi.get(str(pid))
            if pi is not None and gid in id2gi:
                grouped.setdefault(gid, []).append(pi)

        before = engine.cells_checked
        details = []
        recommendations: dict[str, list[str]] = {}
        tested_guns = 0
        eps = 1e-6
        limit = max(0, int(limit))
        for original_id, point_rows in grouped.items():
            point_rows = sorted(set(point_rows))
            original_gi = id2gi[original_id]
            original = engine.gun_specs[original_gi]
            original_dims = np.asarray([
                original.throat_depth, original.throat_width, original.short_arm,
            ], dtype=float)
            ranked = []
            for gi, spec in enumerate(engine.gun_specs):
                if gi == original_gi or spec.kind != original.kind:
                    continue
                dims = np.asarray([
                    spec.throat_depth, spec.throat_width, spec.short_arm,
                ], dtype=float)
                delta = dims - original_dims
                # 三个方向都不缩小，且至少一个方向确实增大；不使用“总体积
                # 更大但某一维更小”的近似，避免候选实际包络反而缩窄。
                if (delta >= -eps).all() and (delta > eps).any():
                    ranked.append((float(delta.sum()), gi, delta))
            ranked.sort(key=lambda item: (item[0], item[1]))

            candidates = []
            considered = set()
            exhausted = True
            for pos, (_, gi, delta) in enumerate(ranked):
                if len(candidates) >= limit:
                    exhausted = False
                    break
                tested_guns += 1
                covered = []
                for pi in point_rows:
                    if not engine._cell_allowed_for_selection(pi, gi):
                        continue
                    if engine._check_cell_cached(pi, gi) != 0:
                        covered.append(pi)
                if not covered:
                    continue
                considered.update(covered)
                spec = engine.gun_specs[gi]
                candidates.append({
                    "gun_id": spec.id,
                    "coverage_count": len(covered),
                    "covered_points": [engine.points[pi][0] for pi in covered],
                    "size_delta_mm": {
                        "throat_depth": round(float(delta[0]), 4),
                        "throat_width": round(float(delta[1]), 4),
                        "short_arm": round(float(delta[2]), 4),
                    },
                })
                # 在最后一个尺寸候选上恰好凑够十个时，枪库也已经查完。
                if len(candidates) >= limit and pos < len(ranked) - 1:
                    exhausted = False
                    break

            # 无任何候选的焊点从候选考虑集合剔除，不再拖累整组替换标记。
            # considered 是本次返回候选的实际覆盖并集；候选覆盖该并集即为
            # group_complete。若提前凑满十个，未覆盖点是否存在其他枪仍需结合
            # search_exhausted=False 判读，不能宣称已经全库证明无候选。
            for candidate in candidates:
                candidate["group_complete"] = bool(considered) and (
                    candidate["coverage_count"] == len(considered))

            original_points = [engine.points[pi][0] for pi in point_rows]
            considered_points = [engine.points[pi][0] for pi in point_rows
                                 if pi in considered]
            excluded_points = [engine.points[pi][0] for pi in point_rows
                               if pi not in considered]
            details.append({
                "type": "replacement_by_original_gun",
                "original_gun": original_id,
                "original_kind": original.kind,
                "original_points": original_points,
                "candidate_count": len(candidates),
                "candidates": candidates,
                "considered_points": considered_points,
                # 仅表示未进入本次返回候选的覆盖集合；search_exhausted=False
                # 时不能据此断言这些点不存在其他可行枪。
                "excluded_points": excluded_points,
                "search_exhausted": exhausted,
            })
            # 二开直接消费简表，不必理解逐点覆盖和搜索状态。只覆盖部分焊点的
            # 枪仍保留在 details，但不会混入可直接整组替换的型号列表。
            recommendations[original_id] = [
                candidate["gun_id"] for candidate in candidates
                if candidate.get("group_complete")
            ][:limit]

        sel["recommendations"] = recommendations
        return {
            "groups": len(details),
            "candidate_count": sum(r["candidate_count"] for r in details),
            "direct_candidate_count": sum(len(ids) for ids in recommendations.values()),
            "limit_per_group": limit,
            "tested_guns": tested_guns,
            "new_cells_checked": int(engine.cells_checked - before),
            "details": details,
        }

    @staticmethod
    def _attach_memory(outputs, profiler: MemoryProfiler,
                       memory_dir: str | None, memory_name: str | None) -> None:
        """停止采样后统一挂接摘要；仅本地显式传 memory_dir 时写完整报告。"""
        summary = profiler.summary()
        paths = None
        report_error = None
        if memory_dir:
            try:
                paths = profiler.export(memory_dir, memory_name)
            except Exception as ex:       # 报告失败不得颠覆已完成的摆放结果
                report_error = str(ex)
                print(f"提示：内存报告导出失败（{ex}）")
        for out in outputs:
            diagnostics = out.setdefault("diagnostics", {})
            diagnostics["memory_summary"] = summary
            if paths:
                diagnostics["memory_report"] = paths
            if report_error:
                diagnostics["memory_report_error"] = report_error

    @staticmethod
    def _begin(inp: TaskInput, guide_png: str | None = None):
        """阶段 0：引擎初始化 + 首轮可行性（漏斗/磁盘缓存）。返回 (engine, timing)。
        guide_png：本地测试传入则导出钣金俯视图边缘导引图（轻量，一张/工序）。"""
        timing: dict[str, float] = {}
        t0 = time.perf_counter()
        with _memory_stage("引擎初始化"):
            engine = FeasibilityEngine(inp)
        timing["init_s"] = time.perf_counter() - t0
        timing.update(engine.init_timing)

        if guide_png and engine.guide is not None:
            t0 = time.perf_counter()
            with _memory_stage("边缘导引可视化"):
                engine.guide.render(guide_png, engine.points, engine.guide_dirs,
                                    engine.guide_dist, inp.params.guide_cone_deg)
            timing["guide_viz_s"] = time.perf_counter() - t0
            print(f"边缘导引俯视图已导出 → {os.path.abspath(guide_png)}")

        t0 = time.perf_counter()
        with _memory_stage("首轮可行性"):
            _, from_cache = engine.load_or_compute_funnel()
        timing["feasibility_initial_s"] = time.perf_counter() - t0
        timing["feasibility_cache_hit"] = from_cache
        return engine, timing

    @staticmethod
    def _debug_point_feasible_guns(engine: FeasibilityEngine) -> dict[str, list[str]]:
        """打印并返回逐焊点可摆放枪清单（仅 DEBUG_POINT_FEASIBLE_GUNS 开启时调用）。"""
        report: dict[str, list[str]] = {}
        if engine.masks is None or engine.checked is None:
            return report
        print("[调试] 逐焊点可摆放焊枪：仅统计已检测格；未检测的枪不代表不可摆放。")
        for pi, (pid, _, _) in enumerate(engine.points):
            gun_ids = [spec.id for gi, spec in enumerate(engine.gun_specs)
                       if engine.checked[pi, gi] and int(engine.masks[pi, gi]) != 0]
            report[str(pid)] = gun_ids
            checked_count = int(engine.checked[pi].sum())
            detail = "、".join(gun_ids) if gun_ids else "无（当前已检测范围内）"
            print(f"[调试] 焊点 {pid}：可摆放 {len(gun_ids)} 把／"
                  f"已检测 {checked_count} 把 → {detail}")
        return report

    @staticmethod
    def _diag_fn(engine: FeasibilityEngine, inp: TaskInput):
        """诊断闭包工厂：单序 run 与多序 run_multi 共用同一份诊断组装。"""

        def _diag(masks: np.ndarray, upright_lost: list) -> dict:
            P, G = masks.shape
            loaded = [g for g in engine.guns if g is not None]
            payload = {
                "n_points": P, "n_guns": G,
                "n_part_stls": len(inp.part["stl_paths"]),
                "legal_ratio": float((masks != 0).mean()),
                "points_without_any_gun": [engine.points[i][0] for i in range(P)
                                           if not (masks[i] != 0).any()],
                # 曾有纯碰撞合法姿态、但被姿态硬约束全部排除的点；字段名保留
                # 以兼容既有 debug 消费方，含义已扩展到大 X 的焊点法向角度规则。
                "points_without_upright_gun": upright_lost,
                # 漏斗统计：等价类塌缩规模/实际检测格数/加深轮数/已加载枪数
                "gun_classes": engine.gun_index.n_classes,
                "funnel_cells_checked": engine.cells_checked,  # 本次运行新增检测
                # 含缓存恢复的历史已检格，适合衡量真实扫描深度。
                "funnel_cells_total": (int(engine.checked.sum())
                                       if engine.checked is not None else 0),
                "funnel_rounds": engine.funnel_rounds,
                "candidate_deepen": {
                    "rounds": engine.candidate_deepen_rounds,
                    "cells_checked": engine.candidate_deepen_cells,
                    "gun_rounds": engine.candidate_deepen_gun_rounds,
                    "limits": list(CANDIDATE_DEEPEN_LIMITS),
                },
                "guns_loaded": len(loaded),
                # 两级方向检测统计：数量均按每个姿态族计；X 枪另有倒放位段。
                "directions": {"coarse": engine.coarse_dir, "fine": engine.n_dir,
                               "x_pose_families": 2, "refined_cells": engine.cells_refined},
                "x_pose_rules": {
                    "head_ground_angle_max_deg": X_HEAD_MAX_GROUND_ANGLE_DEG,
                    "large_dimension_mm": X_LARGE_DIMENSION_MM,
                    "large_weld_normal_undirected_angle_max_deg": X_LARGE_MAX_NORMAL_ANGLE_DEG,
                    "allow_large_x_vertical": engine.allow_large_x_vertical,
                    "no_ground_normal_disables_angle_filter": True,
                },
                "ground_constraint": {
                    "enabled": engine.ground_point is not None,
                    "ground_point": (engine.ground_point.tolist()
                                     if engine.ground_point is not None else None),
                    "ground_normal": (engine.ground_normal.tolist()
                                      if engine.ground_normal is not None else None),
                    "allowed_side": "(p-ground_point)·ground_normal >= -1e-5 mm",
                    "scope": "精细轮廓与初筛中心线全部线段端点；离散角与连续摆角均生效",
                },
                # 初筛（中心线）遥测：剔除方向比例、二轮确认数、射线节省比、
                # 无中心线退回纯精细的格数（非 0 说明有枪切片没产出中心线，
                # 查 STL 封闭性/inset 是否过严）
                "coarse_screen": {
                    "directions_tested": engine.stat_dirs,
                    "killed_by_coarse": engine.stat_coarse_kill,
                    "fine_rechecked": engine.stat_dirs - engine.stat_coarse_kill,
                    "fine_confirmed_hit": engine.stat_fine_hit,
                    "coarse_rays": engine.stat_coarse_rays,
                    "fine_rays": engine.stat_fine_rays,
                    "fine_rays_without_early_exit": engine.stat_fine_rays_no_exit,
                    "pure_fine_rays_would_be": engine.stat_fine_rays_hypo,
                    "rays_saved_pct": round(
                        100.0 * (1.0 - (engine.stat_coarse_rays
                                        + engine.stat_fine_rays)
                                 / max(engine.stat_fine_rays_hypo, 1)), 1),
                    "fine_early_exit_saved_pct": round(
                        100.0 * (1.0 - engine.stat_fine_rays
                                 / max(engine.stat_fine_rays_no_exit, 1)), 1),
                    "fine_early_exit_directions": engine.stat_fine_early_exit,
                    "fine_block_calls": engine.stat_fine_block_calls,
                    "fine_chunk_size": int(inp.params.fine_chunk_size),
                    "fine_reorder_every_cells": int(FINE_REORDER_EVERY_CELLS),
                    "fine_reorders": engine.stat_fine_reorders,
                    "fine_first_hit_block": dict(zip(
                        ["1", "2", "3", "4", "5-8", "9+"],
                        engine.stat_fine_first_hit_blocks)),
                    "cells_without_coarse": engine.stat_no_coarse},
                "fine_dual_run": engine.fine_dual_run,
                # 轮廓规模与逐枪耗时（仅已加载的枪）：定位性能瓶颈用
                "gun_contour_segs": {g.spec.id: len(g.seg_start) for g in loaded},
                "gun_time_s": {engine.gun_specs[j].id: round(float(t), 2)
                               for j, t in enumerate(engine.gun_time) if t > 0},
                "subset_faces_max": max((len(c.subset.faces) for c in engine.subsets),
                                        default=0),
                "n_subset_clusters": len(engine.subsets),
                # 每簇初始化明细：面数、提取/点板距/场景耗时与进程 RSS。
                "subset_cluster_stats": engine.subset_cluster_stats,
                # ---- 漏检体检（「全方向合法」排查入口）----
                # 引擎自检警告：焊点离钣金过远 / 枪轮廓为空 / 包络量级异常等
                "warnings": engine.warnings,
                # 静默放行的检测格：子集为空或轮廓为空的（点×枪）——这些格的结果不可信
                "suspect_cells": [list(c) for c in engine.suspect_cells],
                # 已检测且掩码全方向合法的格子（真实工况极少见，逐一人工复核）
                "all_legal_cells": [
                    [engine.points[i][0], engine.gun_specs[j].id]
                    for i in range(P) for j in range(G)
                    if engine.checked[i, j]
                    and int(engine.masks[i, j]) == engine._all_pose_mask(j)],
                # 焊点到最近钣金面片中心的距离（mm）：焊点应贴在钣金上，过大=坐标系错
                "point_part_dist": {str(engine.points[i][0]): round(float(d), 1)
                                    for i, d in enumerate(engine.point_part_dist)},
                # 每个（焊点×枪）的合法掩码（十六进制，bit=1 合法）：
                # 复核「为什么这个方向判合法/非法」的直接依据。
                # 现为「姿态硬约束 ∧ 碰撞」掩码。低位 n_dir 位=正放，高位
                # n_dir 位=X 枪倒放；非 X 高位恒 0。枪头超过90°及大 X 被30°
                # 规则排除的方向不打射线、直接为0；两个位段均按 coarse_ratio 抽稀。
                "masks_hex": Pipeline._masks_to_hex(engine.masks, engine),
            }
            if DEBUG_POINT_FEASIBLE_GUNS:
                payload["point_feasible_guns_debug"] = \
                    Pipeline._debug_point_feasible_guns(engine)
            return payload

        return _diag

    @staticmethod
    def _dump_contours_if_enabled(engine: FeasibilityEngine, timing: dict) -> None:
        """排查轮廓简化质量：导出全部已加载枪的简化轮廓（infeasible 也导出——
        合法率 0% 正是要看轮廓的时候）。与 VIZ_ENABLED 无关，默认开启，
        大枪库/多把已加载枪时可能非常耗时；不需要排查时应置空。"""
        if GUN_CONTOUR_DUMP_DIR:
            t0 = time.perf_counter()
            try:
                with _memory_stage("枪轮廓诊断导出"):
                    _dump_gun_contours([g for g in engine.guns if g is not None],
                                       GUN_CONTOUR_DUMP_DIR)
            except Exception as ex:
                print(f"提示：枪轮廓导出失败（{ex}）")
            timing["gun_contour_dump_s"] = time.perf_counter() - t0

    @staticmethod
    def _select_with_deepen(engine: FeasibilityEngine, inp: TaskInput,
                            reuse_gun_ids: set[str] | None,
                            top_k_cap: int | None = None):
        """单序选型 + 定向补检 + 均匀加深兜底。

        稀疏候选覆盖不了时，先按 8/16/32 把高潜力枪逐轮补齐未检格并重选，
        优先发现可跨焊点复用的通用枪；仍失败才按 top_k 加倍续走原队列。
        top_k_cap=None 的单序最坏退化为全量扫描，不误报不可覆盖；多序模式
        仍由原跨序同步/全局加深流程处理。返回 (sel, selection_s, deepen_s)。"""
        selection_s = 0.0
        deepen_s = 0.0
        top_k = inp.params.funnel_top_k if inp.params.funnel_enabled else len(inp.guns)
        use_candidates = inp.params.funnel_enabled and top_k_cap is None
        candidate_stage = 0
        while True:
            t0 = time.perf_counter()
            with _memory_stage("单序选型"):
                sel = SelectionSolver.solve(
                    engine.masks, inp.guns, inp.params.max_guns, engine.n_dir,
                    point_ids=[p[0] for p in engine.points],
                    preferred_kinds=engine.pref_kinds,
                    guide_cone_fn=(engine.guide_cone_mask
                                   if engine.guide is not None else None),
                    reuse_ids=reuse_gun_ids,
                    legal_mask=engine.selection_legal_mask())
            selection_s += time.perf_counter() - t0
            if sel["status"] == "ok" or engine.funnel_exhausted():
                break

            # 定向补检阶段：上一轮新增候选后先重选；某档没有新格则直接试下一档，
            # 不在相同掩码上重复调用选型。三档均无新增后进入原均匀加深。
            added = 0
            while use_candidates and candidate_stage < len(CANDIDATE_DEEPEN_LIMITS):
                limit = CANDIDATE_DEEPEN_LIMITS[candidate_stage]
                candidate_stage += 1
                t0 = time.perf_counter()
                with _memory_stage("高潜力候选定向补检"):
                    added = engine.complete_promising_candidates(
                        limit, set(sel.get("selected_guns", [])), reuse_gun_ids)
                deepen_s += time.perf_counter() - t0
                if added > 0:
                    break
            if added > 0:
                continue

            if top_k_cap is not None and top_k >= top_k_cap:
                break
            top_k *= 2
            if top_k_cap is not None:
                top_k = min(top_k, top_k_cap)
            t0 = time.perf_counter()
            engine.compute_funnel(top_k)
            deepen_s += time.perf_counter() - t0
        return sel, selection_s, deepen_s

    @staticmethod
    def _cross_sync(engines: dict, gun_ids: set) -> int:
        """跨序候选同步轮（多序全局选型必跑）：把候选枪在每序的全部未检格
        补检（粗方向 + 不倒置预剔除，与漏斗首轮口径一致）。

        全局集合覆盖只能在「已检格」上决策——逐序独立漏斗的可见候选各自
        收拢在各自队列头部，跨序交集很小；同步轮把任一序看中的枪在其余序
        全部焊点补齐 可行/不可行 记录，「一把枪通吃多序」的组合对全局
        求解器才可见。补检格随各序漏斗缓存落盘，跨次运行复用。
        返回补检格数。"""
        n = 0
        for e in engines.values():
            id2gi = {sp.id: gi for gi, sp in enumerate(e.gun_specs)}
            gis = [id2gi[g] for g in gun_ids if g in id2gi]
            if not gis:
                continue
            e._funnel_init_state()
            for gi in gis:
                e._gun(gi)      # 轮廓就绪（命中磁盘缓存则不碰 STL）
                for pi in range(len(e.points)):
                    if not e.checked[pi, gi] and e._cell_allowed_for_selection(pi, gi):
                        t = time.perf_counter()
                        e.masks[pi, gi] = e.check_cell(pi, gi)
                        e.checked[pi, gi] = True
                        e.cells_checked += 1
                        e.gun_time[gi] += time.perf_counter() - t
                        n += 1
        return n

    @staticmethod
    def run_multi(jobs: list, viz_dirs: dict | None = None,
                  guide_pngs: dict | None = None,
                  memory_dir: str | None = None,
                  memory_name: str | None = None) -> dict:
        """多序批次内存记录包装；线上仅回传小摘要，本地另写批次 HTML/JSON。"""
        name = memory_name or "batch"
        profiler = MemoryProfiler(name).start()
        token = _CURRENT_MEMORY_PROFILER.set(profiler)
        outs = None
        try:
            outs = Pipeline._run_multi_impl(jobs, viz_dirs, guide_pngs)
            return outs
        finally:
            profiler.stop()
            _CURRENT_MEMORY_PROFILER.reset(token)
            Pipeline._attach_memory((outs or {}).values(), profiler,
                                    memory_dir, name)

    @staticmethod
    def _run_multi_impl(jobs: list, viz_dirs: dict | None = None,
                        guide_pngs: dict | None = None) -> dict:
        """多序全局选型（入口在全部工序均为 full_pipeline 且 ≥2 序时调用）。

        流程：各序独立可行性（缓存续用）→ 逐序初选（产出候选枪，不自行加深）→
        跨序候选同步轮（必跑）→ 全局集合覆盖（预算 global_budget →
        global_budget_max 逐档放宽；每序 max_guns 上限取消，允许 4+0 分布）→
        仍超预算/有未覆盖点：各序漏斗 top_k 加倍（封顶 funnel_top_k_max）
        + 再同步后重解 → 逐序在全局集合内分配、分组摆向、复核、输出。

        逐序异常隔离：某序可行性阶段失败只该序 error，其余序照常全局选型；
        全局阶段自身异常时回退为逐序独立初选结果，不拖垮整个批次。
        返回 {工序ID: 完整输出 dict}（未 slim，由入口决定 slim/落盘）。"""
        outs: dict = {}
        engines: dict[str, FeasibilityEngine] = {}
        inps: dict[str, TaskInput] = {}
        timings: dict[str, dict] = {}
        sel0: dict[str, dict] = {}

        # 批次内存优化：多序模式下各序引擎全程同时驻留（峰值=各序之和），
        # 而可行性/漏斗并行的每个 worker 进程各自加载一份钣金网格——worker
        # 数过多会成倍放大批次内存峰值，多序批次内并行度封顶 2（online 入口
        # 本就把 workers 强制为 1，此上限主要作用于 local_test 批次）
        for _, _inp in jobs:
            _inp.params.workers = min(_inp.params.workers, 2)

        # ---- 阶段 0+1：各序可行性 + 逐序初选 ----
        for op, inp in jobs:
            try:
                engine, timing = Pipeline._begin(inp, (guide_pngs or {}).get(op))
            except Exception:
                outs[op] = ContractIO.make_output(
                    inp.task, "error", {"placements": {}}, {}, {},
                    {"code": "InternalError",
                     "message": traceback.format_exc(limit=5)})
                continue
            sel, selection_s, deepen_s = Pipeline._select_with_deepen(
                engine, inp, None, top_k_cap=inp.params.funnel_top_k)
            timing["selection_s"] = selection_s
            timing["feasibility_deepen_s"] = deepen_s
            engines[op], inps[op], timings[op], sel0[op] = engine, inp, timing, sel

        ops = list(engines)
        if not ops:
            return outs

        if len(ops) == 1:
            # 批次内只剩一个健康序：退化为单序收尾（与 Pipeline.run 尾段一致）
            op = ops[0]
            engine, inp, timing = engines[op], inps[op], timings[op]
            timing["feasibility_s"] = (timing["feasibility_initial_s"]
                                       + timing["feasibility_deepen_s"])
            t0 = time.perf_counter()
            with _memory_stage("姿态约束诊断复检"):
                upright_lost = engine.recheck_upright_lost()
            with _memory_stage("诊断汇总"):
                diagnostics = Pipeline._diag_fn(engine, inp)(engine.masks, upright_lost)
            timing["diagnostics_s"] = time.perf_counter() - t0
            sel = sel0[op]
            t0 = time.perf_counter()
            with _memory_stage("按原枪分组候选补检"):
                candidate_diag = Pipeline._build_replacement_candidates(engine, sel)
            timing["replacement_candidates_s"] = time.perf_counter() - t0
            diagnostics["replacement_candidates"] = candidate_diag
            t0 = time.perf_counter()
            engine.save_cache()
            timing["cache_save_s"] = time.perf_counter() - t0
            Pipeline._dump_contours_if_enabled(engine, timing)
            if sel["status"] == "infeasible":
                outs[op] = ContractIO.make_output(inp.task, "partial", sel,
                                                  diagnostics, timing)
            else:
                outs[op] = Pipeline._finalize(engine, inp, sel, diagnostics,
                                              timing, (viz_dirs or {}).get(op))
            return outs

        params0 = inps[ops[0]].params
        budget_lo = int(params0.global_budget)
        budget_hi = max(budget_lo, int(params0.global_budget_max))
        top_k_cap = int(params0.funnel_top_k_max)
        cur_top = {op: (inps[op].params.funnel_top_k
                        if inps[op].params.funnel_enabled else 1 << 30)
                   for op in ops}

        # ---- 阶段 2~4：跨序同步轮（必跑）+ 全局选型 + 超预算加深 ----
        gsol = None
        sync_s = 0.0
        n_sync = 0
        global_s = 0.0
        try:
            t0 = time.perf_counter()
            cand = {gid for op in ops
                    for gid in (sel0[op].get("selected_guns") or [])}
            with _memory_stage("跨序候选同步"):
                n_sync = Pipeline._cross_sync(engines, cand)
            sync_s = time.perf_counter() - t0

            engine_list = [engines[op] for op in ops]
            t0 = time.perf_counter()
            with _memory_stage("多序全局选型"):
                gsol = GlobalSelectionSolver.solve(engine_list, budget_lo, budget_hi)
            while gsol["status"] != "ok" or gsol["over_budget"]:
                # 超预算/有未覆盖点：还有序能加深就 top_k 加倍（封顶）+ 把当前
                # 全局解的枪同步进各序可见集后重解；不能加深即接受现状
                eligible = [op for op in ops
                            if cur_top[op] < top_k_cap
                            and not engines[op].funnel_exhausted()]
                if not eligible:
                    break
                for op in eligible:
                    cur_top[op] = min(cur_top[op] * 2, top_k_cap)
                    t1 = time.perf_counter()
                    engines[op].compute_funnel(cur_top[op])
                    timings[op]["feasibility_deepen_s"] += time.perf_counter() - t1
                cand |= set(gsol["gun_ids"])
                t1 = time.perf_counter()
                with _memory_stage("跨序候选同步"):
                    n_sync += Pipeline._cross_sync(engines, cand)
                sync_s += time.perf_counter() - t1
                with _memory_stage("多序全局选型"):
                    gsol = GlobalSelectionSolver.solve(engine_list, budget_lo, budget_hi)
            global_s = time.perf_counter() - t0
        except Exception as ex:
            # 全局路径失败不拖垮批次：回退为逐序独立初选结果（阶段 1 已算好）
            print(f"提示：多序全局选型失败（{ex}），回退为逐序独立选型")
            gsol = None
        # 释放求解阶段持有的整表引擎引用——否则阶段 5 里 engines[op] = None
        # 释放不掉引擎（同一函数作用域内 engine_list 仍引用着全部引擎）
        engine_list = None

        # ---- 阶段 5：逐序缓存落盘 + 诊断 + 收尾（分配/摆向/复核/输出）----
        for si, op in enumerate(ops):
            engine, inp, timing = engines[op], inps[op], timings[op]
            timing["cross_sync_s"] = sync_s        # 批次级耗时，各序同值记录
            timing["global_selection_s"] = global_s
            timing["feasibility_s"] = (timing["feasibility_initial_s"]
                                       + timing["feasibility_deepen_s"])
            t0 = time.perf_counter()
            with _memory_stage("姿态约束诊断复检"):
                upright_lost = engine.recheck_upright_lost()
            with _memory_stage("诊断汇总"):
                diagnostics = Pipeline._diag_fn(engine, inp)(engine.masks, upright_lost)
            timing["diagnostics_s"] = time.perf_counter() - t0
            Pipeline._dump_contours_if_enabled(engine, timing)

            if gsol is None:
                sel = sel0[op]      # 全局异常回退：逐序独立初选结果
            else:
                diagnostics["global_selection"] = {
                    "budget": budget_lo, "budget_max": budget_hi,
                    "guns_total": gsol["size"],
                    "over_budget": gsol["over_budget"],
                    "sync_cells": n_sync,
                    "gun_ids": gsol["gun_ids"]}
                amap = gsol["assignments"].get(si, {})
                uncovered = gsol["uncovered"].get(si, [])
                assignment = {str(engine.points[r][0]): engine.gun_specs[gi].id
                              for r, gi in amap.items()}
                sel = {
                    "status": "ok" if not uncovered else "partial",
                    "selected_guns": sorted({engine.gun_specs[gi].id
                                             for gi in amap.values()}),
                    "selected_guns_global": gsol["gun_ids"],
                    "assignment": assignment,
                    "uncovered_points": [str(engine.points[r][0])
                                         for r in uncovered],
                }
                msg = []
                if uncovered:
                    msg.append(f"{len(uncovered)} 个焊点在当前枪库/限制下摆不出，"
                               f"其余 {len(assignment)} 个已照常输出摆放；"
                               f"未覆盖点需人工处理或特殊枪")
                if gsol["over_budget"]:
                    msg.append(f"全线共 {gsol['size']} 把枪，超出预算上限 "
                               f"{budget_hi}（已自动放宽）")
                if msg:
                    sel["message"] = "；".join(msg)

            # 全局方案已转换为本序逐点分配，此处与单序共用原枪分组候选逻辑；
            # 候选只在本序实际分配的焊点上补检，不扩大为全线笛卡尔积。
            t0 = time.perf_counter()
            with _memory_stage("按原枪分组候选补检"):
                candidate_diag = Pipeline._build_replacement_candidates(engine, sel)
            timing["replacement_candidates_s"] = time.perf_counter() - t0
            diagnostics["replacement_candidates"] = candidate_diag
            t0 = time.perf_counter()
            engine.save_cache()
            timing["cache_save_s"] = time.perf_counter() - t0
            if not sel.get("assignment"):
                # 该序一把都摆不上：没有摆放可输出（同单序 infeasible 语义）
                outs[op] = ContractIO.make_output(inp.task, "partial", sel,
                                                  diagnostics, timing)
            else:
                outs[op] = Pipeline._finalize(engine, inp, sel, diagnostics,
                                              timing, (viz_dirs or {}).get(op))
            # 批次内存优化：该序输出已定稿，立即释放引擎引用（钣金顶点/子集/
            # open3d 射线场景等大头随引用计数回收）——否则尾部各序收尾期间
            # 所有序的引擎同时驻留，是整个批次的内存峰值所在
            engines[op] = None
            del engine
            gc.collect()
        return outs

    @staticmethod
    def run(inp: TaskInput, viz_dir: str | None = None,
            guide_png: str | None = None,
            reuse_gun_ids: set[str] | None = None,
            memory_dir: str | None = None,
            memory_name: str | None = None) -> dict:
        """单序内存记录包装；算法主体保持在 _run_impl，异常时也停止采样。"""
        name = memory_name or inp.task
        profiler = MemoryProfiler(name).start()
        token = _CURRENT_MEMORY_PROFILER.set(profiler)
        out = None
        try:
            out = Pipeline._run_impl(inp, viz_dir, guide_png, reuse_gun_ids)
            return out
        finally:
            profiler.stop()
            _CURRENT_MEMORY_PROFILER.reset(token)
            Pipeline._attach_memory(() if out is None else (out,), profiler,
                                    memory_dir, name)

    @staticmethod
    def _run_impl(inp: TaskInput, viz_dir: str | None = None,
                  guide_png: str | None = None,
                  reuse_gun_ids: set[str] | None = None) -> dict:
        """单序流水线（多序 full_pipeline 批次由入口改走 run_multi 全局选型）。
        viz_dir：本地测试传入则导出可视化（定位 STL + HTML 预览）；线上不传不落盘。
        guide_png：本地测试传入则导出钣金俯视图边缘导引图（轻量，一张/工序）。
        reuse_gun_ids：逐序兼容路径下前面工序已选中的枪 id 集合——选型打分时
        复用枪加分；单序传 None。"""
        engine, timing = Pipeline._begin(inp, guide_png)
        _diag = Pipeline._diag_fn(engine, inp)
        # 引擎掩码已是「姿态硬约束 ∧ 碰撞」：大 X 不合格方向不打射线。
        # 直接使用引擎内矩阵，不再做事后剔除；其诊断由 recheck_upright_lost 还原。
        masks = engine.masks
        timing["feasibility_s"] = timing["feasibility_initial_s"]

        if inp.task == "feasibility_only":
            t0 = time.perf_counter()
            with _memory_stage("姿态约束诊断复检"):
                upright_lost = engine.recheck_upright_lost()
            with _memory_stage("诊断汇总"):
                diagnostics = _diag(masks, upright_lost)
            timing["diagnostics_s"] = time.perf_counter() - t0
            return ContractIO.make_output(
                inp.task, "ok",
                {"masks_hex": Pipeline._masks_to_hex(masks, engine)},
                diagnostics, timing)

        sel, selection_s, deepen_s = Pipeline._select_with_deepen(
            engine, inp, reuse_gun_ids)
        timing["feasibility_deepen_s"] = deepen_s
        timing["feasibility_s"] = timing["feasibility_initial_s"] + deepen_s
        timing["selection_s"] = selection_s
        t0 = time.perf_counter()
        diagnostics = _diag(masks, engine.recheck_upright_lost())
        timing["diagnostics_s"] = time.perf_counter() - t0
        if reuse_gun_ids:
            diagnostics["gun_reuse_pool"] = sorted(reuse_gun_ids)

        # 先固定主方案的逐点分配，再按实际原枪分组补检替换候选；新增格
        # 与主漏斗共用缓存，候选阶段不重新搜索或改写主方案。
        t0 = time.perf_counter()
        with _memory_stage("按原枪分组候选补检"):
            candidate_diag = Pipeline._build_replacement_candidates(engine, sel)
        timing["replacement_candidates_s"] = time.perf_counter() - t0
        diagnostics["replacement_candidates"] = candidate_diag
        t0 = time.perf_counter()
        engine.save_cache()
        timing["cache_save_s"] = time.perf_counter() - t0
        Pipeline._dump_contours_if_enabled(engine, timing)
        if sel["status"] == "infeasible":
            # 一把枪都摆不上（无任何合法格），没有摆放可输出
            return ContractIO.make_output(inp.task, "partial", sel, diagnostics, timing)
        # ok / partial 都继续：partial 时 sel 里已有能覆盖点的选型与分配，
        # 照常走分组摆向，给二开输出这些点的完整摆放（枪型/角度/变换矩阵）
        if inp.task == "select_only":
            return ContractIO.make_output(inp.task, sel["status"], sel, diagnostics, timing)

        return Pipeline._finalize(engine, inp, sel, diagnostics, timing, viz_dir)

    @staticmethod
    def _finalize(engine: FeasibilityEngine, inp: TaskInput, sel: dict,
                  diagnostics: dict, timing: dict,
                  viz_dir: str | None = None) -> dict:
        """阶段 5（单序 run 与多序 run_multi 共用）：分配格加密到全方向 →
        分组摆向 → 变换矩阵/朝上度 → 可视化 → 组装输出。"""
        t0 = time.perf_counter()
        id2row = {p[0]: i for i, p in enumerate(engine.points)}
        assignment = {id2row[int(pid)]: Pipeline._gun_row(inp, gid)
                      for pid, gid in sel["assignment"].items()}
        # A1 第三级：定枪后把分配格统一加密到全方向——摆向拿 72 向细掩码，
        # 输出角度精度 = 360°/directions（选型阶段的稀疏格已加密过，会跳过）
        with _memory_stage("入选格全向加密"):
            for p, gi in assignment.items():
                if engine.checked[p, gi] and not engine.refined[p, gi]:
                    engine.masks[p, gi] = engine.check_cell(p, gi, full=True)
                    engine.refined[p, gi] = True
                    engine.cells_refined += 1
        with _memory_stage("分组与摆向"):
            groups = PlacementSolver.group_points(
                engine, assignment, inp.constraints,
                inp.params.group_alpha, inp.params.group_beta, inp.params.group_eps)
            thetas, flipped = PlacementSolver.solve_orientations(
                engine, engine.masks, assignment, groups,
                ground_normal=inp.ground_normal)
        timing["placement_s"] = time.perf_counter() - t0

        sel["orientation_deg"] = thetas
        sel["orientation_mode"] = {str(pid): ("flipped" if flipped.get(pid) else "normal")
                                   for pid in thetas}
        sel["groups"] = {str(engine.points[r][0]): g for r, g in groups.items()}
        # 回显实际使用的法向（输入缺省时是估算值），C# 摆放与可视化验证都需要
        sel["normals"] = {str(p[0]): [float(x) for x in p[2]] for p in engine.points}
        # 最终摆放矩阵：枪体 STL 系 → 钣金世界系（行主序 16 数），C# 直接应用即可
        gn_unit = None
        if inp.ground_normal is not None:
            gn_unit = np.asarray(inp.ground_normal, dtype=float)
            gn_unit = gn_unit / np.linalg.norm(gn_unit)
        sel["transforms"] = {}
        up_scores: dict[str, float] = {}
        x_orientation: dict[str, dict] = {}
        for pid_s, deg in thetas.items():
            row = id2row[int(pid_s)]
            gi = assignment[row]
            _, pos, n = engine.points[row]
            is_flipped = bool(flipped.get(pid_s, False))
            M = Transforms.gun_transform(pos, n, np.radians(deg),
                                         flipped=is_flipped)
            T = M @ engine._gun(gi).t_calib
            sel["transforms"][str(pid_s)] = [round(float(x), 4) for x in T.flatten()]
            if gn_unit is not None:
                # 头部朝上度用于90°枪头约束；大 X 另看焊点法向，不看局部Y。
                head_dot = float((M[:3, :3] @ engine._gun(gi).head_local) @ gn_unit)
                up_scores[str(pid_s)] = round(head_dot, 3)
                spec = engine.gun_specs[gi]
                if spec.kind == "X":
                    y_world = M[:3, :3] @ np.array([0.0, 1.0, 0.0])
                    signed_dot = float(y_world @ gn_unit)
                    normal_dot = float(n @ gn_unit)
                    x_orientation[str(pid_s)] = {
                        "mode": "flipped" if is_flipped else "normal",
                        "large_x": engine._is_large_x(spec),
                        "head_ground_angle_deg": round(float(np.degrees(
                            np.arccos(np.clip(head_dot, -1.0, 1.0)))), 3),
                        "weld_normal_ground_undirected_angle_deg": round(float(np.degrees(
                            np.arccos(np.clip(abs(normal_dot), 0.0, 1.0)))), 3),
                        "y_ground_signed_dot": round(signed_dot, 6),
                        "y_ground_undirected_angle_deg": round(float(np.degrees(
                            np.arccos(np.clip(abs(signed_dot), 0.0, 1.0)))), 3),
                    }
        if up_scores:
            diagnostics["orientation_up"] = up_scores
            diagnostics["orientation_up_min"] = min(up_scores.values())
        if x_orientation:
            diagnostics["x_orientation"] = x_orientation
        if viz_dir:
            t0 = time.perf_counter()
            with _memory_stage("逐点可视化导出"):
                written = VizExporter.export(engine, assignment, thetas, up_scores,
                                             viz_dir, flipped)
            timing["viz_s"] = time.perf_counter() - t0
            print(f"可视化已导出 {len(written)} 个文件 → {os.path.abspath(viz_dir)}"
                  f"（打开 index.html 导航）")
        # 状态透传：partial（部分覆盖）时结果里同样带完整摆放 + uncovered_points
        return ContractIO.make_output(inp.task, sel["status"], sel, diagnostics, timing)

    @staticmethod
    def _masks_to_hex(masks: np.ndarray, engine: FeasibilityEngine) -> dict:
        return {str(engine.points[i][0]):
                {engine.gun_specs[j].id: f"0x{int(masks[i, j]):x}"
                 for j in range(masks.shape[1]) if masks[i, j] != 0}
                for i in range(masks.shape[0])}

    @staticmethod
    def _gun_row(inp: TaskInput, gun_id: str) -> int:
        return next(i for i, g in enumerate(inp.guns) if g.id == gun_id)


# =====================================================================
# C# 测试数据适配（原 adapter.py）
# 「算法传入.json」→ 契约 input.json，每个工序生成一个文件
# =====================================================================

KIND_MAP = {"CTypeSpotWelding": "C", "XTypeSpotWelding": "X"}

# 枪体 STL 系 → 规范系的固定旋转（按用户确认的 STL 坐标约定）
# C 枪：两电极连线 = 局部 X，原点在两电极中点，+X = 长臂侧（头部在长臂之上）、
#       -X = 短电极 → 局部 +x 映射为规范系 +Z（接近轴），头部在规范系 +Z 方向
# X 枪：两电极连线 = 局部 Y，+Y = 长臂、-Y = 短臂，头部 = 局部 +X →
#       局部 +y 映射为规范系 +Z（接近轴），头部在规范系 +X 方向
# 注意：X 枪头部确实在局部 +x，不要对 x 行取反（取反会让"朝上优先"把头转到朝下）
CALIB_ROT = {
    "C": [[0, 1, 0], [0, 0, 1], [1, 0, 0]],
    "X": [[1, 0, 0], [0, 0, -1], [0, 1, 0]],
}


class Adapter:

    @staticmethod
    def _xyz(v, what: str) -> list[float]:
        """坐标解析：兼容 [x, y, z] 列表与 {"X":..,"Y":..,"Z":..} 字典两种形式。"""
        if isinstance(v, dict):
            try:
                out = [float(v["X"]), float(v["Y"]), float(v["Z"])]
            except (KeyError, TypeError, ValueError):
                raise ContractError([f"{what} 解析失败（期望 {{X,Y,Z}} 或 [x,y,z]）: {v!r}"])
            return out
        try:
            out = [float(x) for x in v]
        except (TypeError, ValueError):
            raise ContractError([f"{what} 解析失败（期望 3 个数值）: {v!r}"])
        if len(out) != 3:
            raise ContractError([f"{what} 维度错误（应为 3 维）: {v!r}"])
        return out

    @staticmethod
    def _parse_guns(guns_raw: dict) -> list[dict]:
        """C# 枪库 dict → 契约 guns 列表（STL/轮廓文件缺失直接报错，列出全部缺失）。
        build_inputs 与离线预热 preheat_contours 共用——标定约定/字段名只维护一份。
        轮廓 npz：枪条目自带「焊枪切片路径」（二开线上字段）优先，旧字段
        「NPZ路径」兼容兜底；都没有时用顶部 GUN_NPZ_DIR 固定目录按 <枪id>.npz
        兜底（过渡期本地方案，二开接入稳定后清空该常量即关闭）。"""
        guns, missing = [], []
        for gid, g in guns_raw.items():
            stl = g.get("STL路径") or ""
            if not os.path.isfile(stl):
                missing.append(f"  {gid} -> {stl}")
            npz = g.get("焊枪切片路径") or g.get("NPZ路径") or ""
            if npz and not os.path.isfile(npz):
                missing.append(f"  {gid} 的轮廓文件 -> {npz}")
            if not npz and GUN_NPZ_DIR:
                cand = os.path.join(GUN_NPZ_DIR, f"{gid}.npz")
                if os.path.isfile(cand):
                    npz = cand
            kind = KIND_MAP.get(g.get("焊枪类型"), "C")
            guns.append({
                "id": gid,
                "kind": kind,
                "throat_depth": float(g["喉深"]),
                "throat_width": float(g["喉宽"]),
                "short_arm": float(g["静臂高度"]),      # 静臂高度 → 契约 short_arm
                "stl_path": stl,
                "npz_path": os.path.abspath(npz) if npz else None,
                "calibration": {"tip_offset": [0, 0, 0], "rotation": CALIB_ROT[kind]},
                "priority": 1.0,
            })
        if missing:
            raise ContractError(["以下焊枪 STL/轮廓文件不存在:"] + missing)
        return guns

    @staticmethod
    def default_params(cache_dir: str) -> dict:
        """契约 params 默认值：build_inputs 与离线预热共用。轮廓缓存键由这些
        参数（δ/容差/预算/clearance/尾部切除/盒数）决定，两处必须完全一致，
        否则预热产物在正式运行全部失效（白算）。"""
        return {"clearance_mm": 10.0, "directions": 36,
                "tip_exempt_mm": TIP_EXEMPT_R,
                "tip_exempt_z_mm": TIP_EXEMPT_Z,
                "coarse_directions": 12, "refine_legal_max": 2,
                "workers": max(1, min(8, (os.cpu_count() or 4) - 2)),
                "max_guns": 3, "global_budget": 3, "global_budget_max": 5,
                "funnel_top_k_max": 8,
                "group_alpha": 1.0, "group_beta": 40.0,
                "group_eps": 120.0,
                "funnel_enabled": True,
                "funnel_top_k": 4, "gun_class_tol_mm": 15.0,
                "allow_large_x_vertical": False,
                "cache_dir": cache_dir}

    @staticmethod
    def build_inputs(raw: dict, cache_dir: str) -> list[tuple[str, dict]]:
        """C# 原始数据（内存 dict）→ [(工序ID, 契约 input dict)]，不落盘。"""
        guns_raw = raw["所有焊枪数据"]
        parts_raw = raw.get("各序钣金数据")
        points_raw = raw.get("各序焊点数据")
        if parts_raw is None or points_raw is None:
            raise ContractError(["输入缺少「各序钣金数据」或「各序焊点数据」"
                                 "（键名已更新，请确认上游导出版本）"])
        if raw.get("用户修正数据"):
            print("提示：用户修正数据暂忽略（对应契约 constraints，后续接入）")

        # ---- 枪库：STL 缺失直接报错，列出全部缺失型号 ----
        guns = Adapter._parse_guns(guns_raw)

        # 大型 X 枪竖直摆放例外：缺省/false 保持原30°限制；true 只解除该限制。
        allow_large_x_vertical = raw.get("是否允许大型X枪竖直摆放", False)
        if not isinstance(allow_large_x_vertical, bool):
            raise ContractError(["「是否允许大型X枪竖直摆放」必须为 JSON 布尔值 true/false"])
        base_params = Adapter.default_params(cache_dir)
        base_params["allow_large_x_vertical"] = allow_large_x_vertical

        # ---- 地面法向（真实坐标系，朝上指）与可选地面点 ----
        gn_raw = raw.get("地面法向")
        ground_normal = None
        if gn_raw is not None:
            ground_normal = Adapter._xyz(gn_raw, "地面法向")
            if not np.isfinite(np.asarray(ground_normal, dtype=float)).all():
                raise ContractError(["地面法向必须为 3 个有限数值"])
            ng = float(np.linalg.norm(ground_normal))
            if ng < 1e-9:
                raise ContractError(["地面法向是零向量"])
            ground_normal = [v / ng for v in ground_normal]   # 归一化

        # 「焊枪允许的最低点」是地面平面上的一点，不是单纯的 Z 值。
        # 字段缺失/为 null 时完全不启用地面半空间约束；启用时必须已有地面法向。
        gp_raw = raw.get("焊枪允许的最低点")
        ground_point = None
        if gp_raw is not None:
            if ground_normal is None:
                raise ContractError(["提供「焊枪允许的最低点」时必须同时提供「地面法向」"])
            ground_point = Adapter._xyz(gp_raw, "焊枪允许的最低点")
            if not np.isfinite(np.asarray(ground_point, dtype=float)).all():
                raise ContractError(["「焊枪允许的最低点」必须为 3 个有限数值"])

        # ---- 工序配对：同一工序ID的多块钣金合并，全部参与干涉检测 ----
        pts_by_op = {p["工序ID"]: p["焊点"] for p in points_raw}
        stls_by_op: dict[str, list[str]] = {}
        for part in parts_raw:
            stl = part["STL路径"]
            paths = stl if isinstance(stl, list) else [stl]   # 兼容单个/列表两种写法
            stls_by_op.setdefault(part["工序ID"], []).extend(paths)
        out = []
        for op, stls in stls_by_op.items():
            pts = pts_by_op.get(op) or []
            if not pts:
                print(f"警告：工序 {op} 没有焊点，跳过")
                continue
            missing = [s for s in stls if not os.path.isfile(s)]
            if missing:
                raise ContractError([f"工序 {op} 的钣金 STL 不存在:"]
                                    + [f"  {s}" for s in missing])
            inp = {
                "task": "full_pipeline",
                "part": {"stl_paths": [os.path.abspath(s) for s in stls]},
                "guns": guns,
                "weld_points": [
                    {"id": i + 1,
                     "position": Adapter._xyz(p["位置"], f"工序{op} 焊点{i + 1} 位置"),
                     "normal": Adapter._xyz(p["法向"], f"工序{op} 焊点{i + 1} 法向")}
                    for i, p in enumerate(pts)],
                "params": dict(base_params),
                "constraints": {"groups": [], "fixed": []},
                "ground_normal": ground_normal,
            }
            if ground_point is not None:
                inp["ground_point"] = ground_point
            out.append((op, inp))
        return out

    @staticmethod
    def convert(src_path: str, out_dir: str) -> list[str]:
        """本地测试用：读「算法传入.json」，逐工序把契约 input 落盘（便于调试）。"""
        with open(src_path, encoding="utf-8-sig") as f:   # utf-8-sig 兼容 C# 带 BOM 写出
            raw = json.load(f)
        os.makedirs(out_dir, exist_ok=True)
        written = []
        for op, inp in Adapter.build_inputs(
                raw, os.path.join(os.path.abspath(out_dir), "cache")):
            safe_op = op.replace("/", "_").replace("\\", "_")
            p = os.path.join(out_dir, f"input_{safe_op}.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(inp, f, ensure_ascii=False, indent=1)
            written.append(p)
            print(f"已生成 {p}（{len(inp['weld_points'])} 焊点 × {len(inp['guns'])} 枪）")
        return written


# =====================================================================
# 统一入口：run() 是 pythonnet / 本地测试共用的主函数
# =====================================================================

def run(data: str):
    """主入口（C# 通过 pythonnet 直接调这个函数）。

    - data 是完整 JSON 字符串（以 '{' 开头）→ 线上运行：纯计算，
      返回结果 JSON 字符串，不落盘；
    - data 是「算法传入.json」文件路径 → 本地测试：打印过程信息，
      结果 JSON 保存到 weldgun_run/，返回退出码。
    """
    if data.strip().startswith("{"):
        return online_run(data)
    return local_test(data)


def online_run(json_str: str) -> str:
    """线上运行（pythonnet 进程内调用）：JSON 字符串进，JSON 字符串出。

    统一信封结构（C# 强类型友好：无论成功失败，三个字段恒存在）：
      {"status": "ok | partial | error",   # 汇总：整体失败/任一序 error → error；
                                           # 否则任一序 partial → partial；否则 ok
       "results": {"<工序ID>": {"status": "ok | partial | error",
                                "result": {"placements": {...}, ...},
                                "error": null | {"code", "message"}}},
       "error": null | {"code", "message"}}# 整体级错误（解析/契约），此时 results={}
    message 恒为字符串；工序间错误隔离：一序失败不影响其他序返回。
    """
    def envelope(status: str, results: dict, error) -> str:
        return json.dumps({"status": status, "results": results, "error": error},
                          ensure_ascii=False)

    def err_payload(code: str, payload) -> dict:
        # message 恒为字符串（ContractError 的错误列表拼成多行）
        msg = "\n".join(str(x) for x in payload) if isinstance(payload, list) else str(payload)
        return {"code": code, "message": msg}

    def err_envelope(code: str, payload) -> str:
        return envelope("error", {}, err_payload(code, payload))

    try:
        raw = json.loads(json_str)
    except json.JSONDecodeError as e:
        return err_envelope("JsonError", str(e))
    try:
        cache_dir = os.path.join(tempfile.gettempdir(), "weldgun_cache")
        inputs = Adapter.build_inputs(raw, cache_dir)
        if not inputs:
            return err_envelope("ContractError", ["没有可计算的工序（检查工序ID是否配对）"])
    except ContractError as e:
        return err_envelope("ContractError", e.errors)
    except Exception:
        return err_envelope("InternalError", traceback.format_exc(limit=5))

    results = {}
    parsed: list[tuple[str, TaskInput]] = []
    for op, inp_dict in inputs:
        # pythonnet 嵌入式环境下 sys.executable 指向 C# 宿主进程，
        # multiprocessing spawn 会误启宿主程序——线上强制单进程。
        # （确需并行时先在目标环境验证 mp 可用再放开。）
        inp_dict["params"]["workers"] = 1
        try:
            parsed.append((op, ContractIO.parse_input(inp_dict)))
        except ContractError as e:           # 单序契约错误隔离：不影响其他序
            results[op] = {"status": "error", "result": {"placements": {}},
                           "error": err_payload("ContractError", e.errors)}
        except Exception:
            results[op] = {"status": "error", "result": {"placements": {}},
                           "error": err_payload("InternalError", traceback.format_exc(limit=5))}

    full_jobs = [(op, inp) for op, inp in parsed if inp.task == "full_pipeline"]
    if len(full_jobs) >= 2 and len(full_jobs) == len(parsed):
        # 多序全局选型：各序可行性 → 逐序初选 → 跨序候选同步（必跑）→
        # 全局集合覆盖（全线总枪数预算 global_budget→global_budget_max）→
        # 逐序分配摆向。复用从「打分软加分」升级为「全局目标本身」。
        try:
            for op, out in Pipeline.run_multi(full_jobs).items():
                results[op] = ContractIO.slim(out)
        except Exception:
            # run_multi 内部已逐序隔离；此处是最后兜底（正常到不了）
            for op, inp in full_jobs:
                if op not in results:
                    results[op] = {"status": "error",
                                   "result": {"placements": {}},
                                   "error": err_payload(
                                       "InternalError",
                                       traceback.format_exc(limit=5))}
    else:
        # 单序 / 含非 full_pipeline 任务：逐序独立运行（复用池软加分兼容路径）
        reuse_pool: set[str] = set()   # 多序复用池：前面工序已选中的枪，后续序选型加分
        for op, inp in parsed:
            try:
                out = Pipeline.run(inp, reuse_gun_ids=reuse_pool)
                results[op] = ContractIO.slim(out)
                # 复用池从 slim 前的完整结果取（slim 不保留 selected_guns）；
                # infeasible/error 的序没有 selected_guns，自然不入池
                reuse_pool.update(
                    (out.get("result") or {}).get("selected_guns") or [])
            except ContractError as e:       # 单序契约错误隔离：不影响其他序
                results[op] = {"status": "error", "result": {"placements": {}},
                               "error": err_payload("ContractError", e.errors)}
            except Exception:
                results[op] = {"status": "error", "result": {"placements": {}},
                               "error": err_payload("InternalError", traceback.format_exc(limit=5))}
    sts = [r["status"] for r in results.values()]
    agg = "error" if "error" in sts else ("partial" if "partial" in sts else "ok")
    return envelope(agg, results, None)


def local_test(src_path: str) -> int:
    """本地测试：适配 C# 导出数据 → 逐工序全流程计算（打印过程信息）
    → 结果 JSON 保存到 算法传入.json 同级的 weldgun_run/。"""
    try:
        print(f"[1/3] 解析测试数据：{src_path}")
        out_dir = os.path.join(os.path.dirname(os.path.abspath(src_path)), "weldgun_run")
        inputs = Adapter.convert(src_path, out_dir)
        if not inputs:
            print("没有可计算的工序（检查工序ID是否配对）")
            return 1
        # 可视化开关：由文件顶部全局常量 VIZ_ENABLED 控制（当前按诊断需求开启）。
        # 出图是逐焊点 matplotlib 渲染，大钣金（几十万面子集）下耗时
        # 远超计算本身；只看耗时/诊断时保持关闭，排查干涉时再打开
        viz_on = VIZ_ENABLED
        if not viz_on:
            print("可视化已关闭（VIZ_ENABLED=False），只算不出图")

        # 解析全部工序输入（多序全局选型需要所有序的可行性都就绪后统一裁决）
        jobs: list[tuple[str, TaskInput, str, float]] = []  # (工序, 输入, 路径, 读取耗时)
        for in_path in inputs:
            t_load = time.perf_counter()
            inp = ContractIO.load_input(in_path)
            input_load_s = time.perf_counter() - t_load
            op_name = os.path.basename(in_path)[len("input_"):-len(".json")]
            jobs.append((op_name, inp, in_path, input_load_s))

        def _viz_dir(op_name: str) -> str | None:
            return os.path.join(out_dir, f"viz_{op_name}") if viz_on else None

        def _guide_png(op_name: str) -> str | None:
            # 边缘导引俯视图：轻量栅格图（一张/工序），默认开；关法同 VIZ_ENABLED
            return (os.path.join(out_dir, f"guide_{op_name}.png")
                    if GUIDE_VIZ_ENABLED else None)

        full_jobs = [j for j in jobs if j[1].task == "full_pipeline"]
        outs: dict[str, dict] = {}
        if len(full_jobs) >= 2 and len(full_jobs) == len(jobs):
            # 多序全局选型：各序可行性 → 逐序初选 → 跨序候选同步（必跑）→
            # 全局集合覆盖（全线总枪数预算 3→4→5）→ 逐序分配摆向
            print(f"\n[2/3] 多序全局选型：{len(jobs)} 个工序"
                  f"（各序可行性 → 逐序初选 → 跨序候选同步 → 全局集合覆盖 → 摆向）")
            t0 = time.perf_counter()
            outs = Pipeline.run_multi(
                [(op, inp) for op, inp, _, _ in jobs],
                viz_dirs={op: _viz_dir(op) for op, _, _, _ in jobs},
                guide_pngs={op: _guide_png(op) for op, _, _, _ in jobs},
                memory_dir=out_dir, memory_name="batch")
            batch_s = time.perf_counter() - t0
            for op, _, _, _ in jobs:
                if op in outs:
                    outs[op]["timing"]["total_s"] = batch_s   # 批次总耗时，各序同值
        else:
            # 单序 / 含非 full_pipeline 任务：逐序独立运行（复用池软加分兼容路径）
            reuse_pool: set[str] = set()   # 多序复用池：前面工序选中的枪，后续序选型加分
            for op_name, inp, in_path, _ in jobs:
                print(f"\n[2/3] 全流程计算：{os.path.basename(in_path)}")
                t0 = time.perf_counter()
                out = Pipeline.run(inp, viz_dir=_viz_dir(op_name),
                                   guide_png=_guide_png(op_name),
                                   reuse_gun_ids=reuse_pool,
                                   memory_dir=out_dir, memory_name=op_name)
                reuse_pool.update((out.get("result") or {}).get("selected_guns") or [])
                out["timing"]["total_s"] = time.perf_counter() - t0
                outs[op_name] = out

        for op_name, inp, in_path, input_load_s in jobs:
            out = outs[op_name]
            if out.get("status") == "error":
                print(f"      [{op_name}] 计算失败："
                      f"{(out.get('error') or {}).get('message', '')[:200]}")
                continue
            t_write = time.perf_counter()
            out_path = in_path.replace("input_", "output_")
            ContractIO.save_output_atomic(out_path, ContractIO.slim(out))
            # 完整诊断（含警告/可疑格/点板距/合法掩码）另存一份，排查用
            dbg_path = in_path.replace("input_", "debug_")
            dbg = {k: v for k, v in out.items() if k != "result"}
            ContractIO.save_output_atomic(dbg_path, dbg)
            out["timing"]["input_load_s"] = input_load_s
            out["timing"]["result_write_s"] = time.perf_counter() - t_write
            print(f"      [{op_name}] 结果已写出：{out_path}"
                  f"（诊断详情见 {os.path.basename(dbg_path)}）")
            _print_summary(out)
        return 0
    except ContractError as e:
        print("\n输入数据有误：")
        for err in e.errors:
            print(f"  - {err}")
        return 1
    except Exception:
        print("\n内部错误：")
        traceback.print_exc()
        return 1


def preheat_contours(src_path: str, cache_dir: str | None = None,
                     workers: int | None = None) -> int:
    """离线预热枪库轮廓缓存（千把级枪库必备）：把「算法传入.json」里全部焊枪的
    切片轮廓提前并行算好写进磁盘缓存，正式运行（线上/本地）全部命中——命中时
    连枪 STL 都不加载（几何统计随缓存读出），初始化从「每把数秒」降到毫秒级。

    用法：python weldgun.py preheat 算法传入.json [缓存目录] [进程数]
    - 缓存目录默认与线上运行一致（系统临时目录/weldgun_cache）；要给本地测试
      预热需显式传「测试数据同级/weldgun_run/cache」——两者缓存目录不同；
    - 与正式运行同键：全部轮廓参数取自 Adapter.default_params，与
      Adapter.build_inputs 生成的契约 input 完全一致；改参数或替换 STL 后
      缓存自动失效，重跑一次预热即可；
    - 增量：已命中的枪自动跳过，枪库分批扩充时只算新增/变更的枪；
    - 同 STL+同标定的多把枪共享一个缓存键，自动去重只切一次；
    - 覆盖全枪库（比引擎自身的并行预切片更彻底：引擎只预切等价类代表枪，
      后备枪靠懒加载串行补；预热后后备枪也直接命中）。
    返回进程退出码（0=全部成功/无需计算，1=有失败）。"""
    try:
        with open(src_path, encoding="utf-8-sig") as f:   # utf-8-sig 兼容 C# 带 BOM
            raw = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"预热：读取测试数据失败（{e}）")
        return 1
    guns_raw = raw.get("所有焊枪数据") or {}
    if not guns_raw:
        print("预热：输入缺少「所有焊枪数据」")
        return 1
    try:
        guns = Adapter._parse_guns(guns_raw)
    except ContractError as e:
        print("预热：枪库数据有误：")
        for err in e.errors:
            print(f"  - {err}")
        return 1
    if cache_dir is None:
        cache_dir = os.path.join(tempfile.gettempdir(), "weldgun_cache")
    prm = Adapter.default_params(cache_dir)
    if workers is not None:
        prm["workers"] = max(1, int(workers))
    p = Params(**prm)
    step_c, cdir = p.slice_step_mm, p.cache_dir
    tol_c, budget_c = p.contour_tol_mm, p.contour_segs_budget
    clr_c, tail_c, box_c = p.clearance_mm, p.tail_margin_mm, p.noncritical_boxes
    er, ez = p.tip_exempt_mm, p.tip_exempt_z_mm

    # 冷枪清单：缓存键缺失的才切片；同键（同 STL+同标定）去重
    args_all: list[tuple] = []
    seen: set[str] = set()
    n_cached = 0
    for g in guns:
        split = _critical_region(g["kind"], g["throat_depth"], g["throat_width"],
                                 g["short_arm"])
        k = _contour_cache_key(g["stl_path"], _calib_matrix(g["calibration"]),
                               step_c, cdir, split, er, ez, tol_c, budget_c,
                               clr_c, tail_c, box_c)
        if k is not None and os.path.isfile(k):
            n_cached += 1
            continue
        if k is not None:
            if k in seen:
                continue
            seen.add(k)
        args_all.append((g["stl_path"], g["calibration"], step_c, cdir, split,
                         er, ez, tol_c, budget_c, clr_c, tail_c, box_c))

    print(f"预热：枪库 {len(guns)} 把，已命中缓存 {n_cached} 把，"
          f"待切片 {len(args_all)} 把 → {os.path.abspath(cdir)}")
    if not args_all:
        print("预热：无需计算（全部命中缓存）")
        return 0
    t0 = time.perf_counter()
    # 离线预热不沿用引擎的 4 进程上限（那是线上省内存的保守值）：worker 内
    # 每把枪的网格用完即释放，内存峰值 ≈ 单枪，可以放心吃满 CPU
    w = max(1, min(p.workers, len(args_all), (os.cpu_count() or 4)))
    print(f"预热：{w} 个进程并行切片……")
    fails: list[tuple[str, str]] = []
    zero: list[str] = []
    done = 0

    def _collect(results) -> None:
        nonlocal done
        for stl, nseg, err in results:
            done += 1
            if err is not None:
                fails.append((stl, err))
            elif nseg[0] == 0:
                zero.append(stl)
            if done % 25 == 0 or done == len(args_all):
                el = time.perf_counter() - t0
                eta = el / done * (len(args_all) - done)
                print(f"  进度 {done}/{len(args_all)}"
                      f"（已用 {el / 60:.1f} 分钟，约剩 {eta / 60:.1f} 分钟）")

    if w > 1 and len(args_all) > 1:
        ctx = mp.get_context("spawn")
        with ctx.Pool(w) as pool:
            _collect(pool.imap_unordered(_preheat_worker, args_all))
    else:
        _collect(map(_preheat_worker, args_all))

    el = time.perf_counter() - t0
    print(f"预热完成：成功 {len(args_all) - len(fails)}/{len(args_all)}，"
          f"耗时 {el / 60:.1f} 分钟，缓存目录 {os.path.abspath(cdir)}")
    if zero:
        print(f"⚠ {len(zero)} 把枪轮廓为空（切片失败或全被电极豁免区吞掉，"
              f"这些枪正式运行会全方向假合法）:")
        for s in zero[:10]:
            print(f"    {s}")
    if fails:
        print(f"⚠ {len(fails)} 把枪切片失败（正式运行时这些枪仍会串行重切/报错）:")
        for s, err in fails[:5]:
            print(f"    {s}\n{err}")
        return 1
    return 0


def _print_summary(out: dict) -> None:
    """本地测试的过程信息打印。"""
    t = out.get("timing", {})
    d = out.get("diagnostics", {})
    r = out.get("result", {})
    print(f"      状态: {out.get('status')}  总耗时: {t.get('total_s', 0):.1f}s "
          f"(初始化 {t.get('init_s', 0):.1f} + 可行性 {t.get('feasibility_s', 0):.1f}"
          f"{'（缓存）' if t.get('feasibility_cache_hit') else ''} "
          f"+ 选型 {t.get('selection_s', 0):.2f} + 摆向 {t.get('placement_s', 0):.2f}"
          f" + 可视化 {t.get('viz_s', 0):.1f})")
    # 初始化/子集细分计时只保留在 debug JSON，控制台聚焦首轮可行性。
    # 打印所有补充计时，避免「总耗时 - 已显示分项」出现无法定位的大差值
    _timing_labels = {
        "input_load_s": "契约输入读取",
        "feasibility_initial_s": "首轮可行性",
        "feasibility_deepen_s": "选型失败加深",
        "cache_save_s": "可行性缓存写入",
        "diagnostics_s": "诊断/直立复检",
        "gun_contour_dump_s": "枪轮廓导出",
        "guide_viz_s": "边缘导引图",
        "result_write_s": "结果写出",
        "cross_sync_s": "跨序候选同步（批次级）",
        "global_selection_s": "全局选型（批次级）",
        "replacement_candidates_s": "按原枪分组候选补检",
    }
    _shown = {"total_s", "init_s", "feasibility_s", "selection_s",
              "placement_s", "viz_s", "feasibility_cache_hit",
              # 已归档到 debug JSON 的初始化诊断，不再打进计时补充。
              "init_part_index_s", "init_gun_preslice_s", "init_gun_load_s",
              "init_subset_s", "init_guide_build_s", "init_self_check_s",
              "init_subset_extract_s", "init_point_distance_s",
              "init_subset_context_s"}
    _extra = [(k, float(v)) for k, v in t.items()
              if k not in _shown and isinstance(v, (int, float))
              and not isinstance(v, bool)]
    if _extra:
        print("      计时补充: " + "  ".join(
            f"{_timing_labels.get(k, k)}={v:.2f}s" for k, v in _extra))
    ms = d.get("memory_summary") or {}
    if ms:
        peak = ms.get("process_peak_rss_mb")
        stage_peak = ms.get("max_rss_stage_mb")
        print(f"      内存: 主进程峰值 {peak if peak is not None else '不可用'} MB  "
              f"采样最高阶段 {ms.get('max_rss_stage') or '未标记'}"
              f"（{stage_peak if stage_peak is not None else '不可用'} MB）  "
              f"worker {ms.get('worker_count', 0)} 个")
        paths = d.get("memory_report") or {}
        if paths.get("html"):
            print(f"      内存报告: {paths['html']}（JSON: {paths['json']}）")
    print(f"      规模: {d.get('n_points')} 焊点 × {d.get('n_guns')} 枪  "
          f"合法率: {d.get('legal_ratio', 0):.1%}  "
          f"子集簇: {d.get('n_subset_clusters')}")
    n_points = int(d.get("n_points") or 0)
    cells_new = int(d.get("funnel_cells_checked") or 0)
    cells_total = int(d.get("funnel_cells_total") or cells_new)
    avg_cells = cells_total / n_points if n_points else 0.0
    print(f"      枪库检测: {d.get('gun_classes')} 等价类  "
          f"已检格 {cells_total}  平均每点 {avg_cells:.1f} 格  "
          f"本次新增 {cells_new} 格")
    cd = d.get("candidate_deepen") or {}
    if cd.get("rounds"):
        print(f"      候选定向补检: {cd['rounds']} 轮  "
              f"新增 {cd['cells_checked']} 格  "
              f"候选 {cd['gun_rounds']} 枪次")
    rc = d.get("replacement_candidates") or {}
    if rc:
        print(f"      原枪替换候选: {rc.get('groups', 0)} 组  "
              f"直接可用 {rc.get('direct_candidate_count', 0)} 把  "
              f"新增 {rc.get('new_cells_checked', 0)} 格")
    dr = d.get("directions")
    if dr:
        print(f"      方向: {dr['coarse']} 粗 + {dr['fine']} 细"
              f"（{dr['refined_cells']} 格已加密到全方向）")
    cs = d.get("coarse_screen")
    if cs and cs.get("directions_tested"):
        pct = 100.0 * cs["killed_by_coarse"] / cs["directions_tested"]
        print(f"      初筛: 剔除 {cs['killed_by_coarse']}/{cs['directions_tested']} 方向"
              f"（{pct:.1f}%），二轮精细 {cs['fine_rechecked']} 方向"
              f"（确认干涉 {cs['fine_confirmed_hit']}）；射线 "
              f"初筛{cs['coarse_rays']} + 精细{cs['fine_rays']}"
              f" vs 纯精细 {cs['pure_fine_rays_would_be']}"
              f"（省 {cs['rays_saved_pct']}%）"
              + (f"；⚠ {cs['cells_without_coarse']} 格无中心线退回纯精细"
                 if cs["cells_without_coarse"] else ""))
        if cs.get("fine_block_calls"):
            print(f"      精细分块: 每块 {cs['fine_chunk_size']} 段  "
                  f"调用 {cs['fine_block_calls']} 次  "
                  f"提前淘汰 {cs['fine_early_exit_directions']} 方向  "
                  f"精细射线再省 {cs['fine_early_exit_saved_pct']}%  "
                  f"动态重排 {cs['fine_reorders']} 次  "
                  f"首命中块 {cs['fine_first_hit_block']}")
    fd = d.get("fine_dual_run") or {}
    if fd.get("cells_compared"):
        print(f"      精细双跑: {fd['cells_compared']} 格 / "
              f"{fd['directions_compared']} 方向，掩码一致")
    gc = d.get("gun_contour_segs") or {}
    if any(gc.values()):
        print(f"      轮廓线段: " + ", ".join(f"{k}={v}" for k, v in list(gc.items())[:6])
              + (" …" if len(gc) > 6 else ""))
    gt = d.get("gun_time_s") or {}
    if gt:
        slow = sorted(gt.items(), key=lambda kv: kv[1], reverse=True)[:3]
        print(f"      耗时 Top3 枪: " + ", ".join(f"{k}={v}s" for k, v in slow))
    if d.get("warnings"):
        for w in d["warnings"]:
            print(f"      ⚠ {w}")
    if d.get("suspect_cells"):
        print(f"      ⚠ 静默放行的检测格（这些格子的“合法”不可信）: "
              f"{d['suspect_cells'][:8]}"
              + (" …" if len(d["suspect_cells"]) > 8 else ""))
    if d.get("all_legal_cells"):
        print(f"      ⚠ 全方向合法的格子，疑似漏检，请逐一复核: "
              f"{d['all_legal_cells'][:10]}"
              + (" …" if len(d["all_legal_cells"]) > 10 else ""))
    ppd = d.get("point_part_dist") or {}
    if ppd:
        worst = max(ppd.items(), key=lambda kv: kv[1])
        print(f"      焊点-钣金距离: 最大 {worst[1]}mm（焊点 {worst[0]}）"
              f"（正常应只有几 mm；几十 mm 以上说明坐标系/配对有问题）")
    if d.get("points_without_any_gun"):
        print(f"      ⚠ 无任何枪可覆盖的焊点: {d['points_without_any_gun']}")
    if d.get("points_without_upright_gun"):
        print(f"      ⚠ 头朝上方向全部干涉、不允许放倒而判未覆盖的焊点: "
              f"{d['points_without_upright_gun']}")
    if d.get("normal_winding_inconsistent"):
        print(f"      ⚠ 钣金绕序与焊点侧矛盾的焊点: "
              f"{d['normal_winding_inconsistent']}（法向可能反了）")
    if d.get("normal_far_from_plate"):
        print(f"      ⚠ 离钣金表面>5mm 的焊点: "
              f"{list(d['normal_far_from_plate'])}（检查焊点坐标/工序配对）")
    up = d.get("orientation_up") or {}
    if up:
        vals = list(up.values())
        print(f"      背部朝上度: min={min(vals):.2f} 均值={sum(vals)/len(vals):.2f} "
              f"(1=枪体后部正朝天, 0=横放, <0=倒置)")
    if r.get("selected_guns"):
        print(f"      选型: {r['selected_guns']}（另有 {r.get('n_alternative_solutions', 0)} 个替代方案）")
    if r.get("uncovered_points"):
        print(f"      ⚠ 未覆盖焊点: {r['uncovered_points']}（需人工指定特殊枪）")
    if r.get("groups"):
        print(f"      分组: {len(set(r['groups'].values()))} 组")


if __name__ == "__main__":
    # ===== IDE 直接运行（F5）入口：改这个常量即可 =====
    TEST_DATA = r"算法传入.json"    # C# 导出的测试数据路径（相对本文件运行目录）
    # ==================================================
    # 离线预热（千把级枪库先把轮廓缓存算好）：
    #   python weldgun.py preheat 算法传入.json [缓存目录] [进程数]
    if len(sys.argv) > 1 and sys.argv[1] == "preheat":
        sys.exit(preheat_contours(
            sys.argv[2] if len(sys.argv) > 2 else TEST_DATA,
            sys.argv[3] if len(sys.argv) > 3 else None,
            int(sys.argv[4]) if len(sys.argv) > 4 else None))
    sys.exit(run(TEST_DATA))        # 无参数：本地测试全流程
