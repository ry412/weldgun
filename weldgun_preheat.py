"""枪库轮廓离线预处理（独立脚本）。

用途：千把级枪库在本地提前把每把焊枪沿外向法向膨胀安全间隙；在原始拓扑
切片后按对应顶点法向偏移轮廓，存成「一把枪一个 npz」，随枪库分发/拷贝到线上；运行时由契约 GunSpec.npz_path 直接读取，
跳过 STL 加载与切片（加载前校验 npz 内嵌参数签名，不符自动回退实时切片）。

用法：
    python weldgun_preheat.py 算法传入.json [输出目录] [进程数]

- 输入 json 只需含「所有焊枪数据」（STL路径/焊枪类型/喉深/喉宽/静臂高度），
  钣金/焊点数据不需要；
- 输出 <输出目录>/<枪id>.npz，默认 ./gun_npz——与 weldgun.py 过渡期固定目录
  GUN_NPZ_DIR 一致，本地跑完本脚本，本地测试自动生效；
- 轮廓图片导出到 <输出目录>_viz/（三视图 PNG + 可与 STL 叠加的 OBJ 线框，
  标题含段数），并附 段数统计.txt（全枪段数降序表），供评估轮廓优化空间；
- 本次切片参数固定为 clearance=10、电极豁免=(20,12)，其余参数取自
  weldgun.Adapter.default_params + Params；启动时校验主程序默认签名，不一致直接
  停止，避免生成正式运行无法加载的 NPZ。改过轮廓参数后重跑本脚本即可，
  签名匹配的旧文件自动跳过（增量），不匹配的重切；
- 进程数默认 min(8, CPU-2)；worker 每把枪网格用完即释放，内存峰值 ≈ 单枪。
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import sys
import time
import traceback

import numpy as np

import weldgun as wg


# 本次预热参数：必须与正式运行使用的 weldgun.py 默认参数一致。
# tol=0.1 是轮廓合并容差，与安全间隙无关，保持主程序默认值。
CLEARANCE_MM = 10.0
TIP_EXEMPT_MM = 20.0
TIP_EXEMPT_Z_MM = 12.0


def _params_meta(p) -> str:
    """从同一组参数生成切片签名，供预热与主程序默认值交叉校验。"""
    return wg._contour_params_meta(
        p.slice_step_mm, p.tip_exempt_mm, p.tip_exempt_z_mm,
        p.contour_tol_mm, p.contour_segs_budget, p.clearance_mm,
        p.tail_margin_mm, p.noncritical_boxes)


def _worker(task: tuple):
    """单枪切片包装：失败不拖垮整批，错误带回主进程汇总。
    返回 (枪id, (精细段数, 初筛段数), 错误|None, 耗时秒)。"""
    gid, args = task
    t0 = time.perf_counter()
    try:
        return gid, wg._slice_gun_save(*args), None, time.perf_counter() - t0
    except Exception:
        return gid, (-1, -1), traceback.format_exc(limit=3), \
            time.perf_counter() - t0


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else "算法传入.json"
    out_dir = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else "./gun_npz")
    workers = int(sys.argv[3]) if len(sys.argv) > 3 else None
    viz_dir = out_dir.rstrip("/\\") + "_viz"       # 轮廓图片/统计报告目录
    try:
        with open(src, encoding="utf-8-sig") as f:       # utf-8-sig 兼容 C# 带 BOM
            raw = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"读取测试数据失败（{e}）")
        return 1
    guns_raw = raw.get("所有焊枪数据") or {}
    if not guns_raw:
        print("输入缺少「所有焊枪数据」")
        return 1
    try:
        guns = wg.Adapter._parse_guns(guns_raw)
    except wg.ContractError as e:
        print("枪库数据有误：")
        for err in e.errors:
            print(f"  - {err}")
        return 1

    # 当前预热参数显式固定，避免主程序只改 clearance 时仍沿用旧电极豁免值。
    prm = wg.Adapter.default_params("./cache")
    prm.update({"clearance_mm": CLEARANCE_MM,
                "tip_exempt_mm": TIP_EXEMPT_MM,
                "tip_exempt_z_mm": TIP_EXEMPT_Z_MM})
    p = wg.Params(**prm)
    step, er, ez = p.slice_step_mm, p.tip_exempt_mm, p.tip_exempt_z_mm
    tol, budget = p.contour_tol_mm, p.contour_segs_budget
    clr, tail, box = p.clearance_mm, p.tail_margin_mm, p.noncritical_boxes
    meta = _params_meta(p)

    # 正式运行若仍使用旧默认参数，会拒绝本次 NPZ 并回退实时切片；提前终止。
    runtime_meta = _params_meta(wg.Params(**wg.Adapter.default_params("./cache")))
    if runtime_meta != meta:
        print("主程序默认切片参数与本次预热参数不一致，已停止，尚未生成 NPZ。")
        print(f"预热签名: {meta}")
        print(f"运行签名: {runtime_meta}")
        print("请使用与本脚本配套的 weldgun.py，或同步两处切片参数后重试。")
        return 1
    print(f"参数签名: {meta}")

    os.makedirs(out_dir, exist_ok=True)
    tasks: list[tuple] = []
    stats: dict[str, tuple[int, int, float | None]] = {}  # gid -> (精细段数, 初筛段数, 耗时|None=跳过)
    for g in guns:
        out_path = os.path.join(out_dir, f"{g['id']}.npz")
        if os.path.isfile(out_path):
            try:
                with np.load(out_path) as d:
                    if "meta" in d and str(d["meta"]) == meta:
                        stats[g["id"]] = (int(len(d["l"])),
                                          int(len(d["cl"])) if "cl" in d else 0,
                                          None)           # 已是最新
                        continue
            except Exception:
                pass                                  # 损坏文件：重切
        split = wg._critical_region(g["kind"], g["throat_depth"],
                                    g["throat_width"], g["short_arm"])
        tasks.append((g["id"], (g["stl_path"], g["calibration"], step, split,
                                er, ez, tol, budget, clr, tail, box, out_path)))
    n_skip = len(stats)
    print(f"枪库 {len(guns)} 把：已是最新 {n_skip} 把，"
          f"待处理 {len(tasks)} 把 → {out_dir}")

    fails: list[tuple[str, str]] = []
    zero: list[str] = []
    if tasks:
        w = max(1, min(workers or p.workers, len(tasks), (os.cpu_count() or 4)))
        print(f"{w} 个进程并行切片……")
        t0 = time.perf_counter()
        done = 0

        def _collect(results) -> None:
            nonlocal done
            for gid, nseg, err, el in results:
                done += 1
                if err is not None:
                    fails.append((gid, err))
                    print(f"  [{done}/{len(tasks)}] {gid}: ✗ 切片失败")
                else:
                    nf, nc = nseg
                    stats[gid] = (nf, nc, el)
                    if nf == 0:
                        zero.append(gid)
                    print(f"  [{done}/{len(tasks)}] {gid}: "
                          f"精细 {nf} 段 / 初筛 {nc} 段（{el:.1f}s）")

        if w > 1 and len(tasks) > 1:
            ctx = mp.get_context("spawn")
            with ctx.Pool(w) as pool:
                _collect(pool.imap_unordered(_worker, tasks))
        else:
            _collect(map(_worker, tasks))
        print(f"切片完成：{len(tasks) - len(fails)}/{len(tasks)} 成功，"
              f"耗时 {(time.perf_counter() - t0) / 60:.1f} 分钟")

    # ---- 轮廓图片导出（另一个文件夹）：三视图 PNG + OBJ 线框，标题含段数 ----
    geoms = []
    for g in guns:
        npz = os.path.join(out_dir, f"{g['id']}.npz")
        if not os.path.isfile(npz):
            continue
        gg = wg.GunGeometry(wg.GunSpec(**g))
        if gg._load_contour_npz(npz, meta):
            geoms.append(gg)
    if geoms:
        wg._dump_gun_contours(geoms, viz_dir)

    # ---- 段数统计：控制台摘要 + 报告文件（全量降序表）----
    counts = [nf for nf, _, _ in stats.values() if nf >= 0]
    if counts:
        cs = sorted(counts)
        cc = [nc for _, nc, _ in stats.values()]
        over = {gid: nf for gid, (nf, _, _) in stats.items() if nf > budget}
        print(f"精细段数: min={cs[0]} 中位={cs[len(cs) // 2]} "
              f"均值={sum(counts) / len(counts):.0f} max={cs[-1]} | "
              f"初筛段数: 均值={sum(cc) / max(len(cc), 1):.0f} "
              f"max={max(cc) if cc else 0}")
        top = sorted(stats.items(), key=lambda kv: -kv[1][0])[:5]
        print("精细段数 Top5: " + ", ".join(f"{gid}={n}" for gid, (n, _, _) in top))
        if over:
            print(f"⚠ {len(over)} 把枪超过段数预算 {budget}（触发了经线稀疏化；"
                  f"穿透与安全间隙统一依赖膨胀焊枪经线和原始钣金求交，过稀会扩大盲区，"
                  f"建议检查这些枪的图片确认轮廓质量）: "
                  f"{sorted(over.items(), key=lambda kv: -kv[1])[:5]}")
        os.makedirs(viz_dir, exist_ok=True)
        rep = os.path.join(viz_dir, "段数统计.txt")
        with open(rep, "w", encoding="utf-8") as f:
            f.write(f"枪库轮廓段数统计\n参数签名: {meta}\n"
                    f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                    f"总计 {len(counts)} 把，精细段数 min={cs[0]} "
                    f"中位={cs[len(cs) // 2]} "
                    f"均值={sum(counts) / len(counts):.0f} max={cs[-1]}"
                    f"，超预算({budget}) {len(over)} 把\n\n"
                    f"{'枪id':<24}{'精细段数':>10}{'初筛段数':>10}"
                    f"{'切片耗时s':>12}  备注\n")
            for gid, (nf, nc, el) in sorted(stats.items(),
                                            key=lambda kv: -kv[1][0]):
                note = ("超预算（经线已稀疏化）" if nf > budget else
                        "轮廓为空！" if nf == 0 else "")
                f.write(f"{gid:<24}{nf:>10}{nc:>10}"
                        f"{('跳过' if el is None else f'{el:.1f}'):>12}"
                        f"  {note}\n")
        print(f"统计报告已写出：{rep}")
    if zero:
        print(f"⚠ {len(zero)} 把枪轮廓为空（切片失败或全被电极豁免区吞掉，"
              f"这些枪正式运行会全方向假合法）: {zero[:10]}")
    if fails:
        print(f"⚠ {len(fails)} 把枪切片失败:")
        for gid, err in fails[:5]:
            print(f"    {gid}\n{err}")
        return 1
    print(f"图片目录：{viz_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
