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
MIN_GOOD = 10  # SIFT 好匹配数下限：低于这个数认为没找到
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


def match_one(background_gray, template_gray, scales=SCALES, angles=(0,)):
    """多尺度 + 多角度模板匹配，返回 (score, x, y, w, h)。

    默认只扫尺度（angles=(0,)）。传 angles=range(-180,180,20) 可以连旋转一起扫，
    但实测旋转补边会产生黑边、反而把分数拉低，暂时不作为默认。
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


def sift_locate(background_gray, template_gray, *, ratio: float = 0.8, min_good: int = 10):
    """用 SIFT 特征匹配定位一个图标，返回 (good_count, cx, cy)。

    为什么最后选了 SIFT：
      · 模板匹配对旋转无效（实测 0.3~0.5 分，命中要 0.6+）
      · ORB 在 56x50 的线稿上只出 4~5 个好匹配，不够判
      · SIFT 把提示图放大 2 倍后能出 15~27 个好匹配，稳定可分
    代价是慢一些（单张 672x480 约 100~200ms），对这个场景完全可以接受。
    """
    import cv2  # noqa: PLC0415
    import statistics  # noqa: PLC0415

    sift = cv2.SIFT_create(nfeatures=2000, contrastThreshold=0.01, edgeThreshold=10)
    kp_b, des_b = sift.detectAndCompute(background_gray, None)
    if des_b is None or len(kp_b) < 4:
        return (0, -1, -1)

    # 每次的背景图尺寸不一样（有时 672x480，有时 336x240），图标与提示图的比例
    # 也就不固定。所以模板侧也做多尺度，取匹配数最多的那一档。
    best_good, best_kp = [], None
    for factor in (0.75, 1.0, 1.5, 2.0, 3.0):
        scaled = cv2.resize(template_gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
        kp_t, des_t = sift.detectAndCompute(scaled, None)
        if des_t is None or len(kp_t) < 4:
            continue
        pairs = cv2.BFMatcher().knnMatch(des_t, des_b, k=2)
        good = [m for pair in pairs if len(pair) == 2 for m, n in [pair] if m.distance < ratio * n.distance]
        if len(good) > len(best_good):
            best_good, best_kp = good, kp_b

    good = best_good
    if len(good) < min_good:
        return (len(good), -1, -1)

    xs = [best_kp[m.trainIdx].pt[0] for m in good]
    ys = [best_kp[m.trainIdx].pt[1] for m in good]
    cx, cy = statistics.median(xs), statistics.median(ys)

    # 去掉离群点再算一次：真实图标是紧凑一团，误匹配会散得很开
    h, w = template_gray.shape[:2]
    radius = max(w, h) * 1.2
    near = [(x, y) for x, y in zip(xs, ys) if abs(x - cx) <= radius and abs(y - cy) <= radius]
    if len(near) >= max(4, min_good // 2):
        return (len(near), int(statistics.median([p[0] for p in near])), int(statistics.median([p[1] for p in near])))
    return (len(good), int(cx), int(cy))


_DINO = None


def _dino():
    """懒加载 DINOv2 ViT-S/14（CPU 即可）。装不上就返回 None，走回退方案。"""
    global _DINO
    if _DINO is not None:
        return _DINO or None
    try:
        import torch  # noqa: PLC0415

        model = torch.hub.load("facebookresearch/dinov2", "dinov2_vits14", verbose=False)
        model.eval()
        _DINO = model
    except Exception:  # noqa: BLE001 - 没装 torch 就走回退
        _DINO = False
    return _DINO or None


def _pad_square(img):
    import numpy as np  # noqa: PLC0415

    h, w = img.shape[:2]
    s = max(h, w)
    out = np.zeros((s, s), dtype=img.dtype)
    out[(s - h) // 2 : (s - h) // 2 + h, (s - w) // 2 : (s - w) // 2 + w] = img
    return out


def _embed(crop, size: int = 224):
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    import torch  # noqa: PLC0415

    model = _dino()
    img = cv2.resize(crop, (size, size), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    x = torch.from_numpy(np.stack([img] * 3)).unsqueeze(0)
    with torch.no_grad():
        feat = model(x)
    return torch.nn.functional.normalize(feat, dim=-1)[0]


# 候选提取的参数阶梯：不同批次的背景图亮度/对比差很多，
# 一套固定阈值会出现「这张图切得出、那张图切不出」。逐级放宽，切够 3 个就停。
_CANDIDATE_LADDER = (
    dict(block=25, c=10, close_iter=1, min_area=200, max_area=15000, min_side=18, max_side=150),
    dict(block=21, c=8, close_iter=2, min_area=120, max_area=30000, min_side=12, max_side=200),
    dict(block=31, c=12, close_iter=1, min_area=80, max_area=40000, min_side=10, max_side=240),
)


def background_candidates(gray, *, min_area: int = 0, max_area: int = 0, want: int = 3):
    """从背景图里切出候选图标（等比补边后的线稿裁剪）。

    按 `_CANDIDATE_LADDER` 逐级放宽；拿到 >= want 个候选就返回。
    """
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    best = []
    for cfg in _CANDIDATE_LADDER:
        mask = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, cfg["block"], cfg["c"]
        )
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8), iterations=cfg["close_iter"])
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        out = []
        for c in cnts:
            area = cv2.contourArea(c)
            if area < cfg["min_area"] or area > cfg["max_area"]:
                continue
            x, y, w, h = cv2.boundingRect(c)
            if w < cfg["min_side"] or h < cfg["min_side"] or w > cfg["max_side"] or h > cfg["max_side"]:
                continue
            out.append({"box": (x, y, w, h), "crop": _pad_square(255 - gray[y : y + h, x : x + w])})
        if len(out) > len(best):
            best = out
        if len(best) >= want:
            return best
    return best


def split_prompt_robust(prompt_gray, parts: int = 3):
    """把提示条切成 parts 个图标。

    优先用轮廓：提示条是白底黑线稿，连通域就是图标本身。
    轮廓切出来的数量不对（装饰箭头、粘连）再退回等分。
    等分是不可靠的——提示条左侧常有个「◁」装饰，等分会把第一个图标切歪。
    """
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    mask = cv2.adaptiveThreshold(prompt_gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 21, 8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8), iterations=2)
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    boxes = []
    for c in cnts:
        area = cv2.contourArea(c)
        if area < 60:
            continue
        x, y, w, h = cv2.boundingRect(c)
        if w < 8 or h < 12:
            continue
        boxes.append((x, y, w, h))

    if len(boxes) == parts:
        boxes.sort(key=lambda b: b[0])
        pad = 3
        crops = []
        for x, y, w, h in boxes:
            x0, y0 = max(0, x - pad), max(0, y - pad)
            x1, y1 = min(prompt_gray.shape[1], x + w + pad), min(prompt_gray.shape[0], y + h + pad)
            crops.append(255 - prompt_gray[y0:y1, x0:x1])
        return [_pad_square(c) for c in crops]

    # 回退：等分（至少保证数量对）
    width = prompt_gray.shape[1] // parts
    return [_pad_square(255 - prompt_gray[:, i * width : (i + 1) * width]) for i in range(parts)]


def solve_images_dino(prompt_png: bytes, background_png: bytes, *, parts: int = 3, angles=range(0, 360, 45)):
    """DINOv2 方案：提示图等分 → 每个候选算 embedding → 取余弦相似度最高的。

    为什么提示图要**等分**而不是找轮廓：提示条里图标挨得近，轮廓会把一个图标
    切成两半（实测城堡被切成 22px 宽的两块）。
    为什么裁剪要**等比补边**：直接 resize 到 224x224 会把形状拉变形，
    同样的图 3/3 全错；补成正方形后 3/3 全对。
    """
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    import torch  # noqa: PLC0415

    if _dino() is None:
        raise RuntimeError("torch/dinov2 未安装")

    prompt = _to_gray(prompt_png)
    background = _to_gray(background_png)
    prompts = split_prompt_robust(prompt, parts=parts)
    candidates = background_candidates(background)
    if not candidates or not prompts:
        return []

    embeds = [_embed(c["crop"]) for c in candidates]
    used: set[int] = set()
    results = []
    for piece in prompts:
        per_angle = []
        for angle in angles:
            h, w = piece.shape[:2]
            matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
            rotated = cv2.warpAffine(piece, matrix, (w, h), borderValue=0)
            emb = _embed(rotated)
            per_angle.append([float(torch.dot(emb, e)) for e in embeds])
        sims = [max(row[j] for row in per_angle) for j in range(len(candidates))]
        order = [j for j in sorted(range(len(sims)), key=lambda j: -sims[j]) if j not in used]
        if not order:
            break
        j = order[0]
        used.add(j)
        x, y, w, h = candidates[j]["box"]
        results.append((x + w // 2, y + h // 2, round(sims[j], 4)))
    return results


def solve_images(prompt_png: bytes, background_png: bytes, *, parts: int = 3, threshold: float = DEFAULT_THRESHOLD):
    """纯计算部分：返回 [(x, y, score), ...]，坐标是背景图的像素坐标（中心点）。"""
    prompt = _to_gray(prompt_png, edges=True)
    background = _to_gray(background_png, edges=True)

    # 优先用 DINOv2（实测 3/3 正确）；没装 torch 再退回 SIFT/Hu
    try:
        dino_hits = solve_images_dino(prompt_png, background_png, parts=parts)
        if dino_hits:
            return dino_hits
    except Exception:  # noqa: BLE001
        pass

    import cv2  # noqa: PLC0415

    work = background.copy()
    results = []
    min_good = MIN_GOOD
    for piece in split_prompt(prompt, parts):
        good, x, y = sift_locate(work, piece, min_good=min_good)
        if x < 0 or good < min_good:
            results.append((-1, -1, float(good)))
            continue
        results.append((x, y, float(good)))
        # 命中后遮罩，避免下一个图标又落到同一处
        pad = max(20, piece.shape[1])
        cv2.circle(work, (x, y), pad, 0, -1)
    return results


def extract_app_id(page) -> str:
    """从页面里抓腾讯防水墙的 CaptchaAppId（9~10 位数字）。

    打码平台（NexCaptcha / EveryInfra）都要这个值 —— 只给 URL 它们不知道是哪个 appid。
    三条路，从最准到兜底：
      ① performance entries 里 t.captcha.qq.com / captcha.qcloud.com 请求的 aid 参数
      ② 已弹出的 iframe src 里的 aid
      ③ 整页 HTML 正则扫 CaptchaAppId / aid
    """
    import re  # noqa: PLC0415

    try:
        aid = page.evaluate(
            """() => {
                const urls = performance.getEntriesByType('resource').map(e => e.name)
                    .filter(n => /t\.captcha\.qq\.com|captcha\.qcloud\.com/.test(n));
                for (const u of urls) {
                    try { const a = new URL(u).searchParams.get('aid'); if (a) return a; } catch (e) {}
                }
                const f = document.querySelector('iframe[src*="t.captcha.qq.com"]');
                if (f && f.src) {
                    try { const a = new URL(f.src).searchParams.get('aid'); if (a) return a; } catch (e) {}
                }
                return '';
            }"""
        )
        if aid and re.fullmatch(r"\d{9,10}", str(aid)):
            return str(aid)
    except Exception:  # noqa: BLE001
        pass

    try:
        html = page.content()
    except Exception:  # noqa: BLE001
        return ""
    match = re.search(r'(?:CaptchaAppId|\baid\b)["\'\s:=]{1,4}["\']?(\d{9,10})', html, re.I)
    return match.group(1) if match else ""


def collect_images_via_screenshot(page, popup):
    """整张弹窗截图，按固定版式切出「提示条」和「背景图」。

    为什么不查 DOM：腾讯这个弹窗在不同状态下 DOM 结构完全不同 ——
    题面出现时 header 里只剩返回箭头和「安全验证」文字，提示图标根本不在那儿。
    选择器换了三版都踩空，只有像素版式是稳定的：
        header  ~ y 8..42，提示图标在 x 90..250
        图片区  ~ y 50..330，x 8..352
    """
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    shot = popup.screenshot()
    buf = np.frombuffer(shot, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("弹窗截图解码失败")
    h, w = img.shape[:2]

    def frac(x0, y0, x1, y1):
        return img[int(h * y0) : int(h * y1), int(w * x0) : int(w * x1)]

    prompt = frac(0.22, 0.015, 0.72, 0.095)
    background = frac(0.03, 0.12, 0.97, 0.81)
    if prompt.size == 0 or background.size == 0:
        raise ValueError("切图区域为空")
    ok1, pbuf = cv2.imencode(".png", prompt)
    ok2, bbuf = cv2.imencode(".png", background)
    return pbuf.tobytes(), bbuf.tobytes()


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
    # 提示图有精确位置：弹窗头部左侧的 img。
    # 不按面积猜 —— 腾讯 DOM 里有多张图（含上一题的残留），猜错就会拿旧题去匹配新背景，
    # 表现为「点得很自信但全错」（实测踩过）。
    prompt_row = None
    try:
        prompt_row = page.evaluate(
            """() => {
                // header-left 里第一个 img 往往是折叠箭头「◁」，真正的提示条是**最宽**那张。
                // 只取第一个会得到箭头图（实测所有样本都切成了「◁」）。
                const scope = document.querySelector('.tencent-captcha-dy__full-header-left')
                           || document.querySelector('.tencent-captcha-dy__full-header-wrap');
                if (!scope) return null;
                let best = null;
                for (const el of scope.querySelectorAll('img')) {
                    if (!el.src) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width < 40) continue;            // 箭头只有 ~20px
                    if (!best || r.width > best.w) {
                        best = {src: el.src, w: r.width, h: r.height, area: r.width * r.height, kind: 'prompt'};
                    }
                }
                return best;
            }"""
        )
    except Exception:  # noqa: BLE001
        prompt_row = None

    bgs = [r for r in rows if r.get("kind") == "bg"]
    if bgs:
        background = _decode_data_uri(max(bgs, key=lambda r: r["area"])["src"])
    else:
        background = _decode_data_uri(max(rows, key=lambda r: r["area"])["src"])

    if prompt_row and prompt_row.get("src"):
        prompt = _decode_data_uri(prompt_row["src"])
    else:
        candidates = [r for r in rows if r.get("kind") != "bg" and r["w"] < 130 and r["h"] < 60]
        if not candidates:
            candidates = [r for r in rows if r.get("kind") != "bg"]
        prompt = _decode_data_uri(max(candidates, key=lambda r: r["area"])["src"])
    return prompt, background


def save_sample(prompt_png: bytes, background_png: bytes, *, out_dir: str = "", label: str = "") -> str:
    """把一对「提示图 + 背景图」存成训练样本。

    自主打码真正的瓶颈不是算法，是**没有数据**：腾讯每次下发的图都不一样，
    人工标注几十张才能开始训一个 embedding 模型。所以先在跑注册时顺手把图存下来，
    攒够几百张再谈训练 —— 这一步不做，后面永远是拍脑袋调参数。
    """
    import json  # noqa: PLC0415
    import os  # noqa: PLC0415
    import time  # noqa: PLC0415
    from pathlib import Path as _Path  # noqa: PLC0415

    root = _Path(out_dir or os.environ.get("CAPTCHA_DATASET_DIR", "") or "data/captcha-dataset")
    root.mkdir(parents=True, exist_ok=True)
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{int(time.time() * 1000) % 1000:03d}"
    (root / f"{stamp}.prompt.png").write_bytes(prompt_png)
    (root / f"{stamp}.bg.png").write_bytes(background_png)
    (root / f"{stamp}.json").write_text(
        json.dumps({"stamp": stamp, "label": label, "source": "agnes/tcaptcha"}, ensure_ascii=False),
        encoding="utf-8",
    )
    return str(root / stamp)


def solve_popup(page, popup, *, parts: int = 3, threshold: float = DEFAULT_THRESHOLD):
    """在弹窗上求解并点击。返回点击过的坐标（相对背景图）。"""
    try:
        prompt_png, background_png = collect_images_via_screenshot(page, popup)
    except Exception:  # noqa: BLE001
        prompt_png, background_png = collect_images(page, popup)
    try:
        save_sample(prompt_png, background_png, label="")
    except Exception:  # noqa: BLE001 - 存样本失败不该影响解题
        pass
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
