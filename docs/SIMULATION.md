# 全链路演练：注册 → 入池 → 出 Key → 反代 → 观测 → 回收

> 不用真账号，也能证明链路是通的。两套东西：
>
> | 命令 | 是什么 |
> | --- | --- |
> | `npm run simulate` | 人看的清单，74 项逐条打勾 |
> | `npm run test:full` | CI 用的断言（9 条用例） |

## 一、为什么要模拟

真注册需要邮箱和验证码（P0 卡点），在拿到凭据之前，
**"代码到底通不通"不能靠猜**。所以造一个本地 mock 上游：

```js
// scripts/simulate-full-loop.mjs
process.env.DEEPAI_RELAY_MOCK = "http://127.0.0.1:<port>";
```

`defineLine` 看到这个变量就把 `apiBase` 指过去，路径约定 `<mock>/<line>/v1/*`。
**正常跑不会生效**，只有显式设置才走 mock。

这样每一条线都能收到"假上游"的真实 HTTP 响应，而不是被 stub 函数糊弄。

## 二、演练覆盖的 74 项

### 10 条 OpenAI 兼容线（每线 6 项 = 60 项）

| 步骤 | 验什么 |
| --- | --- |
| 入池 | `POST /api/admin/<id>/pool/import` 返回 201，签发 `sk-dcg-` |
| 反代 | 用刚签发的 Key 调 `/<id>/v1/models` → 200，mock 收到请求 |
| 统计 | `status.pool.requests >= 1` |
| 导出 | `pool/export?format=jsonl` 返回文件路径 |
| 下载 | `pool/export?format=keys&download=1` 有内容（匿名线允许为空） |
| 回收 | `DELETE pool/<id>` 之后池子回到 0 |

**额外断言**（在 `tests/full-loop-sim.test.mjs` 里）：

- 上游收到的 `Authorization` 必须等于池里的上游 Key
- 匿名线（kilo / pollinations）**不能**带 `Authorization`
- 请求路径**不能出现双斜杠**（这是之前真踩过的 bug）
- 池视图**不能泄露**上游 Key 明文

### 2 条注册机线（每线 3 项 = 6 项）

| 步骤 | 验什么 |
| --- | --- |
| 入池 | `POST /api/admin/registrars/<id>/pool/import` 返回 201 |
| 池查询 | `stats.accounts >= 1` |
| 导出 | `pool/export` 200 |

### 11 条其余线（每线 1 项 = 11 项）

`status / pool / keys / connect` 四个管理面全 200。

### 网关自身（5 项）

| 步骤 | 结果 |
| --- | --- |
| Key 签发 | `sk-dcg-…` |
| Key 列表 | 11 把 |
| Key 吊销 | `POST /api/admin/keys/<id>/revoke` → 200 |
| 注册前置报告 | `4/21 就绪` |
| 就绪探针 | `/readyz` 200 |
| Prometheus 指标 | 58 行 |

## 三、注册流程也单独仿真了

`tests/register-loop-sim.test.mjs` 用一个假 Python worker
（写 `tools/…/agnes_reg/__main__.py` 打印 JSON 事件）走完整条注册链：

```
{"type":"start","count":2,"concurrency":1}
{"type":"attempt","email":"sim0@mock.local"}
{"type":"account","account":{"email":"sim0@mock.local","apiKey":"sk-sim-0"}}
{"type":"done","created":2}
```

断言：

1. `POST /register` 返回 202，任务是 `running`
2. 轮询到 `done`，`created == 2`
3. 池里 `total == 2`、`keys == 2`
4. 日志里能看到 `worker 启动` 和 `+ sim0@mock.local`
5. **日志不能打印上游 Key 明文**（`sk-sim-` 不能出现）
6. 产出的号能直接查到可用 Key
7. 重复启动 → 409
8. worker 不存在 → 400（不是 500），错误信息可读

## 四、实跑结果

```
=============================================================
全链路演练结果
=============================================================
✓ 线列表             21 条
✓ agnes 反代        /agnes/v1/models
✓ agnes 统计        requests=1
✓ agnes 导出        file ok
✓ agnes 下载        96 字节
✓ agnes 回收        剩余 0
...（10 条线 × 6 项）
✓ cleverai 管理面    status/pool/keys/connect 全 200
...（11 条线）
✓ aws 入池          HTTP 201
✓ aws 池查询         1 个
✓ aws 导出          HTTP 200
✓ apple 入池        HTTP 201
✓ Key 签发          sk-dcg-xxx
✓ Key 吊销          HTTP 200
✓ 注册前置报告          4/21 就绪
✓ 就绪探针            HTTP 200
✓ Prometheus 指标   58 行
-------------------------------------------------------------
74/74 通过，链路闭合 ✓
```

## 五、这套东西证明了什么、没证明什么

**证明了**（除了"真去注册"之外全部闭合）：

- 路由对：每条线的 `/<line>/v1/*` 都能命中，没有双斜杠、没有串线
- 鉴权对：网关 Key 能过，上游拿到的是池里那个 Key，匿名线不带 Key
- 数据对：入池 → 池计数 → 统计 → 导出 → 删号，每个环节数字都对得上
- 脱敏对：池视图和日志都不泄露上游 Key
- 错误路径对：上游 401 原样透传 + `X-Line-Account` 能定位账号
- 运维面对：readyz / metrics / 前置报告都工作

**没证明**（需要真凭据）：

- 真实上游的注册流程（Turnstile、邮箱收码、手机验证）
- 真实上游的模型回复（kilo 已用真 Key 验证过一次，其余线池子空）
- 长时间运行的稳定性（限流、token 过期、Key 轮换）

## 六、怎么跑

```bash
npm run simulate        # 打印 74 项清单
npm run test:full       # 断言版（9 条用例）
node --test tests/full-loop-sim.test.mjs      # 只跑反代闭环
node --test tests/register-loop-sim.test.mjs  # 只跑注册闭环
```
