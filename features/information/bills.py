"""Read-only native APP bills using the existing shared APP credentials."""
from concurrent.futures import Future
from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import re
from threading import RLock

from flask import jsonify, render_template, request

from workspace.accounts.login import APP_IT_HOST, AppLoginError, AppLoginSession
from workspace.http_transport import requests
from workspace.ui_assets import render_ui_page
from recharge.cmcc import SHANGHAI
from ._gateway import AUTH_CODES, call_native_gateway, mask_phone_text as _text

BILLS_PATH = '/biz-orange/BH/newBillsQry/getNewBills'
BALANCE_PATH = '/biz-orange/BN/realFeeQuery/getRealFee'
# 账本（通用账本 / 其他账本）来自 clientaccess.10086.cn 的 accoutQry/getAccoutInfo，
# 该接口走旧版协议：x-qen=2，请求体用 REQUEST_KEY，响应按 x-pen=2 解密。
LEDGER_PATH = '/biz-orange/BH/accoutQry/getAccoutInfo'
LEDGER_ACCOUNT_NAMES = {0: '通用账本', 1: '其他账本'}
ENTRY_NAMES = {'01': '套餐及固定费', '02': '套餐外通话费', '03': '套餐外上网费',
               '04': '套餐外短彩信费', '05': '增值业务费', '06': '代收费', '07': '其他费用'}
PAY_NAMES = {'1': '单位代付', '2': '他人代付', '3': '使用专款', '4': '活动返费', '9': '其他返费'}


class BillError(Exception):
    def __init__(self, message, code='BILLS_ERROR', status=502):
        super().__init__(message)
        self.code, self.status = code, status


def _money(value, *, deduction=False):
    if value is None or value == '':
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None  # The official service also uses "--" for absent amounts.
    if not amount.is_finite():
        return None
    return format(abs(amount) if deduction else amount, '.2f')


def _bill_items(rows):
    return [{'name': ENTRY_NAMES.get(str(row.get('billEntries')), _text(row.get('billEntriesName')) or '费用项目 '+str(row.get('billEntries', ''))),
             'original': _money(row.get('billEntriesOPValue')),
             'discount': _money(row.get('billEntriesSaveValue')),
             'amount': _money(row.get('billEntriesValue')),
             'children': [{'name': _text(child.get('thirdItemsName')) or '费用明细',
                           'original': _money(child.get('thirdItemsValue')),
                           'discount': _money(child.get('thirdItemsSaveValue')),
                           'amount': _money(child.get('thirdItemsRealValue')), 'children': []}
                          for child in row.get('thirdBillMaterialInfo') or []]}
            for row in rows]


def normalize_bill(body, balance, month, now):
    rows = body.get('historyBillInfo') or []
    if not isinstance(rows, list):
        raise BillError('官方账单响应格式异常，本次查询未完成。', 'BILLS_FORMAT')
    # Never display a different month's row under the month selected by the user.
    row = next((row for row in rows if str(row.get('inBill', '')).replace('-', '') == month), None)
    if row is None and rows:
        raise BillError('官方未返回所选月份的账单，请重新选择月份。', 'BILLS_MONTH_MISMATCH', 409)
    row = row or {}
    payments = row.get('billPayInfoMsgRes') or {}
    savings = row.get('billSaveInfoRes') or {}
    combined = (row.get('billInfoAllRes') or [{}])[0]
    summary = [{'name': name, 'amount': _money(value)} for name, value in (
        ('合账账户消费', combined.get('allRealValue')), ('合账账户应付', combined.get('allRaalPay')),
        ('本月为您节省', savings.get('billSaveSum')), ('总余额', balance.get('curFeeTotal')),
        ('实时费用', balance.get('realFee')), ('欠费', balance.get('oweFee')),
        ('实际余额', balance.get('realBalanceFee')))]
    sections = []
    payment_rows = [{'name': PAY_NAMES.get(str(item.get('billPayname')), '代付／返费类型 '+_text(item.get('billPayname'))),
                     'amount': _money(item.get('billPaytypesum')), 'original': None, 'discount': None,
                     'children': [{'name': _text(child.get('billPayName')) or '返费项目 '+_text(child.get('billPayCode')),
                                   'amount': _money(child.get('billPayInfoSum')), 'original': None,
                                   'discount': None, 'children': [
                                       {'name': _text(detail.get('billPayDetailName')) or '返费明细',
                                        'amount': _money(detail.get('billPayDetailnum')),
                                        'date': _text(detail.get('billPayDetailtime')), 'children': []}
                                       for detail in child.get('payDetailRes') or []]}
                                  for child in item.get('payInfoRes') or []]}
                    for item in payments.get('payInfoListRes') or []]
    for source, item in zip(payments.get('payInfoListRes') or [], payment_rows):
        if str(source.get('billPayname')) not in PAY_NAMES or len(item['children']) != 1:
            continue
        child = item['children'][0]
        name = _text(source['payInfoRes'][0].get('billPayName')).strip()
        if (not child['children'] and name in ('', item['name']) and item['amount'] is not None and child['amount'] is not None
                and abs(Decimal(item['amount'])) == abs(Decimal(child['amount']))):
            # Keep original detail data; the UI can omit its duplicate, generated row.
            item['compact_details'] = True
    if payment_rows:
        sections.append({'name': '代付与返费明细', 'items': payment_rows})
    saving_rows = [{'name': _text(item.get('billSaveName')) or '节省项目', 'amount': _money(item.get('billSaveValue')),
                    'original': None, 'discount': None, 'children': []}
                   for item in savings.get('saveInfoMsgRes') or []]
    if saving_rows:
        sections.append({'name': '节省明细', 'items': saving_rows})
    period = ' 至 '.join(str(row[key]) for key in ('billCycleStartDate', 'billCycleEndDate') if row.get(key))
    return {'month': month, 'period': period, 'total': _money(row.get('realConsumeBill')),
            'payable': _money(row.get('realPayBill')), 'original': _money(row.get('totalBill')),
            'discount': _money(row.get('reductionBill'), deduction=True),
            'rebate': _money(payments.get('billPaysum'), deduction=True), 'balance': _money(balance.get('curFee')),
            'items': _bill_items(row.get('billMaterialRes') or []),
            'summary': [item for item in summary if item['amount'] is not None], 'sections': sections,
            'notes': [_text(row['billInfoMsg']).replace('%', '；')] if row.get('billInfoMsg') else [],
            'message': '' if rows else '官方暂未返回该月份账单。', 'queried_at': now.isoformat()}


