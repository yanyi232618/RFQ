# DESIGN.md — RFQ Market Maker

这份实现的目标是先把 RFQ 做市的最小闭环跑通：拿到参考行情，给 taker 报 bid/ask，模拟 taker 成交，然后在 Binance 方向上做一笔反向 hedge，最后更新仓位和 PnL。

我这里选择的是最直接的现货对冲方案：RFQ 在系统内部模拟成交，hedge 在 Binance 现货侧执行。这样做的好处是方向关系和现金流比较清楚，调试成本低；缺点是它没有处理更复杂的库存优化、挂单对冲、跨市场延迟和部分成交等问题。

## 1. 运行链路

当前代码按下面的顺序执行：

1. `MarketDataProvider` 获取 BNB/USDT 的 best bid / best ask。
2. `PricingEngine` 根据 mid price、base spread 和当前 inventory 生成 RFQ quote。
3. `RFQHandler` 模拟 taker 接受报价，生成一笔 RFQ trade。
4. `PositionManager` 先记录 RFQ 对库存和现金的影响。
5. `HedgeEngine` / `LiveHedgeEngine` 根据 RFQ 方向生成反向 hedge。
6. hedge 成功后，再次更新仓位。
7. `PnLCalculator` 记录 spread income、hedge cost、realized PnL 和当前 portfolio value。

阶段 1 使用 mock 行情和模拟 hedge；阶段 2 使用 Binance REST 获取行情、symbol filters，并通过 market order 发起真实或 testnet hedge。

## 2. 报价逻辑

报价从 Binance 的 mid price 开始：

```text
mid = (best_bid + best_ask) / 2
```

基础报价是在 mid 两侧各放半个 spread：

```text
half_spread = mid * base_spread_bps / 2 / 10000
bid = mid - half_spread
ask = mid + half_spread
```

在这个基础上，我加了一个库存偏移：

```text
skew_bps = net_base_exposure * inventory_skew_factor
skew = mid * skew_bps / 10000
bid = mid - half_spread - skew
ask = mid + half_spread - skew
```

这里的 `net_base_exposure` 只表示 RFQ 交易产生的净风险，不把初始库存本身算进去。这样做是为了把“启动时就持有的资产”和“做市交易产生的新风险”分开。

库存偏移的直觉是：

- 如果现在已经 long BNB，继续买入会加大下跌风险，所以 bid 下移；同时 ask 也下移，让 taker 更容易从我这里买走 BNB，帮助我减仓。
- 如果现在 short BNB，则整体报价上移，让我更愿意买回 BNB，同时减少继续卖出 BNB 的吸引力。

不是完整的做市模型，只是一个简单的 inventory-aware quote。作用不是预测价格，而是避免库存越积越偏。

当前还有一个软库存限制：如果一笔成交会超过 long/short 上限，就把对应方向的报价变差。严格来说，真实系统里更应该直接拒绝 quote 或返回不可成交价格；我这里先保留报价，是为了在模拟流程中更容易观察系统行为。

## 3. 成交方向和 hedge 方向

RFQ 里的方向最容易搞反，所以代码里始终区分 `taker_side` 和 `mm_side`。

| Taker 行为 | 成交价 | MM 行为 | RFQ 后 MM 风险 | Hedge |
|---|---:|---|---|---|
| Taker BUY | ask | MM SELL BNB | short BNB，怕价格上涨 | BUY BNB |
| Taker SELL | bid | MM BUY BNB | long BNB，怕价格下跌 | SELL BNB |

所以 hedge 的方向和 taker 方向相同，和 MM 方向相反。

举例：taker buy 的时候，MM 把 BNB 卖给 taker，账上 BNB 变少，相当于产生了 short exposure。为了把这个风险拉平，MM 需要去 Binance 买回同等数量的 BNB。

## 4. 仓位更新

`PositionManager` 记录三类信息：

```text
base_balance       当前 BNB 数量
quote_balance      当前 USDT 数量
net_base_exposure  RFQ 带来的净 BNB 风险
```

RFQ 成交先更新一次仓位：

- MM BUY：BNB 增加，USDT 减少，`net_base_exposure` 增加。
- MM SELL：BNB 减少，USDT 增加，`net_base_exposure` 减少。

hedge 成功后再更新一次：

- Hedge BUY：BNB 增加，USDT 减少，抵消 short exposure。
- Hedge SELL：BNB 减少，USDT 增加，抵消 long exposure。

理想情况下，一笔 RFQ 和对应 hedge 都完成后，`net_base_exposure` 会回到 0。实际阶段 2 中，数量会因为 `step_size` 向下取整，所以可能留下很小的 residual exposure。

## 5. PnL 计算

我把 PnL 拆成两个视角看。

第一层是单笔 round-trip 的 realized PnL：

```text
MM SELL 后 hedge BUY:
realized_pnl = (rfq_sell_price - hedge_buy_price) * hedged_qty

MM BUY 后 hedge SELL:
realized_pnl = (hedge_sell_price - rfq_buy_price) * hedged_qty
```

这是真正锁定下来的现金流结果。

第二层是 spread income 和 hedge cost：

```text
spread_income = RFQ 成交价相对 RFQ mid 的有利偏离 * qty
hedge_cost    = hedge 成交价相对同一个 RFQ mid 的不利偏离 * qty
net_trading_pnl = spread_income - hedge_cost
```

这里 hedge cost 用的是 RFQ 当时的 mid，而不是 hedge 当时的新 mid。原因是想把从报价到对冲之间价格移动造成的损失也算进这笔交易的对冲成本里。如果用新的 hedge mid，可能会把延迟风险从交易结果里隐藏掉。

