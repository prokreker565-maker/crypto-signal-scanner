"""PUMP_FADE_SHORT_15M_1H — paper-only «Отскок после пампа на слабом фоне»."""
import sys
import unittest
from pathlib import Path

import pump_fade as pf

M15 = 900_000
H1 = 3_600_000
T0 = (1_800_000_000_000 // H1) * H1


def bar(i, o, h, l, c, v=100.0, step=M15):
    return {'t': T0 + i * step, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v}


def pump_series(gain=0.20, weak=True, vol_pump=400.0, vol_recent=100.0, wick=True, bearish=True, trig_high_above_top=True):
    """40 плоских 15m-баров, памп от 100 до 100*(1+gain) за ~3 часа (12 баров) с большим объёмом, несколько баров отката,
    затем последняя свеча — триггер слабости у вершины."""
    out = [bar(i, 100, 100.3, 99.7, 100, 100) for i in range(20)]
    top = 100 * (1 + gain)
    n_p = 12
    for k in range(n_p):
        o = 100 + (top - 100) * k / n_p
        c = 100 + (top - 100) * (k + 1) / n_p
        out.append(bar(20 + k, o, c * 1.002, o * 0.999, c, vol_pump))
    # 4 бара лёгкого отката ниже вершины
    for k in range(4):
        p = top * (0.985 - 0.003 * k)
        out.append(bar(32 + k, p * 1.002, p * 1.004, p * 0.997, p, vol_recent))
    i = 36
    if weak:
        lvl = top
        h = lvl * 1.001 if trig_high_above_top else lvl * 0.95
        o = lvl * 0.985
        c = lvl * 0.975 if bearish else lvl * 0.995
        l = c * 0.998
        if not wick and not trig_high_above_top:
            pass
        out.append(bar(i, o, h, l, c, vol_recent))
    else:                                                     # бычья свеча — не триггер
        out.append(bar(i, top * 0.97, top * 0.99, top * 0.965, top * 0.985, vol_recent))
    return out


class PumpDetectionTests(unittest.TestCase):
    def test_detects_15pct_and_more(self):
        p = pf.find_pump(pump_series(gain=0.20), pf.DEFAULT)
        self.assertIsNotNone(p)
        self.assertGreaterEqual(p['gain_pct'], 19)
        p = pf.find_pump(pump_series(gain=0.35), pf.DEFAULT)          # 35% тоже считается
        self.assertGreaterEqual(p['gain_pct'], 34)

    def test_small_move_not_pump(self):
        self.assertIsNone(pf.find_pump(pump_series(gain=0.08), pf.DEFAULT))

    def test_window_2_to_8_hours(self):
        # резкий скачок за 1 бар (меньше 2 часов) — не памп по правилу 2–8ч
        out = [bar(i, 100, 100.3, 99.7, 100) for i in range(30)]
        out.append(bar(30, 100, 125, 100, 124, 500))
        self.assertIsNone(pf.find_pump(out, pf.DEFAULT))


class TriggerTests(unittest.TestCase):
    def test_candidate_short_stop_above_pump_high_min_2pct(self):
        s = pump_series(gain=0.20)
        z, st = pf.candidate('XYZ', s, NOW := T0, pf.DEFAULT)
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual((z['strategy'], z['side'], z['source']), ('PUMP_FADE_SHORT_15M_1H', 'SHORT', 'BingX'))
        self.assertGreaterEqual(z['stop_pct_actual'], 2.0)                       # правило мин. стопа 2%
        self.assertGreaterEqual(z['stop'], z['pump_high'] * 1.003 - 1e-9)       # выше максимума пампа + буфер
        risk = z['stop'] - z['reference_close']
        self.assertAlmostEqual((z['reference_close'] - z['take']) / risk, 2.0, places=6)
        self.assertEqual(z['signal_open_ms'], s[-1]['t'])

    def test_no_trigger_when_bullish_or_no_volume_decline(self):
        z, st = pf.candidate('XYZ', pump_series(weak=False), T0, pf.DEFAULT)
        self.assertIsNone(z)
        self.assertEqual(st, 'NO_WEAKNESS')
        # объём не падает и свеча не медвежья: остаётся 1 признак из 3 (отбой) — триггера нет
        z, st = pf.candidate('XYZ', pump_series(vol_recent=400.0, bearish=False), T0, pf.DEFAULT)
        self.assertIsNone(z)
        self.assertEqual(st, 'NO_WEAKNESS')

    def test_two_of_three_signs_trigger(self):
        # отбой + медвежья свеча, объём НЕ падает -> 2 из 3 -> кандидат
        z, st = pf.candidate('XYZ', pump_series(vol_recent=400.0), T0, pf.DEFAULT)
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual(sorted(z['trigger_signs']), ['bearish', 'rejection'])
        # объём падает + медвежья свеча, без отбора от уровня (максимум свечи далеко ниже) -> 2 из 3
        s = pump_series()
        top = 100 * 1.2
        s[-1] = bar(36, top * 0.96, top * 0.962, top * 0.945, top * 0.947, 100.0)     # ниже сопротивления, медвежья
        z, st = pf.candidate('XYZ', s, T0, pf.DEFAULT)
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual(sorted(z['trigger_signs']), ['bearish', 'volume'])
        # отбой + падение объёма, свеча не медвежья -> 2 из 3
        z, st = pf.candidate('XYZ', pump_series(bearish=False), T0, pf.DEFAULT)
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual(sorted(z['trigger_signs']), ['rejection', 'volume'])

    def test_min_signs_configurable_all_three(self):
        cfg = dict(pf.DEFAULT, min_signs=3)
        z, st = pf.candidate('XYZ', pump_series(vol_recent=400.0), T0, cfg)         # только 2 признака
        self.assertIsNone(z)
        z, st = pf.candidate('XYZ', pump_series(), T0, cfg)                         # все 3
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual(z['trigger_signs'], ['rejection', 'volume', 'bearish'])

    def test_volume_ratio_default_75_and_configurable(self):
        self.assertEqual(pf.DEFAULT['vol_decline_ratio'], 0.75)
        self.assertEqual(pf.DEFAULT['min_signs'], 2)
        # без отбора и без медвежьей — только объём; при отношении 0.7 это 1 признак
        s = pump_series(vol_recent=250.0)
        top = 100 * 1.2
        s[-1] = bar(36, top * 0.95, top * 0.955, top * 0.94, top * 0.952, 250.0)       # без отбора, не медвежья-в-нижней-половине
        s[-1]['c'] = top * 0.953                                                     # бычья
        self.assertIsNone(pf.candidate('XYZ', s, T0, pf.DEFAULT)[0])
        # отбой + объём 0.7 (<0.75) без медвежьей -> 2 признака; объём 0.8 (>0.75) -> 1 признак
        self.assertEqual(pf.candidate('XYZ', pump_series(vol_recent=250.0, bearish=False), T0, pf.DEFAULT)[1], 'CANDIDATE')
        self.assertIsNone(pf.candidate('XYZ', pump_series(vol_recent=320.0, bearish=False), T0, pf.DEFAULT)[0])
        self.assertIsNone(pf.candidate('XYZ', pump_series(vol_recent=250.0, bearish=False), T0,
                                       dict(pf.DEFAULT, vol_decline_ratio=0.6))[0])

    def test_stop_rules_unchanged_with_loose_trigger(self):
        z, st = pf.candidate('XYZ', pump_series(vol_recent=400.0), T0, pf.DEFAULT)
        self.assertGreaterEqual(z['stop_pct_actual'], 2.0)
        self.assertGreaterEqual(z['stop'], z['pump_high'] * 1.003 - 1e-9)
        risk = z['stop'] - z['reference_close']
        self.assertAlmostEqual((z['reference_close'] - z['take']) / risk, 2.0, places=6)

    def test_settings_expose_thresholds(self):
        import public_signals as ps
        self.assertEqual(ps.DEFAULTS['pump_fade']['vol_decline_ratio'], 0.75)
        self.assertEqual(ps.DEFAULTS['pump_fade']['min_signs'], 2)

    def test_no_pump_status(self):
        z, st = pf.candidate('XYZ', pump_series(gain=0.05), T0, pf.DEFAULT)
        self.assertEqual(st, 'NO_PUMP')

    def test_stop_uses_farther_of_buffer_and_2pct(self):
        s = pump_series(gain=0.20)
        z, _ = pf.candidate('XYZ', s, T0, pf.DEFAULT)
        px = z['reference_close']
        self.assertAlmostEqual(z['stop'], max(z['pump_high'] * 1.003, px * 1.02), places=6)

    def test_registers_in_journal_and_time_exit_defaults(self):
        import paper_journal as pj
        import public_signals as ps
        z, _ = pf.candidate('XYZ', pump_series(), T0, pf.DEFAULT)
        z['registered_at_ms'] = z['signal_open_ms'] + pf.M15 + 60_000 if z['frame'] == '15m' else z['signal_open_ms'] + pf.H1 + 60_000
        j = {'trades': []}
        self.assertTrue(pj.register(j, z))
        self.assertNotIn('PUMP_FADE_SHORT_15M_1H', ps.DEFAULTS['paper_only_models'])   # 12.12.2026: переведена в live (низкий приоритет)
        self.assertIn('PUMP_FADE_SHORT_15M_1H', ps.DEFAULTS['active_models'])


class UniverseTests(unittest.TestCase):
    def test_prefilter(self):
        doc = {'code': 0, 'data': [
            {'symbol': 'AAA-USDT', 'highPrice': '120', 'lowPrice': '100', 'quoteVolume': '1000000'},
            {'symbol': 'BBB-USDT', 'highPrice': '105', 'lowPrice': '100', 'quoteVolume': '1000000'},
            {'symbol': 'CCC-USDT', 'highPrice': '130', 'lowPrice': '100', 'quoteVolume': '1000'},         # мало оборота
            {'symbol': 'NCCOGOLD2USD-USDT', 'highPrice': '130', 'lowPrice': '100', 'quoteVolume': '1000000'},
            {'symbol': 'USDC-USDT', 'highPrice': '130', 'lowPrice': '100', 'quoteVolume': '1000000'}]}
        self.assertEqual(pf.universe_prefilter(doc, pf.DEFAULT), ['AAA'])


class ScanIntegrationTests(unittest.TestCase):
    def test_scan_end_to_end_with_tags_and_errors(self):
        series = pump_series(gain=0.25)

        def k(b, i):
            return {'time': b['t'], 'open': b['o'], 'high': b['h'], 'low': b['l'], 'close': b['c'], 'volume': b['v']}
        calls = []

        def fetch(url, params=None):
            calls.append(url)
            if url.endswith('/v2/quote/ticker'):
                return {'code': 0, 'data': [{'symbol': 'PUMP-USDT', 'highPrice': '130', 'lowPrice': '100', 'quoteVolume': '5000000'},
                                            {'symbol': 'FLAT-USDT', 'highPrice': '101', 'lowPrice': '100', 'quoteVolume': '5000000'}]}
            if params.get('interval') == '15m':
                return {'code': 0, 'data': [k(b, i) for i, b in enumerate(series)]}
            if params.get('interval') == '1d':
                return {'code': 0, 'data': [k(bar(i, 1, 1, 1, 1), i) for i in range(10)]}
            raise AssertionError(url)
        now = series[-1]['t'] + M15 + 1000
        out, info = pf.scan({}, now, pf.DEFAULT, fetch, lambda s: None)
        self.assertEqual(info['prefiltered'], 1)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]['new_listing'])                          # 10 дневных свечей < 60
        self.assertTrue(out[0]['launchpad_high_vol'])

    def test_scan_never_raises(self):
        def fetch(url, params=None):
            raise OSError('net')
        out, info = pf.scan({}, T0, pf.DEFAULT, fetch, lambda s: None)
        self.assertEqual(out, [])
        self.assertTrue(info['status'].startswith('TICKER_ERROR'))
        out, info = pf.scan({}, T0, dict(pf.DEFAULT, enabled=False), fetch)
        self.assertEqual(info['status'], 'DISABLED')


