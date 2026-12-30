"""Tests for the 3 scanner upgrades:
1) Promote OI_PRICE_EXPANSION_REAL_OI_SHORT_1H and MTF_LAB_WEEKLY_FLIP_SHORT_1H to live.
2) Tiered risk by model strength: 2.5% for PF >= 1.8 (including low_priority models), 1.5% for rest; max leverage 10x.
3) Shared data.binance.vision metrics loader for C9S2 and C12S2 (zero HTTP 451, zero duplicate downloads).
"""
import io
import json
import math
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import public_signals as ps
import research_papers as rp
from test_bingx_account import acct
from test_risk_stages import S, prep, grade, row, NOW
H = 3_600_000

REAL_OI = 'OI_PRICE_EXPANSION_REAL_OI_SHORT_1H'
MTF_LAB = 'MTF_LAB_WEEKLY_FLIP_SHORT_1H'
OS = 'OVERSOLD_HL_BREAK_LONG_1H'
PUMP = 'PUMP_FADE_SHORT_15M_1H'
WEAK = 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER'


def _closed_book(model, rs, prefix='c'):
    return {
        f'{prefix}_{i}': {
            'ts': NOW - (i + 2) * H,
            'strategy': model,
            'symbol': f'S{i}',
            'status': 'closed',
            'r': r,
            'closed_ms': NOW - (i + 1) * H,
            'risk_pct': 1.5,
        }
        for i, r in enumerate(rs)
    }


class Upgrade1PromotionsTests(unittest.TestCase):
    def test_two_short_models_promoted_and_regime_filters_intact(self):
        for cfg in (ps.DEFAULTS, ps.load_settings(str(ROOT))):
            self.assertEqual(len(cfg['active_models']), 14)
            self.assertEqual(len(cfg['paper_only_models']), 8)
            for m in (REAL_OI, MTF_LAB):
                # MTF_LAB с 30.12.2026 переведена в paper_only
                if m == 'MTF_LAB_WEEKLY_FLIP_SHORT_1H':
                    self.assertNotIn(m, cfg['active_models'])
                    self.assertIn(m, cfg['paper_only_models'])
                else:
                    self.assertIn(m, cfg['active_models'])
                    self.assertNotIn(m, cfg['paper_only_models'])
            # Regime filters & b_short_transition untouched
            self.assertEqual(cfg['block_btc_4h_regimes_short'], ['UNKNOWN'])
            self.assertEqual(cfg['block_btc_4h_regimes_long'], ['TRANSITION', 'UNKNOWN', 'DOWNTREND'])
            self.assertEqual(cfg['b_short_transition'], {'enabled': True, 'regimes': ['TRANSITION'], 'risk_cap_pct': 2.0, 'max_leverage': 10})

    def test_promoted_models_send_live_in_valid_regime_and_block_in_unknown(self):
        for m in (REAL_OI, MTF_LAB):
            r = dict(row(strategy=m), id='id_' + m)
            with grade('A'):
                (notes, _), st, _ = prep([r], acct(equity=150.0, closed_trades=12, peak_equity=150.0), regime='DOWNTREND')
            sigs = [n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]
            if m == MTF_LAB:
                self.assertEqual(sigs, [], m)
                self.assertNotIn('id_' + m, st['public_signals']['sent'])
                self.assertIn('id_' + m, st['public_signals']['paper'])
                continue
            self.assertEqual(len(sigs), 1, m)
            self.assertIn('id_' + m, st['public_signals']['sent'])
            with grade('A'):
                (notes_u, _), st_u, _ = prep([r], acct(equity=150.0, closed_trades=12, peak_equity=150.0), regime='UNKNOWN')
            self.assertEqual([n for n in notes_u if n[0].startswith('PUBLIC_SIGNAL')], [], m)


