"""腾讯点选验证码的本地求解器（零外部依赖，只用 OpenCV）。

题面长这样：
    顶部一行「请依次点击：」后面跟着 3 个小图标，
    下面一张背景图里散布着若干同样的图标，
    要求按提示顺序把对应图标点出来。

为什么能用模板匹配而不是打码平台：
    提示图标和背景里的图标是**同一套线稿**，只是大小不同。
    所以把提示条切成 3 份，逐份到背景图上做多尺度模板匹配，
    取最高分的位置按顺序点即可 —— 全程本地，零成本。

局限（写清楚，免得误以为万能）：
    · 只适用于「图标点选」型；文字点选、滑块、旋转图片都不行
    · 背景纹理和图标颜色接近时匹配分数会掉，阈值要能调
    · 同一图标在背景里出现多次时，取分数最高的那个（可能选错）
"""

from __future__ import annotations

import base64
from typing import Any

DEFAULT_THRESHOLD = 0.22
SCALES = (0.8, 0.9, 1.0, 1.1, 1.2, 1.35, 1.5, 1.7, 1.9, 2.1)  # 配合角度扫描，尺度不宜过密


def _decode_data_uri(src: str) -> bytes:
    text = str(src or "")
    if text.startswith("http://") or text.startswith("https://"):
        # 腾讯的提示图/背景图都是带签名的 CDN 链接，只能现取
        import httpx  # noqa: PLC0415

        with httpx.Client(timeout=15, trust_env=False) as client:
            resp = client.get(text)
            resp.raise_for_status()
            return resp.content
    if "," in text and text.startswith("data:"):
        text = text.split(",", 1)[1]
    return base64.b64decode(text)


