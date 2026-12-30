"""Тесты 4 live-изменений от 21.12.2026:
1) CVD_DIVERGENCE_REV_1H -> live (low_priority, 10%, <=15x, ramp-exempt)
2) VP_SUPPORT_LONG_1H -> live (low_priority, 10%, <=15x, ramp-exempt, обычная автопауза)
3) OVERSOLD_HL_BREAK_LONG_1H -> разрешены лонги в BTC 4H DOWNTREND и TRANSITION (UNKNOWN и остальные лонги заблокированы)
4) VWAP_RANGE_MR_SENS_LONG_1H -> только LONG live-сигналы с логикой VWAP_RANGE_MR_SENS_1H_PAPER (SHORT исключены; paper-модель не тронута).
"""
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import paper_journal as pj
import promotion_alert as pa
import public_signals as ps
import research_papers as rp
from test_research_papers import bars_from, range_series, H1

NOW = 1_800_000_000_000
H = 3_600_000
ROOT = Path(__file__).resolve().parents[1]
S = ps.load_settings(ROOT)

CVD = 'CVD_DIVERGENCE_REV_1H'
VP = 'VP_SUPPORT_LONG_1H'
OS = 'OVERSOLD_HL_BREAK_LONG_1H'
VWAP_L = 'VWAP_RANGE_MR_SENS_LONG_1H'
BULL = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'


def mk_row(strategy, side='LONG', symbol='XYZ', stop_pct=3.0, rid=None):
    sig = NOW - 2 * H
    stop = 100.0 * (1 - stop_pct / 100) if side == 'LONG' else 100.0 * (1 + stop_pct / 100)
    take = 100.0 * (1 + 2 * stop_pct / 100) if side == 'LONG' else 100.0 * (1 - 2 * stop_pct / 100)
    return {'id': rid or f'{symbol}:1h:{strategy}:{sig}', 'symbol': symbol, 'frame': '1h',
            'strategy': strategy, 'side': side, 'signal_open_ms': sig, 'reference_close': 100.0,
            'stop': stop, 'take': take, 'fixed_take': True, 'status': 'pending',
            'earliest_entry_ms': NOW + H, 'registered_at_ms': NOW - 600_000}


def mk_acct(equity=20.0, closed_trades=3):
    return {'ok': True, 'equity': equity, 'peak_equity': equity, 'closed_trades': closed_trades,
            'daily_pnl_usd': 0.0, 'net_pnl_since': 0.0, 'open_symbols': set(), 'positions': [], 'trades': []}


def prep(rows, regime='UPTREND', settings=None, state=None, grade_val='A'):
    st = state or {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'paper': {}, 'skip_log': [], 'seen_skips': {}}}
    cfg = dict(settings or S, daily_report_telegram=False, majors_only=dict(S['majors_only'], auto=False))
    with mock.patch.object(ps, 'btc_regime', return_value=regime),             mock.patch.object(ps, 'btc_shock', return_value=None),             mock.patch.object(ps, 'atr_pct', return_value=1.5),             mock.patch.object(ps, 'vol_ratio', return_value=1.5),             mock.patch.object(ps, 'grade_signal', return_value={'grade': grade_val, 'score': 7.5 if grade_val == 'A' else 5.0, 'parts': {}}):
        out = ps.prepare('/tmp', {'trades': rows}, {'trades': []}, st, {}, NOW, mk_acct(), cfg)
    return out, st


def sigs(notes):
    return [n for n in notes if n[0].startswith('PUBLIC_SIGNAL:')]


