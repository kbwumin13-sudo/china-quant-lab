# 本地 A 股量化信号看板

这是一个面向本地研究的 A 股数据、回测和策略信号系统。它提供全市场涨跌看板、PB + ROE 信号、手工持仓管理、回测结果和数据健康状态。

信号是可解释的研究输出，不是确定性预测，不连接券商，也不会自动修改持仓。行情或历史估值过期时，系统统一返回 `NO_DATA`。

## 安装

需要 Python 3.11-3.14 和 Node.js 20 以上版本。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev,kronos]"

cd web
npm install
npm run build
cd ..
```

## 启动看板

```bash
source .venv/bin/activate
quant-framework dashboard
```

浏览器访问 `http://127.0.0.1:8000`。默认行为：

- 交易时段每 15 秒尝试批量刷新全 A 股行情。
- 行情超过 45 秒时标记为过期，不产生新的买卖信号。
- 公共行情源不可用时保留上一份快照；首次启动则通过 DuckDB 读取本地估值 Parquet 的最后收盘价，并明确标记为 `local-cache`。
- 持仓保存在 `data/dashboard/dashboard.sqlite3`，只能通过看板或 API 手工修改。
- Kronos 每 5 分钟检查一次已跟踪股票；交易日推进后自动滚动日线、信号与预测，同一数据版本命中缓存，不重复下载或推理。

首次运行 Kronos 会从 Hugging Face 下载固定版本的模型和 tokenizer。模型文件进入用户缓存，不写入仓库；也可把已校验的 `config.json` 和 `model.safetensors` 分别放入 `data/models/kronos/{model,tokenizer}`，或用 `QUANT_KRONOS_HOME` 指定该目录。Apple Silicon 默认使用 MPS，亦可通过 `QUANT_KRONOS_DEVICE=cpu` 强制使用 CPU。

开发前端时可分别启动 API 和 Vite：

```bash
quant-framework dashboard --no-auto-refresh --port 8000
cd web && npm run dev
```

## 策略规则

默认 PB + ROE 信号参数统一为：

- PB 历史窗口：500 个有效交易日。
- PB 买入下轨：500 日均值减 `0.8` 倍标准差。
- ROE 买入阈值：大于 10%。
- 卖出条件：持仓 PB 回到中轨，或 ROE 低于 5%。
- 信号状态：`BUY`、`SELL`、`HOLD`、`WATCH`、`NO_DATA`。

全 A 股均可展示实时涨跌；只有历史 PB 和 ROE 完整、数据截止日有效的股票才进入信号覆盖范围。停牌、过期行情、无有效价格和数据不足都会触发风险闸门。

## 数据和回测

全市场采集数据会直接接入技术策略回测。证券代码支持 `000001`、
`sz.000001` 和 `sz_000001` 三种格式，回测会自动过滤停牌与无效行情：

```bash
quant-framework backtest --symbol 000001 --start-date 2020-01-01 --end-date 2024-12-31
quant-framework backtest --strategy turtle --symbol 000001 --start-date 2020-01-01 --end-date 2024-12-31
```

旧的单标的下载缓存仍然兼容，下载和回测时需显式使用同一目录：

```bash
quant-framework download --symbol 000001 --start-date 2020-01-01 --end-date 2024-12-31
quant-framework backtest --symbol 000001 --start-date 2020-01-01 --end-date 2024-12-31 \
  --data-dir data/raw/daily
```

也可以直接组合 YAML 中的策略、仓位和执行模块：

```bash
quant-framework backtest --config configs/ma_cross.yaml
```

配置职责彼此独立。更换 `strategy.name` 只改变信号与交易规则，更换
`portfolio.name` 只改变仓位算法，`execution` 统一管理初始资金、手续费和滑点：

```yaml
execution:
  cash: 100000
  commission: 0.0003
  slippage: 0.0001
strategy:
  name: ma_cross
  params:
    short_window: 20
    long_window: 60
portfolio:
  name: fixed_fraction
  params:
    fraction: 0.95
```

内置仓位模块包括固定现金比例 `fixed_fraction` 和按 ATR 风险预算的
`atr_risk`。原有命令行策略参数仍然兼容。

采集 `2015-01-01` 至最近完成交易日的沪深全 A 股历史数据：

```bash
quant-framework acquire --start-date 2015-01-01 --end-date auto \
  --universe all-a --pilot-size 20 --workers 2 --resume
python valuation_strategy.py --period 500 --std-dev-multiplier 0.8
```

采集层使用 SQLite 保存任务、季度请求和断点状态，Parquet 保存证券主表及逐股票日线，DuckDB 提供统一查询目录。每次写入都先完成结构与时序校验，再原子替换正式文件。前复权历史按完整区间替换，避免不同复权基准被增量拼接。

