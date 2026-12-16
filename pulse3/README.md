# Pulse 3

Pulse 3 是当前唯一运行版本。旧版已于 2026-11-25 退役，历史数据导入工具仍可用于已声明的快照。详见 [退役记录](docs/m6/LEGACY_RETIREMENT.md)。

**仅用于研究和学习，不构成任何投资建议。**

## 组成

| 部分 | 位置 | 说明 |
|---|---|---|
| 契约 | `src/pulse/contracts/data/` | v3 契约（31 个接口）+ 扩展契约（41 个接口），后端校验与前端类型都来自这里 |
| 数据库 | `migrations/` | PostgreSQL 18，迁移脚本按编号执行并记录校验和 |
| 数据湖 | `src/pulse/adapters/lake/` | 按内容寻址的快照文件，带目录索引 |
| 领域逻辑 | `src/pulse/domain/` | 交易规则与费用、账本、排名、特征、战法生命周期 |
| 应用服务 | `src/pulse/application/` | 数据导入、分析发布、账户、研究、情报 |
| 接口 | `src/pulse/api/` | FastAPI，路径 `/v1/...`，扩展接口 `/v1/x/...` |
| 网页 | `apps/web/` | React 19 + Vite + TanStack Query + lightweight-charts |
| 后台任务 | `src/pulse/workers/` | `ingest`（行情导入）、`intel`（新闻、公告、席位）、`analysis`（生成发布） |

## 本地运行

```bash
uv sync
uv run python -m pulse.adapters.postgres.migrate
uv run uvicorn pulse.api.app:app --host 127.0.0.1 --port 8200
```

网页依赖由 `apps/web/pnpm-lock.yaml` 锁定。在 `apps/web/` 内执行 `pnpm install --frozen-lockfile` 和 `pnpm build`，再启动上面的服务以加载构建结果。

## 每日流程（收盘后）

1. `ingest live-daily --universe`：全市场原始日线增量（新浪，每秒最多 1 次请求，约一小时）。
2. `intel news / claims / seats`：新闻、公告观点、龙虎榜席位。
3. `analysis daily`：生成当天的分析发布。原始日线覆盖不足一半时拒绝发布，并说明原因。

## 测试

```bash
uv run pytest -q
cd apps/web
pnpm typecheck
pnpm test
```

数据库测试读取 `PULSE_TEST_ADMIN_DSN`，默认连接本机 55432 端口。请使用独立的 PostgreSQL 测试实例，测试夹具会创建和删除临时数据库。无法连接时数据库测试将跳过，检查 pytest 汇总中的 skipped 数量。

## 同花顺金融数据 API（HiThink / Fuyao 本地湖库）

可通过 `pulse.workers.hithink` 将同花顺官方接口数据（Market Dumps 10 年全 A 日 K/复权事件、全 A 代码表与 1 年交易日历、真 PIT 财报、每日估值快照、涨跌停/炸板/连板统计、龙虎榜、严重异动、热榜、集合竞价、板块成分与官方快讯）落盘到本地不可变湖库（`PULSE_LAKE/hithink/datasets/*.parquet`）：

```bash
uv run python -m pulse.workers.hithink status --ping
uv run python -m pulse.workers.hithink sync-dumps --mode auto
uv run python -m pulse.workers.hithink sync-daily --with-valuations
uv run python -m pulse.workers.hithink sync-financials --period quarterly --limit 20 --max-codes 200
```

密钥读取顺序：`PULSE_HITHINK_KEY_FILE`（服务器 `C:\pulse3\secrets\hithink.key`，通过 `deploy/windows/set_hithink_key.ps1` 写入）→ `HITHINK_FINANCE_API_KEY` → 用户级 `%APPDATA%\hithink-finance\credentials.env`。停用开关为 `PULSE_HITHINK_OFF_FILE`（服务器 `C:\pulse3\switches\hithink.off`）。全链路遵循 `<= 1 req/s` 限速与首次 `429/4001` 熔断。

## 模型调用额度

实时新闻研判需启用 `PULSE_NEXUS_LLM_SWITCH` 并配置可写的 `PULSE_NEXUS_LLM_LEDGER`。选股复核使用 `PULSE_LLM_SCREENER_SWITCH_FILE` 或密钥文件同目录的 `llm_screener.enabled`，额度由 `PULSE_LLM_SCREENER_DAILY_CAP` 控制，设为 0 会停止调用。API 与 CLI 应共享同一账本路径。每次发送前先锁定并记录用量，账本损坏时停止付费调用并报告错误。

## 历史验收记录（截至 M5）

- 已完成：方案中的 M0–M4、I1–I3 与 16 张产品扩展卡片，各自的验证记录在 `docs/*/..._evidence.md`。
- M5 已做（`docs/m5/`）：
  - E01 新旧系统同一截止时点（2026-11-09）对账：证券池、价格、信号、账本逐项比较，只剩 1 只股票的差异未能解释，已单独列出。
  - E02 目标服务器上的中断恢复演练：数据库重启、接口进程被杀、数据源中断、重复构建。演练发现的 3 个问题已修复并复测通过。
  - E05 候选策略、基线和数据源健康的状态快照。
  - E04 影子前向记录已预注册，2026-11-12 开始记录。
- 需要时间才能完成：连续 10 个交易日稳定运行（M5-E03）、前向记录的 5/10/20 日观察节点（M5-E04），以及最终切换（M6，需要用户拍板）。
- 已知缺口：没有盘中逐笔的首次封板时间；换手率为估算值；部分契约字段（类型化特征值、联赛结果枚举、推送流信封）待补，需要契约负责人决定。
