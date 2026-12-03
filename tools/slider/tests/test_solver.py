"""``slider.solver`` 的离线测试：全部用 numpy 合成图像，不依赖网络与真实验证码。

覆盖：
  - ``find_gap``：竖直亮边定位、全灰返回 -1、范围约束、模板匹配；
  - ``build_track``：点数、首尾对齐、时间单调、同 seed 复现、异 seed 差异、
    过冲存在、纵向抖动幅度；
  - ``solve``：canny / template 两条路径的返回结构。
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

# 允许直接 `python -m pytest tools/slider/tests`（不设 PYTHONPATH 也能跑）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from slider.solver import TrackPoint, build_track, find_gap, solve  # noqa: E402


# ---------------------------------------------------------------------------
# 合成图像工具
# ---------------------------------------------------------------------------

def _png_bytes(img: "np.ndarray") -> bytes:
    """把单通道灰度图编码成 PNG 字节，供 find_gap 解码。"""
    ok, buf = cv2.imencode(".png", img)
    assert ok, "PNG 编码失败"
    return buf.tobytes()


def _gray_with_vertical_edge(width: int = 120, height: int = 60, edge_x: int = 80) -> "np.ndarray":
    """合成「灰色背景 + 一条竖直亮边」的图，亮边位于 ``edge_x`` 列。"""
    img = np.full((height, width), 128, dtype=np.uint8)
    img[:, edge_x] = 255  # 竖直亮边，Canny 会在该列产生密集边缘
    return img


def _all_gray(width: int = 120, height: int = 60) -> "np.ndarray":
    """全灰图：没有任何边缘，find_gap 应返回 -1。"""
    return np.full((height, width), 128, dtype=np.uint8)


# ---------------------------------------------------------------------------
# find_gap：Canny 竖直边缘定位
# ---------------------------------------------------------------------------

def test_find_gap_locates_vertical_bright_edge():
    """灰色背景 + 竖直亮边，find_gap 应返回亮边所在列。"""
    edge_x = 80
    bg = _png_bytes(_gray_with_vertical_edge(edge_x=edge_x))
    got = find_gap(bg)
    # Canny 找的是「亮度跃变」，1px 的偏差是边缘检测的固有歧义；
    # 真实滑块本身有 ±2px 容差，所以这里按容差断言而不是要求像素级相等。
    assert abs(got - edge_x) <= 2, f"期望 {edge_x}±2，实际 {got}"


def test_find_gap_all_gray_returns_minus_one():
    """全灰图没有明显缺口，必须返回 -1，而不是瞎给一个坐标。"""
    bg = _png_bytes(_all_gray())
    assert find_gap(bg) == -1


def test_find_gap_respects_min_max_range():
    """在 [min_x, max_x] 范围外有亮边时，应返回 -1，不越界匹配。"""
    bg = _png_bytes(_gray_with_vertical_edge(edge_x=10))
    # 亮边在 x=10，但搜索范围限制在 [50, 100]，范围内没有边缘 → -1
    assert find_gap(bg, min_x=50, max_x=100) == -1


def test_find_gap_range_includes_edge():
    """搜索范围包含亮边时，应正常定位到。"""
    bg = _png_bytes(_gray_with_vertical_edge(edge_x=80))
    assert abs(find_gap(bg, min_x=60, max_x=100) - 80) <= 2


def test_find_gap_template_matching():
    """有拼块图时走模板匹配，拼块放在已知位置应被找到。"""
    bg = np.full((60, 120), 128, dtype=np.uint8)
    # 在背景 x=50 处放一块与拼块相同的亮斑结构
    piece = np.zeros((20, 20), dtype=np.uint8)
    piece[5:15, 3:17] = 200
    bg[10:30, 50:70] = piece
    res = find_gap(_png_bytes(bg), _png_bytes(piece))
    assert res == 50


def test_find_gap_template_no_match_returns_minus_one():
    """拼块在背景里找不到对应结构时，模板匹配应返回 -1。"""
    bg = _png_bytes(_all_gray())
    piece = np.zeros((20, 20), dtype=np.uint8)
    piece[5:15, 3:17] = 200  # 背景全灰，拼块结构无处匹配
    assert find_gap(bg, _png_bytes(piece)) == -1


# ---------------------------------------------------------------------------
# build_track：轨迹结构
# ---------------------------------------------------------------------------

def test_build_track_has_enough_points():
    """轨迹点数应 > 10（默认时长 800ms，采样约每 16ms 一点）。"""
    track = build_track(200.0, seed=1)
    assert len(track) > 10


def test_build_track_first_point_near_zero():
    """首点必须从 0 起步，保证浏览器事件层从起点开始累加。"""
    track = build_track(200.0, seed=1)
    assert abs(track[0].x) < 1e-6


def test_build_track_last_point_near_distance():
    """末点必须精确落在目标距离上，避免累积误差导致对不准缺口。"""
    distance = 200.0
    track = build_track(distance, seed=1)
    assert abs(track[-1].x - distance) < 1e-6


def test_build_track_time_monotonic():
    """时间必须严格单调递增，轨迹才是按时间推进的。"""
    track = build_track(200.0, seed=1)
    ts = [p.t for p in track]
    assert all(b > a for a, b in zip(ts, ts[1:]))


def test_build_track_same_seed_reproducible():
    """同 seed 结果必须完全一致，保证测试可复现。"""
    a = build_track(200.0, seed=42)
    b = build_track(200.0, seed=42)
    assert a == b


def test_build_track_different_seed_differs():
    """不同 seed 结果应不同（抖动与停顿窗口随 seed 变化）。"""
    a = build_track(200.0, seed=1)
    b = build_track(200.0, seed=2)
    assert a != b


def test_build_track_overshoot_exists():
    """轨迹必须存在过冲：最大 x 应大于目标距离（末端再回拉）。"""
    distance = 200.0
    track = build_track(distance, overshoot=0.06, seed=3)
    max_x = max(p.x for p in track)
    assert max_x > distance


def test_build_track_vertical_jitter_bounded():
    """纵向抖动幅度应 ≤ 2px（实现为 ±1px，留足余量）。"""
    track = build_track(200.0, seed=7)
    for p in track:
        assert abs(p.y) <= 2.0


# ---------------------------------------------------------------------------
# solve：整体返回结构
# ---------------------------------------------------------------------------

def test_solve_canny_returns_expected_structure():
    """无拼块时走 canny，返回结构含 distance / track / method。"""
    bg = _png_bytes(_gray_with_vertical_edge(edge_x=80))
    res = solve(bg, seed=1)
    assert res["method"] == "canny"
    assert abs(res["distance"] - 80) <= 2
    assert isinstance(res["track"], list) and len(res["track"]) > 10
    assert all(isinstance(p, TrackPoint) for p in res["track"])


def test_solve_no_gap_returns_minus_one():
    """找不到缺口时，distance 为 -1、track 为空，调用方据此判失败。"""
    bg = _png_bytes(_all_gray())
    res = solve(bg)
    assert res["distance"] == -1
    assert res["track"] == []
