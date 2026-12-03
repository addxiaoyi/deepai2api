"""滑块验证求解器：OpenCV 双通 Canny 缺口定位 + 三次贝塞尔拟人轨迹。

移植自 RegisterHub 的离线滑块方案，聚焦三件事：

1. **缺口定位**（``find_gap``）
   没有拼块图时，用「双通 Canny」抓背景里的竖直边缘，再做列投影，
   找到边缘最集中的那一列——它就是缺口左边缘；有拼块图时，改用
   模板匹配（同样在 Canny 边缘图上做，避免纯色拼块导致的退化）。
   找不到明确缺口时返回 ``-1``，绝不瞎给坐标。

2. **轨迹生成**（``build_track``）
   三次贝塞尔式的「先快后慢」缓动，末端过冲再回拉，纵向加 ±1px 抖动，
   中途带 1~2 次微停顿。总时长与距离无关——人手拖动的节奏由时长决定，
   距离长只是每步跨得大，不会变成「固定速度匀速拖」。

3. **串起来**（``solve``）
   先定位缺口得到距离，再生成轨迹，返回可直接喂给浏览器事件层的结果。

依赖：``numpy`` + ``opencv-python``。二者缺失时在 import 阶段就抛带安装
提示的异常，不做静默降级——滑块求解给错坐标比直接报错更难排查。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Optional

try:
    import numpy as np
    import cv2
except ImportError as exc:  # pragma: no cover - 依赖缺失时的显式报错
    raise ImportError(
        "滑块求解器需要 numpy 与 opencv-python，请先安装：pip install numpy opencv-python"
    ) from exc


@dataclass
class TrackPoint:
    """轨迹上的单个采样点。

    ``x`` / ``y`` 是相对滑块起点的绝对位移（像素），``t`` 是相对时间（毫秒）。
    之所以用「绝对位移」而不是「每步增量」：调用方（浏览器事件层）直接拿
    ``x`` 当鼠标坐标累加即可，不必再自己做前缀和，也避免增量符号搞反。
    """

    x: float
    y: float
    t: float


# ---------------------------------------------------------------------------
# 图像解码与边缘检测
# ---------------------------------------------------------------------------

def _decode_gray(data: bytes) -> "np.ndarray":
    """把 PNG/JPEG 字节解码成单通道灰度图。

    统一转灰度：缺口定位只看明暗对比，颜色通道反而引入无关信息，
    且模板匹配在灰度上做 CCOEFF_NORMED 更稳定。
    """
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError("无法解码图像字节，请确认传入的是有效的 PNG/JPEG 数据")
    return img


def _dual_pass_canny(gray: "np.ndarray") -> "np.ndarray":
    """双通 Canny：先低阈值粗抓、再高阈值精筛，合并得到干净的边缘图。

    为什么分两通：单次 Canny 的阈值是「一刀切」，低了会带进大量纹理噪声，
    高了又会漏掉对比度偏弱的缺口边缘。先用低阈值把候选边缘全抓出来，
    再用高阈值只保留强边缘，最后按位或合并——强边缘保真、弱边缘补全，
    对滑块这种「缺口边缘对比度不固定」的场景更稳。
    """
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    # 第一通：低阈值，抓全所有可能的竖直边缘
    low = cv2.Canny(blur, 40, 120)
    # 第二通：高阈值，只保留强边缘，剔除纹理噪声
    high = cv2.Canny(blur, 100, 200)
    return cv2.bitwise_or(low, high)


# ---------------------------------------------------------------------------
# 缺口定位
# ---------------------------------------------------------------------------

def _find_gap_canny(gray: "np.ndarray", min_x: int, max_x: int) -> int:
    """无拼块图时：双通 Canny + 列投影，找竖直边缘最集中的列。

    返回缺口左边缘的 x 像素；找不到明确竖直边缘时返回 -1。
    """
    h, w = gray.shape
    edges = _dual_pass_canny(gray)

    # 列投影：统计每一列上有多少个边缘像素。
    # 缺口是一条竖直边，其所在列的边缘像素数会远高于普通纹理列。
    col_counts = np.count_nonzero(edges, axis=0)

    # 只在 [min_x, max_x] 范围内搜索；max_x<=0 表示不设上限。
    x_start = max(0, min_x)
    x_end = w if max_x <= 0 else min(w, max_x)
    if x_end <= x_start:
        return -1

    region = col_counts[x_start:x_end]
    max_count = int(region.max()) if region.size else 0
    best_col = int(np.argmax(region)) + x_start

    # 阈值：一列至少要有约 10% 的像素是边缘，才算「明确的竖直边」。
    # 全灰图没有任何边缘，max_count≈0，自然落到 -1。
    threshold = max(5, int(0.10 * h))
    if max_count < threshold:
        return -1

    return best_col


def _find_gap_template(
    gray_bg: "np.ndarray", gray_piece: "np.ndarray", min_x: int, max_x: int
) -> int:
    """有拼块图时：在双通 Canny 边缘图上做模板匹配，找拼块在背景中的位置。

    为什么在边缘图上匹配而不是直接匹配灰度：真实拼块常带纯色区域，
    直接做 TM_CCOEFF_NORMED 会因方差为零而退化（除零），返回的坐标无意义；
    边缘图只保留结构，拼块和缺口的轮廓都能稳定匹配。

    返回匹配位置的左边缘 x；匹配分数过低（找不到）时返回 -1。
    """
    bg_edges = _dual_pass_canny(gray_bg)
    pc_edges = _dual_pass_canny(gray_piece)

    h, w = bg_edges.shape
    ph, pw = pc_edges.shape
    if ph > h or pw > w:
        return -1  # 拼块比背景还大，无法匹配

    try:
        res = cv2.matchTemplate(bg_edges, pc_edges, cv2.TM_CCOEFF_NORMED)
    except cv2.error:
        return -1

    # 把 [min_x, max_x] 之外的位置屏蔽掉，避免匹配到范围外的干扰边缘。
    if max_x > 0:
        res[:, :max(0, min_x)] = -1.0
        res[:, max_x:] = -1.0

    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    # 匹配分数过低说明拼块在背景里找不到对应缺口，返回 -1 让调用方处理。
    if max_val < 0.3:
        return -1

    return int(max_loc[0])


def find_gap(
    background: bytes, piece: Optional[bytes] = None, *, min_x: int = 0, max_x: int = 0
) -> int:
    """返回缺口左边缘的 x 像素。

    ``background`` / ``piece`` 是 PNG/JPEG 字节。没有 ``piece`` 时用双通
    Canny 找竖直边缘；有 ``piece`` 时用模板匹配。找不到明确缺口时返回 -1。
    """
    gray_bg = _decode_gray(background)
    if piece is not None:
        gray_piece = _decode_gray(piece)
        return _find_gap_template(gray_bg, gray_piece, min_x, max_x)
    return _find_gap_canny(gray_bg, min_x, max_x)


# ---------------------------------------------------------------------------
# 轨迹生成
# ---------------------------------------------------------------------------

def _ease_out(u: float, k: float) -> float:
    """先快后慢的缓动函数：``1 - (1-u)^k``，k>1 时起步快、收尾慢。

    为什么用 ease-out 而不是匀速：人手拖滑块是「起步猛、快到目标时收力」，
    匀速轨迹在行为分析眼里是机器特征，ease-out 更接近真人手部惯性。
    """
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    return 1.0 - (1.0 - u) ** k


def build_track(
    distance: float,
    *,
    duration_ms: float = 800.0,
    overshoot: float = 0.06,
    seed: Optional[int] = None,
) -> list[TrackPoint]:
    """生成拟人轨迹：先快后慢 + 轻微过冲回拉 + 纵向抖动 ±1px。

    关键约束：
      - **总时长与距离无关**：``duration_ms`` 固定，距离长只是每步跨得大，
        不会变成固定速度匀速拖（人手拖动的节奏由时长决定，而非距离）。
      - 中途 1~2 次微停顿，模拟人手顿挫。
      - 末端 overshoot 后回拉到精确距离。
      - 所有随机都走可注入的 ``seed``，便于测试复现。
    """
    rng = random.Random(seed)
    distance = float(distance)

    # 距离为 0 时没有可拖动的行程，返回单点占位，避免空列表让调用方越界。
    if distance <= 0.0:
        return [TrackPoint(0.0, 0.0, 0.0)]

    total_t = float(duration_ms)

    # 采样点数只由时长决定（约每 16ms 一个点），与距离无关——这是
    # 「总时长和距离无关」的直接体现。
    n = max(20, int(round(total_t / 16.0)))
    n = min(n, 120)

    # 过冲峰值出现在行程后段（约 78%~86% 的时间点），之后回拉到精确距离。
    u_peak = rng.uniform(0.78, 0.86)
    peak = distance * (1.0 + overshoot)

    # 1~2 次微停顿：在行程中段短暂「按住不动」，x 不变而 t 继续走，
    # 形成速度曲线上的凹陷，模拟人手到中途的顿挫。
    n_pauses = rng.choices([1, 2], weights=[0.6, 0.4])[0]
    pause_windows: list[tuple[float, float]] = []
    for _ in range(n_pauses):
        center = rng.uniform(0.25, 0.60)
        width = rng.uniform(0.04, 0.08)
        pause_windows.append((center - width / 2.0, center + width / 2.0))

    # 缓动指数也带轻微随机，让不同 seed 的轨迹在「快慢手感」上也有差异。
    k = rng.uniform(2.0, 3.0)

    points: list[TrackPoint] = []
    for i in range(n):
        u = i / (n - 1)
        t = u * total_t

        # 前段：0 → 过冲峰值，ease-out 先快后慢。
        if u <= u_peak:
            x = peak * _ease_out(u / u_peak, k)
        else:
            # 后段：从峰值回拉到精确距离，同样用 ease-out 收尾，避免急停。
            v = (u - u_peak) / (1.0 - u_peak)
            x = peak + (distance - peak) * _ease_out(v, k)

        # 微停顿窗口内保持上一帧的 x（位置不动、时间继续），形成顿挫。
        for lo, hi in pause_windows:
            if lo <= u <= hi:
                x = points[-1].x if points else 0.0
                break

        # 纵向抖动 ±1px：人手拖动时鼠标不会严格走直线，微小上下漂移
        # 是真人特征，也能规避部分只盯横向位移的行为检测。
        y = rng.uniform(-1.0, 1.0)

        points.append(TrackPoint(x=float(x), y=float(y), t=float(t)))

    # 首尾精确对齐：首点必须从 0 起步，末点必须精确落在距离上，
    # 否则浏览器事件层累加出来的最终位置会带累积误差。
    points[0] = TrackPoint(0.0, points[0].y, 0.0)
    points[-1] = TrackPoint(float(distance), points[-1].y, total_t)

    return points


# ---------------------------------------------------------------------------
# 串起来
# ---------------------------------------------------------------------------

def solve(background: bytes, piece: Optional[bytes] = None, **kwargs) -> dict:
    """定位缺口并生成轨迹，返回 ``{"distance", "track", "method"}``。

    ``method`` 标识本次用的是 ``"canny"``（无拼块）还是 ``"template"``（有拼块）。
    找不到缺口时 ``distance`` 为 -1、``track`` 为空列表，调用方据此判断失败。
    """
    min_x = int(kwargs.get("min_x", 0))
    max_x = int(kwargs.get("max_x", 0))
    duration_ms = float(kwargs.get("duration_ms", 800.0))
    overshoot = float(kwargs.get("overshoot", 0.06))
    seed = kwargs.get("seed", None)

    distance = find_gap(background, piece, min_x=min_x, max_x=max_x)
    method = "template" if piece is not None else "canny"

    if distance < 0:
        return {"distance": -1, "track": [], "method": method}

    track = build_track(distance, duration_ms=duration_ms, overshoot=overshoot, seed=seed)
    return {"distance": int(distance), "track": track, "method": method}
