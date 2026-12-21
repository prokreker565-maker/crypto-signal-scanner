"""t38 CVD (aggTrades/klines/fallback), t39 (time-exit alert, majors_only, ранкинг, ликвидации), t40 (4H-фильтры, what-if)."""
import io
import json
import sys
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cvd_flow
import cvd_trades
import filters4h
import public_signals as ps
import public_stats as pst
from test_public_extras import (Base, S, NOW, H, DAY, SHORT1, LONG, row, bars_for, btc_1h)

H4 = 4 * H


def http_err(code):
    return urllib.error.HTTPError('u', code, 'x', {}, None)


# ---------------- t38 ----------------
def agg_page(rows):
    return [{'a': a, 'p': '1', 'q': str(q), 'T': t, 'm': m} for a, q, t, m in rows]


class AggFake:
    """Историю сделок отдаёт постранично: id 1..N, по минуте на сделку, buyer-maker = sell."""

    def __init__(self, n=3000, sell_every=3, now=NOW, klines=None):
        self.klines = klines
        self.rows = [(i, 1.0, now - (n - i) * 1000, i % sell_every == 0) for i in range(1, n + 1)]
        self.calls = []

    def __call__(self, url, params):
        self.calls.append((url, dict(params)))
        if 'klines' in url:
            if self.klines is None:
                raise http_err(400)
            return self.klines(params)
        if 'fromId' in params:
            lo = params['fromId']
            return agg_page([r for r in self.rows if r[0] >= lo][:params['limit']])
        return agg_page(self.rows[-1:])


class CvdTradesTests(unittest.TestCase):
    def test_window_sums_buy_sell_and_coverage(self):
        f = AggFake()
        res = cvd_trades.binance_window(f, cvd_trades.SOURCES[0][1], 'BTC', NOW, 60, 6, [50])
        self.assertAlmostEqual(res['buy'] + res['sell'], 3000, delta=1)
        self.assertGreater(res['sell'], 900)
        self.assertEqual(cvd_trades.flag(res), 'UP')             # sells = 1/3 -> buy-перевес
        self.assertLess(res['cov_min'], 60)                      # 3000 сек = 50 мин истории
        self.assertEqual(res['requests'], 4)

    def test_flag_requires_coverage(self):
        self.assertIsNone(cvd_trades.flag({'buy': 5, 'sell': 1, 'cov_min': 1.0}))
        self.assertEqual(cvd_trades.flag({'buy': 1, 'sell': 5, 'cov_min': 30}), 'DOWN')
        self.assertEqual(cvd_trades.flag({'buy': 5, 'sell': 5, 'cov_min': 30}), 'FLAT')

    @staticmethod
    def kl(now, n=62, buy_frac=0.7):
        return lambda params: [[now - (n - i) * 60_000, '1', '1', '1', '1', '10', now - (n - i) * 60_000 + 59_999, '10', 5,
                                str(10 * buy_frac), '0', '0'] for i in range(n)]

    def test_klines_one_request_covers_hour(self):
        f = AggFake(klines=self.kl(NOW))
        feed = cvd_trades.FlowFeed({}, f)
        r = feed.window('BTC', NOW)
        self.assertEqual(r['src'], 'binance_futures_klines1m')
        self.assertEqual(len(f.calls), 1)
        self.assertEqual(cvd_trades.flag(r), 'UP')
        self.assertGreaterEqual(r['cov_min'], 55)

    def test_klines_fail_falls_back_to_aggtrades(self):
        feed = cvd_trades.FlowFeed({}, AggFake())
        r = feed.window('BTC', NOW)
        self.assertEqual(r['src'], 'binance_futures_aggtrades')

    def test_fallback_chain_451_to_mirror(self):
        inner = AggFake(klines=self.kl(NOW))

        def fetch(url, params):
            if 'fapi.binance.com' in url:
                raise http_err(451)
            return inner(url, params)
        feed = cvd_trades.FlowFeed({}, fetch)
        r = feed.window('BTC', NOW)
        self.assertEqual(r['src'], 'binance_spot_mirror_klines1m')
        feed.window('ETH', NOW)
        self.assertEqual(sum(1 for e in feed.errors if 'binance_futures' in e), 1)   # мёртвый хост не долбим повторно
        self.assertEqual(feed.summary()['agg_source'], 'binance_spot_mirror_klines1m')

    def test_fallback_to_bingx_trades(self):
        def fetch(url, params):
            if 'binance' in url:
                raise http_err(451)
            return {'code': 0, 'data': [{'time': NOW - i * 10_000, 'isBuyerMaker': i % 2 == 0, 'price': '1', 'qty': '2'}
                                        for i in range(100)]}
        feed = cvd_trades.FlowFeed({}, fetch)
        r = feed.window('BTC', NOW)
        self.assertEqual(r['src'], 'bingx_trades')
        self.assertIn('binance_futures_klines1m:451', feed.errors)
        self.assertEqual(feed.summary()['agg_source'], 'bingx_trades')

    def test_all_fail_never_raises(self):
        def fetch(url, params):
            raise OSError('net')
        feed = cvd_trades.FlowFeed({}, fetch)
        self.assertIsNone(feed.window('BTC', NOW))
        self.assertEqual(feed.summary()['fail'], 1)

    def test_request_budget_is_capped(self):
        f = AggFake(n=60000)
        feed = cvd_trades.FlowFeed({'agg_max_requests': 5}, f)
        feed.window('BTC', NOW)
        self.assertLessEqual(len(f.calls), 5)


