"""批量采集腾讯点选验证码的「提示图 + 背景图」样本。

为什么要单独写采集器：
    训练/微调模型的第一步是数据。靠人手动点一次存一张太慢，
    这里用 Camoufox 循环触发验证码，每轮存一对图，跑 30 轮就有一批。

用法：
    python tools/linekit/collect_captcha.py --rounds 30 --out data/captcha-dataset

注意：
    · 只**触发**验证码（点发码图标），不尝试解题、不注册
    · 每轮换一个邮箱，避免触发「同一邮箱频繁发码」的风控
    · 单轮失败不影响整体，最后打印成功/失败计数
"""

from __future__ import annotations

import argparse
import random
import re
import string
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for entry in (_ROOT / "tools" / "linekit", _ROOT / "tools" / "agnes-reg"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))


def _rand_email() -> str:
    tag = "".join(random.choices(string.ascii_lowercase + string.digits, k=10))
    return f"{tag}@niceground.shop"


def collect_one(page, out_dir: str) -> bool:
    from linekit import tcaptcha as T  # noqa: PLC0415

    page.goto("https://platform.agnes-ai.cn/login", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3500)

    # 切到注册表单
    for cand in (re.compile(r"注\s*册"), "Sign up"):
        try:
            loc = page.get_by_text(cand, exact=False).first
            if loc.count():
                loc.click(timeout=6000)
                break
        except Exception:  # noqa: BLE001
            continue
    page.wait_for_selector("#verification_code", timeout=15000)

    page.locator("input#email").first.fill(_rand_email())
    try:
        page.wait_for_selector("img[alt='can send']", timeout=8000)
    except Exception:  # noqa: BLE001
        pass
    page.locator("img[alt='can send']").first.click(timeout=6000)
    page.wait_for_timeout(7000)

    popup = page.locator(".tencent-captcha-dy__content").first
    if not popup.count():
        return False
    prompt, background = T.collect_images(page, popup)
    if len(prompt) < 500 or len(background) < 5000:
        return False

    # 质量过滤：加载失败的图会变成纯噪声/纯色，这种样本标了也是噪声。
    # 用标准差判断——正常线稿图的对比度远高于 8。
    import numpy as np  # noqa: PLC0415

    pg = T._to_gray(prompt)
    bg = T._to_gray(background)
    if float(np.std(pg)) < 8.0 or float(np.std(bg)) < 8.0:
        print("  skip: 图像对比度过低（可能是加载失败）", flush=True)
        return False
    stamp = T.save_sample(prompt, background, out_dir=out_dir, label="")
    print(f"  saved {stamp}", flush=True)
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--out", default="data/captcha-dataset")
    parser.add_argument("--headful", action="store_true")
    args = parser.parse_args()

    from camoufox.sync_api import Camoufox  # noqa: PLC0415

    ok = fail = 0
    t0 = time.time()
    with Camoufox(headless=not args.headful, humanize=True, os="windows") as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        for i in range(args.rounds):
            print(f"[{i + 1}/{args.rounds}]", flush=True)
            try:
                if collect_one(page, args.out):
                    ok += 1
                else:
                    fail += 1
            except Exception as exc:  # noqa: BLE001
                fail += 1
                print(f"  fail: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
            time.sleep(random.uniform(3, 8))

    print(f"done: ok={ok} fail={fail} in {time.time() - t0:.0f}s")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
