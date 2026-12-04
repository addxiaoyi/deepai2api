"""把打码平台拿到的票据注入「页面自己发出的请求」。

为什么不能在外部用 httpx 提交：
    agnes 和 cerebras 都验证过 —— 票是真的（腾讯 tr03…、Google 2446 字符），
    但站点照样拒。原因是票只是「人已通过验证」的凭证，站点还要看**发起请求那一方**
    的 cookie、CSRF、UA、指纹。httpx 没有这些，票再真也没用。

做法：不替页面发请求，而是给页面的 fetch / XMLHttpRequest 打补丁 ——
页面自己发请求时（带着它所有的 cookie 和头），我们按规则往 URL 或 header 里塞票据。

用法：
    rules = [
        {"match": "/api/verification", "query": {"ticket": T, "randstr": R}},
        {"match": "/api/auth/sign-up/email", "header": {"x-captcha-response": TOK}},
    ]
    page.add_init_script(build_init_script(rules))
    # 之后正常操作页面即可
"""

from __future__ import annotations

import json
from typing import Any


def build_init_script(rules: list[dict[str, Any]]) -> str:
    """生成一段 patch fetch + XHR 的 JS，规则由 Python 侧传入。"""
    payload = json.dumps(rules, ensure_ascii=False)
    return f"""
(() => {{
  const RULES = {payload};
  const apply = (url, headers) => {{
    let out = url;
    for (const r of RULES) {{
      if (!out.includes(r.match)) continue;
      // 1) 往 query 里补参数
      if (r.query) {{
        const u = new URL(out, location.href);
        for (const [k, v] of Object.entries(r.query)) u.searchParams.set(k, v);
        out = u.toString();
      }}
      // 2) 往 header 里补字段（大小写不敏感，直接 set）
      if (r.header && headers) {{
        for (const [k, v] of Object.entries(r.header)) {{
          try {{ headers.set(k, v); }} catch (e) {{ headers[k] = v; }}
        }}
      }}
    }}
    return out;
  }};

  // ---- fetch ----
  const origFetch = window.fetch;
  window.fetch = function(input, init) {{
    try {{
      const isReq = input instanceof Request;
      const url = isReq ? input.url : String(input);
      const headers = new Headers((init && init.headers) || (isReq ? input.headers : undefined) || {{}});
      const next = apply(url, headers);
      if (isReq && next === url) return origFetch.call(this, input, init);
      const merged = Object.assign({{}}, init || {{}}, {{ headers }});
      return origFetch.call(this, next, merged);
    }} catch (e) {{
      return origFetch.apply(this, arguments);
    }}
  }};

  // ---- XMLHttpRequest ----
  const origOpen = XMLHttpRequest.prototype.open;
  const origSetHeader = XMLHttpRequest.prototype.setRequestHeader;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url) {{
    this.__dcgUrl = apply(String(url), null);
    return origOpen.apply(this, [method, this.__dcgUrl].concat([].slice.call(arguments, 2)));
  }};
  XMLHttpRequest.prototype.setRequestHeader = function(k, v) {{
    const rule = RULES.find(r => r.header && String(this.__dcgUrl || "").includes(r.match));
    if (rule && rule.header[k]) v = rule.header[k];
    return origSetHeader.call(this, k, v);
  }};
  XMLHttpRequest.prototype.send = function() {{
    const rule = RULES.find(r => r.header && String(this.__dcgUrl || "").includes(r.match));
    if (rule) {{
      for (const [k, v] of Object.entries(rule.header)) {{
        try {{ origSetHeader.call(this, k, v); }} catch (e) {{}}
      }}
    }}
    return origSend.apply(this, arguments);
  }};

  window.__dcgInjected = true;
}})();
"""


def inject(page, rules: list[dict[str, Any]]) -> bool:
    """把规则装进页面。返回页面里是否成功打上补丁。"""
    page.add_init_script(build_init_script(rules))
    try:
        return bool(page.evaluate("() => Boolean(window.__dcgInjected)"))
    except Exception:  # noqa: BLE001
        return False