class Upgrade2TieredRiskTests(unittest.TestCase):
    def test_pf_ge_1_8_gets_2_5pct_and_lower_pf_gets_1_5pct_in_weights(self):
        s = ps.load_settings(str(ROOT))
        # OS (low_priority): 14 wins of +1.13R, 6 losses of -1.0R -> PF = 15.82 / 6 = 2.637 (>= 1.8), n=20
        os_rs = [1.13] * 14 + [-1.0] * 6
        # PUMP: 12 wins of +0.847R, 8 losses of -1.0R -> PF = 10.164 / 8 = 1.2705 (< 1.8), n=20
        pump_rs = [0.847] * 12 + [-1.0] * 8
        # WEAK: 6 wins of +1.07R, 6 losses of -1.0R -> PF = 1.07 (< 1.8), n=12
        weak_rs = [1.07] * 6 + [-1.0] * 6
        # REAL_OI (primary): 12 wins of +1.4R, 2 losses of -1.0R -> PF = 8.4 (>= 1.8), n=14
        oi_rs = [1.4] * 12 + [-1.0] * 2

        res = {
            OS: [{'r': r, 'closed_ms': NOW - (i + 1) * H} for i, r in enumerate(os_rs)],
            PUMP: [{'r': r, 'closed_ms': NOW - (i + 1) * H} for i, r in enumerate(pump_rs)],
            WEAK: [{'r': r, 'closed_ms': NOW - (i + 1) * H} for i, r in enumerate(weak_rs)],
            REAL_OI: [{'r': r, 'closed_ms': NOW - (i + 1) * H} for i, r in enumerate(oi_rs)],
        }
        w = ps.compute_weights([OS, PUMP, WEAK, REAL_OI], res, None, NOW, s)
        self.assertAlmostEqual(w[OS]['pf'], 2.637, places=2)
        self.assertEqual((w[OS]['risk_pct'], w[OS]['basis']), (2.5, 'top_pf'))
        self.assertEqual((w[REAL_OI]['risk_pct'], w[REAL_OI]['basis']), (2.5, 'top_pf'))
        self.assertAlmostEqual(w[PUMP]['pf'], 1.27, places=2)
        self.assertEqual(w[PUMP]['risk_pct'], 1.5)
        self.assertAlmostEqual(w[WEAK]['pf'], 1.07, places=2)
        self.assertEqual(w[WEAK]['risk_pct'], 1.5)

    def test_end_to_end_prepare_with_risk_stages_and_10x_leverage_cap(self):
        s = dict(ps.load_settings(str(ROOT)), daily_report_telegram=False,
                 majors_only=dict(ps.DEFAULTS['majors_only'], auto=False),
                 streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False))
        # Leverage must remain 10x everywhere
        self.assertEqual(s['max_leverage'], 10)
        self.assertEqual(s['low_priority_max_leverage'], 10)
        self.assertEqual(s['leverage']['max_by_grade'], {'A': 10, 'B': 10, 'C': 10})

        os_rs = [1.13] * 14 + [-1.0] * 6       # PF 2.64 -> 2.5%
        pump_rs = [0.847] * 12 + [-1.0] * 8    # PF 1.27 -> 1.5%
        st = {
            'notified': {},
            'public_signals': {
                'sent': {**_closed_book(OS, os_rs, 'os'), **_closed_book(PUMP, pump_rs, 'pf')},
                'virtual': {}, 'paper': {}, 'skip_log': [], 'seen_skips': {},
            },
        }
        r_os = dict(row(strategy=OS), side='LONG', reference_close=100.0, stop=97.0, take=104.5, symbol='ETH', id='sig_os')
        r_pf = dict(row(strategy=PUMP), side='SHORT', reference_close=100.0, stop=103.0, take=95.5, symbol='DOGE', id='sig_pf')
        a = acct(equity=150.0, closed_trades=12, peak_equity=150.0)
        with grade('A'), mock.patch.object(ps, 'btc_regime', return_value='UPTREND'),                 mock.patch.object(ps, 'ACCOUNT', a):
            notes, _ = ps.prepare(tempfile.mkdtemp(), {'trades': [r_os, r_pf]}, {'trades': []}, st, {}, NOW, None, s)
        by_id = {k.split(':', 1)[1]: v for k, v in notes if k.startswith('PUBLIC_SIGNAL:')}
        self.assertIn('BingX разгон 5%', by_id['sig_os'])          # топ-модель (PF 2.64): разгон BingX 5%
        self.assertIn('(5.00%)', by_id['sig_os'])
        self.assertIn('(1.50%)', by_id['sig_pf'])                  # не топ: прежний расчёт
        for txt in by_id.values():
            lev = float(re.search(r'Плечо: (\d+(?:\.\d+)?)x', txt).group(1))
            self.assertLessEqual(lev, 10.0)


