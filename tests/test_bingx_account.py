"""READ-ONLY аккаунт BingX: allowlist-гард, подписанный GET-клиент, снимок, интеграция без утечек данных счёта."""
import hashlib
import hmac
import io
import json
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import bingx_account as ba
import public_signals as ps

H = 3_600_000
DAY = ps.DAY_MS
NOW = 1_800_000_000_000 // DAY * DAY + 10 * H
KEY, SECRET = 'KEY_abcdef123456', 'SECRET_zyxwvu987654'
S = dict(ps.DEFAULTS, daily_report_telegram=False, only_a_signals=False, majors_only=dict(ps.DEFAULTS['majors_only'], auto=False), streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False), risk_stages=dict(ps.DEFAULTS['risk_stages'], enabled=False))             # force_stage=None: автоматический этап; суточный отчёт выкл. в тестах   # легаси-тесты старой схемы риска; новая схема — tests/test_risk_stages.py
SHORT2 = 'OI_PRICE_EXPANSION_PROXY_SHORT_1H'


class GuardTests(unittest.TestCase):
    def test_allowed_paths_pass(self):
        for p in ba.ALLOWED_PATHS:
            self.assertTrue(ba.check_request('GET', p))

    def test_non_get_methods_blocked(self):
        for m in ('POST', 'PUT', 'DELETE', 'PATCH'):
            with self.assertRaises(ba.GuardError):
                ba.check_request(m, '/openApi/swap/v2/user/balance')

    def test_trading_paths_blocked(self):
        for p in ('/openApi/swap/v2/trade/order', '/openApi/swap/v2/trade/leverage', '/openApi/swap/v2/trade/marginType',
                  '/openApi/swap/v2/trade/positionMargin', '/openApi/swap/v2/trade/closeAllPositions',
                  '/openApi/swap/v2/trade/cancelAllOpenOrders', '/openApi/swap/v2/trade/batchOrders',
                  '/openApi/wallets/v1/capital/withdraw/apply', '/openApi/api/v3/post/asset/transfer',
                  '/openApi/swap/v2/trade/allOrders', '/openApi/swap/v2/user/positionSide/dual',
                  '/openApi/spot/v1/trade/order', '/openApi/swap/v2/quote/klines'):
            with self.assertRaises(ba.GuardError, msg=p):
                ba.check_request('GET', p)

    def test_tricks_blocked(self):
        for p in ('/openApi/swap/v2/user/balance?x=1', '/openApi/swap/v2/user/balance/../trade/order',
                  '//openApi/swap/v2/user/balance', '/openApi/swap/v2/user/BALANCE', 'openApi/swap/v2/user/balance'):
            with self.assertRaises(ba.GuardError, msg=p):
                ba.check_request('GET', p)
        with self.assertRaises(ba.GuardError):
            ba.check_request('GET', '/openApi/swap/v2/user/balance', body={'a': 1})
        with self.assertRaises(ba.GuardError):
            ba.check_request('GET', '/openApi/swap/v2/user/balance', host='https://evil.example')


class FakeResp:
    def __init__(self, doc):
        self.doc = doc

    def read(self):
        return json.dumps(self.doc).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, doc=None, error=None):
        self.doc, self.error, self.requests = doc, error, []

    def open(self, req, timeout=None):
        self.requests.append(req)
        if self.error:
            raise self.error
        return FakeResp(self.doc)


