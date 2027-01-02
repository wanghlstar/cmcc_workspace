#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sms_pool.py —— 局域网短信猫池接码客户端（只读，不改设备任何配置）

本文件不内置任何设备或号码，请用环境变量配置你自己的猫池：

    LINGXI_SMS_POOL   JSON：{"设备IP": {"卡名": "号码", ...}, ...}
    LINGXI_SMS_AUTH   管理台账号密码："用户名:密码"（只有用户名时密码留空）

背景
----
猫池是「短信转发器」，每台 2 个卡槽。设备把收到的短信转发到 webhook，同时在本地保留
最近若干条转发日志，日志可以直接读，不需要动它的任何配置：

    GET http://<ip>/logContent?type=ok      # 转发成功的
    GET http://<ip>/logContent?type=failed  # 转发失败的（短信正文同样在里面）

号码的来源：设备管理台首页的 SIM 表，由 POST /mgr?a=getHtmlData_index 读取。
请求体是 `keys=` + JSON 对象（不是裸数组）：

    keys={"keys":["SIM1_PHNUM","SIM1_CARDNAME",...]}

写成裸数组会得到 200 {"success":true,"data":{}}，看着像"读不到"，其实是格式不对。
卡名也是同一接口的 SIM1_CARDNAME 字段。

注意：部分设备的「成功日志记录」(REQOKLOG) 默认未开启，/logContent?type=ok 会返回
"未开启记录选项"。可在管理台（POST /mgr?a=saveLog，body=reqOkLog=1&reqErrLog=2）开启。