class BillQueries:
    def __init__(self, credentials, *, recover=None, accept_credentials=None, app_factory=None, now=None):
        self.credentials, self.recover, self.accept_credentials = credentials, recover, accept_credentials
        self.app_factory = app_factory or AppLoginSession.from_credentials
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.lock, self.pending = RLock(), {}

    def months(self):
        # Same default window as the native monthSelector: current + 12 months.
        current = self.now()
        index = current.year*12+current.month-1
        return [f'{(index-i)//12:04d}{(index-i)%12+1:02d}' for i in range(13)]

    @staticmethod
    def _call(flow, path, payload):
        return call_native_gateway(
            flow, path, payload, error_cls=BillError, service_label='账单',
            prefix='BILLS', text_fn=_text, allow_empty_body=True,
        )

    def query(self, login_id, month):
        if month not in self.months():
            raise BillError('请选择当前月或此前十二个月。', 'INVALID_MONTH', 400)
        key = login_id, month
        with self.lock:
            future = self.pending.get(key)
            leader = future is None
            if leader:
                future = self.pending[key] = Future()
        if not leader:
            return deepcopy(future.result())
        try:
            with requests.Session() as transport:
                for attempt in range(2):
                    snapshot = self.credentials(login_id)
                    if snapshot is None:
                        raise BillError('共享账号不存在或尚未登录，请在账号管理恢复登录。', 'BILLS_LOGIN_REQUIRED', 401)
                    if not snapshot.get('cookie'):
                        if attempt or self.recover is None:
                            raise BillError('共享账号不存在或尚未登录，请在账号管理恢复登录。', 'BILLS_LOGIN_REQUIRED', 401)
                        try:
                            self.recover(snapshot)
                        except AppLoginError as recovery_error:
                            raise BillError('APP 会话未能恢复，请完成当前验证或在账号管理重新登录后再查询。', 'BILLS_LOGIN_REQUIRED', 401) from recovery_error
                        continue
                    flow = self.app_factory(snapshot)
                    flow.transport = transport
                    selected_month = month[:4]+'-'+month[4:]
                    try:
                        body = self._call(flow, BILLS_PATH, {'cellNum': snapshot['phone'], 'bgnMonth': selected_month, 'endMonth': selected_month})
                    except BillError as error:
                        if error.code != 'BILLS_LOGIN_REQUIRED' or attempt or self.recover is None:
                            raise
                        try:
                            self.recover(snapshot)
                        except AppLoginError as recovery_error:
                            raise BillError('APP 会话未能恢复，请完成当前验证或在账号管理重新登录后再查询。', 'BILLS_LOGIN_REQUIRED', 401) from recovery_error
                        continue
                    break
                balance, warning = {}, ''
                try:
                    balance = self._call(flow, BALANCE_PATH, {'cellNum': snapshot['phone']})
                except BillError as error:
                    # A secondary balance failure must not discard a valid bill or
                    # trigger another login/whole-bill request.
                    warning = '账单已查询；余额未更新：'+str(error)
            if self.accept_credentials is not None and flow.cookie != snapshot['cookie']:
                self.accept_credentials(snapshot, flow)
            result = normalize_bill(body, balance, month, self.now())
            if warning:
                result['notes'].append(warning)
            future.set_result(result)
            return deepcopy(result)
        except Exception as error:
            future.set_exception(error)
            raise
        finally:
            with self.lock:
                self.pending.pop(key, None)