class ClientTests(unittest.TestCase):
    def test_signed_get_request(self):
        op = FakeOpener({'code': 0, 'data': {'ok': 1}})
        c = ba.Client(KEY, SECRET, opener=op, clock=lambda: 1_700_000_000.0)
        self.assertEqual(c.get('/openApi/swap/v2/user/income', {'limit': 5}), {'ok': 1})
        req = op.requests[0]
        self.assertEqual(req.get_method(), 'GET')
        self.assertIsNone(req.data)
        self.assertEqual(req.get_header('X-bx-apikey'), KEY)
        url = req.full_url
        self.assertTrue(url.startswith('https://open-api.bingx.com/openApi/swap/v2/user/income?'))
        qs, sig = url.split('?', 1)[1].rsplit('&signature=', 1)
        self.assertEqual(sig, hmac.new(SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest())
        self.assertIn('timestamp=1700000000000', qs)
        self.assertNotIn(KEY, url)
        self.assertNotIn(SECRET, url)

    def test_guard_blocks_before_any_network(self):
        op = FakeOpener({'code': 0, 'data': {}})
        c = ba.Client(KEY, SECRET, opener=op)
        for p in ('/openApi/swap/v2/trade/order', '/openApi/swap/v2/trade/leverage'):
            with self.assertRaises(ba.GuardError):
                c.get(p)
        self.assertEqual(op.requests, [])

    def test_errors_are_generic_and_secret_free(self):
        cases = [(FakeOpener({'code': 100419, 'msg': f'IP not allowed {KEY}'}), 'api_100419'),
                 (FakeOpener(error=urllib.error.HTTPError('https://x/?signature=abc', 403, f'bad {SECRET}', {}, io.BytesIO(b'not json'))), 'http_403'),
                 (FakeOpener(error=OSError(f'boom {KEY} {SECRET}')), 'network_OSError')]
        for op, code in cases:
            c = ba.Client(KEY, SECRET, opener=op)
            with self.assertRaises(ba.AccountError) as cm:
                c.get('/openApi/swap/v2/user/balance')
            self.assertEqual(cm.exception.code, code)
            text = f'{cm.exception!r} {cm.exception}'
            self.assertNotIn(KEY, text)
            self.assertNotIn(SECRET, text)
        self.assertNotIn(KEY, repr(ba.Client(KEY, SECRET)))

    def test_call_budget(self):
        c = ba.Client(KEY, SECRET, opener=FakeOpener({'code': 0, 'data': []}), max_calls=2)
        c.get('/openApi/swap/v2/user/balance'); c.get('/openApi/swap/v2/user/balance')
        with self.assertRaises(ba.AccountError):
            c.get('/openApi/swap/v2/user/balance')


class FakeClient:
    def __init__(self, fail=()):
        self.paths, self.fail = [], set(fail)

    def get(self, path, params=None):
        self.paths.append(path)
        ba.check_request('GET', path)
        if path in self.fail:
            raise ba.AccountError('api_100004')
        if path.endswith('/balance'):
            return {'balance': {'asset': 'USDT', 'balance': '230.0', 'equity': '234.57', 'unrealizedProfit': '4.57'}}
        if path.endswith('/positions'):
            return [{'symbol': 'DOGE-USDT', 'positionAmt': '10', 'unrealizedProfit': '-1.5'},
                    {'symbol': 'ETH-USDT', 'positionAmt': '0', 'unrealizedProfit': '0'}]
        if path.endswith('/income'):
            return [{'incomeType': 'REALIZED_PNL', 'income': '-2.0'}, {'incomeType': 'TRADING_FEE', 'income': '-0.5'},
                    {'incomeType': 'TRANSFER', 'income': '100'}]
        return {'fill_orders': [{'orderId': 1, 'realizedPnl': '1.0', 'time': NOW - DAY},
                                {'orderId': 1, 'realizedPnl': '0.5', 'time': NOW - DAY},      # тот же ордер
                                {'orderId': 2, 'realizedPnl': '-1.0', 'time': NOW - DAY},
                                {'orderId': 3, 'realizedPnl': '0', 'time': NOW - DAY}]}       # открытие — не считается


CFG = ps.DEFAULTS['account']


class SnapshotTests(unittest.TestCase):
    def test_full_snapshot_values(self):
        fc = FakeClient()
        s = ba.snapshot(CFG, {}, NOW, client=fc, sleep=lambda x: None)
        self.assertTrue(s['ok'])
        self.assertIsNone(s['reason'])
        self.assertAlmostEqual(s['equity'], 234.57)
        self.assertEqual(s['open_symbols'], {'DOGE'})
        self.assertAlmostEqual(s['pnl_today'], -2.0 - 0.5 - 1.5)
        self.assertEqual(s['closed_trades'], 2)
        self.assertTrue(set(fc.paths) <= ba.ALLOWED_PATHS)
        self.assertEqual(ba.status_line(s), 'account: ok')

    def test_partial_failure_keeps_other_parts(self):
        s = ba.snapshot(CFG, {}, NOW, client=FakeClient(fail={'/openApi/swap/v2/trade/allFillOrders'}), sleep=lambda x: None)
        self.assertTrue(s['ok'])
        self.assertIsNone(s['closed_trades'])
        self.assertIn('history: api_100004', s['reason'])
        self.assertTrue(ba.status_line(s).startswith('account: partial'))

    def test_all_fail_and_missing_keys(self):
        s = ba.snapshot(CFG, {}, NOW, client=FakeClient(fail=ba.ALLOWED_PATHS), sleep=lambda x: None)
        self.assertFalse(s['ok'])
        self.assertTrue(ba.status_line(s).startswith('account: unavailable'))
        s = ba.snapshot(CFG, {}, NOW)
        self.assertFalse(s['ok'])
        self.assertIn('нет ключей', s['reason'])
        self.assertEqual(ba.snapshot(dict(CFG, enabled=False), {}, NOW)['reason'], 'disabled')

    def test_status_line_has_no_numbers_from_account(self):
        line = ba.status_line(ba.snapshot(CFG, {}, NOW, client=FakeClient(), sleep=lambda x: None))
        for v in ('234', 'DOGE', '4.57'):
            self.assertNotIn(v, line)

    def test_closing_orders_since(self):
        fills = [{'orderId': 1, 'realizedPnl': '1', 'time': 100}, {'orderId': 2, 'realizedPnl': '1', 'time': 500}]
        self.assertEqual(ba.closing_orders(fills, since_ms=200), 1)


def row(strategy=SHORT2, symbol='DOGE', side='SHORT'):
    sig = NOW - 2 * H
    return {'id': f'{symbol}:1h:{strategy}:{sig}', 'symbol': symbol, 'frame': '1h', 'strategy': strategy,
            'side': side, 'signal_open_ms': sig, 'reference_close': 100.0, 'stop': 103.0, 'take': 94.0,
            'status': 'pending', 'earliest_entry_ms': NOW + H, 'registered_at_ms': NOW - 600_000}


def acct(**kw):
    base = {'ok': True, 'reason': None, 'parts': {}, 'equity': 200.0, 'open_symbols': set(), 'pnl_today': 0.0,
            'unrealized': 0.0, 'closed_trades': 0}
    base.update(kw)
    return base


class IntegrationTests(unittest.TestCase):
    def prep(self, rows, account, settings=None, state=None, root=None):
        state = state if state is not None else {'notified': {}}
        root = root or tempfile.mkdtemp()
        buf = io.StringIO()
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'), mock.patch.object(ps, 'ACCOUNT', account), \
                redirect_stdout(buf):
            out = ps.prepare(root, {'trades': rows}, {'trades': []}, state, {}, NOW, None, settings or S)
        return out, state, root, buf.getvalue()

    def test_sizing_uses_real_equity_and_shows_balance(self):
        (notes, rep), st, root, log = self.prep([row()], acct(equity=200.0, closed_trades=12))
        text = notes[0][1]
        self.assertIn('Риск: $', text)
        self.assertIn('Риск: $3.00 (1.50%)', text)       # базовый риск 1.5% от эквити (2.5% при PF >= 1.8)
        (notes, rep), st, root, log = self.prep([row()], acct(equity=200.0, closed_trades=3))
        self.assertIn('Риск: $1.50 (0.75%)', notes[0][1])  # разгон считается по реальным сделкам
        self.assertIn('Риск: $', notes[0][1])

    def test_fallback_to_settings_deposit_without_account(self):
        (notes, rep), st, root, log = self.prep([row()], None)
        self.assertIn('Риск: $', notes[0][1])
        self.assertNotIn('Баланс BingX', notes[0][1])

    def test_ramp_uses_signal_count_when_history_unavailable(self):
        (notes, rep), st, root, log = self.prep([row()], acct(closed_trades=None))
        self.assertIn('Риск: $', notes[0][1])

    def test_open_position_symbol_skipped_silently(self):
        (notes, rep), st, root, log = self.prep([row(symbol='DOGE'), row(symbol='SOL')], acct(open_symbols={'DOGE'}))
        self.assertEqual(len(notes), 1)
        self.assertIn('SOLUSDT', notes[0][1])
        self.assertNotIn('DOGE', log)
        self.assertEqual(rep['skips_this_run'], [])
        self.assertNotIn('DOGE', json.dumps(st['public_signals']['seen_skips']))
        day = max(st['public_signals']['stats']['days'])
        self.assertEqual(st['public_signals']['stats']['days'][day]['blocked'], {'ACCOUNT_POSITION_OPEN': 1})

    def test_daily_limit_from_real_pnl(self):
        a = acct(equity=190.0, pnl_today=-15.0)                     # −15 / (190+15) = −7.3%: ручной убыток, сигналов нет
        (notes, rep), st, root, log = self.prep([row()], a)
        # с 13.12.2026 дневной лимит считается только по сделкам отправленных сигналов — ручной убыток его не включает
        self.assertEqual(len([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]), 1)
        self.assertFalse(rep['halted'])
        self.assertNotIn('DAILY_LOSS_LIMIT', [x['reason'] for x in rep['skips_this_run']])
        (notes, rep), st, root, log = self.prep([row()], acct(equity=190.0, pnl_today=-10.0))    # −5%: защита (≥3%), но не жёсткий лимит
        self.assertFalse(rep['halted'])
        self.assertNotIn('PROTECTION_STOP', [x['reason'] for x in rep['skips_this_run']])   # ручной убыток −5% тоже не считается
        (notes, rep), st, root, log = self.prep([row()], acct(equity=190.0, pnl_today=-5.0))     # −2.5% — можно
        self.assertFalse(rep['halted'])

    def test_unavailable_notice_once_per_day_and_no_crash(self):
        bad = {'ok': False, 'reason': 'api_100419', 'parts': {}, 'equity': None, 'open_symbols': None,
               'pnl_today': None, 'closed_trades': None}
        (notes, rep), st, root, log = self.prep([row()], bad)
        msgs = [n for n in notes if n[0].startswith('PUBLIC_ACCOUNT')]
        self.assertEqual(len(msgs), 1)
        self.assertIn('BingX read-only: недоступно (api_100419)', msgs[0][1])
        self.assertEqual(len([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]), 1)         # сигналы идут как раньше
        st['notified'][msgs[0][0]] = NOW
        (notes, rep), st, root, log = self.prep([], bad, state=st)
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_ACCOUNT')], [])

    def test_no_account_values_in_public_files(self):
        a = acct(equity=234.57, pnl_today=-3.21, closed_trades=7, open_symbols={'ZZPRIV'})                       # WIF теперь есть в публичном списке монет Hash Hedge
        (notes, rep), st, root, log = self.prep([row(symbol='DOGE')], a)
        blobs = [log, json.dumps(st, default=list), json.dumps(rep, default=list)]
        for f in Path(root).rglob('*.json'):
            blobs.append(f.read_text(encoding='utf-8'))
        joined = '\n'.join(blobs)
        for secret in ('234.57', '234.6', '3.21', 'ZZPRIV', 'KEY_', 'SECRET_'):
            self.assertNotIn(secret, joined, secret)
        self.assertEqual(rep['settings']['deposit_usd'], 20.0)
        self.assertIsNone(rep['day_result_pct_of_deposit'])
        self.assertIsNone(rep['risk_stage']['count'])
        self.assertNotIn('notional', json.dumps(st['public_signals']['sent']))
        self.assertIn('Риск: $', notes[0][1])                                     # только в Telegram

    def test_weekly_summary_gets_balance_line(self):
        txt = ps.weekly_summary_text({'models': {}}, None, 'Этап: x\nБаланс $200.00')
        self.assertIn('Баланс $200.00', txt)


if __name__ == '__main__':
    unittest.main()