日志里的单条记录形如（已解 HTML 实体）：

    通讯时间：26-12-11 10:21:02  通讯方式：POST / JSON  通讯结果：200
    接口地址：https://oapi.dingtalk.com/...
    推送内容：{ "msgtype":"text", "text": { "content": "
    809574
    验证码：809574，尊敬的用户，您正在办理业务，请勿泄露给他人。
    发件：10086660
    卡槽：1
    收信卡：13800000000　卡1
    信号：99%
    时间：2026-12-06 14:09:15" } }
    接收内容：{"errcode":0,"errmsg":"ok"}

用法
----
    python sms_pool.py list                 # 打印所有设备最近的短信
    python sms_pool.py wait 13800000000     # 阻塞等这个号的验证码（默认 180s）
    python sms_pool.py wait 13800000000 -t 60

作为库使用：

    import sms_pool
    since = sms_pool.now()
    ...  # 触发发码
    code = sms_pool.wait_code("13800000000", since=since, timeout=180)
"""

import base64
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.request

try:
    from .sms_forwarder import open_default as open_forwarder
except ImportError:
    from sms_forwarder import open_default as open_forwarder

# ---------------------------------------------------------------- 设备表

# 设备表默认留空：请用环境变量配置自己的猫池，例如
#   LINGXI_SMS_POOL='{"192.168.1.100":{"卡1":"13800000000","卡2":"13900000000"}}'
DEVICES = {}


def _load_auth():
    """管理台账号密码来自环境变量 LINGXI_SMS_AUTH（"用户名:密码"；只有用户名时密码留空）。"""
    raw = (os.environ.get("LINGXI_SMS_AUTH") or "").strip()
    if not raw:
        return ("", "")
    if ":" in raw:
        user, _, password = raw.partition(":")
        return (user, password)
    return (raw, "")


AUTH = _load_auth()
TIMEOUT = 12


def _load_devices():
    """设备表允许用环境变量覆盖，避免换卡后改代码。

    LINGXI_SMS_POOL='{"192.168.1.100":{"槽1":"13800000000"}}'
    """
    raw = (os.environ.get("LINGXI_SMS_POOL") or "").strip()
    if not raw:
        return {ip: dict(slots) for ip, slots in DEVICES.items()}
    try:
        data = json.loads(raw)
        return {str(ip): {str(k): str(v) for k, v in dict(slots).items()} for ip, slots in data.items()}
    except Exception:
        return {ip: dict(slots) for ip, slots in DEVICES.items()}


DEVICES = _load_devices()
PHONE_ALIASES = {}


def pool_phones():
    """猫池里当前所有卡槽的号码。"""
    return {phone for slots in DEVICES.values() for phone in slots.values()}


def supports(phone):
    """这个号是否在猫池里（不在就取不到码）。"""
    return str(phone or "").strip() in pool_phones()


def _get(url, timeout=TIMEOUT):
    """带 Basic 认证 + gzip 解压的 GET。"""
    req = urllib.request.Request(url)
    if AUTH and AUTH[0]:
        req.add_header(
            "Authorization", "Basic " + base64.b64encode(("%s:%s" % AUTH).encode()).decode()
        )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = r.read()
    if d[:2] == b"\x1f\x8b":
        d = gzip.decompress(d)
    return d.decode("utf-8", "replace")


# ---------------------------------------------------------------- 解析

_ENTRY_SPLIT = re.compile(r"通讯时间[：:]\s*<font[^>]*>([^<]*)</font>")
_RE_CARD = re.compile(r"收信卡[：:]\s*(\d{11})\s*([^<\s\\\"]*)")
_RE_SLOT = re.compile(r"卡槽[：:]\s*(\d+)")
_RE_SENDER = re.compile(r"发件[：:]\s*([^<\s\\\"]*)")
_RE_WHEN = re.compile(r"时间[：:]\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_RE_CODE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
# 关键字后面紧跟的 6 位数字：验证码 / 验证密码 / 校验码 / 动态码 / 随机码 / 密码 / code
_RE_KEYCODE = re.compile(
    r"(?:验证码|验证密码|校验码|动态码|随机码|密码|code)[^0-9]{0,12}(?<!\d)(\d{6})(?!\d)",
    re.I,
)
# 兜底时排除这些不可能是验证码的 6 位串
_BAD_CODES = {"123456", "000000", "111111", "666666", "888888"}
_RE_CARD_MASKED = re.compile(r"卡槽[：:]\s*(\d{11})\s*(?:（卡(\d)）)?\s*([^<\s\\\"]*)")


class _MaskedCard:
    """「↑卡槽：13640877440（卡1）从化13」型记录的收信卡兜底。"""

    __slots__ = ("_phone", "_name")

    def __init__(self, phone, name=""):
        self._phone = phone
        self._name = name

    def group(self, i):
        return (self._phone, self._name)[i - 1] if i in (1, 2) else ""


def _parse(raw):
    """把 /logContent 的 HTML 切成一条条记录。"""
    txt = html.unescape(raw)
    out = []
    # 用「通讯时间：<font ...>xx</font>」做切分锚点
    marks = list(_ENTRY_SPLIT.finditer(txt))
    for idx, m in enumerate(marks):
        body = txt[m.end() : marks[idx + 1].start() if idx + 1 < len(marks) else len(txt)]
        card = _RE_CARD.search(body)
        if not card:
            masked = _RE_CARD_MASKED.search(body)
            if masked:
                card = _MaskedCard(masked.group(1), masked.group(3) or "")
        slot = _RE_SLOT.search(body)
        sender = _RE_SENDER.search(body)
        when = _RE_WHEN.search(body)
        # 短信正文：推送内容里 content 的第一个换行之后、到「发件：」之前
        content = ""
        cm = re.search(r'"content"\s*:\s*"(.*?)"\s*\}', body, re.S)
        if cm:
            content = cm.group(1).replace("\\n", "\n")
            head = content.split("发件：")[0]
            # 去掉开头的裸验证码行（设备会把验证码单独提一行）
            content = head.strip()
        ok = "通讯结果：<font color=green>" in body or "通讯结果：200" in body
        out.append(
            {
                "dev_time": m.group(1).strip(),      # 设备侧通讯时间
                "sms_time": when.group(1) if when else "",
                "sender": sender.group(1) if sender else "",
                "slot": slot.group(1) if slot else "",
                "card": card.group(1) if card else "",
                "name": card.group(2) if card else "",
                "text": content,
                "ok": ok,
            }
        )
    return out


def device_of(phone):
    """号码所在设备的 IP；不在池里返回 ''。"""
    phone = str(phone or "").strip()
    for ip, slots in DEVICES.items():
        if phone in slots.values():
            return ip
    return ""


def fetch_device(ip, include_failed=True, timeout=TIMEOUT, deadline=None):
    """只拉一台设备的日志（2 个请求），返回按短信时间倒序的记录列表。

    等验证码时用这个而不是 fetch_all()：一台设备 2 个 GET，四台就是 8 个，
    轮询间隔压到 1 秒后全量拉会把猫池打满，定向拉才划算。
    """
    recs = []
    types = ["ok", "failed"] if include_failed else ["ok"]
    for t in types:
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            timeout = min(timeout, remaining)
        try:
            raw = _get("http://%s/logContent?type=%s" % (ip, t), timeout=timeout)
        except Exception as e:  # 单类日志失败不影响另一类
            print("[warn] %s type=%s: %s" % (ip, t, e), file=sys.stderr)
            continue
        for r in _parse(raw):
            r["ip"] = ip
            r["src"] = t
            recs.append(r)
    seen, uniq = set(), []
    for r in recs:
        k = (r["card"], r["sms_time"], r["text"][:60])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    uniq.sort(key=lambda x: x["sms_time"], reverse=True)
    return uniq


def fetch_all(include_failed=True, deadline=None):
    """拉全部设备的日志，返回按短信时间倒序的记录列表。"""
    recs = []
    for ip in DEVICES:
        if deadline is not None and time.time() >= deadline:
            break
        recs.extend(fetch_device(ip, include_failed=include_failed, deadline=deadline))
    # 去重：同一 (card, sms_time, text) 只留一条
    seen, uniq = set(), []
    for r in recs:
        k = (r["card"], r["sms_time"], r["text"][:60])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    uniq.sort(key=lambda x: x["sms_time"], reverse=True)
    return uniq


def now():
    """当前时间字符串，作为「只看这之后的短信」的游标。"""
    return time.strftime("%Y-%m-%d %H:%M:%S")


SINCE_SKEW_SECONDS = 10


def _sms_time_ok(sms_time, since):
    """这条短信是否算 since 之后的新短信（含几秒时钟偏差）。"""
    if not sms_time:
        return False
    if sms_time >= since:
        return True
    try:
        fmt = "%Y-%m-%d %H:%M:%S"
        return time.mktime(time.strptime(since, fmt)) - time.mktime(time.strptime(sms_time, fmt)) <= SINCE_SKEW_SECONDS
    except (ValueError, OverflowError):
        return False


def code_of(text):
    """从短信正文里抠 6 位验证码。

    官方用词不统一：登录/过户类写「验证码」，用券类写「验证密码」，
    所以关键字要一起认。必须正好 6 位且前后都不是数字——否则会把
    「业务退订可拨打10086热线」里的 10086 当成验证码（历史 bug）。
    """
    m = _RE_KEYCODE.search(text)
    if m:
        return m.group(1)
    # 退而求其次：正文里任意独立的 6 位数字
    for hit in _RE_CODE.findall(text):
        if hit not in _BAD_CODES:
            return hit
    return ""


def find_code(phone, since=None, timeout=180, poll=3.0, verbose=True):
    """阻塞等待 phone 收到带验证码的短信。since 为 'YYYY-mm-dd HH:MM:SS'。

    默认只盯号码所在的那台设备（2 个 GET/轮），这样把 poll 压到 1 秒也只多
    2 个请求；号码不在池里（手工加的号）时退回全量拉取，行为不变。
    """
    phone = str(phone or "").strip()
    ip = device_of(phone)
    accepted = {phone}
    alias = PHONE_ALIASES.get(phone)
    if alias:
        accepted.add(alias)
    forwarder_since = None
    if since is not None:
        if isinstance(since, (int, float)):
            forwarder_since = float(since) - SINCE_SKEW_SECONDS
        else:
            try:
                forwarder_since = time.mktime(time.strptime(str(since), "%Y-%m-%d %H:%M:%S")) - SINCE_SKEW_SECONDS
            except (ValueError, OverflowError):
                forwarder_since = False
    t0 = time.time()
    deadline = t0 + timeout
    while time.time() < deadline:
        if forwarder_since is not False:
            rows = []
            for number in sorted(accepted):
                try:
                    rows.extend(open_forwarder().recent(number, since_epoch=forwarder_since, limit=50))
                except Exception:
                    continue
            rows.sort(key=lambda row: row.get("received_at", 0), reverse=True)
            for row in rows:
                c = code_of(row.get("text", ""))
                if c:
                    if verbose:
                        print("[code] SmsForwarder %s 验证码=%s 发件=%s"
                              % (row.get("phone"), c, row.get("sender")))
                    return c
        records = fetch_device(ip, deadline=deadline) if ip else fetch_all(deadline=deadline)
        for r in records:
            if r["card"] not in accepted:
                continue
            if since:
                # 发码前已存在的短信不能当成这次的新验证码；没有时间的记录
                # 无法判断新旧，也必须跳过，避免把旧码自动填进当前流程。
                # 手机/短信中心时钟可能比服务器慢几秒，比较时留 SINCE_SKEW_SECONDS 余量。
                if not _sms_time_ok(r["sms_time"], since):
                    continue
            c = code_of(r["text"])
            if c:
                if verbose:
                    print(
                        "[code] %s %s 验证码=%s 发件=%s"
                        % (r["name"], r["sms_time"], c, r["sender"])
                    )
                return c
        remaining = deadline - time.time()
        if remaining > 0:
            time.sleep(min(poll, remaining))
    return ""


def wait_code(phone, since=None, timeout=180):
    return find_code(phone, since=since, timeout=timeout)


# ---------------------------------------------------------------- CLI


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return
    cmd = args[0]
    if cmd == "list":
        recs = fetch_all()
        if not recs:
            print("(没有日志记录)")
            return
        for r in recs:
            tag = "OK " if r["ok"] else "ERR"
            print(
                "%-4s %s  %-11s %-6s %-8s %s"
                % (tag, r["sms_time"], r["card"], r["name"], r["sender"], r["text"].replace("\n", " ")[:80])
            )
    elif cmd == "wait":
        phone = args[1]
        timeout = 180
        if "-t" in args:
            timeout = int(args[args.index("-t") + 1])
        c = wait_code(phone, timeout=timeout)
        print(c if c else "TIMEOUT")
    else:
        print("未知命令：%s" % cmd)
        print(__doc__)


if __name__ == "__main__":
    main()