需要注意在库存偏移很强的时候，某些 RFQ 可能会故意让出一部分 spread 来减仓，所以 spread income 不一定永远为正。这种情况不是 bug，而是库存控制和单笔利润之间的取舍。

## 6. Binance 接入和下单约束

阶段 2 里我用了 REST，而不是 WebSocket 下单。原因是当前 RFQ 频率很低，REST 更容易调试、记录请求和复盘。行情也先用 `bookTicker` REST 接口，后续如果做高频报价，再换成 WebSocket 更合理。

真实下单前必须处理 Binance 的 symbol filters，主要包括：

| Filter | 作用 |
|---|---|
| `LOT_SIZE` | 数量必须满足最小数量和 step size |
| `PRICE_FILTER` | limit 价格必须满足 tick size；当前 market order 用得少 |
| `MIN_NOTIONAL` / `NOTIONAL` | 订单名义金额必须达到最小值 |

所以不能直接按理论数量下单。比如理论 hedge 是 `0.123456 BNB`，但 step size 是 `0.01`，实际只能下 `0.12 BNB`。我选择向下取整，因为向上取整可能会让 hedge 超过原始风险，反而产生反向 exposure。

下单方式目前选择 market order。理由是 hedge 的优先级是尽快消除风险，而不是等一个更好的价格。代价是实际成交价可能偏离理论价格，原因包括 bid/ask spread、盘口深度、滑点、行情延迟、手续费，以及 market order 被多个价位撮合。

## 7. 异常处理和日志

当前记录的关键信息包括：

- market data：RFQ 和 hedge 使用的 bid/ask/mid。
- order request：symbol、side、target quantity、target price。
- exchange response：order id、status、filled quantity、VWAP fill price、commission。
- failure case：错误码、错误信息、失败时的 trade id。

我主动覆盖了几类失败：

1. 下单金额小于 min notional。
2. 数量低于 min qty，或者向下取整后变成 0。
3. API secret 错误导致签名失败。
4. 余额不足或交易所拒单。

目前最不完善的是网络超时处理。真实系统里，超时不代表订单没有成交；请求可能已经到达交易所，只是本地没收到返回。正确处理应该是用 client order id 查询订单状态，确认是否成交后再决定是否补单。当前版本只是记录失败并保留 exposure，这一点不够生产化。

## 8. 复盘问题回答

### 8.1 Taker buy / taker sell 分别对应 MM 承担什么方向的风险？

Taker buy 时，MM sell BNB，RFQ 后 MM 少了 BNB，承担 short BNB 风险，主要怕价格上涨。

Taker sell 时，MM buy BNB，RFQ 后 MM 多了 BNB，承担 long BNB 风险，主要怕价格下跌。

### 8.2 Hedge 为什么是这个方向？

Hedge 的目的不是再赚一笔方向收益，而是把 RFQ 造成的 base exposure 拉回 0。

因此：

- MM sell BNB 后，需要 hedge buy BNB。
- MM buy BNB 后，需要 hedge sell BNB。

也就是说 hedge side 和 taker side 相同，和 MM side 相反。

### 8.3 Spread 收入与 hedge 成本的关系是什么？

RFQ 做市不是只看报价 spread。真正结果要看：

```text
trading_pnl = spread_income - hedge_cost
```

spread income 是给 taker 的报价相对 mid 的 edge；hedge cost 是实际把风险拿掉时付出的成本。只要 hedge 成本、手续费和延迟风险超过了报价里收的 spread，这笔交易就会亏。

### 8.4 Inventory 为什么会影响报价？

因为 inventory 会让 MM 暴露在价格方向风险里。库存越偏，继续接同方向交易的风险越大。

所以报价不能只围绕 mid 固定展开，还要让价格反过来引导成交方向：库存太多时更愿意卖，库存太少或 short 时更愿意买。这样系统不会被动地把风险越滚越大。

### 8.5 为什么不能直接按理论数量下单？

交易所不接受任意小数数量。实际下单必须满足 step size、min qty、max qty 和 min notional。理论数量如果不处理，可能直接被交易所拒单。

### 8.6 哪些交易规则会导致下单失败？

常见的是数量精度不符合 `LOT_SIZE`、订单金额小于 `MIN_NOTIONAL` / `NOTIONAL`、余额不足、API 签名错误、时间戳超出窗口，以及交易对状态不可交易。

### 8.7 实际 hedge price 为什么会偏离理论价格？

因为理论价格通常来自报价时刻的 best bid/ask 或 mid，而真实 hedge 是稍后发到交易所的 market order。中间可能发生价格变化，market order 也可能吃到多个价位；再加上 spread、滑点和手续费，最终 VWAP fill price 很可能和理论价格不同。

## 9. 当前版本的边界

这版主要是为了证明链路和方向关系是对的，还不是生产系统。主要限制包括：

- 没有真正的 quote expiry 校验，虽然模型里有 `valid_for_ms` 字段。
- 没有处理 taker reject quote 或 partial fill。
- 没有把手续费完整计入每个资产的余额变化，尤其是 commission asset 不同时。
- 库存上限现在是软处理，真实系统更应该硬拒绝。
- 网络超时后没有自动查询订单状态。
- 没有并发控制；多个 RFQ 同时成交时，position update 需要锁或事务。
- 没有风控开关，例如最大单笔 notional、最大日亏损、连续 hedge 失败后暂停报价。

如果继续完善会补充三方面：quote expiry、hedge 状态查询、硬风控限制。这三点比继续优化 spread 参数更重要，因为它们直接关系到系统会不会在异常情况下失控。
