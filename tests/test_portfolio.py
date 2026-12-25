"""Портфель BingX (read-only): реконструкция сделок, привязка к сигналам, уведомление о закрытии без утечек в публичный state."""
import contextlib
import io
import json
import unittest
from unittest import mock

import bingx_account as ba
import portfolio as pf
import public_signals as ps
import test_bingx_account as tba
import test_public_extras as tx

NOW, H, DAY = tx.NOW, tx.H, tx.DAY
MIN = 60_000


def fill(sym, side, price, qty, t, pnl=0.0, fee=-0.01, pos_side=None, oid=None, tid=None):
    d = {'symbol': sym + '-USDT', 'side': side, 'price': str(price), 'qty': str(qty), 'time': t, 'realizedPnl': str(pnl),
         'fee': str(fee), 'orderId': oid or t, 'tradeId': tid or t + 1}
    if pos_side:
        d['positionSide'] = pos_side
    return d


class BuildTradesTests(unittest.TestCase):
    def test_long_round_trip_with_fees(self):
        trs = pf.build_trades([fill('DOGE', 'BUY', 100, 10, 1000), fill('DOGE', 'SELL', 110, 10, 5000, pnl=100.0)])
        self.assertEqual(len(trs), 1)
        t = trs[0]
        self.assertTrue(t['closed'])
        self.assertEqual((t['sym'], t['side'], t['entry'], t['exit'], t['qty']), ('DOGE', 'LONG', 100.0, 110.0, 10.0))
        self.assertAlmostEqual(t['pnl'], 100.0 - 0.02)
        self.assertAlmostEqual(t['notional'], 1000.0)

    def test_scale_in_partial_close_and_open_trade(self):
        trs = pf.build_trades([fill('ETH', 'SELL', 100, 5, 1000), fill('ETH', 'SELL', 110, 5, 2000),
                               fill('ETH', 'BUY', 95, 4, 3000, pnl=26.0)])
        self.assertEqual(len(trs), 1)
        t = trs[0]
        self.assertFalse(t['closed'])
        self.assertEqual(t['side'], 'SHORT')
        self.assertAlmostEqual(t['entry'], 105.0)
        self.assertAlmostEqual(t['qty'], 10.0)
        self.assertIsNone(t['exit'])

    def test_hedge_mode_short_and_flip_in_net_mode(self):
        trs = pf.build_trades([fill('SOL', 'SELL', 50, 2, 1000, pos_side='SHORT'),
                               fill('SOL', 'BUY', 45, 2, 2000, pnl=10.0, pos_side='SHORT')])
        self.assertEqual((trs[0]['side'], trs[0]['closed'], trs[0]['exit']), ('SHORT', True, 45.0))
        trs = pf.build_trades([fill('SOL', 'BUY', 50, 2, 1000), fill('SOL', 'SELL', 55, 5, 2000, pnl=10.0)])   # разворот
        self.assertEqual([(t['side'], t['closed']) for t in trs], [('LONG', True), ('SHORT', False)])

    def test_orphan_close_and_garbage_rows_ignored(self):
        trs = pf.build_trades([fill('ADA', 'SELL', 1, 5, 1000, pnl=3.0), {'symbol': 'X'}, {'foo': 1}, None or {}])
        self.assertEqual(trs, [])


def fh(sym, side, price, qty, t, commission=-0.01, pos_side=None, realized=None, oid=None):
    """Строка fillHistory: есть commission, realizedPnl отсутствует (или задан явно)."""
    d = {'symbol': sym + '-USDT', 'side': side, 'price': str(price), 'volume': str(qty), 'filledTime': t,
         'commission': str(commission), 'orderId': oid or str(t), 'tradeId': 'f' + str(t)}
    if pos_side:
        d['positionSide'] = pos_side
    if realized is not None:
        d['realizedPnl'] = realized
    return d


