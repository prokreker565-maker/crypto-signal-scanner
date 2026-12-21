"""Paper-only лонги VP_SUPPORT_LONG_1H и OVERSOLD_HL_BREAK_LONG_1H на синтетических свечах."""
import unittest

import new_longs as nl
import public_signals as ps

H = 3_600_000
DAY = 24 * H
NOW = 1_800_000_000_000 // DAY * DAY + 10 * H


def mk(t, o, h, l, c, v=100.0):
    return {'t': t, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v}


def vp_bars(last_vol=300.0, last_low=96.0):
    """8 суток 1h: цена и объём сосредоточены у 100 (профиль), сегодня цена выше, последняя свеча прокалывает уровень."""
    today = NOW // DAY * DAY
    last_t = today + 9 * H
    bars, t = [], today - 7 * DAY
    while t < today:
        bars.append(mk(t, 100, 100.5, 99.5, 100))
        t += H
    while t < last_t:
        bars.append(mk(t, 102, 102.3, 101.7, 102))
        t += H
    bars.append(mk(last_t, 102, 102.2, last_low, 101.0, last_vol))
    return bars


def oversold_bars(final_close=91.5):
    tail = [100 - i for i in range(1, 16)] + [84]
    tail += [86, 88, 89, 90, 89.8, 89, 88] + [86.5, 88, 89, 89.5, 89.8] + [final_close]
    pad = 120 - len(tail)
    closes = [100.0] * pad + tail
    t0 = NOW - (len(closes) - 1) * H
    return [mk(t0 + i * H, c, c * 1.003, c * 0.997, c) for i, c in enumerate(closes)]


class IndicatorTests(unittest.TestCase):
    def test_volume_profile_poc_and_value_area(self):
        bars = [mk(i * H, 100, 100.5, 99.5, 100, 100.0) for i in range(30)] + [mk(99 * H, 90, 95, 90, 95, 10.0)]
        p = nl.volume_profile(bars)
        self.assertAlmostEqual(p['poc'], 100.0, delta=0.5)
        self.assertLessEqual(p['val'], p['poc'])
        self.assertGreaterEqual(p['vah'], p['poc'])
        self.assertGreaterEqual(p['val'], 90)
        self.assertIsNone(nl.volume_profile([mk(0, 1, 1, 1, 1)]))

    def test_rsi_extremes(self):
        down = [mk(i * H, 100 - i, 100 - i, 100 - i, 100 - i) for i in range(30)]
        self.assertLess(nl.rsi_series(down)[-1], 5)
        up = [mk(i * H, 100 + i, 100 + i, 100 + i, 100 + i) for i in range(30)]
        self.assertGreater(nl.rsi_series(up)[-1], 95)


class VpSupportTests(unittest.TestCase):
    def test_touch_and_close_above_with_volume_gives_candidate(self):
        z, st = nl.vp_support('ETH', vp_bars())
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual((z['strategy'], z['side'], z['frame'], z['source']), ('VP_SUPPORT_LONG_1H', 'LONG', '1h', 'BingX'))
        risk = z['reference_close'] - z['stop']
        self.assertGreaterEqual(risk / z['reference_close'], 0.02)
        self.assertAlmostEqual(z['take'] - z['reference_close'], 2 * risk)           # RR 2
        self.assertLess(z['stop'], 96.0)                                              # ниже прокола и уровня
        self.assertIn('vp_level', z)

    def test_needs_volume_1_3x(self):
        self.assertEqual(nl.vp_support('ETH', vp_bars(last_vol=120.0))[1], 'CHECKED_NO_SIGNAL')

    def test_stop_under_2pct_is_skipped(self):
        z, st = nl.vp_support('ETH', vp_bars(last_low=99.9))
        self.assertIsNone(z)
        self.assertEqual(st, 'STOP_OUT_OF_RANGE_MIN_2PCT')

    def test_no_touch_no_signal_and_short_history(self):
        self.assertEqual(nl.vp_support('ETH', vp_bars(last_low=101.5))[1], 'CHECKED_NO_SIGNAL')
        self.assertEqual(nl.vp_support('ETH', vp_bars()[:30])[1], 'DATA_MISSING')


