"""Новая схема риска live-сигналов: этап 1 (2% / A 3%), этап 2 (4% / A 5% после 10 сделок с чистым плюсом),
просадка от пика, потолки, низкий приоритет и B-TRANSITION ≤1%, масштабированная дневная защита."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import public_signals as ps
from test_bingx_account import acct, row, NOW

RS = ps.DEFAULTS['risk_stages']
S = dict(ps.DEFAULTS, daily_report_telegram=False, only_a_signals=False,
         majors_only=dict(ps.DEFAULTS['majors_only'], auto=False), streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False),
         protection=dict(ps.DEFAULTS['protection'], disabled_until=None))          # защита включена (в проде временно отключена до 12.12)
VWAP_LP = 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER'


def prep(rows, account, settings=None, state=None, regime='DOWNTREND'):
    state = state if state is not None else {'notified': {}}
    root = tempfile.mkdtemp()
    with mock.patch.object(ps, 'btc_regime', return_value=regime), mock.patch.object(ps, 'ACCOUNT', account), \
            redirect_stdout(io.StringIO()):
        out = ps.prepare(root, {'trades': rows}, {'trades': []}, state, {}, NOW, None, settings or S)
    return out, state, root


def grade(g):
    return mock.patch.object(ps, 'grade_signal', return_value={'grade': g, 'score': 8 if g == 'A' else 6, 'parts': {}})


def text(notes):
    return notes[0][1]


class ChoiceTests(unittest.TestCase):
    def c(self, count, pnl, eq=100.0, peak=100.0, cfg=RS):
        return ps.risk_stage_choice(cfg, count, pnl, eq, peak)

    def test_stage1_default(self):
        r = self.c(3, 5.0)
        self.assertEqual((r['stage'], r['base'], r['a'], r['cap']), (1, 10.0, 10.0, 10.0))

    def test_stage2_needs_10_trades_and_positive_net(self):
        r = self.c(10, 1.0)
        self.assertEqual((r['stage'], r['base'], r['a'], r['cap']), (2, 10.0, 10.0, 10.0))
        self.assertEqual(self.c(9, 1.0)['stage'], 1)
        self.assertEqual(self.c(12, 0.0)['stage'], 1)            # чистый результат ≤ 0
        self.assertEqual(self.c(12, -3.0)['stage'], 1)
        self.assertEqual(self.c(12, None)['stage'], 1)           # результат недоступен

    def test_drawdown_steps_down(self):
        r = self.c(12, 1.0, eq=80.0, peak=100.0)                 # этап 2, просадка 20%
        self.assertEqual((r['stage'], r['base'], r['a'], r['stepped_down']), (1, 10.0, 10.0, True))
        r = self.c(12, 1.0, eq=86.0, peak=100.0)                 # 14% — без понижения
        self.assertEqual((r['stage'], r['base']), (2, 10.0))
        r = self.c(2, None, eq=80.0, peak=100.0)                 # этап 1 → 1%
        self.assertEqual((r['fallback'], r['base'], r['a']), (True, 10.0, 10.0))

    def test_unknown_peak_does_not_step_down(self):
        self.assertFalse(self.c(2, None, eq=80.0, peak=None)['fallback'])


class SignalRiskTests(unittest.TestCase):
    def test_stage1_base_and_grade_a_with_80_equity(self):
        a = acct(equity=80.0, closed_trades=3, peak_equity=80.0)
        with grade('B'):
            (notes, rep), st, root = prep([row()], a)
        t = text(notes)
        self.assertIn('Баланс $80.00 → риск с комиссией $8.00 (10.00%)', t)
        self.assertIn('маржа 15×', t)
        self.assertIn('Плечо 15×', t)
        self.assertIn('Этап риска 1: 10% на сделку, грейд A 10% (потолок 10%)', t)
        with grade('A'):
            (notes, rep), st, root = prep([row()], a)
        t = text(notes)
        self.assertIn('риск с комиссией $8.00 (10.00%)', t)
        self.assertIn('Плечо 15×', t)

    def test_stage2_after_10_trades_with_net_profit(self):
        # с 13.12.2026 плюс по ВСЕМУ счёту (включая ручные сделки) этап 2 не включает: нужен плюс по сделкам сигналов
        with grade('B'):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=10, peak_equity=80.0, net_pnl_since=1.0))
        self.assertIn('(10.00%)', text(notes))
        self.assertNotIn('Этап риска 2', text(notes))

    def test_stage2_not_entered_when_net_not_positive_or_unknown(self):
        for net in (-1.0, 0.0, None):
            with grade('A'):
                (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=15, peak_equity=80.0, net_pnl_since=net))
            self.assertIn('(10.00%)', text(notes))
            self.assertIn('этап 2 не включён', text(notes))

    def test_drawdown_from_stage1_falls_back_to_1pct(self):
        # просадка счёта из-за ручных сделок больше не понижает этап (13.12.2026)
        with grade('A'):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=3, peak_equity=100.0))
        self.assertIn('(10.00%)', text(notes))
        self.assertNotIn('понижен до 1%', text(notes))

    def test_low_priority_and_b_transition_stay_1pct(self):
        r = row(strategy=VWAP_LP)
        r['frame'] = '15m'
        with grade('A'):
            (notes, rep), st, root = prep([r], acct(equity=80.0, closed_trades=12, peak_equity=80.0, net_pnl_since=5.0))
        self.assertIn('вес 10% риска', text(notes))
        with grade('B'):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=12, peak_equity=80.0, net_pnl_since=5.0),
                                          settings=dict(S, only_a_signals=True), regime='TRANSITION')
        self.assertIn('(10.00%)', text(notes))
        self.assertIn('TRANSITION', text(notes))

    def test_streak_bonus_respects_stage_caps(self):
        s = dict(S, streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=True))
        with grade('B'), mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=3, peak_equity=80.0), settings=s)
            self.assertIn('(10.00%)', text(notes))               # 10% × 1.5 → потолок этапа 1 = 10%
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=12, peak_equity=80.0, net_pnl_since=1.0), settings=s)
            self.assertIn('(10.00%)', text(notes))               # этап 1 (нет плюса по сигналам): 10% × 1.5 → потолок 10%
        with grade('A'), mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st, root = prep([row()], acct(equity=80.0, closed_trades=3, peak_equity=80.0), settings=s)
            self.assertIn('(10.00%)', text(notes))

    def test_no_account_numbers_in_public_files(self):
        with grade('B'):
            (notes, rep), st, root = prep([row()], acct(equity=137.5, closed_trades=12, peak_equity=150.0, net_pnl_since=4.25))
        with open(root + '/public_signals_latest.json', encoding='utf-8') as f:
            latest = f.read()
        for bad in ('137.5', '4.25', 'rs_info', '"rs"', 'Этап риска'):
            self.assertNotIn(bad, latest)
        self.assertNotIn('net_pnl', json.dumps(st, default=str))


class ProtectionScaleTests(unittest.TestCase):
    def day(self, pnl_today, account_extra=None, settings=None):
        a = acct(**dict({'equity': 100.0, 'closed_trades': 3, 'peak_equity': 100.0, 'pnl_today': pnl_today}, **(account_extra or {})))
        with grade('B'):
            (notes, rep), st, root = prep([row()], a, settings=settings)
        sig = [n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]
        return sig

    def test_stage1_levels(self):
        # дневной результат счёта теперь включает ручные сделки и на защиту не влияет (13.12.2026): сигналы идут с полным риском
        for pnl in (-1.0, -2.2, -3.4, -4.5, -6.5):
            sig = self.day(pnl)
            self.assertEqual(len(sig), 1, pnl)
            self.assertIn('(10.00%)', sig[0][1], pnl)

    def test_stage2_levels(self):
        ex = {'closed_trades': 12, 'net_pnl_since': 1.0}
        for pnl in (-3.0, -4.3, -9.0):
            self.assertEqual(len(self.day(pnl, ex)), 1, pnl)

    def test_override_still_disables_protection(self):
        s = dict(S, protection=dict(S['protection'], disabled_until='2099-01-01T00:00:00Z'))
        self.assertEqual(len(self.day(-9.0, settings=s)), 1)


class SettingsTests(unittest.TestCase):
    def test_defaults_and_flags(self):
        s = ps.load_settings()
        self.assertTrue(s['risk_stages']['enabled'])
        self.assertFalse(s['equity_tiers']['enabled'])
        self.assertFalse(s['early_full_risk']['enabled'])
        self.assertEqual(s['protection']['disabled_until'], '2026-12-12T00:00:00Z')
        self.assertEqual(s['low_priority_models'][VWAP_LP], 10.0)
        self.assertEqual(s['b_short_transition']['risk_cap_pct'], 10.0)
        self.assertEqual(s['leverage']['max_by_grade'], {'A': 15, 'B': 15, 'C': 15})


if __name__ == '__main__':
    unittest.main()