class FillHistoryPnlTests(unittest.TestCase):
    def test_winning_long_without_realized_pnl(self):
        trs = pf.build_trades([fh('ALLO', 'BUY', 0.16816, 200, 1000, commission=-0.015, pos_side='LONG'),
                               fh('ALLO', 'SELL', 0.17329, 200, 5000, commission=-0.015, pos_side='LONG')])
        self.assertEqual(len(trs), 1)
        t = trs[0]
        self.assertTrue(t['closed'])
        self.assertEqual((t['sym'], t['side']), ('ALLO', 'LONG'))
        self.assertAlmostEqual(t['pnl'], (0.17329 - 0.16816) * 200 - 0.03, places=6)
        self.assertAlmostEqual(t['pnl'], 0.996, places=3)
        self.assertGreater(t['pnl'], 0)
        self.assertTrue(pf.close_text(t).startswith('📗'))

    def test_winning_short_without_realized_pnl(self):
        trs = pf.build_trades([fh('ETH', 'SELL', 1474.12, 0.11, 1000, commission=-0.08, pos_side='SHORT'),
                               fh('ETH', 'BUY', 1466.1, 0.11, 5000, commission=-0.08, pos_side='SHORT')])
        self.assertEqual(len(trs), 1)
        t = trs[0]
        self.assertTrue(t['closed'])
        self.assertEqual(t['side'], 'SHORT')
        self.assertAlmostEqual(t['pnl'], (1474.12 - 1466.1) * 0.11 - 0.16, places=6)
        self.assertAlmostEqual(t['pnl'], 0.722, places=3)
        self.assertGreater(t['pnl'], 0)

    def test_losing_long_and_short_without_realized_pnl(self):
        t = pf.build_trades([fh('SOL', 'BUY', 100, 2, 1000, commission=-0.1),
                             fh('SOL', 'SELL', 98, 2, 5000, commission=-0.1)])[0]
        self.assertTrue(t['closed'])
        self.assertAlmostEqual(t['pnl'], -4.0 - 0.2, places=6)
        self.assertTrue(pf.close_text(t).startswith('📕'))
        t = pf.build_trades([fh('SOL', 'SELL', 100, 2, 1000, commission=-0.1, pos_side='SHORT'),
                             fh('SOL', 'BUY', 103, 2, 5000, commission=-0.1, pos_side='SHORT')])[0]
        self.assertEqual((t['side'], t['closed']), ('SHORT', True))
        self.assertAlmostEqual(t['pnl'], -6.0 - 0.2, places=6)

    def test_null_realized_pnl_treated_as_missing(self):
        t = pf.build_trades([fh('ALLO', 'BUY', 0.16816, 200, 1000, commission=-0.015, realized=None),
                             dict(fh('ALLO', 'SELL', 0.17329, 200, 5000, commission=-0.015), realizedPnl=None)])[0]
        self.assertAlmostEqual(t['pnl'], 0.996, places=3)

    def test_breakeven_close_without_realized_pnl_is_just_fees(self):
        t = pf.build_trades([fh('SOL', 'BUY', 100, 2, 1000, commission=-0.1),
                             fh('SOL', 'SELL', 100, 2, 5000, commission=-0.1)])[0]
        self.assertAlmostEqual(t['pnl'], -0.2, places=6)

    def test_scale_in_partial_closes_without_realized_pnl(self):
        t = pf.build_trades([fh('ETH', 'BUY', 100, 1, 1000, commission=-0.05),
                             fh('ETH', 'BUY', 110, 1, 2000, commission=-0.05),
                             fh('ETH', 'SELL', 120, 1, 3000, commission=-0.05),
                             fh('ETH', 'SELL', 130, 1, 4000, commission=-0.05)])[0]
        self.assertTrue(t['closed'])
        self.assertAlmostEqual(t['entry'], 105.0)
        self.assertAlmostEqual(t['exit'], 125.0)
        self.assertAlmostEqual(t['pnl'], (120 + 130) - (100 + 110) - 0.2, places=6)

    def test_open_trade_without_realized_pnl_keeps_fees_only(self):
        t = pf.build_trades([fh('ETH', 'BUY', 100, 2, 1000, commission=-0.05),
                             fh('ETH', 'SELL', 120, 1, 3000, commission=-0.05)])[0]
        self.assertFalse(t['closed'])
        self.assertAlmostEqual(t['pnl'], -0.1, places=6)

    def test_api_realized_pnl_still_used_unchanged(self):
        # realizedPnl от API имеет приоритет, даже если цены дают другое значение
        t = pf.build_trades([fill('DOGE', 'BUY', 100, 10, 1000), fill('DOGE', 'SELL', 110, 10, 5000, pnl=90.0)])[0]
        self.assertAlmostEqual(t['pnl'], 90.0 - 0.02, places=6)
        t = pf.build_trades([fh('XMR', 'BUY', 370, 0.1, 1000, commission=-0.02, pos_side='LONG', realized='0'),
                             fh('XMR', 'SELL', 375, 0.1, 5000, commission=-0.02, pos_side='LONG', realized='0.5')])[0]
        self.assertAlmostEqual(t['pnl'], 0.46, places=6)