class OversoldTests(unittest.TestCase):
    def test_oversold_higher_low_then_close_above_swing_high(self):
        z, st = nl.oversold_hl_break('SOL', oversold_bars())
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual((z['strategy'], z['side']), ('OVERSOLD_HL_BREAK_LONG_1H', 'LONG'))
        ev = z['oversold_evidence']
        self.assertGreater(ev['higher_low'], ev['oversold_low'])
        self.assertGreater(z['reference_close'], ev['swing_high'])
        self.assertLess(z['stop'], ev['higher_low'])                                  # стоп под higher low
        risk = z['reference_close'] - z['stop']
        self.assertGreaterEqual(risk / z['reference_close'], 0.02)
        self.assertAlmostEqual(z['take'] - z['reference_close'], 2 * risk)

    def test_no_close_above_swing_high_no_signal(self):
        self.assertEqual(nl.oversold_hl_break('SOL', oversold_bars(final_close=89.9))[1], 'CHECKED_NO_SIGNAL')

    def test_no_oversold_no_signal(self):
        flat = [mk(NOW - (120 - 1 - i) * H, 100, 100.3, 99.7, 100) for i in range(120)]
        self.assertEqual(nl.oversold_hl_break('SOL', flat)[1], 'CHECKED_NO_SIGNAL')
        self.assertEqual(nl.oversold_hl_break('SOL', flat[:50])[1], 'DATA_MISSING')


class LatestAndPolicyTests(unittest.TestCase):
    def test_latest_interface(self):
        out, st = nl.latest('ETH', {('ETH', '1h'): vp_bars()})
        self.assertEqual([z['strategy'] for z in out], ['VP_SUPPORT_LONG_1H'])
        self.assertEqual(st['VP_SUPPORT_LONG_1H'], 'CANDIDATE')
        self.assertEqual(nl.latest('ETH', {})[1]['OVERSOLD_HL_BREAK_LONG_1H'], 'NATIVE_DATA_MISSING')

    def test_paper_only_flags_and_promotion_rule(self):
        s = ps.load_settings('/nonexistent')
        self.assertIn('VP_SUPPORT_LONG_1H', s['active_models'])
        self.assertNotIn('VP_SUPPORT_LONG_1H', s['paper_only_models'])
        # OVERSOLD_HL_BREAK_LONG_1H переведена в live 19.12.2026 (ранее paper_only)
        self.assertIn('OVERSOLD_HL_BREAK_LONG_1H', s['active_models'])
        self.assertNotIn('OVERSOLD_HL_BREAK_LONG_1H', s['paper_only_models'])
        self.assertEqual((s['promote_min_trades'], s['promote_min_pf']), (15, 1.0))
        res = lambda rs: {m: [{'r': r, 'closed_ms': NOW - i * H} for i, r in enumerate(rs)] for m in ('VP_SUPPORT_LONG_1H',)}
        live = list(s['active_models'])
        ok = ps.compute_weights(live, res([1.0, -0.5] * 8), None, NOW, s, paper_models=['VP_SUPPORT_LONG_1H'])
        self.assertTrue(ok['VP_SUPPORT_LONG_1H'].get('promote_ready'))
        few = ps.compute_weights(live, res([1.0, -0.5] * 6), None, NOW, s, paper_models=['VP_SUPPORT_LONG_1H'])
        self.assertFalse(few['VP_SUPPORT_LONG_1H'].get('promote_ready'))
        bad = ps.compute_weights(live, res([0.4, -0.5] * 8), None, NOW, s, paper_models=['VP_SUPPORT_LONG_1H'])
        self.assertFalse(bad['VP_SUPPORT_LONG_1H'].get('promote_ready'))


if __name__ == '__main__':
    unittest.main()
