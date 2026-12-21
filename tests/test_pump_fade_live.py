"""PUMP_FADE_SHORT_15M_1H переведена в live как модель низкого приоритета (12.12.2026): риск ≤ 1% даже на этапах 1/2,
плечо ≤ 5×, все обычные фильтры live; алерт «Кандидат на повышение» для неё больше не срабатывает."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import promotion_alert as pa
import public_signals as ps
from test_bingx_account import acct, NOW

PUMP = 'PUMP_FADE_SHORT_15M_1H'
S = dict(ps.DEFAULTS, daily_report_telegram=False, majors_only=dict(ps.DEFAULTS['majors_only'], auto=False),
         protection=dict(ps.DEFAULTS['protection'], disabled_until=None))


def prow(frame='15m', symbol='XYZ', stop=104.0, rid=None):
    step = 900_000 if frame == '15m' else 3_600_000
    sig = NOW - step - 5 * 60_000 if frame == '15m' else NOW - 2 * 3_600_000
    sig = sig // step * step
    return {'id': rid or f'{symbol}:{frame}:{PUMP}:{sig}', 'symbol': symbol, 'frame': frame, 'strategy': PUMP, 'side': 'SHORT',
            'signal_open_ms': sig, 'reference_close': 100.0, 'stop': stop, 'take': 100.0 - 2 * (stop - 100.0), 'status': 'pending',
            'earliest_entry_ms': NOW + step, 'registered_at_ms': NOW - 60_000}


def prep(rows, account=None, settings=None, regime='DOWNTREND', state=None):
    state = state if state is not None else {'notified': {}}
    with mock.patch.object(ps, 'btc_regime', return_value=regime), mock.patch.object(ps, 'ACCOUNT', account), \
            redirect_stdout(io.StringIO()):
        out = ps.prepare(tempfile.mkdtemp(), {'trades': rows}, {'trades': []}, state, {}, NOW, None, settings or S)
    return out, state


def grade(g):
    return mock.patch.object(ps, 'grade_signal', return_value={'grade': g, 'score': 8 if g == 'A' else 6, 'parts': {}})


def sigs(notes):
    return [n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]


class LiveListTests(unittest.TestCase):
    def test_lists(self):
        s = ps.load_settings()
        self.assertIn(PUMP, s['active_models'])
        self.assertNotIn(PUMP, s['paper_only_models'])
        self.assertEqual(s['low_priority_models'][PUMP], 2.0)
        self.assertEqual(s['low_priority_max_leverage'], 10)
        self.assertIn(PUMP, s['risk_ramp']['exempt_low_priority_models'])
        self.assertEqual(s['low_priority_models']['WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER'], 2.0)
        self.assertEqual(s['low_priority_models']['WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER'], 2.0)
        self.assertIn('RS_LONG_VS_BTC_DOWN_1H', s['paper_only_models'])          # остальные paper-модели не тронуты


class RiskLeverageTests(unittest.TestCase):
    def test_stage1_risk_capped_1pct_and_leverage_5(self):
        for g in ('A', 'B'):
            with grade(g):
                (notes, rep), st = prep([prow()], acct(equity=100.0, closed_trades=3, peak_equity=100.0), settings=dict(S, only_a_signals=False))
            s_ = sigs(notes)
            self.assertEqual(len(s_), 1, g)
            self.assertIn('(2.00%)', s_[0][1])
            self.assertIn('Маржа (10x изол.)', s_[0][1])   # стоп 4%: 10× не проходит запас до ликвидации
            self.assertLessEqual(st['public_signals']['sent'][prow()['id']]['risk_pct'], 2.0 + 1e-3)

    def test_stage2_still_1pct(self):
        with grade('A'):
            (notes, rep), st = prep([prow('1h')], acct(equity=100.0, closed_trades=12, peak_equity=100.0, net_pnl_since=5.0))
        s_ = sigs(notes)
        self.assertEqual(len(s_), 1)
        self.assertIn('(2.00%)', s_[0][1])                       # с 18.12.2026 низкий приоритет тоже 10%
        self.assertIn('Маржа (10x изол.)', s_[0][1])

    def test_streak_bonus_does_not_raise_above_1pct(self):
        s = dict(S, streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=True))
        with grade('A'), mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st = prep([prow()], acct(equity=100.0, closed_trades=12, peak_equity=100.0, net_pnl_since=5.0), settings=s)
        self.assertIn('(2.00%)', sigs(notes)[0][1])

    def test_live_filters_apply(self):
        with grade('A'):
            (notes, rep), st = prep([prow()], acct(equity=100.0, closed_trades=3), regime='UNKNOWN')
        self.assertEqual(sigs(notes), [])                                          # шорт при BTC 4H UNKNOWN блокируется
        self.assertTrue(any('BTC_4H_UNKNOWN_SHORT' in x['reason'] for x in rep.get('skips_this_run', [])))
        with grade('A'):
            (notes, rep), st = prep([prow(stop=101.0)], acct(equity=100.0, closed_trades=3))
        self.assertEqual(sigs(notes), [])                                          # стоп 1% < минимальных 2%
        with grade('C'):
            (notes, rep), st = prep([prow()], acct(equity=100.0, closed_trades=3), settings=dict(S, only_a_signals=True))
        self.assertEqual(sigs(notes), [])                                          # грейд C не отправляется

    def test_low_priority_daily_slot_limit(self):
        rows = [prow(symbol=s, rid=f'r{i}') for i, s in enumerate(('AAA', 'BBB', 'CCC'))]
        with grade('A'):
            (notes, rep), st = prep(rows, acct(equity=100.0, closed_trades=3))
        self.assertEqual(len(sigs(notes)), 3)   # max_signals_per_day=0: дневной лимит и резерв low-priority слотов отключены


class PromotionAlertTests(unittest.TestCase):
    def test_alert_does_not_fire_for_promoted_model(self):
        paper = {str(i): {'strategy': PUMP, 'status': 'closed', 'r': 1.5 if i % 2 else -0.8, 'closed_ms': NOW - i * 86_400_000}
                 for i in range(60)}
        book = {'paper': paper, 'promotion_alerted': {PUMP: {'active': False, 'alerts': 1}}}
        notes = pa.evaluate(book, dict(ps.DEFAULTS), NOW)
        self.assertEqual([n for n in notes if PUMP in n[0]], [])
        st = pa.model_stats(book, set(ps.DEFAULTS['paper_only_models']), ps.DEFAULTS['active_models'])
        self.assertNotIn(PUMP, st)


if __name__ == '__main__':
    unittest.main()