class PromotionSettingsTests(unittest.TestCase):
    def test_settings_and_defaults_consistent(self):
        for cfg in (S, ps.DEFAULTS):
            for m in (CVD, VP, OS, VWAP_L):
                self.assertIn(m, cfg['active_models'])
                self.assertNotIn(m, cfg['paper_only_models'])
                self.assertEqual(cfg['low_priority_models'][m], 2.5)
                self.assertIn(m, cfg['risk_ramp']['exempt_low_priority_models'])
            self.assertEqual(cfg['low_priority_max_leverage'], 10)
            self.assertEqual(cfg['time_exit']['bars_by_model'][VWAP_L], 48)
            self.assertEqual(cfg['block_btc_4h_regimes_long'], ['TRANSITION', 'UNKNOWN', 'DOWNTREND'])
            self.assertEqual(cfg['allow_btc_4h_regimes_long_by_model'], {OS: ['DOWNTREND', 'TRANSITION'], 'C9S1_HOURNORM_CLIMAX_LONG_1H': ['DOWNTREND', 'TRANSITION'], 'C8S1_WEEKEND_VWAP_LONG_1H': ['DOWNTREND', 'TRANSITION'], 'MR_VWAP_ADX_MEAN_1H': ['DOWNTREND', 'TRANSITION'], 'C7S1_NAKED_POC_V2_1H': ['DOWNTREND', 'TRANSITION']})
            self.assertNotIn(CVD, cfg['weighting']['adaptive_pause_exempt_models'])
            self.assertNotIn(VP, cfg['weighting']['adaptive_pause_exempt_models'])
            self.assertNotIn(VWAP_L, cfg['weighting']['adaptive_pause_exempt_models'])
            self.assertNotIn('VWAP_RANGE_MR_SENS_1H_PAPER', cfg['active_models'])

    def test_promotion_alerts_disabled_for_promoted_models(self):
        for m in (CVD, VP, VWAP_L):
            paper = {str(i): {'strategy': m, 'status': 'closed', 'r': 1.5 if i % 2 else -0.8, 'closed_ms': NOW - i * 86_400_000}
                     for i in range(60)}
            book = {'paper': paper, 'promotion_alerted': {m: {'active': False, 'alerts': 1}}}
            notes = pa.evaluate(book, dict(S), NOW)
            self.assertEqual([n for n in notes if m in n[0]], [])


class CvdAndVpLiveTests(unittest.TestCase):
    def test_cvd_and_vp_send_live_with_10pct_risk_and_15x_cap(self):
        for m, side, reg in ((CVD, 'SHORT', 'DOWNTREND'), (CVD, 'LONG', 'UPTREND'), (VP, 'LONG', 'UPTREND')):
            (notes, _), st = prep([mk_row(m, side=side)], regime=reg)
            sg = sigs(notes)
            self.assertEqual(len(sg), 1, (m, side))
            txt = sg[0][1]
            self.assertIn('Риск: $', txt)
            self.assertLessEqual(float(re.search(r'Плечо: (\d+(?:\.\d+)?)x', txt).group(1)), 10.0)
            sent = list(st['public_signals']['sent'].values())
            self.assertEqual(len(sent), 1)
            self.assertAlmostEqual(sent[0]['risk_pct'], 1.5, places=2)

    def test_vp_auto_pauses_normally_when_pf_below_0_8(self):
        res = {VP: [{'r': -1.0 if i < 14 else 1.0, 'closed_ms': NOW - i * H} for i in range(20)]}
        w = ps.compute_weights(S['active_models'], res, None, NOW, S)
        self.assertTrue(w[VP]['paused'])
        self.assertEqual(w[VP]['risk_pct'], 0.0)


class OversoldRegimeExemptionTests(unittest.TestCase):
    def test_oversold_allowed_in_downtrend_and_transition_blocked_in_unknown(self):
        for reg in ('DOWNTREND', 'TRANSITION'):
            (notes, _), _ = prep([mk_row(OS, side='LONG')], regime=reg)
            self.assertEqual(len(sigs(notes)), 1, reg)
        (notes, rep), _ = prep([mk_row(OS, side='LONG')], regime='UNKNOWN')
        self.assertEqual(sigs(notes), [])
        self.assertTrue(any('BTC_4H_UNKNOWN_LONG' in x['reason'] for x in rep.get('skips_this_run', [])))

    def test_other_long_models_remain_blocked_in_downtrend_transition_and_unknown(self):
        for m in (VP, CVD, VWAP_L, 'VWAP_RANGE_REV_1H'):
            for reg in ('DOWNTREND', 'TRANSITION', 'UNKNOWN'):
                (notes, rep), _ = prep([mk_row(m, side='LONG')], regime=reg)
                self.assertEqual(sigs(notes), [], (m, reg))
                self.assertTrue(any(f'BTC_4H_{reg}_LONG' in x['reason'] for x in rep.get('skips_this_run', [])), (m, reg))