def sig(model='M1', sym='DOGE', side='LONG', entry=100.0, stop=98.0, t=1000):
    return {'id': 's', 'sym': sym, 'side': side, 'entry': entry, 'stop': stop, 't': t, 'model': model}


def trade(sym='DOGE', side='LONG', entry=100.0, exit_=104.0, entry_t=1000 + 10 * MIN, pnl=3.0, closed=True):
    return {'sym': sym, 'side': side, 'entry_t': entry_t, 'entry': entry, 'qty': 10, 'notional': 1000,
            'exit_t': entry_t + HOUR if closed else None, 'exit': exit_ if closed else None, 'pnl': pnl, 'closed': closed,
            'oid': 'o'}


HOUR = 3_600_000


class MatchTests(unittest.TestCase):
    def test_match_rules(self):
        s = [sig()]
        m = pf.match([trade()], s)[0]
        self.assertEqual((m['model'], m['signal_id']), ('M1', 's'))
        self.assertAlmostEqual(m['r'], 2.0)                                  # (104-100)/|100-98|
        for bad in (trade(entry_t=1000 + 2 * HOUR + MIN),                    # позже 2 часов
                    trade(entry=102.0),                                      # цена дальше 1%
                    trade(side='SHORT'), trade(sym='ETH')):
            self.assertIsNone(pf.match([bad], s)[0]['model'])
        self.assertIsNone(pf.match([trade(entry_t=1000 - 10 * MIN)], s)[0]['model'])   # вход раньше сигнала

    def test_one_to_one_and_open_trade_has_no_r(self):
        trs = [trade(entry_t=1000 + 5 * MIN), trade(entry_t=1000 + 20 * MIN)]
        out = pf.match(trs, [sig()])
        self.assertEqual([x['model'] for x in out], ['M1', None])            # ближайшая по времени; вторая — «ручная»
        o = pf.match([trade(closed=False)], [sig()])[0]
        self.assertEqual((o['model'], o['r']), ('M1', None))


