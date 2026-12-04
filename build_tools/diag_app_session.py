"""诊断某个账号的 APP 会话续期链路（只读，不写库、不发短信、不改账号状态）。

用法（容器内）：
  python3 build_tools/diag_app_session.py --phone 1573
  python3 build_tools/diag_app_session.py --phone 15737363914 --data-dir /data

输出：设备身份摘要，以及 refreshSession / autoLogin 各自返回的 retCode。
不打印 cookie，xk/cid 只给前缀，便于和档案对比。
"""
import argparse
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from workspace.accounts.login import (AUTH_REFRESH_PATH, AUTO_LOGIN_PATH, REFRESH_PATH,
                                      AppLoginError, AppLoginSession, encrypt_phone)
from workspace.accounts.storage import DatabaseLoginStorage

SUMMARY_KEYS = ('sn', 'sv', 'cv', 'xc', 'nt', 'sb')
PLACEHOLDER_COOKIE = 'JSESSIONID=diag-placeholder; UID=placeholder'


def mask(value, size=8):
    text = str(value or '')
    return text if len(text) <= size else text[:size] + '…'


def auto_login_body(session, device):
    return {'cellNum': encrypt_phone(session.phone), 'sysTime': str(int(time.time() * 1000)),
            'imei': device.get('imei') or '', 'pageUrl': 'ZF10000', 'reqSource': 'init',
            'channelId': '1', 'sendSmsFlag': '0'}


def probe(session, path, body):
    cookie = session.cookie
    session.cookie = PLACEHOLDER_COOKIE if path != REFRESH_PATH else cookie
    try:
        _, value, _ = session.call(path, body)
        return str(value.get('retCode'))
    except AppLoginError as error:
        return '异常 ' + str(error.code or type(error).__name__) + ' ' + str(error)[:60]
    except Exception as error:  # 网络、证书、连接被断
        return '异常 ' + type(error).__name__ + ' ' + str(error)[:60]
    finally:
        session.cookie = cookie


def main() -> int:
    parser = argparse.ArgumentParser(description='诊断 APP 会话续期（只读）')
    parser.add_argument('--phone', required=True, help='完整手机号或尾号')
    parser.add_argument('--data-dir', default='/data', help='数据目录（默认 /data）')
    args = parser.parse_args()

    storage = DatabaseLoginStorage(Path(args.data_dir) / 'accounts.sqlite3')
    records = [item for item in storage.load() if str(item.get('phone', '')).endswith(args.phone)]
    if not records:
        print('没有找到匹配的账号记录')
        return 1

    for record in records:
        context = record.get('app_context') or {}
        device = context.get('device') or {}
        phone = record['phone']
        print('=== 账号 %s****%s 状态 %s ===' % (phone[:3], phone[-4:], record.get('status')))
        print('设备来源:', device.get('source') or '（旧记录，只有 xk）')
        print('设备摘要:', ' · '.join(str(device[key]) for key in SUMMARY_KEYS if device.get(key)) or '（无档案）')
        print('oaid:', '有' if device.get('imei') else '无', '| cid 前缀:', mask(device.get('cid')))
        print('xk 前缀:', mask(device.get('xk') or context.get('xk')), '| device_id:', mask(context.get('device_id')))
        print('autoLoginPath:', device.get('autoLoginPath') or AUTO_LOGIN_PATH,
              '| refreshToken:', '有' if context.get('refreshToken') else '无')

        session = AppLoginSession.from_credentials({
            'cookie': record['cookie'], 'phone': phone,
            'profile': record.get('profile') or {}, 'app_context': context,
        })
        print('refreshSession →', probe(session, REFRESH_PATH, {'cellNum': phone}))
        print('autoLogin(uamrandcodelogin) →',
              probe(session, '/biz-orange/LN/uamrandcodelogin/autoLogin', auto_login_body(session, device)))
        print('autoLogin(uamonekeylogin) →',
              probe(session, '/biz-orange/LN/uamonekeylogin/autoLogin', auto_login_body(session, device)))
        if context.get('refreshToken'):
            refresh_body = {
                'cellNum': encrypt_phone(phone), 'imei': '', 'devToken': '', 'sendSmsFlag': '0',
                'loginType': '80028' if 'sessiontype=' in record['cookie'].lower() else '60028',
                'refreshToken': context['refreshToken'], 'pageUrl': 'ZF10000', 'channelId': '1',
                'reqSource': 'appStart',
            }
            print('凭证续期(refreshToken) →', probe(session, AUTH_REFRESH_PATH, refresh_body))
        else:
            print('凭证续期(refreshToken) → 无 refreshToken')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