class VwapMrSensLongLiveTests(unittest.TestCase):
    def test_long_candidate_matches_signal_vwap_and_short_is_excluded(self):
        mc = rp.DEFAULT['vwap_range_mr_sens']
        g_long = rp.Grid(bars_from(range_series(last_move=-0.12)))
        i = g_long.n - 1
        sig, why = rp.signal_vwap(g_long, i, mc)
        self.assertEqual((why, sig['side']), ('SIGNAL', 'LONG'))
        cand, cwhy = rp.vwap_long_candidate('ETH', g_long, i, mc)
        self.assertEqual(cwhy, 'CANDIDATE')
        self.assertEqual((cand['strategy'], cand['side'], cand['frame'], cand['fixed_take']),
                         (VWAP_L, 'LONG', '1h', True))
        self.assertAlmostEqual(cand['reference_close'], g_long.c[i], places=8)
        self.assertAlmostEqual(cand['take'], sig['tp_px'], places=8)
        self.assertAlmostEqual(cand['stop'], g_long.c[i] * (1 - sig['sl_frac']), places=8)

        g_short = rp.Grid(bars_from(range_series(last_move=+0.12)))
        sig_s, why_s = rp.signal_vwap(g_short, g_short.n - 1, mc)
        self.assertEqual((why_s, sig_s['side']), ('SIGNAL', 'SHORT'))
        cand_s, cwhy_s = rp.vwap_long_candidate('SOL', g_short, g_short.n - 1, mc)
        self.assertIsNone(cand_s)
        self.assertEqual(cwhy_s, 'SHORT_EXCLUDED')

    def test_live_vwap_long_candidates_reads_cache_and_registers_in_paper_journal(self):
        long_bars = bars_from(range_series(last_move=-0.12))
        short_bars = bars_from(range_series(last_move=+0.12))
        now_ms = long_bars[-1]['t'] + H1 + 60_000
        with tempfile.TemporaryDirectory() as d:
            rp.save_json(Path(d) / rp.BARS_FILE, {
                'bars': {
                    'ETH': [[b['t'], b['o'], b['h'], b['l'], b['c'], b['v']] for b in long_bars],
                    'SOL': [[b['t'], b['o'], b['h'], b['l'], b['c'], b['v']] for b in short_bars],
                },
            })
            cands, info = rp.live_vwap_long_candidates(d, {}, ['ETH', 'SOL'], now_ms, rp.DEFAULT)
        self.assertEqual(info['status'], 'OK')
        self.assertEqual(info['candidates'], 1)
        self.assertEqual(info['skipped_short'], 1)
        self.assertEqual(len(cands), 1)
        self.assertEqual((cands[0]['symbol'], cands[0]['strategy'], cands[0]['side']), ('ETH', VWAP_L, 'LONG'))

        self.assertEqual(pj.HOLDS[VWAP_L], 48)
        journal = {'trades': []}
        audit = {}
        ok = pj.register(journal, cands[0], audit=audit)
        self.assertTrue(ok, audit)
        rec = journal['trades'][0]
        self.assertEqual(rec['strategy'], VWAP_L)
        self.assertTrue(rec['fixed_take'])
        self.assertAlmostEqual(rec['take'], cands[0]['take'], places=8)

        (notes, _), st = prep([mk_row(VWAP_L, side='LONG')], regime='UPTREND')
        sg = sigs(notes)
        self.assertEqual(len(sg), 1)
        self.assertIn('Риск: $', sg[0][1])

    def test_research_paper_model_remains_intact(self):
        self.assertIn(rp.N_VWAP, rp.MODELS)
        self.assertNotIn(rp.N_VWAP, S['active_models'])
        self.assertNotIn(VWAP_L, rp.MODELS)


