import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deriv_data as dd
import deriv_models as dm
import momentum_ls as ml
import public_signals as ps

DAY, HOUR = 86_400_000, 3_600_000


def tick_doc(rows):
    return {'code': 0, 'data': [{'symbol': s + '-USDT', 'lastPrice': str(p), 'quoteVolume': str(q)} for s, p, q in rows]}


class FundingTests(unittest.TestCase):
    CFG = {'enabled': True, 'long_max_pct8h': 0.05, 'short_min_pct8h': 0.0, 'long_max_annualized_pct': None}

    def test_normalizes_interval_to_8h(self):
        doc = {'code': 0, 'data': [{'symbol': 'BTC-USDT', 'lastFundingRate': '0.0001', 'fundingIntervalHours': 8},
                                   {'symbol': 'XYZ-USDT', 'lastFundingRate': '0.0001', 'fundingIntervalHours': 4},
                                   {'symbol': 'BAD-USDT', 'lastFundingRate': 'x'}]}
        f = dd.parse_funding(doc)
        self.assertAlmostEqual(f['BTC']['pct8h'], 0.01)
        self.assertAlmostEqual(f['XYZ']['pct8h'], 0.02)
        self.assertNotIn('BAD', f)

    def test_pass_fail_rules(self):
        c = self.CFG
        self.assertEqual(dd.funding_pass('LONG', 0.06, c), 'FAIL')
        self.assertEqual(dd.funding_pass('LONG', 0.05, c), 'PASS')
        self.assertEqual(dd.funding_pass('LONG', -0.2, c), 'PASS')
        self.assertEqual(dd.funding_pass('SHORT', -0.001, c), 'FAIL')
        self.assertEqual(dd.funding_pass('SHORT', 0.0, c), 'PASS')
        self.assertEqual(dd.funding_pass('SHORT', None, c), 'NA')
        c2 = dict(c, long_max_annualized_pct=10)            # 0.02%/8h = 21.9% годовых
        self.assertEqual(dd.funding_pass('LONG', 0.02, c2), 'FAIL')
        self.assertEqual(dd.funding_pass('LONG', 0.02, dict(c, enabled=False)), 'NA')

    def test_annotation_and_no_block_by_default(self):
        s = ps.load_settings(tempfile.mkdtemp())
        ps.FUNDING = {'AAA': {'pct8h': 0.08}}
        try:
            self.assertEqual(ps.funding_note({'symbol': 'AAA', 'side': 'LONG'}, s),
                             {'funding_pass': 'FAIL', 'funding_pct8h': 0.08})
            self.assertEqual(ps.funding_note({'symbol': 'ZZZ', 'side': 'LONG'}, s), {'funding_pass': 'NA'})
            self.assertFalse(s['funding_filter']['enforce_live'])
            ps.FUNDING = None
            self.assertEqual(ps.funding_note({'symbol': 'AAA', 'side': 'LONG'}, s), {'funding_pass': 'NA'})
        finally:
            ps.FUNDING = None

    def test_stats_group_by_funding_pass(self):
        import public_stats as st
        book = {'a': {'status': 'closed', 'r': 1.0, 'closed_ms': 5, 'funding_pass': 'PASS', 'strategy': 'X'},
                'b': {'status': 'closed', 'r': -1.0, 'closed_ms': 5, 'funding_pass': 'FAIL', 'strategy': 'X'},
                'c': {'status': 'closed', 'r': -1.0, 'closed_ms': 5, 'strategy': 'X'}}
        summ = st.build_summary({'sent': book, 'virtual': {}, 'paper': {}, 'stats': {}}, 10 * DAY)
        self.assertEqual(summ['funding_all']['PASS']['n'], 1)
        self.assertEqual(summ['funding_all']['FAIL']['n'], 1)
        self.assertEqual(summ['funding_all']['—']['n'], 1)
        txt = ps.weekly_summary_text({'models': {}}, summ)
        self.assertIn('Funding-фильтр', txt)


class TickerTests(unittest.TestCase):
    def test_filters_non_crypto_and_stables(self):
        d = dd.parse_tickers(tick_doc([('BTC', 100, 9e9), ('NCCOGOLD2USD', 1, 9e9), ('USDC', 1, 9e9), ('ETH', 5, 1e9)]))
        self.assertEqual(sorted(d), ['BTC', 'ETH'])
        with self.assertRaises(ValueError):
            dd.parse_tickers({'code': 100400})


