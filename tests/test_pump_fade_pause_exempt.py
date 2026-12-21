"""PUMP_FADE_SHORT_15M_1H исключена из паузы адаптивных весов (weighting.adaptive_pause_exempt_models), 12.12.2026.
Остальные модели паузятся как раньше; риск PUMP_FADE остаётся ≤ 1%, плечо ≤ 5×."""
import unittest
from unittest import mock

import public_signals as ps
from test_pump_fade_live import PUMP, S, prep, prow, grade, sigs

ROLL = 'ROLLING_VWAP_REV_SHORT_15M'
LIVE = list(ps.DEFAULTS['active_models'])


def bad(n=20):
    """n закрытых сделок с PF < pause_pf."""
    return [{'r': 0.2, 'closed_ms': 1}] * 2 + [{'r': -1.0, 'closed_ms': 2}] * (n - 2)


def paused_state(models=(PUMP,)):
    return {'models': {m: {'n': 20, 'pf': 0.9, 'avg_r': -0.03, 'total_r': -0.6, 'paused': True, 'priority': False,
                           'risk_pct': 0.0, 'basis': 'paused', 'status': 'пауза'} for m in models}}


class PauseExemptTests(unittest.TestCase):
    def test_config_list(self):
        s = ps.load_settings()
        self.assertEqual(s['weighting']['adaptive_pause_exempt_models'], [PUMP])
        self.assertEqual(s['low_priority_models'][PUMP], 2.0)
        self.assertEqual(s['low_priority_max_leverage'], 10)

    def test_pump_not_paused_others_still_paused(self):
        res = {m: bad() for m in LIVE}
        out = ps.compute_weights(LIVE, res, None, 0, ps.load_settings())
        self.assertFalse(out[PUMP]['paused'])
        self.assertGreater(out[PUMP]['risk_pct'], 0)
        self.assertLessEqual(out[PUMP]['risk_pct'], 2.0)
        for m in LIVE:
            if m != PUMP:
                self.assertTrue(out[m]['paused'], m)
                self.assertEqual(out[m]['risk_pct'], 0.0)

    def test_previously_paused_pump_is_released(self):
        out = ps.compute_weights(LIVE, {PUMP: bad()}, {PUMP: {'paused': True}}, 0, ps.load_settings())
        self.assertFalse(out[PUMP]['paused'])
        self.assertLessEqual(out[PUMP]['risk_pct'], 2.0)

    def test_empty_list_restores_pause(self):
        s = dict(S, weighting=dict(ps.DEFAULTS['weighting'], adaptive_pause_exempt_models=[]))
        out = ps.compute_weights(LIVE, {PUMP: bad()}, None, 0, s)
        self.assertTrue(out[PUMP]['paused'])

    def test_saved_paused_weight_overridden_immediately(self):
        w = paused_state((PUMP, ROLL))
        o = ps.model_weight(w, PUMP, ps.load_settings())
        self.assertFalse(o['paused'])
        self.assertEqual(o['risk_pct'], 2.0)
        self.assertTrue(ps.model_weight(w, ROLL, ps.load_settings())['paused'])   # ROLLING_VWAP не тронут

    def test_prepare_sends_pump_despite_saved_pause(self):
        state = {'notified': {}, 'public_signals': {'weights': dict(paused_state(), day='x', settings_sig='x')}}
        with grade('A'):
            (notes, rep), st = prep([prow()], settings=dict(S, only_a_signals=False), state=state)
        s_ = sigs(notes)
        self.assertEqual(len(s_), 1)
        self.assertIn('(2.00%)', s_[0][1])
        self.assertIn('Маржа (10x изол.)', s_[0][1])


if __name__ == '__main__':
    unittest.main()
