# 全民掼蛋挑战赛

2026-12-12 使用已登录的共享 APP 会话直接调用官方 DIY 活动接口核对；未使用注入、代理或浏览器业务执行。

官方入口：<https://wx.10086.cn/qwhdhub/diy-client/1126090514?A_C_CODE=aEvxYYAV3C>

活动 `templateActivity`：`activityName=中国移动APP全民掼蛋挑战赛`、`code=1126090514`、`state=RUNNING`、`startAt=2026-09-18 00:00:00`、`finishAt=2027-02-28 23:59:59`。

## 已核对协议

- 认证：复用签到域共享 APP 会话（`qwhdmark:1021122301`）。进入活动入口后官方下发 `QWHD_SESSION_TOKEN` Cookie；本活动包按 token 的 SHA-256 记录入口状态，token 变化即重新走入口并同步缓存。本活动不独占任何凭据域。
- 请求头：`Content-Type: application/json`、`login-check: 1`、`Referer` 为活动入口。响应统一 `{"code":"SUCCESS","data":…}`；`code` 非 `SUCCESS` 视为官方拒绝，401 或 `code=GOTO_LOGIN` 视为活动身份需恢复。
- 活动配置：`GET /qwhdhub/diyActivity/info/1126090514`。`playMethodInfos` 中已确认两个抽奖组件：
  - 大转盘 `componentId=7M6vIq0-TFMj5T-ZGjks`（`activity.id=2026120809` / `code=1326091547`），9 个奖品；`playMethodHighConfig` 为 `dayTimes=0 / maxTimes=0 / clearPeriodType=WEEK / oneTimeValue=1 / vscoreName=次数`。
  - 掼蛋个性化奖品 `componentId=xIhzWA0-ZiqxEzNCcWOZ`（`activity.id=2026120810` / `code=2026090421`），13 个奖品，含 100 元话费兑换券、OPPO Find X9、50/20/10 元话费券与 500 元话费券决赛奖池。
- 剩余次数：`POST /qwhdhub/diyLottery/period/remain/{componentId}`。实测大转盘 `{"winRemain":3,"remain":0,"limitedPeriod":"MAX"}`，个性化奖品 `{"winRemain":22,"remain":22}`。
- 可领券：`POST /qwhdhub/diyLottery/queryCoupons`，body `{componentId}`。**返回行的 `id` 才是抽奖要传的 `prizeCode`**，与 `prizes` 里的 `stockId` 不是同一字段。实测个性化组件返回 2 条（OPPO Find X9 `id=1226091657`、100 元话费兑换券 `id=1326091682`），大转盘返回 1 条（心跳萌物系列充电宝 `id=1526091601`）。
- 任务：`GET /qwhdhub/diyTask/list/{componentId}`。实测仅「进入游戏」一条，`type=browse`、`maxPerDay=1`、`todayRemain=1`、`taskStage=UNDO`，链接指向咪咕掼蛋小游戏 —— **需要真实进入小游戏，本活动包不自动化**。
- 中奖记录：`GET /qwhdhub/diyLottery/queryWinRecord?withStatus=true`，实测 `{"total":0,"data":[]}`。
- 抽奖：`POST /qwhdhub/diyLottery/lotterySafely`，body `{componentId, prizeCode}`。调用形态来自官方引擎 bundle（`clientServer.js` + `cordwood-engine.js`）的静态分析，**成功回执形态尚未实测**。
- 未使用：`/diyLottery/queryLast`（404）、`/diyLottery/querySeckillCoupons`（`data:null`）。

## 运行验证与限制

**本活动包不提供自动抽奖。** 抽奖涉及实物与话费券，且官方回执形态未实测，写操作只在页面内逐次手动确认后提交一次：提交前先落盘意图，结果不确定（网络异常、响应格式异常）时保留标记并拒绝再次提交，只允许刷新核实；官方明确拒绝时清除标记。后台线程只做只读的活动配置刷新（默认每 6 小时一次），不提交任何写操作。

活动规则正文从官方 `activityPageConfigJson`（base64 + zlib）里的 `activityRulesWindow` 组件解析，解析失败不影响其余字段。

如官方以后调整组件 ID、活动标识或增加人工校验，客户端会拒绝提交并提示由用户在 APP 内完成。
