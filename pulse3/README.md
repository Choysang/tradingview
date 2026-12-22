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

同花顺命令行任务共用 `PULSE_HITHINK_LEDGER`，按北京时间每天最多预留 `PULSE_HITHINK_DAILY_CAP` 次请求，默认 600 次。签名下载、跳转也计入。首次阻断后同日后续进程停止请求。先用不带 `--ping` 的 `status` 核查覆盖日期和上次归档，再选择恢复方式。

- 已归档的日线和复权事件可通过 `uv run python -m pulse.workers.hithink restore-dumps --bars-sha256 <日线哈希> --adj-sha256 <复权事件哈希>` 离线合并。恢复与日常同步应错开执行。合并按代码和交易日去重，冲突以本次导入为准，保留最近一次历史导入的摘要。历史包的导入时间不能倒填为历史决策时点。
- `backfill-history --before YYYY-MM-DD --max-days N` 仅处理截至指定日之前的历史交易日，按最近日期优先。逐日保存进度，出现异常时核查已归档结果再处理。不要用历史收盘数据代替实时采样。
- 仅补全空白交易日时增加 `--verified`，每批 1 至 40 日。先检查原始日线和 5 GiB 磁盘余量，再分批暂存，核对涨跌停和炸板池价格、覆盖日期和原表完整性后才发布。中断会保留 `hithink/backfill-pending.jsonl` 及已归档原文，核对回执前不得重发。Windows 的 `run_hithink.ps1 -Mode recovery -Before YYYY-MM-DD -MaxDays 40` 最多使用共享账本当天前 350 次请求，遵守已有更低上限。可用 `switches/hithink_backfill.off` 单独暂停下一批。
- 周任务使用 `uv run python -m pulse.workers.refdata listings --source hithink` 从本地生成上市清单，要求同一快照、沪深两市覆盖且不超过 7 天。旧接口收到阻断时停止，不自动转向其他网络源。

## Windows 存储维护

`uv run python -m pulse.workers.storage` 只查看目录统计。部署脚本会注册缺少的维护任务，保留已有排程。默认每日 04:10 低优先级压缩超过 24 小时的原始文本，跳过已由 WOF 管理或物理占用已低于原长度一半的文件，按实际占用差额计量，只处理 16 KiB 到 1 MiB 的内容寻址文件，每次最多 20 分钟、30,000 个文件。压缩前后校验 SHA-256、文件身份和修改时间。正常日按上次时间窗口推进，每 30 天重新核查一次全库。周日 03:00 运行湖库垃圾回收和数据库维护。创建 `switches/maintenance.off` 可暂停下一次运行。

巡检在可用空间低于 10 GiB 或预计不足 7 天触及 5 GiB 预留线时提醒。预测基于最近一周的净可用空间变化，至少需要跨两天的观测。原始证据和已发布快照持续累积，需根据净增长安排扩容或独立归档。

## 模型调用额度

Gemini 4 Neon 使用 `gemini-4-neon` 和默认 `xhigh`。Windows 下可用 `switches/gemini.off` 停用。能读取凭据只代表配置有效，收到 HTTP 402 后须核对服务商的计费和额度。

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