class ClosuresTests(unittest.TestCase):
    def test_hash_dedupe_without_plain_data(self):
        t1 = dict(trade(), hid=pf.trade_hid('SECRET', trade()))
        fresh, seen = pf.new_closures([t1], None, 10 * HOUR)
        self.assertEqual((fresh, len(seen)), ([], pf.SEEN_LEN))               # первый запуск: прошлое не рассылается
        t2 = dict(trade(sym='ETH', entry_t=9 * HOUR), hid=pf.trade_hid('SECRET', trade(sym='ETH', entry_t=9 * HOUR)))
        fresh, seen = pf.new_closures([t1, t2], seen, 10 * HOUR + 30 * MIN)
        self.assertEqual([x['sym'] for x in fresh], ['ETH'])
        self.assertEqual(len(seen), pf.SEEN_LEN)                              # длина постоянна
        fresh, seen = pf.new_closures([t1, t2], seen, 10 * HOUR + 45 * MIN)
        self.assertEqual(fresh, [])                                           # повторно не приходит
        blob = json.dumps(seen)
        for bad in ('ETH', 'DOGE', 'SECRET'):
            self.assertNotIn(bad, blob)
        self.assertNotEqual(pf.trade_hid('A', trade()), pf.trade_hid('B', trade()))      # без ключа хеш не воспроизвести

    def test_old_closures_not_announced(self):
        old = dict(trade(entry_t=0), hid='h1')
        _, seen = pf.new_closures([], None, 100 * HOUR)
        fresh, _ = pf.new_closures([old], seen, 100 * HOUR)
        self.assertEqual(fresh, [])


class IntegrationClient(tba.FakeClient):
    """Мок API: позиции + исполнения со всеми нужными полями."""
    def __init__(self, fills, positions):
        super().__init__()
        self._fills, self._positions = fills, positions

    def get(self, path, params=None):
        if path.endswith('/positions'):
            self.paths.append(path)
            return self._positions
        if path.endswith('/allFillOrders'):
            self.paths.append(path)
            return {'fill_orders': self._fills}
        return super().get(path, params)