class MomentumTests(unittest.TestCase):
    def test_score_and_skip(self):
        closes = [100.0 * 1.01 ** i for i in range(70)]
        s = ml.score(closes)
        self.assertGreater(s, 0)
        self.assertIsNone(ml.score(closes[:50]))
        # последний день пропускается: скачок в последней свече не меняет score
        spike = closes[:-1] + [closes[-1] * 3]
        self.assertAlmostEqual(ml.score(spike), s)

    def test_select_top_bottom(self):
        sc = {f'S{i:02d}': i / 100 for i in range(20)}
        longs, shorts = ml.select(sc, 5, 5)
        self.assertEqual(longs[0], 'S19')
        self.assertEqual(set(shorts), {f'S0{i}' for i in range(5)})
        self.assertEqual(ml.select({'A': 1, 'B': 2}, 5, 5), ([], []))

    def test_universe_filters_volume(self):
        t = {'A': {'qv': 10e6, 'last': 1}, 'B': {'qv': 1e6, 'last': 1}, 'C': {'qv': 20e6, 'last': 1}}
        self.assertEqual(ml.universe(t, 2, 5e6), ['C', 'A'])

    def _world(self, n=12, drift=None):
        syms = [f'C{i:02d}' for i in range(n)]
        tickers = tick_doc([(s, 100.0, 50e6 - i * 1e6) for i, s in enumerate(syms)])
        return syms, tickers

    def _fetch(self, syms, tickers, now_ms, last_mult=None):
        today0 = now_ms // DAY * DAY
        calls = {'n': 0}

        def fetch(url, params=None):
            if url.endswith('/ticker'):
                return tickers
            if url.endswith('/premiumIndex'):
                return {'code': 0, 'data': [{'symbol': s + '-USDT', 'lastFundingRate': '0.0001', 'fundingIntervalHours': 8}
                                            for s in syms]}
            calls['n'] += 1
            i = int(params['symbol'][1:3])
            g = 1 + (i - 6) / 1000               # C11 растёт быстрее всех, C00 падает
            rows = [{'time': today0 - k * DAY, 'close': str(100 * g ** (70 - k))} for k in range(0, 70)]
            return {'code': 0, 'data': rows}
        fetch.calls = calls
        return fetch

    def test_rebalance_picks_leaders_and_laggards_with_fees(self):
        syms, tickers = self._world()
        now = 20_000 * DAY + 5 * HOUR
        feed = dd.Feed(self._fetch(syms, tickers, now))
        st = {}
        cfg = {'enabled': True, 'rebalance_days': 5, 'universe_size': 12, 'min_quote_volume_usd': 1e6, 'n_long': 5,
               'n_short': 5, 'fee_pct': 0.05, 'start_equity': 100.0, 'pace_s': 0}
        r = ml.update(st, feed.fetch, feed, now, cfg, sleep=lambda s: None)
        self.assertEqual(r['status'], 'REBALANCED')
        m = st['momentum_ls']
        self.assertEqual(set(m['longs']), {f'C{i:02d}' for i in range(7, 12)})
        self.assertEqual(set(m['shorts']), {f'C{i:02d}' for i in range(0, 5)})
        self.assertAlmostEqual(m['fees_paid'], 100 * 0.0005, places=6)       # только комиссия открытия, 0.05%
        self.assertAlmostEqual(m['equity'], 100 - 0.05, places=6)
        # внутри того же 5-дневного окна новый ребаланс не делается и свечи не грузятся
        n_before = feed.fetch.calls['n']
        r2 = ml.update(st, feed.fetch, dd.Feed(feed.fetch), now + DAY, cfg, sleep=lambda s: None)
        self.assertEqual(r2['status'], 'MARK_TO_MARKET')
        self.assertEqual(feed.fetch.calls['n'], n_before)
        # через 5 суток — ребаланс, комиссия закрытия + открытия
        r3 = ml.update(st, feed.fetch, dd.Feed(feed.fetch), now + 5 * DAY, cfg, sleep=lambda s: None)
        self.assertEqual(r3['status'], 'REBALANCED')
        self.assertEqual(st['momentum_ls']['rebalances'], 2)
        self.assertGreater(st['momentum_ls']['fees_paid'], 0.1)

    def test_wide_universe_not_top_n_and_resume_after_budget_cut(self):
        syms, tickers = self._world(n=80)
        # объёмы ниже порога исключаются, всё остальное (не только топ-N) входит во вселенную
        for r in tickers['data']:
            r['quoteVolume'] = '5000000'
        tickers['data'][-1]['quoteVolume'] = '10'
        now = 20_000 * DAY + 3 * HOUR
        fetch = self._fetch(syms, tickers, now)
        feed = dd.Feed(fetch)
        cfg = {'enabled': True, 'rebalance_days': 5, 'min_quote_volume_usd': 1e6, 'pace_s': 0, 'workers': 4,
               'n_long': 5, 'n_short': 5}
        st = {}
        r = ml.update(st, fetch, feed, now, dict(cfg, time_budget_s=-1))           # бюджет исчерпан до первой пачки
        self.assertEqual(r['status'], 'REBALANCE_PARTIAL')
        self.assertEqual(fetch.calls['n'], 0)
        self.assertNotIn('retry_after_ms', st['momentum_ls'])                       # продолжение — со следующего запуска
        # прогресс кэшируется: симулируем частичный прогресс и убеждаемся, что дозагружается только остаток
        st['momentum_ls']['pending'] = {'today0': now // DAY * DAY, 'scores': {s: 0.01 for s in syms[:30]},
                                        'tried': syms[:30]}
        r = ml.update(st, fetch, dd.Feed(fetch), now + 15 * 60_000, dict(cfg, time_budget_s=100))
        self.assertEqual(r['status'], 'REBALANCED')
        self.assertEqual(fetch.calls['n'], 79 - 30)                                 # 79 выше порога, 30 уже в кэше
        self.assertEqual(st['momentum_ls']['universe_n'], 79)
        self.assertNotIn('pending', st['momentum_ls'])

    def test_pnl_and_funding_accrual(self):
        st = {'momentum_ls': {'equity': 100.0, 'positions': [
            {'sym': 'L', 'side': 1, 'entry': 100.0, 'notional': 50.0},
            {'sym': 'S', 'side': -1, 'entry': 100.0, 'notional': 50.0}], 'bucket': 5, 'rebalances': 1,
            'fees_paid': 0.0, 'funding_net': 0.0, 'curve': {}, 'last_ms': 0, 'started_ms': 0}}
        now = 5 * DAY + 1
        m = st['momentum_ls']
        m['last_ms'] = now - 8 * HOUR
        tickers = {'L': {'last': 110.0, 'qv': 1e9}, 'S': {'last': 90.0, 'qv': 1e9}}

        class F:
            def tickers(self): return tickers
            def funding(self): return {'L': {'pct8h': 0.1}, 'S': {'pct8h': 0.1}}
        cfg = {'enabled': True, 'rebalance_days': 5, 'start_equity': 100.0}
        ml.update(st, None, F(), now, cfg)
        # лонг платит 0.05, шорт получает 0.05 -> funding нетто 0; PnL: +5 +5
        self.assertAlmostEqual(m['funding_net'], 0.0, places=9)
        self.assertAlmostEqual(m['last_equity'], 110.0, places=3)

    def test_data_failure_does_not_rebalance_and_no_crash(self):
        syms, tickers = self._world()
        now = 20_000 * DAY

        def fetch(url, params=None):
            if url.endswith('/ticker'):
                return tickers
            raise OSError('net')
        feed = dd.Feed(fetch)
        st = {}
        cfg = {'enabled': True, 'universe_size': 12, 'min_quote_volume_usd': 1e6, 'pace_s': 0}
        r = ml.update(st, fetch, feed, now, cfg, sleep=lambda s: None)
        self.assertEqual(r['status'], 'REBALANCE_SKIPPED_DATA')
        self.assertEqual(st['momentum_ls']['positions'], [])
        self.assertEqual(ml.update({}, fetch, dd.Feed(lambda *a, **k: (_ for _ in ()).throw(OSError())), now, cfg)['status'],
                         'TICKERS_UNAVAILABLE')

    def test_state_has_only_public_market_data(self):
        syms, tickers = self._world()
        now = 20_000 * DAY
        feed = dd.Feed(self._fetch(syms, tickers, now))
        st = {}
        ml.update(st, feed.fetch, feed, now, {'universe_size': 12, 'min_quote_volume_usd': 1e6, 'pace_s': 0}, sleep=lambda s: None)
        blob = json.dumps(st)
        for bad in ('"balance"', 'apiKey', 'secret', 'signature'):
            self.assertNotIn(bad, blob)