def _ledger_entries(account, key):
    """把 getAccoutInfo 的收支明细数组规整为 [{time, amount, name}]。"""
    rows = []
    for item in account.get(key) or []:
        if not isinstance(item, dict):
            continue
        rows.append({
            'time': _text(item.get('entryBilltime') or item.get('expendTime') or ''),
            'amount': _money(item.get('entryBillnum') or item.get('expendNum')),
            'name': _text(item.get('payTypeName') or item.get('expendName') or '') or '账目明细',
        })
    return rows


def normalize_ledger(body, month, now):
    """解析 accoutQry/getAccoutInfo 响应，按通用账本/其他账本拆分收入与支出。"""
    histories = body.get('accoutQryInfoHis') or []
    if not isinstance(histories, list) or not histories:
        return {'month': month, 'ledgers': [], 'message': '官方暂未返回该月份账本。', 'queried_at': now.isoformat()}
    row = histories[0]
    accounts = row.get('accoutQryInfo') or []
    ledgers = []
    for account in accounts:
        if not isinstance(account, dict):
            continue
        # accoutQryInfo 项没有 accoutType，用 accoutState（0=话费账户/通用账本，
        # 1=专项账户/其他账本）配合 accoutTypeName 识别账本类型。
        native_name = _text(account.get('accoutTypeName'))
        accout_state = account.get('accoutState')
        if '专项' in native_name or str(accout_state) == '1':
            accout_type = 1
        else:
            accout_type = 0
        ledgers.append({
            'accoutType': str(accout_type),
            'name': LEDGER_ACCOUNT_NAMES.get(accout_type, native_name or '账本'),
            'nativeName': native_name,
            'lastMonthBill': _money(account.get('lastMonthBill')),
            'thisMonthBill': _money(account.get('thisMonthBill')),
            'thisMonthOutBill': _money(account.get('thisMonthOutBill')),
            'thisMonthEntryBill': _money(account.get('thisMonthEntryBill')),
            'income': _ledger_entries(account, 'thisMonthEntryBillmsg'),
            'expense': _ledger_entries(account, 'thisMonthOutBillmsg'),
        })
    # 客户端 tab 顺序固定：通用账本在前，其他账本在后。
    ledgers.sort(key=lambda item: (0 if item['accoutType'] == '0' else 1 if item['accoutType'] == '1' else 2))
    return {
        'month': month,
        'ledgers': ledgers,
        'cycle': ' 至 '.join(str(row[key]) for key in ('billCycleStartDate', 'billCycleEndDate') if row.get(key)),
        'lastMonthBill': _money(row.get('allLastMonthBill')),
        'thisMonthBill': _money(row.get('allThisMonthBill')),
        'thisMonthOutBill': _money(row.get('allThisMonthOutBill')),
        'thisMonthEntryBill': _money(row.get('allThisMonthEntryBill')),
        'inBill': _text(row.get('inBill')),
        'message': '' if ledgers else '官方暂未返回该月份账本。',
        'queried_at': now.isoformat(),
    }