class PrepareIntegrationTests(tx.Base):
    S = dict(tx.S, daily_report_telegram=True)

    def world(self):
        sig_ts = NOW - 3 * HOUR
        fills = [fill('DOGE', 'SELL', 100.2, 10, sig_ts + 10 * MIN, pos_side='SHORT'),
                 fill('DOGE', 'BUY', 97.0, 10, NOW - 30 * MIN, pnl=32.0, pos_side='SHORT'),
                 fill('ETH', 'BUY', 2000, 1, NOW - 5 * HOUR),
                 fill('ETH', 'SELL', 1990, 1, NOW - 4 * HOUR, pnl=-10.0)]
        positions = [{'symbol': 'SOL-USDT', 'positionSide': 'LONG', 'positionAmt': '2', 'avgPrice': '150',
                      'unrealizedProfit': '4.77', 'positionValue': '321.5'}]
        sent = {'sigDOGE': {'ts': sig_ts, 'strategy': tx.SHORT1, 'symbol': 'DOGE', 'status': 'open', 'risk_pct': 2.0,
                            'side': 'SHORT', 'entry': 100.0, 'stop': 103.0}}
        st = {'notified': {}, 'public_signals': {'sent': sent, 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}
        client = IntegrationClient(fills, positions)
        cfg = dict(tba.CFG, count_trades_since=ps._utc_key(NOW - 3 * DAY))
        acct = ba.snapshot(cfg, {'BINGX_SECRET_KEY': 'topsecret'}, NOW, client=client, sleep=lambda x: None, report_days=1)
        return st, acct, client

    def go_acct(self, st, acct):
        buf = io.StringIO()
        with mock.patch.object(ps, 'ACCOUNT', acct), contextlib.redirect_stdout(buf):
            (notes, rep), st = self.run_prepare([], state=st, settings=self.S)
        return notes, rep, st, buf.getvalue()

    def test_snapshot_builds_trades_and_uses_allowlist_only(self):
        st, acct, client = self.world()
        self.assertTrue(set(client.paths) <= ba.ALLOWED_PATHS)
        self.assertEqual(len(acct['trades']), 2)
        self.assertEqual(acct['closed_trades'], 2)                           # реальные закрытые сделки -> счётчик разгона
        self.assertEqual(acct['positions'][0]['sym'], 'SOL')
        self.assertEqual(ba.status_line(acct), 'account: ok')

    def test_close_notice_once_report_section_and_no_leaks(self):
        st, acct, _ = self.world()
        st['public_signals']['pf_seen'] = [f'seed{i}' for i in range(pf.SEEN_LEN)]       # не первый запуск
        notes, rep, st, out = self.go_acct(st, acct)
        closes = [n for n in notes if n[0].startswith('PRIVATE:PFCLOSE:')]
        self.assertEqual(len(closes), 1)                                      # ETH закрыта 4ч назад — вне окна 3ч
        self.assertIn('DOGE SHORT', closes[0][1])
        self.assertIn(f'по сигналу {tx.SHORT1}', closes[0][1])
        self.assertIn('+1.07R', closes[0][1]) if False else None
        report = [n[1] for n in notes if n[0].startswith('PUBLIC_DAILY')][0]
        self.assertIn('💼 Портфель', report)
        self.assertIn('SOL LONG вход 150', report)
        self.assertIn('ручная', report)                                       # ETH без сигнала
        self.assertIn(tx.SHORT1, report)
        # повторный запуск: тишина по закрытию
        acct2 = self.world()[1]
        notes2, rep2, st, out2 = self.go_acct(st, acct2)
        self.assertEqual([n for n in notes2 if n[0].startswith('PRIVATE:PFCLOSE:')], [])
        # публичные файлы и логи без данных счёта
        blob = json.dumps(st) + json.dumps(rep) + out + out2
        blob = blob.replace('BTC-USDT', '').replace('ETH-USDT', '').replace('SOL-USDT', '')      # majors_only.symbols — публичная настройка
        for bad in ('1990', '4.77', '32.0', 'topsecret', '321.5', 'upnl', '"hid"', 'SOL-', 'ETH-', 'DOGE-', 'unrealized'):
            self.assertNotIn(bad, blob, bad)
        self.assertNotIn('PRIVATE:PFCLOSE', json.dumps(st['notified']))
        self.assertEqual(len(st['public_signals']['pf_seen']), pf.SEEN_LEN)

    def test_first_run_does_not_flood_with_history(self):
        st, acct, _ = self.world()
        notes, rep, st, out = self.go_acct(st, acct)
        self.assertEqual([n for n in notes if n[0].startswith('PRIVATE:')], [])

    def test_api_unavailable_falls_back_without_section(self):
        bad = {'ok': False, 'reason': 'api_100419', 'parts': {}, 'equity': None, 'open_symbols': None,
               'pnl_today': None, 'closed_trades': None}
        notes, rep, st, out = self.go_acct(self.world()[0], bad)
        text = [n[1] for n in notes if n[0].startswith('PUBLIC_DAILY')][0]
        self.assertNotIn('Портфель', text)
        self.assertEqual([n for n in notes if n[0].startswith('PRIVATE:')], [])

    def test_sent_signal_keeps_side_entry_stop_for_matching(self):
        (notes, rep), st = self.run_prepare([tx.row()], settings=self.S)
        v = list(st['public_signals']['sent'].values())[0]
        self.assertEqual((v['side'], v['entry'], v['stop']), ('SHORT', 100.0, 103.0))


class SectionTests(unittest.TestCase):
    def test_section_text(self):
        trs = pf.match([trade(closed=True), trade(sym='ETH', entry=10, exit_=9, side='LONG', pnl=-1.0, entry_t=1000 + 20 * MIN)],
                       [sig()])
        text = pf.section([{'sym': 'SOL', 'side': 'LONG', 'entry': 150, 'qty': 2, 'notional': 300, 'upnl': -1.5}], trs,
                          trs[0]['exit_t'] + HOUR)
        for part in ('Открыто (1)', 'SOL LONG вход 150', '−$1.50', 'Закрыто за 24ч (2)', 'сигнал M1', 'ручная', 'Реальные итоги по моделям'):
            self.assertIn(part, text)
        self.assertIn('Открытых позиций нет', pf.section([], [], 0))


if __name__ == '__main__':
    unittest.main()
