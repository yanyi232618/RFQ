# RFQ Market Making System

RFQ（Request For Quote）做市模拟系统。模拟做市商接收 taker 询价、生成 bid/ask 报价、执行成交、对冲风险并计算盈亏的完整流程。

## 环境要求

- Python 3.10+
- 无额外依赖（标准库即可运行）

## 阶段 1：本地模拟

```bash
# 使用 mock 数据运行 10 轮模拟
python main.py

# 指定轮数和随机种子（可复现）
python main.py --rounds 20 --seed 42

# 调整 spread 参数
python main.py --spread 50 --rounds 10

# 查看详细日志
python main.py --log-level DEBUG --rounds 3
```

## 阶段 2：接入 Binance 实盘对冲

### 准备 API Key

1. 前往 [Binance Spot Testnet](https://testnet.binance.vision/)，用 GitHub 登录
2. 生成 HMAC_SHA256 类型的 API Key
3. 设置环境变量：

```bash
export BINANCE_TESTNET_API_KEY="your_api_key"
export BINANCE_TESTNET_API_SECRET="your_api_secret"
```

### 运行

```bash
# Dry-run：使用真实行情，但不下真实订单（验证连通性）
python main_stage2.py --dry-run --rounds 3

# 真实对冲（Testnet，虚拟资金）
python main_stage2.py --rounds 3

# 也可直接传 key（不推荐，会留在 shell history 中）
python main_stage2.py --rounds 3 \
  --api-key "your_key" \
  --api-secret "your_secret"

# 生产环境（⚠️ 真实资金，极度小心）
python main_stage2.py --rounds 1 --production
```

### 关键参数

| 参数 | 默认值 | 说明 |
|-----|-------|------|
| `--rounds` | 3 | 模拟的 RFQ 轮数 |
| `--spread` | 30 | 基础 spread (basis points) |
| `--dry-run` | false | 真实行情 + 模拟对冲 |
| `--production` | false | 使用生产环境（有 5 秒确认倒计时） |
| `--seed` | 无 | 随机种子 |
| `--log-level` | INFO | 日志级别 |

## 运行测试

```bash
# 全部测试（34 cases）
python -m unittest tests.test_core tests.test_stage2 -v

# 仅阶段 1
python -m unittest tests.test_core -v

# 仅阶段 2
python -m unittest tests.test_stage2 -v
```

## 对冲失败测试

主动制造三种失败场景，验证异常处理：

```bash
python test_hedge_failures.py
```

会依次触发 MIN_NOTIONAL 违规、min_qty 不足、签名错误，并验证系统正确捕获每种错误。

## 真实小额端到端验证

Testnet 跑通后，用真实 Binance 账户做最小量级验证：

```bash
python main_stage2.py --rounds 1 --production \
  --api-key "YOUR_REAL_KEY" \
  --api-secret "YOUR_REAL_SECRET"
```

注意：生产模式启动时有 5 秒倒计时，Ctrl+C 可取消。交易量控制在 0.05-0.3 BNB。

## 日志样例

`examples/stage2_testnet_run.log` 包含一次完整的 testnet 对冲运行日志。

## 文档

- [DESIGN.md](DESIGN.md) — 系统设计、报价/对冲逻辑、复盘问题解答、风险分析