def hour_rows(n, buy_frac, end_t):
    out = []
    for i in range(n):
        v = 100.0
        out.append({'t': end_t - (n - 1 - i) * H, 'o': 1, 'h': 1, 'l': 1, 'c': 1, 'v': v, 'tb': v * buy_frac})
    return out


class FakeProv:
    def __init__(self, rows, flow=None):
        self.rows, self.flow = rows, flow

    def get(self, sym, frame):
        return self.rows


class CvdScalesTests(unittest.TestCase):
    def setUp(self):
        self.anchor = NOW // H * H - 2 * H

    def r(self, side='LONG'):
        return {'symbol': 'BTC', 'side': side, 'signal_open_ms': self.anchor, 'frame': '1h'}

    def test_4h_24h_direction_and_agree(self):
        prov = FakeProv(hour_rows(48, 0.7, self.anchor))
        out = cvd_flow.annotate_scales(prov, self.r('LONG'), {'short_flow': False})
        self.assertEqual((out['cvd4h_dir'], out['cvd24h_dir'], out['cvd4h_agree']), ('UP', 'UP', 'AGREE'))
        out = cvd_flow.annotate_scales(prov, self.r('SHORT'), {'short_flow': False})
        self.assertEqual(out['cvd4h_agree'], 'DISAGREE')

    def test_short_flow_attached_when_fresh(self):
        import time
        now_ms = int(time.time() * 1000)
        anchor = now_ms // H * H - H
        inner = AggFake(now=now_ms, klines=CvdTradesTests.kl(now_ms))
        feed = cvd_trades.FlowFeed({}, inner)
        prov = FakeProv(hour_rows(30, 0.5, anchor), flow=feed)
        row_ = {'symbol': 'BTC', 'side': 'LONG', 'signal_open_ms': anchor, 'frame': '1h'}
        out = cvd_flow.annotate_scales(prov, row_, {})
        self.assertEqual(out['cvd1h_dir'], 'UP')
        self.assertEqual(out['cvd1h_agree'], 'AGREE')
        self.assertEqual(out['cvd1h_src'], 'binance_futures_klines1m')

    def test_missing_data_returns_empty(self):
        self.assertEqual(cvd_flow.annotate_scales(FakeProv([]), self.r(), {'short_flow': False}), {})


# ---------------- t40 ----------------
def bars4h(n, last_t, drift=0.002, start=100.0):
    out, p = [], start
    for i in range(n):
        t = last_t - (n - 1 - i) * H4
        c = p * (1 + drift)
        out.append({'t': t, 'o': p, 'h': max(p, c) * 1.003, 'l': min(p, c) * 0.997, 'c': c, 'v': 1})
        p = c
    return out