class AnnotationTests(unittest.TestCase):
    def test_paper_book_records_pump_tags_and_filter_annotations(self):
        import public_signals as ps
        from test_public_extras import Base, S, NOW, row, bars_for, btc_1h
        z, _ = pf.candidate('XYZ', pump_series(gain=0.25), T0, pf.DEFAULT)
        z = dict(z or {}, launchpad_high_vol=True)
        z['new_listing'] = True
        z['atr_pct_1h'] = 6.0
        b = Base('run')
        st = {'notified': {}}
        import paper_journal as pj
        z['registered_at_ms'] = z['signal_open_ms'] + 900_000 + 60_000
        j = {'trades': []}
        self.assertTrue(pj.register(j, z))
        root = __import__('tempfile').mkdtemp()
        from unittest import mock
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            notes, rep = ps.prepare(root, j, {'trades': []}, st, {}, NOW, None, dict(S, paper_only_models=['PUMP_FADE_SHORT_15M_1H'], active_models=[m for m in S['active_models'] if m != 'PUMP_FADE_SHORT_15M_1H']))
        book = st['public_signals']['paper']
        self.assertEqual(len(book), 1)
        v = next(iter(book.values()))
        for k in ('pump_gain_pct', 'launchpad_high_vol', 'new_listing', 'atr_pct_1h', 'stop_pct_actual', 'trigger_tf',
                  'pump_target_1r'):
            self.assertIn(k, v, k)
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_SIGNAL:')], [])       # никогда не live


class PromotionAndRankingTests(unittest.TestCase):
    def test_listed_in_ranking_and_candidates(self):
        import public_signals as ps
        from test_public_extras import NOW, DAY
        self.assertIn('PUMP_FADE_SHORT_15M_1H', ps.DEFAULTS['active_models'])
        w = {'models': {'PUMP_FADE_SHORT_15M_1H': {'n': 30, 'pf': 1.6, 'total_r': 8.0, 'wr_pct': 50, 'paper': True}}}
        rows = ps.rank_models(w, {'paper': {}}, NOW, dict(ps.DEFAULTS))
        self.assertEqual(rows[0]['model'], 'PUMP_FADE_SHORT_15M_1H')
        paper = {f'x{i}': {'strategy': 'PUMP_FADE_SHORT_15M_1H', 'ts': NOW - 20 * DAY + i * 1000, 'status': 'closed', 'r': 1.0 if i % 3 else -0.5}
                 for i in range(30)}
        c = ps.promotion_candidates({'paper': paper}, NOW, dict(ps.DEFAULTS))
        self.assertEqual([r['model'] for r in c['ready']], [])            # уже live — кандидатом на повышение больше не считается


if __name__ == '__main__':
    unittest.main()
