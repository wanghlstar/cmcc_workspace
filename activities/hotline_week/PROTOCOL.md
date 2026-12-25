# 热线七日礼（1126123185）

活动入口来自中国移动 App 中转页，最终页面：

```
https://wx.10086.cn/qwhdhub/diy-client/1126123185?A_C_CODE=13utYoIh1q
```

活动信息（2026-12-15 实测）：

- 名称：热线七日礼；范围 `provs=000`、`cityCodes` 为空；规则对象为中国移动在网用户（不含港澳台）。
- 页面配置时间：2026-12-10 00:00:00 至 2027-01-31 23:59:59；规则文案写至 2026-12-31。
- 玩法组件：`好礼直送`，组件 ID `YhBAT90-0CdD6RFzzk5E`，任务列表为空。
- 奖品：7 张 0.39 元话费兑换券券包，领取后第 0–6 天分批生效，每张有效期 2 天。
- 限制：每个号码每月一次，非 100% 中奖，库存有限；只能在中国移动客户端兑换，仅限领取号码本人使用。

## 协议

复用签到域的 `qwhdmark:1021122301` 共享 QWHD 会话（APP 登录态换票）。
普通浏览器的 UA 会得到 `channelNonsupport`，应使用项目的 APP UA 与已登录活动会话。

只读接口：

```
GET /qwhdhub/diyActivity/info/1126123185
POST /qwhdhub/diyLottery/period/remain/YhBAT90-0CdD6RFzzk5E
```

实际领取（会创建券包并消耗次数，**不是只读 GET**）：

```
GET /qwhdhub/diyLottery/lotterySafely/YhBAT90-0CdD6RFzzk5E
```

该 GET 对应页面 `giftDelivery` 组件加载时触发的 `useFetchLotterySafely`，
页面本身没有单独的 POST 领取按钮。成功回执 `code=SUCCESS`，`data` 为数组，包含
`prizeName=7张0.39元话费券`、`orderNumber`、`activityId`、`winAt`、`useUrl` 等字段。
领取后再查 `period/remain`，`remain` 应为 0。

## 安全约定

- 领取前先查 `remain`，为 0 不提交。
- 提交前调用 `before_submit` 持久化尝试意图；网络中断或结果不确定时不自动重放，先查官方记录/剩余次数。
- 只使用本项目已登录的共享活动会话，不创建浏览器、WebView、ADB 或手机任务。

