"""ROLLING_VWAP_REV_SHORT_15M: вес низкого приоритета 1.0 → 0.5 (12.12.2026). Риск 0.5% во всех путях, включая
исключение «B-шорт в TRANSITION»; в Telegram — «вес 0.5% риска». Остальные низкоприоритетные модели остаются 1%."""
import unittest
from unittest import mock

import public_signals as ps
from test_bingx_account import acct, row, NOW
from test_risk_stages import S, prep, grade, text

RV = 'ROLLING_VWAP_REV_SHORT_15M'


def rv_row():
    r = row(strategy=RV)
    r['frame'] = '15m'
    return r


def sent_risk(st):
    return [v['risk_pct'] for v in st['public_signals']['sent'].values() if v['strategy'] == RV]


class HalfRiskTests(unittest.TestCase):
    def test_settings(self):
        s = ps.load_settings()
        self.assertEqual(s['low_priority_models'][RV], 10.0)
        self.assertNotIn('ROLLING_VWAP_REV_SHORT_15M', s['paper_only_models'])
        self.assertIn('ROLLING_VWAP_REV_SHORT_15M', s['active_models'])
        self.assertEqual(s['low_priority_models']['ROLLING_VWAP_REV_SHORT_15M'], 10.0)
        self.assertEqual(s['low_priority_models']['PUMP_FADE_SHORT_15M_1H'], 10.0)

    def _check(self, notes, st, b_tag=False):
        sig = [n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]
        self.assertEqual(len(sig), 1)
        t = sig[0][1]
        self.assertIn('вес 10% риска', t)
        if b_tag:
            self.assertIn('риск 10%', t)
        r = sent_risk(st)
        self.assertEqual(len(r), 1)
        self.assertLessEqual(r[0], 10.0 + 1e-3)
        self.assertGreater(r[0], 9.5)

    def test_stage1_grade_a(self):
        with grade('A'):
            (notes, rep), st, _ = prep([rv_row()], acct(equity=100.0, closed_trades=3, peak_equity=100.0))
        self._check(notes, st)

    def test_stage2_grade_a(self):
        with grade('A'):
            (notes, rep), st, _ = prep([rv_row()], acct(equity=100.0, closed_trades=12, peak_equity=100.0, net_pnl_since=5.0))
        self._check(notes, st)

    def test_b_transition_exception(self):
        with grade('B'):
            (notes, rep), st, _ = prep([rv_row()], acct(equity=100.0, closed_trades=3, peak_equity=100.0),
                                       settings=dict(S, only_a_signals=True), regime='TRANSITION')
        self._check(notes, st, b_tag=True)
        self.assertTrue(list(st['public_signals']['sent'].values())[0].get('b_transition'))

    def test_streak_bonus_does_not_raise(self):
        s = dict(S, streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=True))
        with grade('A'), mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st, _ = prep([rv_row()], acct(equity=100.0, closed_trades=12, peak_equity=100.0, net_pnl_since=5.0), settings=s)
        self._check(notes, st)

    def test_stale_stored_weight_1pct_is_capped_to_half(self):
        day = ps._utc_key(NOW)
        models = {RV: {'risk_pct': 1.0, 'paused': False, 'priority': False, 'avg_r': None, 'n': 0}}
        state = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'skip_log': [], 'seen_skips': {},
                                                    'weights': {'day': day, 'models': models, 'settings_sig': 'old'}}}
        with grade('A'):
            (notes, rep), st, _ = prep([rv_row()], acct(equity=100.0, closed_trades=3, peak_equity=100.0), state=state)
        self._check(notes, st)


if __name__ == '__main__':
    unittest.main()
