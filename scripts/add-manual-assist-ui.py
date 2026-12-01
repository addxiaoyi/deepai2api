"""在 RegisterSetup 里加「人工辅助」面板。

三块：
  1. 短信通道（5sim / sms-activate / smspool / 手工）+ 余额
  2. DeepAI 社交登录：粘贴 Google 账号（email:password[:totp]）→ 一键开跑
  3. Gitee AI：粘贴 token → 入池

目标是把"必须人工"的步骤从"翻文档改代码"降到"填个框、点一下"。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOTS = [Path("patches/files/src"), Path("vendor/open-webui/src")]

SCRIPT_STATE_OLD = """	let policy: any = null;"""
SCRIPT_STATE_NEW = """	let policy: any = null;
	let sms: any = null;
	let smsBalance: any = null;
	let socialAccounts = '';
	let socialProvider = 'google';
	let socialBusy = false;
	let giteeToken = '';
	let giteeBusy = false;"""

LOAD_OLD = """			try {
				policy = await getMailPolicy(token());
			} catch {
				policy = null;
			}"""
LOAD_NEW = """			try {
				policy = await getMailPolicy(token());
			} catch {
				policy = null;
			}
			try {
				sms = await getSmsConfig(token());
			} catch {
				sms = null;
			}"""

FUNCS_ANCHOR = """	onMount(load);"""
FUNCS = """	async function saveSms() {
		try {
			await saveSmsConfig(token(), {
				provider: sms?.provider || '5sim',
				api_key: '',
				country: '',
				operator: ''
			});
			toast.success('短信通道已保存');
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '保存失败');
		}
	}

	async function checkSmsBalance() {
		try {
			smsBalance = await getSmsBalance(token());
			if (smsBalance?.ok) toast.success(`余额：${smsBalance.balance} ${smsBalance.currency ?? ''}`);
			else toast.error(smsBalance?.error ?? '查询失败');
		} catch (err: any) {
			toast.error(err?.message ?? '查询失败');
		}
	}

	async function startSocial() {
		const accounts = socialAccounts
			.split('\\n')
			.map((line) => line.trim())
			.filter(Boolean);
		if (!accounts.length) {
			toast.error('先粘贴 Google 账号（email:password[:totp]）');
			return;
		}
		socialBusy = true;
		try {
			await startSocialRegister(token(), { provider: socialProvider, accounts });
			toast.success('社交注册任务已启动');
		} catch (err: any) {
			toast.error(err?.message ?? '启动失败');
		}
		socialBusy = false;
	}

	async function importGitee() {
		if (!giteeToken.trim()) {
			toast.error('先粘贴 Gitee token');
			return;
		}
		giteeBusy = true;
		try {
			await importLineAccount(token(), 'giteeai', { email: 'gitee@local', apiKey: giteeToken.trim() });
			toast.success('已入池');
			giteeToken = '';
			await load();
		} catch (err: any) {
			toast.error(err?.message ?? '导入失败');
		}
		giteeBusy = false;
	}

	onMount(load);"""

PANEL = """
	<div class="rounded-lg border border-gray-200 p-4 dark:border-gray-800">
		<div class="mb-3 font-medium">人工辅助</div>
		<div class="mb-3 text-xs text-gray-500 dark:text-gray-400">
			这几步上游要求真人，但可以压缩成「填框 + 点一下」。
		</div>

		<!-- 短信通道 -->
		<div class="mb-4 rounded border border-gray-200 p-3 dark:border-gray-800">
			<div class="mb-2 flex flex-wrap items-center gap-2 text-xs">
				<span class="font-medium">短信通道（poe / aws / apple）</span>
				{#if sms?.configured}
					<span class="text-emerald-600">已配置 · {sms.provider}</span>
				{:else}
					<span class="text-amber-600">未配置</span>
				{/if}
			</div>
			<div class="grid gap-2 text-xs md:grid-cols-3">
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">平台</span>
					<select class="rounded border px-2 py-1 dark:bg-gray-900" bind:value={sms.provider}>
						{#each sms?.providers ?? [] as item}
							<option value={item.id}>{item.label}</option>
						{/each}
					</select>
				</label>
				<label class="flex flex-col gap-1 md:col-span-2">
					<span class="text-gray-500">API Key（留空表示不改）</span>
					<input
						type="password"
						class="rounded border px-2 py-1 dark:bg-gray-900"
						placeholder={sms?.detail?.hasKey ? `${sms.detail.keyPreview}（已配置）` : '粘贴 key'}
						on:input={(event) => (sms.apiKeyInput = event.currentTarget.value)}
					/>
				</label>
			</div>
			<div class="mt-2 flex flex-wrap gap-2 text-xs">
				<button
					class="rounded bg-blue-600 px-2 py-1 text-white hover:bg-blue-700"
					on:click={async () => {
						try {
							await saveSmsConfig(token(), {
								provider: sms?.provider || '5sim',
								api_key: sms?.apiKeyInput || ''
							});
							toast.success('已保存');
							await load();
						} catch (err: any) {
							toast.error(err?.message ?? '保存失败');
						}
					}}>保存</button
				>
				<button
					class="rounded bg-gray-200 px-2 py-1 hover:bg-gray-300 dark:bg-gray-800 dark:hover:bg-gray-700"
					on:click={checkSmsBalance}>查余额</button
				>
				{#if smsBalance?.ok}
					<span class="text-gray-500">余额 {smsBalance.balance} {smsBalance.currency}</span>
				{/if}
			</div>
		</div>

		<!-- DeepAI 社交登录 -->
		<div class="mb-4 rounded border border-gray-200 p-3 dark:border-gray-800">
			<div class="mb-2 text-xs font-medium">DeepAI 社交登录（只认 Google / Apple）</div>
			<div class="mb-2 grid gap-2 text-xs md:grid-cols-4">
				<label class="flex flex-col gap-1">
					<span class="text-gray-500">类型</span>
					<select class="rounded border px-2 py-1 dark:bg-gray-900" bind:value={socialProvider}>
						<option value="google">Google</option>
						<option value="apple">Apple</option>
					</select>
				</label>
				<label class="flex flex-col gap-1 md:col-span-3">
					<span class="text-gray-500">账号（一行一个：email:password[:totp]）</span>
					<textarea
						class="h-20 rounded border px-2 py-1 font-mono dark:bg-gray-900"
						bind:value={socialAccounts}
						placeholder="me@gmail.com:password"
					/>
				</label>
			</div>
			<button
				class="rounded bg-blue-600 px-3 py-1 text-xs text-white hover:bg-blue-700 disabled:opacity-50"
				on:click={startSocial}
				disabled={socialBusy}>{socialBusy ? '启动中…' : '开始社交注册'}</button
			>
		</div>

		<!-- Gitee AI -->
		<div class="rounded border border-gray-200 p-3 dark:border-gray-800">
			<div class="mb-2 text-xs font-medium">Gitee AI（没有注册机，只能导入 token）</div>
			<div class="flex flex-wrap items-end gap-2 text-xs">
				<label class="flex min-w-[240px] flex-1 flex-col gap-1">
					<span class="text-gray-500">个人令牌</span>
					<input
						type="password"
						class="rounded border px-2 py-1 font-mono dark:bg-gray-900"
						bind:value={giteeToken}
						placeholder="gitee token"
					/>
				</label>
				<button
					class="rounded bg-blue-600 px-3 py-1 text-white hover:bg-blue-700 disabled:opacity-50"
					on:click={importGitee}
					disabled={giteeBusy}>{giteeBusy ? '导入中…' : '导入号池'}</button
				>
			</div>
		</div>
	</div>
"""


def patch(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in raw else "\n"
    t = raw.replace("\r\n", "\n")

    if "人工辅助" in t:
        print("已存在:", path)
        return

    assert SCRIPT_STATE_OLD in t, f"state 锚点缺失: {path}"
    t = t.replace(SCRIPT_STATE_OLD, SCRIPT_STATE_NEW, 1)

    assert LOAD_OLD in t, f"load 锚点缺失: {path}"
    t = t.replace(LOAD_OLD, LOAD_NEW, 1)

    assert FUNCS_ANCHOR in t, f"onMount 锚点缺失: {path}"
    t = t.replace(FUNCS_ANCHOR, FUNCS, 1)

    old_import = """		probeMailhub,
		getMailPolicy
	} from '$lib/apis/deepai';"""
    new_import = """		probeMailhub,
		getMailPolicy,
		getSmsConfig,
		saveSmsConfig,
		getSmsBalance,
		startSocialRegister,
		importLineAccount
	} from '$lib/apis/deepai';"""
    assert old_import in t, f"import 锚点缺失: {path}"
    t = t.replace(old_import, new_import, 1)

    # 插在邮箱配置卡片之后（文件末尾前）
    tail_marker = "</div>\n"
    index = t.rstrip().rfind("</div>")
    assert index > 0
    t = t[:index] + PANEL.strip() + "\n" + t[index:]

    path.write_text(t.replace("\n", eol), encoding="utf-8")
    print("已加人工辅助面板:", path)


for root in ROOTS:
    target = root / "lib/components/admin/Settings/RegisterSetup.svelte"
    if target.exists():
        patch(target)

v = Path("vendor/open-webui/src/lib/components/admin/Settings/RegisterSetup.svelte")
p = Path("patches/files/src/lib/components/admin/Settings/RegisterSetup.svelte")
if v.exists():
    shutil.copy2(v, p)
    print("已同步 patches")