def hour_bars(n, step=HOUR, start=1_700_000_000_000, price=100.0, vol=100.0):
    out = []
    for i in range(n):
        out.append({'t': start + i * step, 'o': price, 'h': price * 1.002, 'l': price * 0.998, 'c': price, 'v': vol})
    return out


def make_stub(name, symbol, frame, bars, side, sl, rr):
    c = bars[-1]['c']
    risk = c * 0.02
    return dict(strategy=name, symbol=symbol, source='BingX', frame=frame, side=side, signal_open_ms=bars[-1]['t'],
                reference_close=c, stop=c + risk if side == 'SHORT' else c - risk,
                take=c - rr * risk if side == 'SHORT' else c + rr * risk)


class OiSeriesTests(unittest.TestCase):
    def test_sample_and_lookup(self):
        now = 1_700_000_000_000
        st = {}
        fetch = lambda url, params=None: {'code': 0, 'data': {'symbol': params['symbol'], 'openInterest': '1000', 'time': now}}
        n = dd.sample_oi(st, ['BTC', 'ETH'], now, fetch, sleep=lambda s: None)
        self.assertEqual(n, 2)
        self.assertEqual(dd.oi_at(st['oi_series']['BTC'], now + 60_000, 120_000), 1000.0)
        self.assertIsNone(dd.oi_at(st['oi_series']['BTC'], now + 3 * HOUR, 120_000))

    def test_failures_and_stale_ignored(self):
        now = 1_700_000_000_000
        st = {}

        def fetch(url, params=None):
            if params['symbol'].startswith('ETH'):
                raise OSError()
            return {'code': 0, 'data': {'openInterest': '5', 'time': now - HOUR}}
        self.assertEqual(dd.sample_oi(st, ['BTC', 'ETH'], now, fetch, sleep=lambda s: None), 0)
        self.assertEqual(st['oi_series_info']['ok'], 0)


