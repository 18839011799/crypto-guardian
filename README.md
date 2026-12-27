# Crypto Guardian V3.0 — 可运行基础版

这是 V3.0 的第一阶段可部署工程：响应式网页 + FastAPI 后端 + SQLite 持久化 + Binance USDⓈ-M 公共行情采集。默认只读监控，不含自动下单。

## 已实现
- 自动扫描 Binance USDⓈ-M 24h 成交额排名靠前的 USDT 永续合约（默认 40 个）。
- 保存行情快照、OI、资金费率、近期主动买卖成交样本。
- 24h 方向概率基线演示（透明启发式，不是已训练 AI）。
- 持仓手动录入、现价估算盈亏、止盈止损参考价。
- 历史采集日志、健康检查 API。
- SQLite 文件持久化；Docker volume 持久化。

## 重要数据边界
- 当前不是“全交易所全币种”。当前数据适配器只接 Binance USDⓈ-M USDT 永续合约；后续再接 OKX、Bybit、现货和更多数据源。
- `/fapi/v1/aggTrades?limit=1000` 是最近成交样本，不等于完整小时买卖金额。界面明确标记为样本。完整小时统计需持续消费 WebSocket aggTrade 并按小时聚合，需另行实现与压测。
- OI 是合约未平仓数量字段；跨交易所汇总、统一币本位/USDT本位单位仍需适配层。
- 当前概率仅是技术演示基线，不可视为可靠预测。正式模型需存储足够历史数据、训练、时间序列验证、概率校准和滚动回测。
- 止盈止损建议当前为保守占位规则，不含 ATR、强平价、手续费、资金费率和仓位风险预算；正式版本应使用用户实际仓位与交易所规则计算。
- 真实爆仓成交、估算清算热力图、订单簿挂单、链上大额转账是不同数据类别，必须分开显示并标明来源。
- 本版本没有连接交易账户，不需要 API Key，也不会下单。

## 本地启动（电脑）
需要 Python 3.11+。

```bash
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows:
.venv\\Scripts\\activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

浏览器打开 `http://127.0.0.1:8000`。首次启动后后台会自动采集，等待约 1–2 分钟。

## Docker 部署
```bash
cp .env.example .env
docker compose up -d --build
docker compose logs -f
```
打开 `http://服务器IP:8000`。生产环境请放在 HTTPS 反向代理后，配置防火墙、访问认证和备份；不要裸露管理接口到公网。

## iPhone 使用
先在电脑或云服务器运行服务。iPhone Safari 打开服务器 HTTPS 地址，使用“分享 → 添加到主屏幕”。GitHub Pages 只能托管静态前端，不能运行本项目的 Python 采集服务和数据库。

## 配置
`.env`：
- `SCAN_INTERVAL_SECONDS=60`：后台采集间隔（建议先 60 秒，避免过度请求）。
- `MAX_SYMBOLS=40`：扫描币种数量。
- `DATABASE_PATH=data/crypto_guardian.db`：SQLite 数据库文件。

## API
- `GET /api/health`
- `GET /api/market`
- `GET /api/predictions`
- `GET /api/logs`
- `GET /api/positions`
- `POST /api/positions`
- `GET /api/positions/analysis`
- `DELETE /api/positions/{id}`
- `GET /api/flow/{symbol}`
- `GET /api/alerts`
- `POST /api/collect`

## 下一阶段开发清单
1. WebSocket 成交流持久化，形成真正完整的每小时主动买入/卖出金额。
2. OKX、Bybit 适配器与跨交易所 OI/资金费率标准化。
3. 真实爆仓历史与清算估算热力图分层展示。
4. ATR、波动率、最大亏损预算、保证金模式、强平价辅助的仓位风险引擎。
5. 解锁日历、新闻公告和链上鲸鱼事件。
6. 1h/4h/8h/12h/24h 多周期模型、滚动回测、概率校准和信号版本记录。
7. 登录、用户隔离、PostgreSQL/TimescaleDB、备份恢复、监控告警和安全加固。

## 安全
- 不要提交 `.env`、交易所密钥或个人数据到 GitHub。
- 未来若接账户，只申请只读权限；绝不启用提现权限。自动交易不在本项目当前范围内。