def _to_gray(blob: bytes, *, edges: bool = False):
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    buf = np.frombuffer(blob, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("图片解码失败")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if not edges:
        return gray
    # 提示图是纯白底黑线稿，背景图是照片 + 黑线稿。
    # 直接比灰度会被照片纹理带偏，转成边缘图之后两边都是「线」，匹配才稳。
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    return cv2.Canny(gray, 60, 160)


def split_prompt(prompt_gray, parts: int = 3):
    """提示条是 3 个图标并排，等分切开。"""
    h, w = prompt_gray.shape[:2]
    step = w // parts
    return [prompt_gray[:, i * step : (i + 1) * step] for i in range(parts)]


def _rotate(image, angle: float):
    import cv2  # noqa: PLC0415

    h, w = image.shape[:2]
    center = (w / 2.0, h / 2.0)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    matrix[0, 2] += nw / 2.0 - center[0]
    matrix[1, 2] += nh / 2.0 - center[1]
    return cv2.warpAffine(image, matrix, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=0)


def match_one(background_gray, template_gray, scales=SCALES, angles=tuple(range(-180, 180, 20))):
    """多尺度 + 多角度模板匹配，返回 (score, x, y, w, h)。

    腾讯背景里的图标是**随机旋转**的，只做尺度扫描分数上不去（实测 0.3~0.5，
    正确命中应该在 0.6 以上），所以要连角度一起扫。
    """
    import cv2  # noqa: PLC0415

    best = (-1.0, 0, 0, 0, 0)
    bh, bw = background_gray.shape[:2]
    for angle in angles:
        rotated = template_gray if angle == 0 else _rotate(template_gray, angle)
        for scale in scales:
            th = int(rotated.shape[0] * scale)
            tw = int(rotated.shape[1] * scale)
            if th < 8 or tw < 8 or th >= bh or tw >= bw:
                continue
            tpl = cv2.resize(rotated, (tw, th), interpolation=cv2.INTER_AREA)
            res = cv2.matchTemplate(background_gray, tpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val > best[0]:
                best = (float(max_val), int(max_loc[0]), int(max_loc[1]), tw, th)
    return best


def solve_images(prompt_png: bytes, background_png: bytes, *, parts: int = 3, threshold: float = DEFAULT_THRESHOLD):
    """纯计算部分：返回 [(x, y, score), ...]，坐标是背景图的像素坐标（中心点）。"""
    prompt = _to_gray(prompt_png, edges=True)
    background = _to_gray(background_png, edges=True)

    import cv2  # noqa: PLC0415

    work = background.copy()
    results = []
    for piece in split_prompt(prompt, parts):
        score, x, y, w, h = match_one(work, piece)
        if score < threshold:
            results.append((-1, -1, score))
            continue
        results.append((x + w // 2, y + h // 2, score))
        # 关键：把命中区域涂黑，避免下一个图标又匹配到同一个位置。
        # 不加这一步，两个形状相近的图标会双双落到同一处（实测点两次同一个点）。
        pad = max(14, w)  # 按图标尺度遮，留太小会漏掉相邻的同一个图标
        cv2.rectangle(
            work,
            (max(0, x - pad), max(0, y - pad)),
            (min(work.shape[1] - 1, x + w + pad), min(work.shape[0] - 1, y + h + pad)),
            0,
            -1,
        )
    return results


def collect_images(page, popup) -> tuple[bytes, bytes]:
    """从弹窗 DOM 里取「提示条」和「背景图」两张 base64 图。

    判定依据是渲染面积：提示条很扁很小，背景图是弹窗里最大的一块。
    """
    rows = page.evaluate(
        """() => {
            const pop = document.querySelector('.tencent-captcha-dy__content')
                     || document.querySelector('div[id*="tcaptcha"]');
            if (!pop) return [];
            const out = [];
            for (const el of pop.querySelectorAll('img')) {
                const r = el.getBoundingClientRect();
                if (r.width < 8 || r.height < 8) continue;
                let src = el.src || '';
                if (!src.startsWith('data:')) {
                    // 背景图可能是 blob:/https:，统一画到 canvas 转 dataURL。
                    // 跨域会污染 canvas 导致 toDataURL 抛错，那就跳过。
                    try {
                        const c = document.createElement('canvas');
                        c.width = el.naturalWidth || r.width;
                        c.height = el.naturalHeight || r.height;
                        c.getContext('2d').drawImage(el, 0, 0);
                        src = c.toDataURL('image/png');
                    } catch (e) { /* 跨域就退回原始 URL，Python 侧再下载 */ }
                }
                out.push({src, w: r.width, h: r.height, area: r.width * r.height, kind: 'img'});
            }
            for (const el of pop.querySelectorAll('*')) {
                const bg = getComputedStyle(el).backgroundImage || '';
                // 引号可能没有，也可能被单引号包着，统一抓 url(...) 里的内容
                const m = bg.match(/url\(\s*["\']?((?:data:|https?:)[^"\')]+)["\']?\s*\)/);
                if (!m) continue;
                const r = el.getBoundingClientRect();
                if (r.width < 40 || r.height < 40) continue;
                out.push({src: m[1], w: r.width, h: r.height, area: r.width * r.height, kind: 'bg'});
            }
            for (const el of pop.querySelectorAll('canvas')) {
                const r = el.getBoundingClientRect();
                if (r.width < 40 || r.height < 40) continue;
                try {
                    out.push({src: el.toDataURL('image/png'), w: r.width, h: r.height, area: r.width * r.height, kind: 'canvas'});
                } catch (e) {}
            }
            return out;
        }"""
    )
    if len(rows) < 2:
        raise ValueError(f"弹窗里只找到 {len(rows)} 张图，结构可能变了")

    # 腾讯的弹窗里有一堆 7x5 的占位图，真正的两张是带 getcapbysig 的 CDN 图：
    #   提示条 —— 窄而扁（约 83x25）
    #   背景图 —— 大图（约 330x236），挂在 CSS background 上
    # 所以按「有签名 URL」+「尺寸」来挑，而不是简单按面积排序。
    def _signed(row) -> bool:
        return "getcapbysig" in str(row.get("src", "")) or str(row.get("src", "")).startswith("data:image/png;base64,iVBOR")

    bgs = [r for r in rows if r.get("kind") == "bg"]
    if bgs:
        background = _decode_data_uri(max(bgs, key=lambda r: r["area"])["src"])
    else:
        background = _decode_data_uri(max(rows, key=lambda r: r["area"])["src"])

    candidates = [r for r in rows if r.get("kind") != "bg" and r["w"] < 130 and r["h"] < 60]
    if not candidates:
        candidates = [r for r in rows if r.get("kind") != "bg"]
    prompt = _decode_data_uri(max(candidates, key=lambda r: r["area"])["src"])
    return prompt, background


def solve_popup(page, popup, *, parts: int = 3, threshold: float = DEFAULT_THRESHOLD):
    """在弹窗上求解并点击。返回点击过的坐标（相对背景图）。"""
    prompt_png, background_png = collect_images(page, popup)
    hits = solve_images(prompt_png, background_png, parts=parts, threshold=threshold)

    box = popup.bounding_box()
    if box is None:
        raise ValueError("弹窗没有 bounding box")

    # 背景图在弹窗里的偏移：用「最大那张图」的 rect 相对弹窗的位置换算
    rect = page.evaluate(
        """() => {
            const pop = document.querySelector('.tencent-captcha-dy__content')
                     || document.querySelector('div[id*="tcaptcha"]');
            if (!pop) return null;
            let best = null;
            for (const el of pop.querySelectorAll('img')) {
                const r = el.getBoundingClientRect();
                if (!best || r.width * r.height > best.w * best.h) best = {x: r.x, y: r.y, w: r.width, h: r.height};
            }
            for (const el of pop.querySelectorAll('*')) {
                const bg = getComputedStyle(el).backgroundImage || '';
                if (!bg.startsWith('url("data:')) continue;
                const r = el.getBoundingClientRect();
                if (!best || r.width * r.height > best.w * best.h) best = {x: r.x, y: r.y, w: r.width, h: r.height};
            }
            return best;
        }"""
    )
    if not rect:
        raise ValueError("找不到背景图位置")

    clicked = []
    for x, y, score in hits:
        if x < 0:
            continue
        # 背景图按渲染尺寸缩放
        scale_x = rect["w"] / max(1, _width(background_png))
        scale_y = rect["h"] / max(1, _height(background_png))
        page_x = rect["x"] + x * scale_x
        page_y = rect["y"] + y * scale_y
        page.mouse.click(page_x, page_y)
        page.wait_for_timeout(600)
        clicked.append((round(page_x), round(page_y), round(score, 3)))
    return clicked


def _width(png: bytes) -> int:
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    return cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR).shape[1]


def _height(png: bytes) -> int:
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    return cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR).shape[0]