class RealOiTests(unittest.TestCase):
    CFG = {'oi_min_change_pct': 1.0}

    def _market(self, direction):
        h = hour_bars(100)
        last = h[-1]
        if direction == 'down':
            last.update(o=100.0, c=99.0, l=98.9, v=400.0)
        else:                      # новый хай + аптренд
            for i, b in enumerate(h):
                p = 80 + i * 0.2
                b.update(o=p, c=p, h=p * 1.001, l=p * 0.999)
            p = h[-2]['c']
            last.update(o=p, c=p * 1.01, h=p * 1.011, l=p, v=400.0)
        return {('AAA', '1h'): h}

    def _series(self, m, change):
        b = m[('AAA', '1h')][-1]
        return {'AAA': [[b['t'], 1000.0], [b['t'] + HOUR + 60_000, 1000.0 * (1 + change / 100)]]}

    def test_short_with_real_oi(self):
        m = self._market('down')
        c, st = dm.real_oi('AAA', m, self._series(m, 2.0), make_stub, self.CFG)
        self.assertEqual([x['strategy'] for x in c], [dm.REAL_SHORT])
        self.assertEqual(c[0]['side'], 'SHORT')
        self.assertAlmostEqual(c[0]['oi_change_pct_observed'], 2.0, places=2)
        c, _ = dm.real_oi('AAA', m, self._series(m, 0.2), make_stub, self.CFG)
        self.assertEqual(c, [])

    def test_long_mirror_requires_new_high_uptrend_and_oi(self):
        m = self._market('up')
        c, st = dm.real_oi('AAA', m, self._series(m, 2.0), make_stub, self.CFG)
        self.assertEqual([x['strategy'] for x in c], [dm.REAL_LONG])
        self.assertEqual(c[0]['side'], 'LONG')
        c, _ = dm.real_oi('AAA', m, self._series(m, -2.0), make_stub, self.CFG)
        self.assertEqual(c, [])

    def test_missing_oi_gives_no_signal(self):
        m = self._market('down')
        c, st = dm.real_oi('AAA', m, {}, make_stub, self.CFG)
        self.assertEqual(c, [])
        self.assertEqual(st[dm.REAL_SHORT], 'OI_SAMPLES_MISSING')


