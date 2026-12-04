"""把采集到的验证码样本生成一个可视化标注页。

为什么用 HTML 而不是终端交互：
    标注要同时看「提示条 3 个图标」和「背景里 9 个候选」，终端里做不到。
    一个页面、三行下拉框、点一下复制 JSON 就能交回来 —— 标 100 张大概 20 分钟。

用法：
    python tools/linekit/label_captcha.py --dir data/captcha-dataset
    # 生成 data/captcha-dataset/label.html，浏览器打开即可
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for entry in (_ROOT / "tools" / "linekit", _ROOT / "tools" / "agnes-reg"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))


def _b64_png(image) -> str:
    import cv2  # noqa: PLC0415

    ok, buf = cv2.imencode(".png", image)
    return "data:image/png;base64," + base64.b64encode(buf.tobytes()).decode()


def build_page(sample_dir: Path) -> str:
    from linekit import tcaptcha as T  # noqa: PLC0415
    import cv2  # noqa: PLC0415

    samples = sorted(sample_dir.glob("*.prompt.png"))
    rows = []
    for prompt_path in samples:
        stamp = prompt_path.name.replace(".prompt.png", "")
        bg_path = sample_dir / f"{stamp}.bg.png"
        if not bg_path.exists():
            continue
        prompt = T._to_gray(prompt_path.read_bytes())
        background = T._to_gray(bg_path.read_bytes())
        width = prompt.shape[1] // 3
        icons = [prompt[:, i * width : (i + 1) * width] for i in range(3)]
        cands = T.background_candidates(background)

        icon_imgs = "".join(
            f'<img src="{_b64_png(cv2.resize(c, None, fx=2.2, fy=2.2, interpolation=cv2.INTER_NEAREST))}" class="icon">'
            for c in icons
        )
        cand_imgs = "".join(
            f'<figure><img src="{_b64_png(cv2.resize(c["crop"], (96, 96), interpolation=cv2.INTER_AREA))}">'
            f"<figcaption>{i}</figcaption></figure>"
            for i, c in enumerate(cands)
        )
        selects = "".join(
            f'<label>图标{i}<select data-stamp="{stamp}" data-icon="{i}">'
            + "".join(f'<option value="{j}">{j}</option>' for j in range(len(cands)))
            + "</select></label>"
            for i in range(3)
        )
        rows.append(
            f'<section><h3>{stamp}</h3><div class="prompt">{icon_imgs}</div>'
            f'<div class="cands">{cand_imgs}</div><div class="picks">{selects}</div></section>'
        )

    return f"""<!doctype html><meta charset="utf-8"><title>验证码标注</title>
<style>
body{{font-family:system-ui;background:#111;color:#eee;margin:24px}}
section{{border:1px solid #333;border-radius:8px;padding:12px;margin-bottom:18px}}
.prompt img.icon{{height:56px;margin-right:8px;background:#fff;border-radius:4px}}
.cands{{display:flex;gap:10px;flex-wrap:wrap;margin:10px 0}}
figure{{margin:0;text-align:center}} figure img{{width:96px;height:96px;background:#fff;border-radius:4px}}
figcaption{{font-size:12px;color:#9cf}}
.picks label{{margin-right:16px}} select{{padding:4px 8px;font-size:15px}}
textarea{{width:100%;height:180px;background:#000;color:#0f0;font-family:monospace}}
</style>
<h1>验证码标注（{len(rows)} 个样本）</h1>
<p>对每个样本，选出「图标0/1/2」分别对应背景里的第几个候选。选完点下面的按钮复制 JSON。</p>
<button onclick="dump()">生成标注 JSON</button>
<textarea id="out" readonly></textarea>
{''.join(rows)}
<script>
function dump() {{
  const rows = {{}};
  document.querySelectorAll('select').forEach(s => {{
    const st = s.dataset.stamp, ic = s.dataset.icon;
    rows[st] = rows[st] || {{}};
    rows[st][ic] = Number(s.value);
  }});
  document.getElementById('out').value = JSON.stringify(rows, null, 2);
}}
</script>"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default="data/captcha-dataset")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    sample_dir = Path(args.dir)
    if not sample_dir.exists():
        print(f"目录不存在: {sample_dir}")
        return 2
    html = build_page(sample_dir)
    target = Path(args.out) if args.out else sample_dir / "label.html"
    target.write_text(html, encoding="utf-8")
    print(f"已生成 {target}（{target.stat().st_size // 1024} KB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
