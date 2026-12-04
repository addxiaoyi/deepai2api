"""在冻结的 DINOv2 之上训一个投影头（triplet loss），把「提示图标」和「背景候选」
映射到同一个 128 维空间，让正确配对的距离小于错误配对。

为什么只训投影头：
    样本量只有几百，全量微调 DINOv2 必然过拟合，而且 CPU 训不动。
    冻结主干 + 只学一层线性投影，参数量 384x128 ≈ 5 万，几分钟就能收敛，
    效果却能把「通用视觉特征」掰到「腾讯线稿图标」这个具体领域上。

输入：
    <dir>/*.prompt.png / *.bg.png   采集器存的原图
    <dir>/label.json                {"<stamp>": {"0": 候选号, "1": ..., "2": ...}}

输出：
    <dir>/head.pt                   {"weight": [...], "bias": [...], "dim": 128}

用法：
    python tools/linekit/train_captcha_head.py --dir data/captcha-dataset --epochs 300
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for entry in (_ROOT / "tools" / "linekit",):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))


def build_features(sample_dir: Path, labels: dict):
    """把每个样本转成 (prompt_emb[3], cand_embs[N], label[3])。"""
    import torch  # noqa: PLC0415
    import cv2  # noqa: PLC0415
    from linekit import tcaptcha as T  # noqa: PLC0415

    if T._dino() is None:
        raise SystemExit("torch/DINOv2 不可用")

    rows = []
    for prompt_path in sorted(sample_dir.glob("*.prompt.png")):
        stamp = prompt_path.name.replace(".prompt.png", "")
        if stamp not in labels:
            continue
        bg_path = sample_dir / f"{stamp}.bg.png"
        if not bg_path.exists():
            continue
        prompt = T._to_gray(prompt_path.read_bytes())
        background = T._to_gray(bg_path.read_bytes())
        width = prompt.shape[1] // 3
        icons = [T._pad_square(255 - prompt[:, i * width : (i + 1) * width]) for i in range(3)]
        cands = T.background_candidates(background)
        if len(cands) < 3:
            continue
        label = labels[stamp]
        try:
            target = [int(label[str(i)]) for i in range(3)]
        except Exception:  # noqa: BLE001
            continue
        if any(t < 0 or t >= len(cands) for t in target):
            continue
        pe = torch.stack([T._embed(c) for c in icons])
        ce = torch.stack([T._embed(c["crop"]) for c in cands])
        rows.append((pe, ce, target))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default="data/captcha-dataset")
    parser.add_argument("--epochs", type=int, default=300)
    parser.add_argument("--dim", type=int, default=128)
    parser.add_argument("--lr", type=float, default=1e-2)
    parser.add_argument("--margin", type=float, default=0.3)
    args = parser.parse_args()

    import torch  # noqa: PLC0415

    sample_dir = Path(args.dir)
    label_path = sample_dir / "label.json"
    if not label_path.exists():
        print(f"缺少 {label_path}，先用 label_captcha.py 生成标注页并导出 JSON")
        return 2
    labels = json.loads(label_path.read_text(encoding="utf-8"))

    rows = build_features(sample_dir, labels)
    if len(rows) < 5:
        print(f"可用样本只有 {len(rows)} 个，太少（至少 5 个，建议 100+）")
        return 2

    in_dim = rows[0][0].shape[1]
    head = torch.nn.Linear(in_dim, args.dim, bias=True)
    opt = torch.optim.Adam(head.parameters(), lr=args.lr)

    for epoch in range(1, args.epochs + 1):
        total = 0.0
        for pe, ce, target in rows:
            p = torch.nn.functional.normalize(head(pe), dim=-1)   # 3 x D
            c = torch.nn.functional.normalize(head(ce), dim=-1)   # N x D
            sim = p @ c.t()                                        # 3 x N
            loss = 0.0
            for i in range(3):
                pos = sim[i, target[i]]
                neg = sim[i].clone()
                neg[target[i]] = -1e9
                loss = loss + torch.clamp(args.margin - pos + neg.max(), min=0.0)
            opt.zero_grad()
            loss.backward()
            opt.step()
            total += float(loss)
        if epoch % 50 == 0 or epoch == 1:
            print(f"epoch {epoch:4d}  loss={total / len(rows):.4f}")

    out = sample_dir / "head.pt"
    torch.save({"weight": head.weight.detach(), "bias": head.bias.detach(), "dim": args.dim}, out)
    print(f"saved {out}")

    # 训练集准确率（看是否真的学到了，不是看 loss）
    correct = total_n = 0
    with torch.no_grad():
        for pe, ce, target in rows:
            p = torch.nn.functional.normalize(head(pe), dim=-1)
            c = torch.nn.functional.normalize(head(ce), dim=-1)
            pred = (p @ c.t()).argmax(dim=1).tolist()
            for i in range(3):
                total_n += 1
                correct += int(pred[i] == target[i])
    print(f"train top-1: {correct}/{total_n} = {correct / max(1, total_n):.1%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