class DemoteAndLiveTakeRrTests(unittest.TestCase):
    def test_mtf_lab_paper_only_rolling_vwap_back_live_and_10_live_models(self):
        for cfg in (S, ps.DEFAULTS):
            self.assertEqual(len(cfg['active_models']), 14)
            self.assertEqual(len(cfg['paper_only_models']), 8)
            for m in ('MTF_LAB_WEEKLY_FLIP_SHORT_1H', 'OI_PRICE_EXPANSION_REAL_OI_SHORT_1H'):
                # MTF_LAB с 30.12.2026 переведена в paper_only
                if m == 'MTF_LAB_WEEKLY_FLIP_SHORT_1H':
                    self.assertNotIn(m, cfg['active_models'])
                    self.assertIn(m, cfg['paper_only_models'])
                else:
                    self.assertIn(m, cfg['active_models'])
                    self.assertNotIn(m, cfg['paper_only_models'])
                self.assertNotIn(m, cfg['low_priority_models'])
                self.assertNotIn(m, cfg['risk_ramp']['exempt_low_priority_models'])
            rv = 'ROLLING_VWAP_REV_SHORT_15M'
            self.assertIn(rv, cfg['active_models'])
            self.assertNotIn(rv, cfg['paper_only_models'])
            self.assertEqual(cfg['low_priority_models'][rv], 2.5)
            self.assertIn(rv, cfg['risk_ramp']['exempt_low_priority_models'])
            self.assertEqual(cfg['live_take_rr'], 1.5)

    def test_mtf_lab_tracked_on_paper_after_demotion(self):
        r = mk_row('MTF_LAB_WEEKLY_FLIP_SHORT_1H', side='SHORT', symbol='AAA')
        r['frame'] = '1h'
        (notes, _), st = prep([r], regime='DOWNTREND')
        self.assertEqual(len(sigs(notes)), 0)
        self.assertNotIn(r['id'], st['public_signals']['sent'])
        self.assertIn(r['id'], st['public_signals']['paper'])

    def test_live_take_rr_caps_far_targets_to_1_5r_and_keeps_closer_targets(self):
        # SHORT with 2.0R take (entry 100, stop 103, take 94) -> capped to 95.5 (1.5R)
        r_short = mk_row('OI_PRICE_EXPANSION_PROXY_SHORT_1H', side='SHORT', symbol='BBB', stop_pct=3.0)
        self.assertAlmostEqual(ps.live_take(r_short, S), 95.5, places=6)
        (notes, _), st = prep([r_short], regime='DOWNTREND')
        sg = sigs(notes)
        self.assertEqual(len(sg), 1)
        self.assertIn('Тейк: 95.5 (1.5R)', sg[0][1])
        self.assertIn('1:1', sg[0][1])   # partial_be +1R line preserved
        self.assertAlmostEqual(st['public_signals']['sent'][r_short['id']]['take'], 95.5, places=6)

        # LONG with 2.0R take (entry 100, stop 97, take 106) -> capped to 104.5 (1.5R)
        r_long = mk_row(OS, side='LONG', symbol='CCC', stop_pct=3.0)
        self.assertAlmostEqual(ps.live_take(r_long, S), 104.5, places=6)
        (notes_l, _), st_l = prep([r_long], regime='UPTREND')
        self.assertIn('Тейк: 104.5 (1.5R)', sigs(notes_l)[0][1])
        self.assertAlmostEqual(st_l['public_signals']['sent'][r_long['id']]['take'], 104.5, places=6)

        # Closer target (0.67R, e.g. VWAP_RANGE_MR_SENS_LONG_1H) is NOT expanded past VWAP
        r_vwap = mk_row(VWAP_L, side='LONG', symbol='DDD', stop_pct=3.0)
        r_vwap['take'] = 102.0   # 0.67R
        self.assertAlmostEqual(ps.live_take(r_vwap, S), 102.0, places=6)


if __name__ == '__main__':
    unittest.main()
