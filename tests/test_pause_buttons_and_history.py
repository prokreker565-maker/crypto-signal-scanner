"""Тесты для кнопок управления паузой в Telegram и фолбэка истории сделок BingX."""
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import bingx_account as ba
import portfolio
import public_signals as ps
import scanner

H = 3_600_000
DAY = ps.DAY_MS
NOW = 1_800_000_000_000 // DAY * DAY + 10 * H
DAY_KEY = ps._utc_key(NOW)
SHORT2 = 'OI_PRICE_EXPANSION_PROXY_SHORT_1H'


class _FakeHttpResp:
    def __init__(self, raw):
        self._raw = raw if isinstance(raw, bytes) else json.dumps(raw).encode('utf-8')

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _SeqOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append((req.full_url, req.data.decode('utf-8') if req.data else ''))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _FakeHttpResp(item)


class _FallbackClient:
    def __init__(self, fail_code='bad_json', fill_history_rows=None):
        self.fail_code = fail_code
        self.fill_history_rows = fill_history_rows if fill_history_rows is not None else []
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        if path.endswith('/balance'):
            return {'balance': {'asset': 'USDT', 'balance': '150.0', 'equity': '150.0', 'unrealizedProfit': '0'}}
        if path.endswith('/positions'):
            return []
        if path.endswith('/income'):
            return []
        if path.endswith('/allFillOrders'):
            raise ba.AccountError(self.fail_code)
        if path.endswith('/fillHistory'):
            return {'fill_history_orders': self.fill_history_rows, 'total': len(self.fill_history_rows)}
        return {}


def _market(now=NOW):
    bars_4h = [[now - (12 - i) * 4 * H, 100, 101, 99, 100, 1000] for i in range(12)]
    bars_1h = [[now - (48 - i) * H, 100, 102.5, 98.5, 100, 1000] for i in range(48)]
    return {'BTC:4h': bars_4h, 'BTC:1h': bars_1h, 'DOGE:1h': bars_1h}


def _cand(symbol='DOGE', strategy=SHORT2, now=NOW):
    sig = now - 2 * H
    return {'id': f'{symbol}:1h:{strategy}:{sig}', 'symbol': symbol, 'frame': '1h', 'strategy': strategy,
            'side': 'SHORT', 'signal_open_ms': sig, 'reference_close': 100.0, 'stop': 103.0, 'take': 94.0,
            'status': 'pending', 'registered_at_ms': now - H, 'earliest_entry_ms': now + H}


