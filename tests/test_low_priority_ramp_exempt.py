"""ROLLING_VWAP_REV_SHORT_15M и WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H: 1% риска даже на этапе разгона (не 0.5%),
но никогда выше 1% — в том числе с бонусом серии. Флаг: risk_ramp.exempt_low_priority_models."""
import unittest
from unittest import mock

import public_signals as ps
import test_public_extras as tx

NOW, H, DAY = tx.NOW, tx.H, tx.DAY
VWAP, WEAK, PUMP = 'VWAP_RANGE_REV_1H', tx.WEAK, 'PUMP_FADE_SHORT_15M_1H'
RAMP = dict(tx.S, risk_ramp=dict(ps.DEFAULTS['risk_ramp']), only_a_signals=False,
            streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=True))     # force_stage=None -> автоматический разгон


def wins(n):
    return {f'w{i}': {'ts': NOW - 20 * H, 'strategy': tx.SHORT1, 'symbol': 'AAA', 'status': 'closed', 'risk_pct': 2.0,
                      'r': 1.0, 'closed_ms': NOW - (30 - i) * H, 'exit_reason': 'take'} for i in range(n)}


class ExemptTests(tx.Base):
    def prep(self, rows, sent=None, settings=None, regime='DOWNTREND'):
        st = {'notified': {}, 'public_signals': {'sent': sent or {}, 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}
        with mock.patch.object(ps, 'btc_regime', return_value=regime), \
                mock.patch.object(ps, 'grade_signal', return_value={'grade': 'A', 'score': 7.0, 'parts': {}}):
            out = ps.prepare('/tmp', {'trades': rows}, {'trades': []}, st, {}, NOW, None, settings or RAMP)
        return out, st

    def test_default_flag(self):
        self.assertEqual(ps.DEFAULTS['risk_ramp']['exempt_low_priority_models'], ['ROLLING_VWAP_REV_SHORT_15M', WEAK, PUMP, VWAP, 'OVERSOLD_HL_BREAK_LONG_1H', 'CVD_DIVERGENCE_REV_1H', 'VP_SUPPORT_LONG_1H', 'VWAP_RANGE_MR_SENS_LONG_1H'])

    def test_apply_ramp_keeps_two_models_at_1pct_and_halves_others(self):
        e = ps.apply_ramp(RAMP, {'name': 'ramp'})
        self.assertEqual(e['low_priority_models'], {'ROLLING_VWAP_REV_SHORT_15M': 10.0, WEAK: 10.0, PUMP: 10.0, VWAP: 10.0, 'OVERSOLD_HL_BREAK_LONG_1H': 10.0, 'CVD_DIVERGENCE_REV_1H': 10.0, 'VP_SUPPORT_LONG_1H': 10.0, 'VWAP_RANGE_MR_SENS_LONG_1H': 10.0})
        self.assertEqual(e['risk_pct'], 5.0)
        self.assertEqual(e['weighting']['priority_risk_pct'], 5.0)
        # флаг пустой -> прежнее поведение: ×0.5
        off = dict(RAMP, risk_ramp=dict(ps.DEFAULTS['risk_ramp'], exempt_low_priority_models=[]))
        self.assertEqual(ps.apply_ramp(off, {'name': 'ramp'})['low_priority_models'], {'ROLLING_VWAP_REV_SHORT_15M': 5.0, WEAK: 5.0, PUMP: 5.0, VWAP: 5.0, 'OVERSOLD_HL_BREAK_LONG_1H': 5.0, 'CVD_DIVERGENCE_REV_1H': 5.0, 'VP_SUPPORT_LONG_1H': 5.0, 'VWAP_RANGE_MR_SENS_LONG_1H': 5.0})

    def test_sent_signal_of_low_priority_model_has_1pct_in_ramp(self):
        for m, txt, pct in ((VWAP, 'риск с комиссией $1.00 (5.00%)', 5.0), (WEAK, 'риск с комиссией $1.00 (5.00%)', 5.0)):
            r = tx.row(strategy=m, symbol='DOGE', rid='x' + m)
            (notes, rep), st = self.prep([r])
            sig = self.sig(notes)
            self.assertEqual(len(sig), 1, m)
            self.assertIn(txt, sig[0][1], m)
            self.assertAlmostEqual(st['public_signals']['sent']['x' + m]['risk_pct'], pct, places=3)

    def test_streak_bonus_capped_at_1pct_for_them(self):
        for m, txt in ((VWAP, 'риск с комиссией $1.50 (7.50%)'), (WEAK, 'риск с комиссией $1.50 (7.50%)')):
            r = tx.row(strategy=m, symbol='DOGE', rid='s' + m)
            (notes, rep), st = self.prep([r], sent=wins(3))
            sig = self.sig(notes)
            self.assertEqual(len(sig), 1, m)
            self.assertIn(txt, sig[0][1], m)                                               # бонус серии не поднимает выше капа модели
            self.assertNotIn('1.50%', sig[0][1])

    def test_other_models_ramp_unchanged_and_streak_still_boosts_them(self):
        r = tx.row(strategy=tx.SHORT1, symbol='DOGE', rid='o1')                 # без серии: 5% (разгон от 10%)
        (notes, _), st = self.prep([r])
        self.assertIn('риск с комиссией $1.00 (5.00%)', self.sig(notes)[0][1])
        (notes, _), st = self.prep([tx.row(strategy=tx.SHORT1, symbol='SOL', rid='o2')], sent=wins(3))
        self.assertIn('Серия 3✅ → риск 7.5%', self.sig(notes)[0][1])         # 5% × 1.5, ниже капа 10%

    def test_flag_off_restores_halving(self):
        off = dict(RAMP, risk_ramp=dict(ps.DEFAULTS['risk_ramp'], exempt_low_priority_models=[]))
        (notes, _), st = self.prep([tx.row(strategy=VWAP, symbol='DOGE', rid='f1')], settings=off)
        self.assertIn('риск с комиссией $1.00 (5.00%)', self.sig(notes)[0][1])            # разгон: потолок risk_pct 5% (низкий приоритет 10% × 0.5 = 5%)

    def test_daily_protection_can_still_reduce_them(self):
        sent = {f'x{i}': {'ts': NOW - H, 'strategy': tx.SHORT2, 'symbol': f'X{i}', 'status': 'closed', 'r': -1.0,
                          'closed_ms': NOW - H, 'risk_pct': 2.0, 'exit_reason': 'stop'} for i in range(1)}   # −2%
        s2 = dict(RAMP, protection=dict(ps.DEFAULTS['protection'], disabled_until=None))
        (notes, rep), st = self.prep([tx.row(strategy=VWAP, symbol='NEW', rid='p1')], sent=sent, settings=s2)
        self.assertEqual(rep['protection_tier'], 'REDUCE')
        self.assertIn('риск с комиссией $0.50 (2.50%)', self.sig(notes)[0][1])            # разгон 5% × защита 0.5


if __name__ == '__main__':
    unittest.main()


class StoredWeightsTests(tx.Base):
    def test_stale_stored_half_weight_is_lifted_to_1pct_same_day(self):
        day = ps._utc_key(NOW)
        models = {VWAP: {'risk_pct': 0.5, 'paused': False, 'priority': False, 'avg_r': None, 'n': 0},
                  WEAK: {'risk_pct': 0.5, 'paused': False, 'priority': False, 'avg_r': None, 'n': 0},
                  tx.SHORT1: {'risk_pct': 1.0, 'paused': False, 'priority': False, 'avg_r': None, 'n': 0}}
        st = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'skip_log': [], 'seen_skips': {},
                                                 'weights': {'day': day, 'models': models, 'settings_sig': 'old'}}}
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            ps.prepare('/tmp', {'trades': []}, {'trades': []}, st, {}, NOW, None, RAMP)
        w = st['public_signals']['weights']['models']
        self.assertEqual((w[VWAP]['risk_pct'], w[WEAK]['risk_pct']), (5.0, 5.0))

