"""把 Pools.svelte 里的 6 张"线专属卡片"拆成可单独渲染的块。

Pools.svelte 1838 行，里面平铺着 6 张卡片：

    <!-- 总览 -->
    <!-- Clever AI Hub -->        Clever AI 的号池 + App Check 续期
    <!-- Gab AI -->               Gab AI 的号池
    <!-- proxyscrape 代理池 -->    代理抓取/检测/分享
    <!-- jev-ai.org Key 池 -->     JEV AI 的 Key 池与签到
    <!-- AMD 开发者云 -->          GPU 实例 + 自动刷课 + 兑换
    <!-- DeepAI：Google 登录路线 --> DeepAI 的 Google/Apple 社交登录

以前它们全挤在 /admin/pools 底部，等于"另一个 DeepAI 混合页"。

做法：给 Pools.svelte 加 `only` 属性，用 `{#if}` 包住每块；
每个 Settings 页签只传自己的 kind，于是每页只渲染一张卡片。
不传 `only` 时行为不变（总览页仍然显示全部）。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

# 锚点 → only 的取值
BLOCKS = [
    ("cleverai", "\t<!-- Clever AI Hub -->"),
    ("gabai", "\t<!-- Gab AI -->"),
    ("proxyscrape", "\t<!-- proxyscrape 代理池 -->"),
    ("jevai", "\t<!-- jev-ai.org Key 池 -->"),
    ("amd", "\t<!-- AMD 开发者云（GPU 实例 + 自动刷课） -->"),
    ("deepai-social", "\t<!-- DeepAI：Google 登录路线 -->"),
]


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "export let only" in t:
        print("已有 only，跳过:", path)
        return

    # 1) 加 prop
    anchor = "</script>"
    assert anchor in t
    if "	export let only = '';" not in t:
        t = t.replace(
            anchor,
            """	/**
	 * 只渲染某一条线的卡片（'' = 全部）。
	 * 以前 6 张卡片全挤在 /admin/pools 底部，现在每个 Settings 页签传自己的 kind，
	 * 各自只看到自己那张，语义上和"这条线"绑定。
	 */
	export let only = '';
</script>""",
            1,
        )

    # 2) 给每块包 {#if}
    for kind, mark in BLOCKS:
        assert mark in t, f"锚点缺失 {kind}: {mark!r}"
        t = t.replace(mark, f"\t{{#if !only || only === '{kind}'}}\n{mark}", 1)

    # 3) 每块结束 = 下一个锚点之前；最后一块结束在文件末尾的 </div> 前
    #    用「下一块已插入的 {#if} 之前」放 {/if}
    for index in range(1, len(BLOCKS)):
        kind, mark = BLOCKS[index]
        opened = f"\t{{#if !only || only === '{kind}'}}\n{mark}"
        t = t.replace(opened, f"\t{{/if}}\n\n{opened}", 1)

    # 最后一块的收尾
    tail = "\t</div>\n</div>"
    last_close = t.rfind("</div>")
    assert last_close > 0
    t = t[:last_close] + "\t{/if}\n" + t[last_close:]

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加 only 分块:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/Pools.svelte"
    if target.exists():
        patch(target)

# 同步
v = Path("vendor/open-webui/src/lib/components/admin/Settings/Pools.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/Pools.svelte")
if v.exists() and p.exists():
    shutil.copy2(v, p)
    print("已同步 patches")