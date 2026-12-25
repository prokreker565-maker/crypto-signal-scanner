"""Unit tests for live kline-only strategies:
  1) C9S1_HOURNORM_CLIMAX_LONG_1H (cycle9_s1.t6 LONG-only)
  2) C8S1_WEEKEND_VWAP_LONG_1H (cycle8_s1.t2 LONG-only, dynamic flat Sun 23:00 UTC)
"""
import json
import math
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import paper_journal as pj
import public_signals as ps
import research_papers as rp

H1 = rp.H1
C9 = rp.N_C9_CLIMAX_LIVE_LONG
C8 = rp.N_C8_WKND_LIVE_LONG


def _ts(year, month, day, hour):
    return int(datetime(year, month, day, hour, 0, tzinfo=timezone.utc).timestamp() * 1000)


def _make_bars(n, start_ms, base_price=100.0, vol=1000.0, osc=0.005):
    """Build n hourly bars with gentle oscillation (non-zero sigma_d and volume std)."""
    bars = []
    px = base_price
    for k in range(n):
        t = start_ms + k * H1
        # gentle sine-like oscillation so sigma_d > 0 and er72 stays small
        ret = osc * math.sin(k * 0.7)
        c = px * (1.0 + ret)
        o = px
        h = max(o, c) * 1.003
        l = min(o, c) * 0.997
        # slightly varying volume per day so same-hour log(v) has non-zero std
        v = vol * (1.0 + 0.1 * math.sin(k * 0.13 + (k // 24) * 0.5))
        bars.append({'t': t, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v})
        px = c
    return bars


class C9HournormClimaxTests(unittest.TestCase):
    def _climax_grid(self, *, range_mult=4.0, vol_mult=10.0, down=True, close_loc=0.75):
        start = _ts(2026, 11, 1, 0)
        bars = _make_bars(750, start)
        prev = bars[-2]
        prev_atr = rp.atr_n(rp.Grid(bars[:-1]), len(bars) - 2, 24)
        rng = prev_atr * range_mult
        if down:
            c = prev['c'] * 0.985
        else:
            c = prev['c'] * 1.015
        l = c - close_loc * rng
        h = l + rng
        bars[-1] = {
            't': prev['t'] + H1, 'o': prev['c'], 'h': h, 'l': l, 'c': c,
            'v': bars[-1]['v'] * vol_mult,
        }
        return rp.Grid(bars), len(bars) - 1

    def test_valid_long_climax_signal_and_levels(self):
        g, i = self._climax_grid(range_mult=4.0, vol_mult=10.0, down=True, close_loc=0.75)
        cand, why = rp.c9_climax_long_candidate('SOL', g, i, rp.DEFAULT['c9s1_hournorm_climax'])
        self.assertEqual(why, 'CANDIDATE')
        self.assertIsNotNone(cand)
        self.assertEqual(cand['strategy'], C9)
        self.assertEqual(cand['side'], 'LONG')
        self.assertTrue(cand['fixed_take'])
        px = g.c[i]
        rng = g.h[i] - g.l[i]
        sd = rp.sigma_d(g, i)
        expected_tp = px * (1.0 + rng / px)
        expected_sl = px * (1.0 - ((1.0 - g.l[i] / px) + 0.1 * sd))
        self.assertAlmostEqual(cand['take'], expected_tp, places=6)
        self.assertAlmostEqual(cand['stop'], expected_sl, places=6)
        self.assertGreater(cand['hour_vol_z'], 2.5)
        self.assertGreater(cand['range_atr_ratio'], 2.5)
        self.assertGreater(cand['close_loc'], 0.6)

    def test_short_climax_excluded(self):
        g, i = self._climax_grid(range_mult=4.0, vol_mult=10.0, down=False, close_loc=0.25)
        cand, why = rp.c9_climax_long_candidate('SOL', g, i, rp.DEFAULT['c9s1_hournorm_climax'])
        self.assertIsNone(cand)
        self.assertEqual(why, 'SHORT_EXCLUDED')

    def test_rejections_low_range_low_vol_weak_wick(self):
        g, i = self._climax_grid(range_mult=1.0, vol_mult=10.0, down=True, close_loc=0.75)
        self.assertEqual(rp.signal_c9_climax(g, i, rp.DEFAULT['c9s1_hournorm_climax'])[1], 'LOW_RANGE')

        g, i = self._climax_grid(range_mult=4.0, vol_mult=1.0, down=True, close_loc=0.75)
        self.assertEqual(rp.signal_c9_climax(g, i, rp.DEFAULT['c9s1_hournorm_climax'])[1], 'LOW_VOLZ')

        g, i = self._climax_grid(range_mult=4.0, vol_mult=10.0, down=True, close_loc=0.35)
        self.assertEqual(rp.signal_c9_climax(g, i, rp.DEFAULT['c9s1_hournorm_climax'])[1], 'NO_WICK_REVERSAL')

    def test_insufficient_history_returns_no_sigma(self):
        bars = _make_bars(50, _ts(2026, 12, 1, 0))
        g = rp.Grid(bars)
        self.assertEqual(rp.signal_c9_climax(g, g.n - 1, rp.DEFAULT['c9s1_hournorm_climax'])[1], 'NO_SIGMA')


class C8WeekendVwapTests(unittest.TestCase):
    def _weekend_grid(self, end_dt_tuple, dip_factor=0.92):
        end_ms = _ts(*end_dt_tuple)
        n = 500
        start_ms = end_ms - (n - 1) * H1
        bars = _make_bars(n, start_ms, base_price=100.0, osc=0.004)
        # Drop the last bar sharply below 24h VWAP (> 1.5 sigma_d)
        prev_c = bars[-2]['c']
        c = prev_c * dip_factor
        bars[-1] = {'t': end_ms, 'o': prev_c, 'h': prev_c, 'l': c * 0.995, 'c': c, 'v': bars[-1]['v']}
        return rp.Grid(bars), n - 1

    def test_saturday_and_sunday_signals_and_dynamic_sun23_hold(self):
        # 2026-12-26 is Saturday; 2026-12-27 is Sunday
        # Sat 00:00 UTC -> 47 bars to Sun 23:00 UTC
        g, i = self._weekend_grid((2026, 12, 26, 0), dip_factor=0.92)
        cand, why = rp.c8_weekend_vwap_long_candidate('ETH', g, i, rp.DEFAULT['c8s1_weekend_vwap'])
        self.assertEqual(why, 'CANDIDATE')
        self.assertEqual(cand['strategy'], C8)
        self.assertEqual(cand['side'], 'LONG')
        self.assertTrue(cand['fixed_take'])
        self.assertEqual(cand['max_hold_bars'], 47)
        self.assertEqual(cand['force_exit_utc'], 'SUN_23_UTC')
        self.assertAlmostEqual(cand['take'], cand['vwap_entry'], places=6)

        # Sun 20:00 UTC -> 3 bars (21, 22, 23 UTC)
        g2, i2 = self._weekend_grid((2026, 12, 27, 20), dip_factor=0.92)
        cand2, why2 = rp.c8_weekend_vwap_long_candidate('ETH', g2, i2, rp.DEFAULT['c8s1_weekend_vwap'])
        self.assertEqual(why2, 'CANDIDATE')
        self.assertEqual(cand2['max_hold_bars'], 3)

    def test_weekday_and_late_sunday_and_short_rejected(self):
        # Friday 2026-12-25 12:00 UTC -> NOT_WEEKEND
        g, i = self._weekend_grid((2026, 12, 25, 12), dip_factor=0.92)
        self.assertEqual(rp.signal_c8_weekend_vwap(g, i, rp.DEFAULT['c8s1_weekend_vwap'])[1], 'NOT_WEEKEND')

        # Sunday 2026-12-27 21:00 UTC -> NOT_WEEKEND (entry window closes at 20:00)
        g2, i2 = self._weekend_grid((2026, 12, 27, 21), dip_factor=0.92)
        self.assertEqual(rp.signal_c8_weekend_vwap(g2, i2, rp.DEFAULT['c8s1_weekend_vwap'])[1], 'NOT_WEEKEND')

        # Saturday pump above VWAP -> SHORT_EXCLUDED
        g3, i3 = self._weekend_grid((2026, 12, 26, 10), dip_factor=1.09)
        self.assertEqual(rp.signal_c8_weekend_vwap(g3, i3, rp.DEFAULT['c8s1_weekend_vwap'])[1], 'SHORT_EXCLUDED')

    def test_paper_journal_dynamic_sun23_time_exit(self):
        g, i = self._weekend_grid((2026, 12, 27, 20), dip_factor=0.92)
        cand, why = rp.c8_weekend_vwap_long_candidate('ETH', g, i, rp.DEFAULT['c8s1_weekend_vwap'])
        self.assertEqual(why, 'CANDIDATE')
        self.assertEqual(cand['max_hold_bars'], 3)
        cand = pj.with_full_stop_policy(cand)
        self.assertAlmostEqual(cand['take'], cand['vwap_entry'], places=6)  # fixed_take preserved

        journal = {'trades': []}
        ok = pj.register(journal, cand)
        self.assertTrue(ok)
        # Duplicate active position blocked
        self.assertFalse(pj.register(journal, dict(cand, signal_open_ms=cand['signal_open_ms'] + H1)))

        # Feed 3 bars (Sun 21, 22, 23 UTC) that stay strictly between stop and take
        t0 = cand['signal_open_ms']
        px = cand['reference_close']
        mid_bars = [
            {'t': t0 + k * H1, 'o': px, 'h': px * 1.005, 'l': px * 0.995, 'c': px * 1.002, 'v': 1000.0}
            for k in (1, 2, 3)
        ]
        pj.advance(journal, {('ETH', '1h'): mid_bars})
        tr = journal['trades'][0]
        self.assertEqual(tr['status'], 'closed')
        self.assertEqual(tr['bars_held'], 3)
        self.assertEqual(tr['exit_ms'], t0 + 4 * H1)


class KlineLiveIntegrationTests(unittest.TestCase):
    def test_settings_defaults_and_public_signals_downtrend_b_grade(self):
        with open(os.path.join(os.path.dirname(__file__), '..', 'settings.json'), encoding='utf-8') as f:
            sfile = json.load(f)
        for cfg in (ps.DEFAULTS, sfile):
            for m in (C9, C8):
                self.assertIn(m, cfg['active_models'])
                self.assertNotIn(m, cfg['low_priority_models'])
                self.assertEqual(cfg['allow_btc_4h_regimes_long_by_model'].get(m), ['DOWNTREND', 'TRANSITION'])
                self.assertEqual(cfg['b_long_by_model']['models'].get(m), ['DOWNTREND', 'TRANSITION'])
            self.assertEqual(cfg['time_exit']['bars_by_model'][C9], 24)
            self.assertEqual(cfg['time_exit']['bars_by_model'][C8], 48)
            self.assertIn('c9s1_hournorm_climax', cfg['research_papers'])
            self.assertIn('c8s1_weekend_vwap', cfg['research_papers'])

        # Verify public_signals.prepare sends C8 in BTC 4H DOWNTREND with B-grade exception and dynamic time_exit=3h
        now = _ts(2026, 12, 27, 21) + 5 * 60_000
        row = {
            'id': 'ETH:1h:' + C8 + ':1', 'symbol': 'ETH', 'frame': '1h', 'strategy': C8, 'side': 'LONG',
            'status': 'pending', 'signal_open_ms': _ts(2026, 12, 27, 20),
            'registered_at_ms': now - 60_000, 'earliest_entry_ms': _ts(2026, 12, 27, 22),
            'reference_close': 100.0, 'stop': 94.0, 'take': 104.0, 'fixed_take': True, 'max_hold_bars': 3,
        }
        st = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}
        s = dict(ps.DEFAULTS, deposit_usd=1000.0, only_a_signals=True)
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'), \
             mock.patch.object(ps, 'btc_shock', return_value=None), \
             mock.patch.object(ps, 'atr_pct', return_value=1.5), \
             mock.patch.object(ps, 'grade_signal', return_value={'grade': 'B', 'score': 5.5, 'parts': {}}):
            (notes, _rep) = ps.prepare('/tmp', {'trades': [row]}, {'trades': []}, st, {}, now, None, s)
        sigs = [n for n in notes if n[0].startswith('PUBLIC_SIGNAL:')]
        self.assertEqual(len(sigs), 1)
        self.assertIn('через ~3ч (3 свечи 1h)', sigs[0][1])
        self.assertEqual(st['public_signals']['sent'][row['id']]['max_hold_bars'], 3)

    def test_live_kline_long_candidates_reads_cache_and_marketdata(self):
        end_ms = _ts(2026, 12, 27, 20)
        n = 500
        bars = _make_bars(n, end_ms - (n - 1) * H1, base_price=100.0, osc=0.004)
        prev_c = bars[-2]['c']
        c = prev_c * 0.92
        bars[-1] = {'t': end_ms, 'o': prev_c, 'h': prev_c, 'l': c * 0.995, 'c': c, 'v': bars[-1]['v']}
        with tempfile.TemporaryDirectory() as tmp:
            cache_rows = [[b['t'], b['o'], b['h'], b['l'], b['c'], b['v']] for b in bars[:-5]]
            with open(os.path.join(tmp, rp.BARS_FILE), 'w', encoding='utf-8') as f:
                json.dump({'bars': {'ETH': cache_rows}}, f)
            cands, info = rp.live_kline_long_candidates(
                tmp, {('ETH', '1h'): bars[-5:]}, ['ETH'], end_ms + H1 + 60_000, rp.DEFAULT
            )
        self.assertEqual(info['status'], 'OK')
        self.assertEqual(info['c8_candidates'], 1)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]['strategy'], C8)
        self.assertEqual(cands[0]['max_hold_bars'], 3)


if __name__ == '__main__':
    unittest.main()