首轮先试采 20 只长期上市、新股、科创板、创业板和退市样本；全部通过质量门禁后自动继续全量。ROE 使用真实公告日 `pubDate` 向后合并，停牌记录保留在数据层并由回测读取层过滤。北交所暂不在统一数据源覆盖范围内，采集报告会明确记录该限制。

可重复指定股票进行定向采集，或仅重试 SQLite 中的失败任务：

```bash
quant-framework acquire --symbol sh.600000 --symbol sz.000001 --resume
quant-framework acquire --retry-failed --resume
```

旧入口 `python data_scanner.py ...` 仍会转发到新采集命令，但不再生成新的估值 CSV。

## 每日滚动预测与建议

Kronos 使用最近 256 个有效交易日的 OHLCVA 数据预测未来 5 个上交所交易日。预测结果按“股票 + 数据截止日 + 模型版本 + 窗口”写入 SQLite，因此每天保留独立快照，可按历史日期回看；输入哈希确保补数后会重新计算，也避免未来数据进入历史预测。

先更新选定股票日线，再生成当日建议：

```bash
quant-framework daily-roll \
  --symbol 000001 --symbol 600000 --symbol 600036 --symbol 600519 \
  --limit 4 --horizon 5 --lookback 256 --engine kronos
```

首次用这条命令确定跟踪股票。看板进程随后每 5 分钟做一次幂等检查：只有已跟踪股票的价格日线早于最近完成交易日时才联网更新，成功后同步收盘快照、PB + ROE 信号和 Kronos 预测；同一交易日不会重复下载。

`daily-roll` 通过 AkShare 新浪源完整重拉前复权日线，不能把未复权实时价增量拼入模型历史；新浪不可用时才尝试东方财富。另取同区间未复权价格，以最近已知点时 PB/PE 为锚按价格比率延展每日估值，ROE 沿用最近已披露值并保留原 `pubDate/statDate`，不会引入尚未披露的财务信息。目标交易日、原始价格锚或因子任一缺失时任务降级并返回 `NO_DATA`。季度报告发布后仍应运行 `acquire --resume` 更新新的财务锚点。

已有最新日线时可只做预测，或复现某个历史截面的结果：

```bash
quant-framework forecast --limit 20 --engine auto
quant-framework forecast --symbol 600000 --as-of 2026-07-13 --force --engine kronos
```

`auto` 模式在 Kronos 不可用时显示确定性基线，但明确标为降级且只返回 `WATCH`，不会把降级结果包装成买卖建议。日线没有更新到最近完成交易日时统一返回 `NO_DATA`。模型输出与 PB + ROE 信号共同形成研究建议，仍不连接券商、不自动下单。

## API

- `GET /api/market`：分页、搜索、排序和行情/信号筛选。
- `GET /api/stocks/{code}`：行情、PB 通道、ROE 和历史序列。
- `GET /api/signals`：策略信号列表。
- `GET /api/recommendations`：最新或指定历史截面的量化建议。
- `POST /api/forecasts/refresh`：按股票、窗口和预测周期刷新每日预测。
- `GET /api/forecasts/{code}/history`：读取股票的每日版本化预测快照。
- `GET/POST/PATCH/DELETE /api/portfolio`：手工持仓。
- `GET /api/backtests`：已有回测指标。
- `GET /api/system/status`：覆盖率、过期数量和刷新任务。
- `POST /api/system/refresh`：立即尝试刷新行情。

交互式接口文档位于 `http://127.0.0.1:8000/docs`。

## 验证

```bash
source .venv/bin/activate
pytest -q

cd web
npm run typecheck
npm test
npm run build
```

## 结构

```text
src/quant_framework/
  analysis/      绩效与统计验证
  backtest/      Backtrader 运行器
  dashboard/     FastAPI、SQLite、行情与看板应用服务
  data/          数据源、SQLite 采集状态、DuckDB 查询层与 Parquet 仓储
  domain/        行情、信号、持仓和风险规则
  execution/     Broker 资金与交易成本配置
  forecasting/   Kronos 推理、每日快照、缓存和量化建议
  portfolio/     可替换的仓位分配策略
  strategies/    技术策略
  workflows/     估值数据、PB+ROE 回测和旧邮件监控兼容流程
web/             React + TypeScript 深色交易台
tests/           无网络依赖的回归与 API 测试
```

Kronos 推理代码以 MIT 许可证从上游固定提交 vendored 到 `src/quant_framework/vendor/kronos`，来源与修改说明见该目录的 `NOTICE.md`。

仅供量化研究，不构成投资建议。