class BreakoutTests(unittest.TestCase):
    CFG = {'breakout_donchian': 20, 'breakout_vol_ratio': 1.5, 'breakout_min_oi_change_pct': 2.0,
           'breakout_oi_lookback_bars': [1, 2, 3]}
    H4 = 4 * HOUR

    def _bars(self, side, vol=200.0):
        f = hour_bars(60, step=self.H4, vol=100.0)
        last = f[-1]
        if side == 'LONG':
            last.update(o=100.0, c=103.0, h=103.5, l=99.9, v=vol)
        else:
            last.update(o=100.0, c=97.0, h=100.1, l=96.5, v=vol)
        return {('AAA', '4h'): f}

    def _series(self, m, now_change, older=0.0):
        b = m[('AAA', '4h')][-1]
        tc = b['t'] + self.H4
        return {'AAA': [[tc - 2 * self.H4, 1000.0], [tc - self.H4, 1000.0 * (1 + older / 100)],
                        [tc + 120_000, 1000.0 * (1 + now_change / 100)]]}

    def test_long_breakout_levels(self):
        m = self._bars('LONG')
        c, st = dm.breakout_oi('AAA', m, self._series(m, 3.0), self.CFG)
        self.assertEqual(len(c), 1)
        z = c[0]
        self.assertEqual((z['strategy'], z['side'], z['frame']), (dm.BREAKOUT, 'LONG', '4h'))
        self.assertGreaterEqual((z['reference_close'] - z['stop']) / z['reference_close'], 0.02)
        self.assertAlmostEqual(z['take'] - z['reference_close'], 2 * (z['reference_close'] - z['stop']))

    def test_short_breakout(self):
        m = self._bars('SHORT')
        c, _ = dm.breakout_oi('AAA', m, self._series(m, 3.0), self.CFG)
        self.assertEqual(c[0]['side'], 'SHORT')
        self.assertGreater(c[0]['stop'], c[0]['reference_close'])
        self.assertLess(c[0]['take'], c[0]['reference_close'])

    def test_filters(self):
        m = self._bars('LONG', vol=120.0)                                  # объём < 1.5x
        self.assertEqual(dm.breakout_oi('AAA', m, self._series(m, 3.0), self.CFG)[0], [])
        m = self._bars('LONG')
        self.assertEqual(dm.breakout_oi('AAA', m, self._series(m, 1.0), self.CFG)[0], [])   # OI < 2%
        c, st = dm.breakout_oi('AAA', m, {}, self.CFG)                                       # нет OI
        self.assertEqual((c, st[dm.BREAKOUT]), ([], 'OI_SAMPLES_MISSING'))
        f = hour_bars(60, step=self.H4)
        self.assertEqual(dm.breakout_oi('AAA', {('AAA', '4h'): f}, {}, self.CFG)[0], [])     # нет пробоя

    def test_oi_change_over_any_of_1_to_3_bars(self):
        m = self._bars('LONG')
        # за 1 бар +0.5%, за 2 бара +3% -> проходит
        b = m[('AAA', '4h')][-1]; tc = b['t'] + self.H4
        ser = {'AAA': [[tc - 2 * self.H4, 1000.0], [tc - self.H4, 1025.0], [tc + 60_000, 1030.0]]}
        self.assertEqual(len(dm.breakout_oi('AAA', m, ser, self.CFG)[0]), 1)


class RegistrationTests(unittest.TestCase):
    def test_models_registered_paper_only_not_live(self):
        s = ps.load_settings(tempfile.mkdtemp())
        for n in dm.NAMES:
            if n == dm.REAL_SHORT:
                self.assertIn(n, s['active_models'])
                self.assertNotIn(n, s['paper_only_models'])
            else:
                self.assertIn(n, s['paper_only_models'])
                self.assertNotIn(n, s['active_models'])
        import paper_journal as pj
        for n in dm.NAMES:
            self.assertIn(n, pj.HOLDS)
        self.assertTrue(pj.HOLDS)
        self.assertFalse(s['funding_filter']['enforce_live'])
        self.assertEqual(s['momentum_ls']['rebalance_days'], 5)
        self.assertEqual(len(s['deriv']['oi_symbols']), 12)
        self.assertGreaterEqual(s['momentum_ls']['universe_size'], 500)
        self.assertLessEqual(s['momentum_ls']['min_quote_volume_usd'], 1_000_000)


if __name__ == '__main__':
    unittest.main()