def _make_metrics_zip(day_str, rows_specs):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        lines = [
            'create_time,symbol,sum_open_interest,sum_open_interest_value,'
            'count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,'
            'count_long_short_ratio,sum_taker_long_short_vol_ratio'
        ]
        for hhmm, oi, top_acct, top_pos, lsr in rows_specs:
            lines.append(f'{day_str} {hhmm}:00,BTCUSDT,{oi},1000000,{top_acct},{top_pos},{lsr},1.0')
        zf.writestr(f'BTCUSDT-metrics-{day_str}.csv', '\n'.join(lines) + '\n')
    return buf.getvalue()


class Upgrade3VisionSharedLoaderTests(unittest.TestCase):
    def test_parse_vision_metrics_zip_all_extracts_whale_lsr_and_oi(self):
        raw = _make_metrics_zip('2026-12-21', [
            ('00:00', 1000.0, 2.0, 1.5, 2.2),
            ('00:55', 1010.0, 2.1, 1.6, 2.3),
            ('01:00', 1020.0, 2.2, 1.7, 2.4),
            ('23:55', 1100.0, 2.5, 1.9, 3.0),
        ])
        parsed = rp.parse_vision_metrics_zip_all(raw)
        self.assertEqual(parsed['whale'], (1.9, 2.5))
        t0 = rp._day_ms('2026-12-21')
        # 00:00 -> t0, 01:00 overrides 00:55 -> t0 + 1h, 23:55 -> t0 + 24h
        self.assertEqual(parsed['lsr'][str(t0)], 2.2)
        self.assertEqual(parsed['lsr'][str(t0 + rp.H1)], 2.4)
        self.assertEqual(parsed['lsr'][str(t0 + 24 * rp.H1)], 3.0)
        self.assertEqual(parsed['oi'][str(t0 + rp.H1)], 1020.0)
        self.assertEqual(parsed['oi'][str(t0 + 24 * rp.H1)], 1100.0)

    def test_shared_vision_mem_avoids_duplicate_downloads_and_451(self):
        last_closed = rp._day_ms('2026-12-22') + 18 * rp.H1
        zips = {}
        for d_str, oi_base, lsr_val in (('2026-12-20', 1000.0, 2.0), ('2026-12-21', 900.0, 2.5)):
            zips[d_str] = _make_metrics_zip(d_str, [
                (f'{h:02d}:00', oi_base, 2.0, 1.8, lsr_val) for h in range(24)
            ])
        calls = []

        def fake_fetch_bytes(url):
            calls.append(url)
            for d_str, raw in zips.items():
                if d_str in url:
                    return raw
            raise rp.urllib.error.HTTPError(url, 404, 'Not Found', {}, None)

        whale_cache, lsr_cache, oi_cache, vision_mem = {}, {}, {}, {}
        info = {'errors': []}
        ctl = {'requests': 0, 'blocked': None}
        mc_w = dict(rp.DEFAULT['c14s2_top_acct_vs_pos'], z_window=0)  # need_days=5
        rp.whale_update_cache(fake_fetch_bytes, mc_w, whale_cache, ['BTC'], last_closed, info,
                              lsr_cache=lsr_cache, oi_cache=oi_cache, vision_mem=vision_mem)
        n_calls_after_whale = len(calls)
        self.assertGreater(n_calls_after_whale, 0)
        self.assertIn('BTC', lsr_cache.get('v', {}))
        self.assertIn('BTC', oi_cache.get('v', {}))

        # C12S2 and C9S2 reuse vision_mem for those days -> 0 extra downloads for already-fetched days
        mc_oi = dict(rp.DEFAULT['c12s2_mkt_oi_flush'], metrics_keep_days=2)
        rp.vision_fill_series(fake_fetch_bytes, mc_oi, oi_cache, ['BTC'], last_closed, 'oi',
                              120, ctl, vision_mem=vision_mem)
        self.assertEqual(len(calls), n_calls_after_whale)
        self.assertIsNone(ctl['blocked'])

        # Verify 24h OI delta works with D+1 lag (oi_max_lag_h=48)
        o1, ts1 = rp.oi_at_ts(oi_cache['v']['BTC'], last_closed + rp.H1, 48)
        o0 = rp.oi_at(oi_cache['v']['BTC'], ts1 - 24 * rp.H1, 3)
        self.assertEqual((o1, o0), (900.0, 1000.0))
        self.assertAlmostEqual(math.log(o1 / o0), math.log(0.9), places=6)


if __name__ == '__main__':
    unittest.main()
