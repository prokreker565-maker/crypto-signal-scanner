"""Точечное исключение из only_a_signals: грейд B для OVERSOLD_HL_BREAK_LONG_1H (LONG) при BTC 4H DOWNTREND/TRANSITION
(21.12.2026, решение владельца). Риск ≤ 2%, плечо ≤ 10×; остальные B/C и другие LONG-модели не отправляются."""
import re
import unittest

import public_signals as ps
from test_bingx_account import acct
from test_risk_stages import S, prep, grade
from test_oversold_hl_live import vrow, sigs, OS

SA = dict(S, only_a_signals=True)


def run(g, regime, rows=None, settings=None):
    with grade(g):
        (notes, rep), st, _ = prep(rows or [vrow()], acct(equity=100.0, closed_trades=3, peak_equity=100.0),
                                   settings=settings or SA, regime=regime)
    return notes, rep, st


class BLongByModelTests(unittest.TestCase):
    def test_defaults_and_settings(self):
        for c in (ps.DEFAULTS['b_long_by_model'], ps.load_settings()['b_long_by_model']):
            self.assertTrue(c['enabled'])
            self.assertEqual(c['models'], {OS: ['DOWNTREND', 'TRANSITION'], 'C9S1_HOURNORM_CLIMAX_LONG_1H': ['DOWNTREND', 'TRANSITION'], 'C8S1_WEEKEND_VWAP_LONG_1H': ['DOWNTREND', 'TRANSITION'], 'MR_VWAP_ADX_MEAN_1H': ['DOWNTREND', 'TRANSITION'], 'C7S1_NAKED_POC_V2_1H': ['DOWNTREND', 'TRANSITION']})
            self.assertEqual((c['risk_cap_pct'], c['max_leverage']), (2.0, 10))
        s = ps.load_settings()
        self.assertTrue(s['only_a_signals'])
        self.assertEqual(s['b_short_transition'], {'enabled': True, 'regimes': ['TRANSITION'], 'risk_cap_pct': 2.0, 'max_leverage': 10})
        self.assertEqual((s['risk_pct'], s['max_leverage'], s['live_take_rr'], s['deposit_usd']), (2.5, 10, 1.5, 150.0))

    def test_b_sent_in_downtrend_and_transition_with_caps(self):
        for regime in ('DOWNTREND', 'TRANSITION'):
            notes, rep, st = run('B', regime)
            sg = sigs(notes)
            self.assertEqual(len(sg), 1, regime)
            t = sg[0][1]
            self.assertIn(f'[B · {regime}]', t)
            self.assertIn('исключение грейд B', t)
            self.assertLessEqual(float(re.search(r'Плечо: (\d+(?:\.\d+)?)x', t).group(1)), 10)
            sent = [v for v in st['public_signals']['sent'].values() if v['strategy'] == OS]
            self.assertEqual(len(sent), 1)
            self.assertLessEqual(sent[0]['risk_pct'], 2.0 + 1e-3)
            self.assertTrue(sent[0]['b_long_model'])
            self.assertNotIn('b_transition', sent[0])

    def test_grade_c_not_sent(self):
        for regime in ('DOWNTREND', 'TRANSITION'):
            notes, rep, st = run('C', regime)
            self.assertEqual(sigs(notes), [], regime)

    def test_b_not_sent_in_uptrend(self):
        notes, rep, st = run('B', 'UPTREND')
        self.assertEqual(sigs(notes), [])
        self.assertIn('GRADE_B_NOT_SENT_PAPER_TRACKED', [x['reason'] for x in rep['skips_this_run']])

    def test_other_long_model_b_not_sent(self):
        other = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'
        s2 = dict(SA, allow_btc_4h_regimes_long_by_model={OS: ['DOWNTREND', 'TRANSITION'], other: ['DOWNTREND', 'TRANSITION']})
        for regime in ('DOWNTREND', 'TRANSITION'):
            r = dict(vrow(rid='o1'), strategy=other, id='o1')
            notes, rep, st = run('B', regime, rows=[r], settings=s2)
            self.assertEqual(sigs(notes), [], regime)

    def test_disabled_and_caps_configurable(self):
        s2 = dict(SA, b_long_by_model=dict(ps.DEFAULTS['b_long_by_model'], enabled=False))
        notes, rep, st = run('B', 'DOWNTREND', settings=s2)
        self.assertEqual(sigs(notes), [])
        s3 = dict(SA, b_long_by_model=dict(ps.DEFAULTS['b_long_by_model'], risk_cap_pct=0.5, max_leverage=3))
        notes, rep, st = run('B', 'DOWNTREND', settings=s3)
        t = sigs(notes)[0][1]
        self.assertLessEqual(float(re.search(r'Плечо: (\d+(?:\.\d+)?)x', t).group(1)), 3)
        sent = [v for v in st['public_signals']['sent'].values() if v['strategy'] == OS]
        self.assertLessEqual(sent[0]['risk_pct'], 0.5 + 1e-3)


if __name__ == '__main__':
    unittest.main()
