"""给 Settings 侧边栏补两个页签：Poe 号池、MoonAI。

DeepAI Code 页里原来塞着这两块，现在各占一个页签。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

TABS = [
    ("admin:poe", "Poe 号池", "PoePanel", "Pools"),
    ("admin:moonai", "MoonAI", "MoonAIPanel", "Pools"),
]


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "admin:poe" in t:
        print("已存在，跳过:", path)
        return

    # 1) import
    anchor_import = "import AdminPoolsPage from '$lib/components/admin/Settings/AdminPoolsPage.svelte';"
    assert anchor_import in t, f"import 锚点缺失: {path}"
    extra_import = "\n".join(
        f"import {component} from '$lib/components/admin/Settings/{component}.svelte';"
        for _, _, component, _ in TABS
    )
    t = t.replace(anchor_import, anchor_import + "\n" + extra_import, 1)

    # 2) adminSettings 数组：插在最后一个池页签之后
    anchor_settings = """		{
			id: 'admin:session-pools',
			titleKey: 'settings.admin.session-pools.title',
			title: $i18n.t('会话池'),
			searchPrefixes: ['settings.admin.session-pools.']
		},"""
    assert anchor_settings in t, f"adminSettings 锚点缺失: {path}"
    extra_settings = "\n".join(
        f"""		{{
			id: '{tab_id}',
			titleKey: 'settings.admin.{tab_id.split(':')[1]}.title',
			title: $i18n.t('{label}'),
			searchPrefixes: ['settings.admin.{tab_id.split(':')[1]}.']
		}},"""
        for tab_id, label, _, _ in TABS
    )
    t = t.replace(anchor_settings, anchor_settings + "\n" + extra_settings, 1)

    # 3) 分组
    anchor_group = "\t\t'admin:session-pools': $i18n.t('Pools'),"
    assert anchor_group in t, f"分组锚点缺失: {path}"
    extra_group = "\n".join(f"\t\t'{tab_id}': $i18n.t('{group}')," for tab_id, _, _, group in TABS)
    t = t.replace(anchor_group, anchor_group + "\n" + extra_group, 1)

    # 4) 渲染分支
    anchor_branch = """			{:else if selectedTab === 'admin:session-pools'}
				<AdminPoolsPage kind="session-pool" embedded />"""
    assert anchor_branch in t, f"分支锚点缺失: {path}"
    extra_branch = "\n".join(
        f"""			{{:else if selectedTab === '{tab_id}'}}
				<{component} />"""
        for tab_id, _, component, _ in TABS
    )
    t = t.replace(anchor_branch, anchor_branch + "\n" + extra_branch, 1)

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加页签:", path)


for root in ROOTS:
    target = root / "lib/components/chat/SettingsModal.svelte"
    if target.exists():
        patch(target)

# 保证 patches 与 vendor 一致
v = Path("vendor/open-webui/src/lib/components/chat/SettingsModal.svelte")
p = Path("patches/files/src/lib/components/chat/SettingsModal.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")