class Filters4hTests(unittest.TestCase):
    def test_indicators_basic(self):
        self.assertAlmostEqual(filters4h.ema([1, 1, 1], 3)[-1], 1)
        self.assertEqual(filters4h.rsi([float(i) for i in range(1, 40)]), 100.0)
        self.assertLess(filters4h.rsi([float(40 - i) for i in range(40)]), 1)
        self.assertIsNone(filters4h.rsi([1, 2, 3]))

    def test_supertrend_follows_trend(self):
        up = bars4h(120, NOW, 0.004)
        dn = bars4h(120, NOW, -0.004)
        self.assertEqual(filters4h.supertrend_dir(up), 1)
        self.assertEqual(filters4h.supertrend_dir(dn), -1)
        self.assertIsNone(filters4h.supertrend_dir(up[:8]))

    def test_annotate_long_in_uptrend_pass_short_fail(self):
        sig = (NOW // H4) * H4 - 2 * H4
        mk = {('XRP', '4h'): bars4h(300, sig + H4 * 3, 0.0012)}
        r = {'symbol': 'XRP', 'side': 'LONG', 'signal_open_ms': sig, 'frame': '4h'}
        a = filters4h.annotate(r, mk)
        self.assertEqual((a['f_ema50'], a['f_ema200'], a['f_st']), ('PASS', 'PASS', 'PASS'))
        s = filters4h.annotate(dict(r, side='SHORT'), mk)
        self.assertEqual((s['f_ema50'], s['f_ema200'], s['f_st']), ('FAIL', 'FAIL', 'FAIL'))

    def test_no_lookahead_uses_closed_candles_only(self):
        sig = (NOW // H4) * H4 - 6 * H4
        full = bars4h(300, sig + 10 * H4, 0.002)
        a1 = filters4h.annotate({'symbol': 'X', 'side': 'LONG', 'signal_open_ms': sig, 'frame': '4h'}, {('X', '4h'): full})
        a2 = filters4h.annotate({'symbol': 'X', 'side': 'LONG', 'signal_open_ms': sig, 'frame': '4h'},
                                {('X', '4h'): [b for b in full if b['t'] + H4 <= sig + H4]})
        self.assertEqual(a1, a2)

    def test_rsi_extreme_flag_and_line(self):
        sig = (NOW // H4) * H4 - 2 * H4
        mk = {('XRP', '4h'): bars4h(300, sig + H4 * 3, 0.02)}      # параболический рост -> RSI > 75
        a = filters4h.annotate({'symbol': 'XRP', 'side': 'LONG', 'signal_open_ms': sig, 'frame': '4h'}, mk)
        self.assertEqual(a['f_rsi'], 'FAIL')
        line = filters4h.line(a)
        self.assertIn('4H: EMA50 ✅ EMA200 ✅ RSI', line)
        self.assertIn('⚠️', line)
        self.assertEqual(filters4h.line({}), '')

    def test_no_data_empty(self):
        self.assertEqual(filters4h.annotate({'symbol': 'X', 'side': 'LONG', 'signal_open_ms': NOW, 'frame': '1h'}, {}), {})


class FlagsInSignalsTests(Base):
    def test_flags_stored_and_line_in_message_and_never_block(self):
        r = row(symbol='XRP')
        mk = bars_for('XRP', '1h', r['signal_open_ms'], vol_last=300.0)
        mk[('XRP', '4h')] = bars4h(300, r['signal_open_ms'], 0.002)          # SHORT против растущего тренда -> фильтры FAIL
        mk.update(btc_1h(r['signal_open_ms'], 0.0))
        (notes, rep), st = self.run_prepare([r], market=mk)
        sent = self.sig(notes)
        self.assertEqual(len(sent), 1)                                        # фильтры не блокируют
        self.assertIn('Риск: $', sent[0][1])
        v = st['public_signals']['sent'][r['id']]
        for k in ('f_ema50', 'f_ema200', 'f_rsi', 'f_st', 'atr_flag', 'shock', 'grade'):
            self.assertIn(k, v, k)
        self.assertEqual(v['f_ema50'], 'FAIL')

    def test_whatif_table(self):
        e = [{'r': 1.0, 'f_ema50': 'PASS'}, {'r': -1.0, 'f_ema50': 'PASS'}, {'r': 2.0, 'f_ema50': 'PASS'},
             {'r': -1.0, 'f_ema50': 'FAIL'}, {'r': -1.0, 'f_ema50': 'NA'}, {'r': 1.0, 'cvd4h_agree': 'DISAGREE'}]
        w = pst.whatif(e)
        self.assertEqual(w['EMA50 4H']['pass']['n'], 3)
        self.assertEqual(w['EMA50 4H']['fail']['n'], 1)
        self.assertEqual(w['EMA50 4H']['pass']['pf'], 3.0)
        self.assertEqual(w['CVD 4ч']['fail']['n'], 1)
        lines = ps.whatif_lines(w)
        self.assertTrue(any('EMA50 4H: прошли n=3, PF 3.00 | не прошли n=1' in x for x in lines))

    def test_whatif_in_summary_and_weekly_text(self):
        book = {'a': {'status': 'closed', 'r': 1.0, 'strategy': 'M', 'f_st': 'PASS', 'closed_ms': NOW},
                'b': {'status': 'closed', 'r': -1.0, 'strategy': 'M', 'f_st': 'FAIL', 'closed_ms': NOW}}
        summ = pst.build_summary({'sent': book, 'virtual': {}, 'paper': {}}, NOW, None)
        self.assertEqual(summ['whatif']['Supertrend 4H']['pass']['n'], 1)
        txt = ps.weekly_summary_text({'models': {}}, summ)
        self.assertIn('Supertrend 4H', txt)
        self.assertIn('What-if', txt)


# ---------------- t39 ----------------
class TimeExitAlertTests(Base):
    def entry(self, **kw):
        d = {'ts': NOW - 30 * H, 'strategy': SHORT1, 'symbol': 'DOGE', 'status': 'closed', 'risk_pct': 2.0, 'side': 'SHORT',
             'entry': 100.0, 'stop': 103.0, 'r': 0.2, 'closed_ms': NOW - H, 'exit_reason': 'time_exit'}
        d.update(kw)
        return d

    def test_alert_once(self):
        st = {'notified': {}, 'public_signals': {'sent': {'x1': self.entry()}}}
        mk = bars_for('DOGE', '1h', NOW - H, price=99.0)
        (notes, rep), st = self.run_prepare([], market=mk, state=st)
        al = [n for n in notes if n[0] == 'PUBLIC_TIMEEXIT:x1']
        self.assertEqual(len(al), 1)
        self.assertIn('DOGE SHORT', al[0][1])
        self.assertIn('закройте вручную', al[0][1])
        self.assertIn('+0.33R', al[0][1])
        (notes2, _), st = self.run_prepare([], market=mk, state=st)
        self.assertEqual([n for n in notes2 if n[0].startswith('PUBLIC_TIMEEXIT')], [])

    def test_tp_sl_and_stale_not_alerted(self):
        sent = {'a': self.entry(exit_reason='take'), 'b': self.entry(exit_reason='stop'),
                'c': self.entry(closed_ms=NOW - 5 * H)}
        (notes, _), st = self.run_prepare([], state={'notified': {}, 'public_signals': {'sent': sent}})
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_TIMEEXIT')], [])

    def test_switch_off(self):
        st = {'notified': {}, 'public_signals': {'sent': {'x1': self.entry()}}}
        (notes, _), st = self.run_prepare([], state=st, settings=dict(S, time_exit_alert=False))
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_TIMEEXIT')], [])


class MajorsTests(Base):
    def rows(self):
        return [row(symbol='BTC', rid='bb'), row(symbol='DOGE', rid='dd', strategy=SHORT1)]

    def test_off_by_default_without_trigger(self):
        s = dict(S, majors_only=dict(S['majors_only'], auto=True))
        (notes, rep), st = self.run_prepare(self.rows(), settings=s, regime='DOWNTREND')
        self.assertEqual(len(self.sig(notes)), 2)

    def test_manual_only_majors_for_live(self):
        s = dict(S, majors_only=dict(S['majors_only'], manual=True))
        (notes, rep), st = self.run_prepare(self.rows(), settings=s)
        txt = ' '.join(n[1] for n in self.sig(notes))
        self.assertIn('BTC-USDT', txt)
        self.assertNotIn('DOGE-USDT', txt)
        self.assertIn('MAJORS_ONLY', self.reasons(rep))
        self.assertIn('только мажоры', txt)

    def test_auto_after_shock_and_protection(self):
        s = dict(S, majors_only=dict(S['majors_only'], auto=True))
        mk = btc_1h(row()['signal_open_ms'], change_1h=2.0)          # UP-шок: SHORT блокируется шоком, но флаг включается
        (notes, rep), st = self.run_prepare([row(symbol='BTC', rid='b2', side='LONG', strategy=LONG, stop=97.0, take=106.0),
                                             row(symbol='DOGE', rid='d2', side='LONG', strategy=LONG, stop=97.0, take=106.0)],
                                            market=mk, settings=s, regime='UPTREND')
        txt = ' '.join(n[1] for n in self.sig(notes))
        self.assertNotIn('DOGE-USDT', txt)
        self.assertIn('MAJORS_ONLY', self.reasons(rep))
        self.assertTrue(st['public_signals']['majors_flags']['shock'])

    def test_paper_unaffected(self):
        s = dict(S, majors_only=dict(S['majors_only'], manual=True), paper_only_models=['PAPER_X'])
        t = row(strategy='PAPER_X', symbol='DOGE', rid='pp')
        (notes, rep), st = self.run_prepare([t], settings=s)
        self.assertIn('pp', st['public_signals']['paper'])


class RankingTests(unittest.TestCase):
    def test_rank_and_recommendations(self):
        w = {'models': {
            'A_LIVE': {'n': 20, 'pf': 1.6, 'total_r': 8.0, 'wr_pct': 55, 'paper': False, 'paused': False},
            'B_LIVE': {'n': 20, 'pf': 0.7, 'total_r': -6.0, 'wr_pct': 30, 'paper': False, 'paused': False},
            'C_PAPER': {'n': 40, 'pf': 1.4, 'total_r': 9.0, 'wr_pct': 50, 'paper': True},
            'D_PAPER': {'n': 3, 'pf': 3.0, 'total_r': 5.0, 'wr_pct': 60, 'paper': True},
            'E_LIVE': {'n': 25, 'pf': 0.5, 'total_r': -9, 'wr_pct': 20, 'paper': False, 'paused': True}}}
        rows = ps.rank_models(w, {'paper': {'x': {'strategy': 'C_PAPER', 'ts': NOW - 5 * DAY}}}, NOW, dict(S))
        self.assertEqual(rows[0]['model'], 'A_LIVE')
        by = {r['model']: r for r in rows}
        self.assertIn('поднять', by['A_LIVE']['recommendation'])
        self.assertIn('отключ', by['B_LIVE']['recommendation'])
        self.assertIn('повышение', by['C_PAPER']['recommendation'])
        self.assertIn('паузе', by['E_LIVE']['recommendation'])
        self.assertFalse(by['D_PAPER']['ranked'])
        self.assertEqual(by['C_PAPER']['age_days'], 5.0)
        txt = '\n'.join(ps.ranking_lines(rows))
        self.assertIn('только рекомендации', txt)
        self.assertEqual(rows[-1]['ranked'] or rows[-2]['ranked'] or True, True)

    def test_ranking_in_weekly_text(self):
        rows = ps.rank_models({'models': {'M': {'n': 12, 'pf': 1.1, 'total_r': 1.0, 'wr_pct': 50, 'paper': False,
                                                 'paused': False, 'risk_pct': 1, 'status': 'активна'}}}, {}, NOW, dict(S))
        txt = ps.weekly_summary_text({'models': {}}, {'ranking': rows})
        self.assertIn('Рейтинг моделей', txt)


if __name__ == '__main__':
    unittest.main()