class LedgerQueries:
    """账本查询：复用共享 APP 凭据，走 clientaccess.10086.cn 旧版协议。"""

    def __init__(self, credentials, *, recover=None, accept_credentials=None, app_factory=None, now=None):
        self.credentials, self.recover, self.accept_credentials = credentials, recover, accept_credentials
        self.app_factory = app_factory or AppLoginSession.from_credentials
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.lock, self.pending = RLock(), {}

    def months(self):
        current = self.now()
        index = current.year*12+current.month-1
        return [f'{(index-k)//12:04d}{(index-k)%12+1:02d}' for k in range(13)]

    @staticmethod
    def _call(flow, path, payload):
        return call_native_gateway(
            flow, path, payload, error_cls=BillError, service_label='账本',
            prefix='LEDGER', text_fn=_text, allow_empty_body=True,
        )

    @staticmethod
    def _make_flow(snapshot):
        flow = AppLoginSession.from_credentials(snapshot)
        flow.gateway_host = APP_IT_HOST
        flow.request_version = 2
        return flow

    def query(self, login_id, month):
        if month not in self.months():
            raise BillError('请选择当前月或此前十二个月。', 'INVALID_MONTH', 400)
        key = login_id, month
        with self.lock:
            future = self.pending.get(key)
            leader = future is None
            if leader:
                future = self.pending[key] = Future()
        if not leader:
            return deepcopy(future.result())
        try:
            flow = None
            with requests.Session() as transport:
                for attempt in range(2):
                    snapshot = self.credentials(login_id)
                    if snapshot is None:
                        raise BillError('共享账号不存在或尚未登录，请在账号管理恢复登录。', 'LEDGER_LOGIN_REQUIRED', 401)
                    if not snapshot.get('cookie'):
                        if attempt or self.recover is None:
                            raise BillError('共享账号不存在或尚未登录，请在账号管理恢复登录。', 'LEDGER_LOGIN_REQUIRED', 401)
                        try:
                            self.recover(snapshot)
                        except AppLoginError as recovery_error:
                            raise BillError('APP 会话未能恢复，请完成当前验证或在账号管理重新登录后再查询。', 'LEDGER_LOGIN_REQUIRED', 401) from recovery_error
                        continue
                    flow = self._make_flow(snapshot)
                    flow.transport = transport
                    selected_month = month[:4]+'-'+month[4:]
                    payload = {'cellNum': snapshot['phone'], 'beginMonth': selected_month, 'endMonth': selected_month}
                    try:
                        body = self._call(flow, LEDGER_PATH, payload)
                    except BillError as error:
                        if error.code != 'LEDGER_LOGIN_REQUIRED' or attempt or self.recover is None:
                            raise
                        try:
                            self.recover(snapshot)
                        except AppLoginError as recovery_error:
                            raise BillError('APP 会话未能恢复，请完成当前验证或在账号管理重新登录后再查询。', 'LEDGER_LOGIN_REQUIRED', 401) from recovery_error
                        continue
                    break
            if self.accept_credentials is not None and flow is not None and flow.cookie != snapshot['cookie']:
                self.accept_credentials(snapshot, flow)
            result = normalize_ledger(body, month, self.now())
            future.set_result(result)
            return deepcopy(result)
        except Exception as error:
            future.set_exception(error)
            raise
        finally:
            with self.lock:
                self.pending.pop(key, None)


def register_bills(app, accounts, credentials, *, recover=None, accept_credentials=None):
    queries = BillQueries(credentials, recover=recover, accept_credentials=accept_credentials)
    app.extensions['bill_queries'] = queries
    ledger_queries = LedgerQueries(credentials, recover=recover, accept_credentials=accept_credentials)
    app.extensions['ledger_queries'] = ledger_queries

    @app.get('/information')
    @app.get('/bills')
    def bills_page():
        return render_ui_page(
            'information',
            'bills.html',
            title='信息查询 · 本地工具台',
            workspace='bills',
            feature='bills',
        )

    @app.get('/api/bills/accounts')
    def bills_accounts():
        months = queries.months()
        return jsonify(accounts=accounts(), months=months, default_month=months[0])

    @app.get('/api/bills/query')
    def bill_query():
        login_id = request.args.get('login_id')
        account = next((row for row in accounts() if row['id'] == login_id), None)
        if account is None:
            return jsonify(error='请选择已有的共享账号。', code='ACCOUNT_NOT_FOUND'), 404
        try:
            result = queries.query(login_id, request.args.get('month'))
        except BillError as error:
            account = next((row for row in accounts() if row['id'] == login_id), account)
            return jsonify(error=str(error), code=error.code, account=account), error.status
        result['account'] = next((row for row in accounts() if row['id'] == login_id), account)
        return jsonify(result)

    @app.get('/api/bills/ledger')
    def ledger_query():
        login_id = request.args.get('login_id')
        account = next((row for row in accounts() if row['id'] == login_id), None)
        if account is None:
            return jsonify(error='请选择已有的共享账号。', code='ACCOUNT_NOT_FOUND'), 404
        try:
            result = ledger_queries.query(login_id, request.args.get('month'))
        except BillError as error:
            account = next((row for row in accounts() if row['id'] == login_id), account)
            return jsonify(error=str(error), code=error.code, account=account), error.status
        result['account'] = next((row for row in accounts() if row['id'] == login_id), account)
        return jsonify(result)