class PauseButtonsTests(unittest.TestCase):
    def test_pause_reply_markup_for_stop_and_halt(self):
        for key in (f'PUBLIC_PROTECT_STOP:{DAY_KEY}', f'PUBLIC_HALT:{DAY_KEY}'):
            rm = ps.notification_reply_markup(key)
            self.assertIsNotNone(rm)
            rows = rm['inline_keyboard']
            flat = [btn for row in rows for btn in row]
            callbacks = [b['callback_data'] for b in flat]
            self.assertEqual(callbacks, [f'pause_keep:{DAY_KEY}', f'pause_resume:{DAY_KEY}'])
        self.assertIsNone(ps.notification_reply_markup(f'PUBLIC_PROTECT_REDUCE:{DAY_KEY}'))
        self.assertIsNone(ps.notification_reply_markup('PUBLIC_SIGNAL:abc'))

    def test_telegram_sends_reply_markup(self):
        opener = _SeqOpener([{'ok': True, 'result': {'message_id': 1}}])
        rm = ps.pause_reply_markup(DAY_KEY)
        with mock.patch.dict('os.environ', {'TELEGRAM_BOT_TOKEN': 'tok', 'TELEGRAM_CHAT_ID': '12345'}),              mock.patch('urllib.request.urlopen', side_effect=opener.open):
            ok = scanner.telegram('pause text', reply_markup=rm)
        self.assertTrue(ok)
        self.assertEqual(len(opener.requests), 1)
        body = urllib.parse.parse_qs(opener.requests[0][1])
        self.assertEqual(json.loads(body['reply_markup'][0]), rm)

    def test_poll_resume_sets_override_and_allows_signals(self):
        updates = {
            'ok': True,
            'result': [
                {
                    'update_id': 101,
                    'callback_query': {
                        'id': 'cq-1',
                        'data': f'pause_resume:{DAY_KEY}',
                        'message': {'message_id': 55, 'chat': {'id': 9999}},
                    },
                }
            ],
        }
        opener = _SeqOpener([
            updates,
            {'ok': True},  # answerCallbackQuery
            {'ok': True},  # editMessageReplyMarkup
            {'ok': True},  # sendMessage
        ])
        state = {'notified': {}, 'public_signals': {'stats': {'days': {DAY_KEY: {'protect_stop': True}}}}}
        res = ps.poll_telegram_callbacks(
            state,
            env={'TELEGRAM_BOT_TOKEN': 'tok', 'TELEGRAM_CHAT_ID': '9999'},
            opener=opener,
        )
        self.assertTrue(res['ok'])
        self.assertEqual(res['processed'], 1)
        self.assertEqual(res['last_action'], f'resume:{DAY_KEY}')
        self.assertEqual(state['public_signals']['pause_override_day'], DAY_KEY)
        self.assertEqual(state['public_signals']['tg_update_offset'], 102)
        self.assertFalse(state['public_signals']['stats']['days'][DAY_KEY]['protect_stop'])
        methods = [u.rsplit('/', 1)[-1] for u, _ in opener.requests]
        self.assertEqual(methods, ['getUpdates', 'answerCallbackQuery', 'editMessageReplyMarkup', 'sendMessage'])

        # Now verify prepare() does NOT pause and allows signal on DAY_KEY even with -5.2% virtual PnL
        s = dict(
            ps.DEFAULTS,
            active_models=[SHORT2],
            only_a_signals=False,
            grading=dict(ps.DEFAULTS['grading'], a_min=0, b_min=0),
            daily_report_telegram=False,
            majors_only=dict(ps.DEFAULTS['majors_only'], auto=False),
            streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False),
            risk_stages=dict(ps.DEFAULTS['risk_stages'], enabled=False),
            protection=dict(ps.DEFAULTS['protection'], enabled=True, reduce_at_pct=2.0, stop_at_pct=4.0),
            block_btc_4h_regimes_short=[],
        )
        # Seed -5.2% realized virtual loss today
        state['public_signals']['sent'] = {
            'OLD1': {'ts': NOW - 4 * H, 'closed_ms': NOW - 2 * H, 'r': -1.3, 'risk_pct': 2.0, 'symbol': 'XRP', 'strategy': SHORT2},
            'OLD2': {'ts': NOW - 3 * H, 'closed_ms': NOW - H, 'r': -1.3, 'risk_pct': 2.0, 'symbol': 'ADA', 'strategy': SHORT2},
        }
        with tempfile.TemporaryDirectory() as td:
            Path(td, 'settings.json').write_text(json.dumps(s), encoding='utf-8')
            old_acct = ps.ACCOUNT
            ps.ACCOUNT = None
            try:
                notes, rep = ps.prepare(td, {'trades': [_cand()]}, {'trades': []}, state, _market(), NOW)
            finally:
                ps.ACCOUNT = old_acct
        self.assertFalse(rep['halted'])
        self.assertIsNone(rep['protection_tier'])
        self.assertNotIn('PROTECTION_STOP', [x['reason'] for x in rep['skips_this_run']])
        self.assertEqual([k for k, _ in notes if k.startswith(('PUBLIC_PROTECT_STOP:', 'PUBLIC_HALT:'))], [])
        self.assertEqual(len([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL:')]), 1)

    def test_wrong_chat_id_callback_is_ignored(self):
        updates = {
            'ok': True,
            'result': [
                {
                    'update_id': 200,
                    'callback_query': {
                        'id': 'cq-evil',
                        'data': f'pause_resume:{DAY_KEY}',
                        'message': {'message_id': 77, 'chat': {'id': 1111}},
                    },
                }
            ],
        }
        opener = _SeqOpener([updates])
        state = {'notified': {}}
        res = ps.poll_telegram_callbacks(
            state,
            env={'TELEGRAM_BOT_TOKEN': 'tok', 'TELEGRAM_CHAT_ID': '9999'},
            opener=opener,
        )
        self.assertTrue(res['ok'])
        self.assertEqual(res['processed'], 0)
        self.assertNotIn('pause_override_day', state.get('public_signals', {}))
        self.assertEqual(state['public_signals']['tg_update_offset'], 201)
        self.assertEqual(len(opener.requests), 1)  # only getUpdates, no answer/send

    def test_pause_keep_keeps_pause_active(self):
        updates = {
            'ok': True,
            'result': [
                {
                    'update_id': 305,
                    'callback_query': {
                        'id': 'cq-keep',
                        'data': f'pause_keep:{DAY_KEY}',
                        'message': {'message_id': 88, 'chat': {'id': 9999}},
                    },
                }
            ],
        }
        opener = _SeqOpener([updates, {'ok': True}, {'ok': True}, {'ok': True}])
        state = {'notified': {}, 'public_signals': {'pause_override_day': DAY_KEY}}
        res = ps.poll_telegram_callbacks(
            state,
            env={'TELEGRAM_BOT_TOKEN': 'tok', 'TELEGRAM_CHAT_ID': '9999'},
            opener=opener,
        )
        self.assertTrue(res['ok'])
        self.assertEqual(res['processed'], 1)
        self.assertEqual(res['last_action'], f'keep:{DAY_KEY}')
        self.assertNotIn('pause_override_day', state['public_signals'])

    def test_poll_network_error_is_safe(self):
        opener = _SeqOpener([TimeoutError('tg timeout')])
        state = {'notified': {}}
        res = ps.poll_telegram_callbacks(
            state,
            env={'TELEGRAM_BOT_TOKEN': 'tok', 'TELEGRAM_CHAT_ID': '9999'},
            opener=opener,
        )
        self.assertFalse(res['ok'])
        self.assertEqual(res['reason'], 'poll_failed')


class BingXHistoryFallbackTests(unittest.TestCase):
    def test_client_retries_empty_body_and_bad_json(self):
        # First call returns empty body, second succeeds
        op = _SeqOpener([b'', {'code': 0, 'data': {'ok': 1}}])
        c = ba.Client('KEY', 'SEC', opener=op, retries=1, sleep=lambda _: None)
        self.assertEqual(c.get('/openApi/swap/v2/user/balance'), {'ok': 1})
        self.assertEqual(c.calls, 2)

        # Persistent invalid JSON raises bad_json (no secret leak)
        op2 = _SeqOpener([b'<html>bad gateway</html>', b'<html>bad gateway</html>'])
        c2 = ba.Client('KEY_123', 'SEC_456', opener=op2, retries=1, sleep=lambda _: None)
        with self.assertRaises(ba.AccountError) as cm:
            c2.get('/openApi/swap/v2/trade/allFillOrders')
        self.assertEqual(cm.exception.code, 'bad_json')
        self.assertNotIn('KEY_123', str(cm.exception))
        self.assertNotIn('SEC_456', str(cm.exception))

    def test_history_falls_back_to_fill_history_on_bad_json(self):
        rows = [
            {'symbol': 'XMR-USDT', 'side': 'BUY', 'positionSide': 'LONG', 'price': '370.0', 'volume': '0.1',
             'filledTm': '2026-12-24T05:00:00+00:00', 'realizedPnl': '0', 'commission': '-0.02', 'orderId': '10', 'tradeId': 't1'},
            {'symbol': 'XMR-USDT', 'side': 'SELL', 'positionSide': 'LONG', 'price': '375.0', 'volume': '0.1',
             'filledTime': NOW - H, 'realizedPnl': '0.5', 'commission': '-0.02', 'orderId': '11', 'tradeId': 't2'},
        ]
        fc = _FallbackClient(fail_code='bad_json', fill_history_rows=rows)
        cfg = dict(ps.DEFAULTS['account'], count_trades_since='2026-12-10')
        snap = ba.snapshot(cfg, {'BINGX_SECRET_KEY': 'sec'}, NOW, client=fc, sleep=lambda _: None)
        self.assertTrue(snap['ok'])
        self.assertIsNone(snap['reason'])
        self.assertEqual(snap['parts']['history'], 'ok')
        self.assertEqual(snap['closed_trades'], 1)
        self.assertIsNotNone(snap['trades'])
        self.assertEqual(len(snap['trades']), 1)
        self.assertTrue(snap['trades'][0]['closed'])
        self.assertAlmostEqual(snap['trades'][0]['pnl'], 0.46, places=4)
        self.assertIn('/openApi/swap/v2/trade/fillHistory', [p for p, _ in fc.calls])


    def test_fill_history_without_realized_pnl_counts_closed_trades_and_pnl(self):
        rows = [
            {'symbol': 'ALLO-USDT', 'side': 'BUY', 'positionSide': 'LONG', 'price': '0.16816', 'volume': '200',
             'filledTime': NOW - 3 * H, 'commission': '-0.015', 'orderId': '20', 'tradeId': 'a1'},
            {'symbol': 'ALLO-USDT', 'side': 'SELL', 'positionSide': 'LONG', 'price': '0.17329', 'volume': '200',
             'filledTime': NOW - 2 * H, 'commission': '-0.015', 'orderId': '21', 'tradeId': 'a2'},
            {'symbol': 'ETH-USDT', 'side': 'SELL', 'positionSide': 'SHORT', 'price': '1474.12', 'volume': '0.11',
             'filledTm': '2026-12-24T05:00:00+00:00', 'commission': '-0.08', 'orderId': '22', 'tradeId': 'e1'},
            {'symbol': 'ETH-USDT', 'side': 'BUY', 'positionSide': 'SHORT', 'price': '1466.1', 'volume': '0.11',
             'filledTime': NOW - H, 'commission': '-0.08', 'orderId': '23', 'tradeId': 'e2'},
        ]
        fc = _FallbackClient(fail_code='bad_json', fill_history_rows=rows)
        cfg = dict(ps.DEFAULTS['account'], count_trades_since='2026-12-10')
        snap = ba.snapshot(cfg, {'BINGX_SECRET_KEY': 'sec'}, NOW, client=fc, sleep=lambda _: None)
        self.assertEqual(snap['parts']['history'], 'ok')
        self.assertIn('/openApi/swap/v2/trade/fillHistory', [p for p, _ in fc.calls])
        self.assertEqual(snap['closed_trades'], 2)
        by_sym = {t['sym']: t for t in snap['trades']}
        self.assertTrue(by_sym['ALLO']['closed'] and by_sym['ETH']['closed'])
        self.assertAlmostEqual(by_sym['ALLO']['pnl'], 0.996, places=3)
        self.assertAlmostEqual(by_sym['ETH']['pnl'], 0.722, places=3)
        self.assertEqual(sum(1 for t in snap['trades'] if t['closed'] and t['pnl'] > 0), 2)

    def test_norm_fill_parses_filled_time_and_iso_filled_tm(self):
        f1 = portfolio.norm_fill({
            'symbol': 'BTC-USDT', 'side': 'BUY', 'positionSide': 'LONG',
            'price': '45000', 'volume': '0.01', 'filledTime': 1798100000000, 'commission': '-0.1',
        })
        self.assertIsNotNone(f1)
        self.assertEqual(f1['t'], 1798100000000)

        f2 = portfolio.norm_fill({
            'symbol': 'ETH-USDT', 'side': 'SELL', 'positionSide': 'SHORT',
            'price': '1500', 'volume': '0.2', 'filledTm': '2026-12-24T10:00:00Z', 'commission': '-0.05',
        })
        self.assertIsNotNone(f2)
        self.assertGreater(f2['t'], 0)


if __name__ == '__main__':
    unittest.main()
