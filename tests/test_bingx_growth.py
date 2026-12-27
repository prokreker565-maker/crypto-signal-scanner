import copy
import json
import unittest
from pathlib import Path
from unittest import mock

import public_signals as ps
from tests.test_public_signals import NOW, S, row

TOP = {'basis': 'top_pf', 'paused': False, 'paper': False, 'n': 20, 'pf': 2.9, 'avg_r': 0.4}
WEAK = {'basis': 'avg_r_positive', 'paused': False, 'paper': False, 'n': 20, 'pf': 1.2, 'avg_r': 0.1}
ROOT = Path(__file__).resolve().parents[1]


def settings():
    return ps.load_settings(ROOT)


class BingxGrowthUnitTests(unittest.TestCase):
    def setUp(self):
        self.s = settings()
        self.rs = dict(self.s, deposit_usd=62.0, risk_pct=1.5, max_leverage=10, _symbol='DOGE')
        self.row = row()

    def test_settings_enabled_and_hash_hedge_untouched(self):
        g = self.s['bingx_growth']
        self.assertTrue(g['enabled'])
        self.assertEqual(g['risk_pct'], 5.0)
        self.assertEqual(g['max_concurrent'], 2)
        self.assertTrue(g['top_models_only'])
        hh = self.s['hash_hedge']
        self.assertEqual(hh['account_usd'], 10000.0)
        self.assertEqual(hh['risk_pct'], 1.0)
        self.assertEqual(len(hh['allowed_models']), 8)
        self.assertEqual(len(hh['allowed_symbols']), 135)
        self.assertIn('bingx_growth', ps.NESTED)

    def test_top_model_sized_at_5pct_of_balance(self):
        plan = ps.bingx_growth_plan(self.row, TOP, self.s, self.rs, {'positions': []})
        self.assertEqual(plan['status'], 'ok')
        z = plan['sizing']
        self.assertAlmostEqual(z['risk_usd'], 62.0 * 0.05, places=6)
        self.assertAlmostEqual(z['real_risk_pct'], 5.0, places=2)   # округление количества до 4 значащих цифр
        base = ps.size_position(100.0, 103.0, 'SHORT', self.rs)
        self.assertGreater(z['margin'], base['margin'] * 2)
        head, det = ps.bingx_growth_lines(plan)
        self.assertIn('<b>Ставить: $', head)
        self.assertIn('BingX разгон 5%', head)
        self.assertIn('открыто на BingX 0 из 2', det[0])

    def test_non_top_model_not_for_growth(self):
        plan = ps.bingx_growth_plan(self.row, WEAK, self.s, self.rs, {'positions': []})
        self.assertEqual(plan['status'], 'not_top')
        head, det = ps.bingx_growth_lines(plan)
        self.assertIsNone(head)                      # обычная строка «Ставить» остаётся
        self.assertIn('не в топе', det[0])

    def test_paused_top_is_not_top(self):
        plan = ps.bingx_growth_plan(self.row, dict(TOP, paused=True), self.s, self.rs, None)
        self.assertEqual(plan['status'], 'not_top')

    def test_two_open_positions_block_bingx_entry_only(self):
        acct = {'positions': [{'sym': 'ONDO'}, {'sym': 'BTC'}]}
        plan = ps.bingx_growth_plan(self.row, TOP, self.s, self.rs, acct)
        self.assertEqual(plan['status'], 'limit')
        head, det = ps.bingx_growth_lines(plan)
        self.assertIn('BingX: не входить', head)
        self.assertIn('лимит 2', det[0])

    def test_one_open_plus_reserved_reaches_limit(self):
        plan = ps.bingx_growth_plan(self.row, TOP, self.s, self.rs, {'positions': [{'sym': 'ONDO'}]}, reserved=1)
        self.assertEqual(plan['status'], 'limit')
        plan = ps.bingx_growth_plan(self.row, TOP, self.s, self.rs, {'positions': [{'sym': 'ONDO'}]}, reserved=0)
        self.assertEqual(plan['status'], 'ok')

    def test_unknown_positions_warns_but_sizes(self):
        plan = ps.bingx_growth_plan(self.row, TOP, self.s, self.rs, None)
        self.assertEqual(plan['status'], 'ok')
        self.assertIsNone(plan['open'])
        self.assertIn('не видны', ps.bingx_growth_lines(plan)[1][0])

    def test_open_symbols_fallback(self):
        self.assertEqual(ps.bingx_open_count({'open_symbols': {'A', 'B'}}), 2)
        self.assertIsNone(ps.bingx_open_count({'open_symbols': None}))

    def test_protection_factor_scales_growth_risk(self):
        plan = ps.bingx_growth_plan(self.row, TOP, self.s, self.rs, {'positions': []}, protect_factor=0.5)
        self.assertEqual(plan['risk_pct'], 2.5)

    def test_disabled_returns_none(self):
        s = dict(self.s, bingx_growth=dict(self.s['bingx_growth'], enabled=False))
        self.assertIsNone(ps.bingx_growth_plan(self.row, TOP, s, self.rs, None))

    def test_hash_hedge_block_identical_with_growth_lines(self):
        hh_row = dict(self.row, strategy='OI_PRICE_EXPANSION_REAL_OI_SHORT_1H', symbol='AAVE')
        sizing = ps.size_position(100.0, 103.0, 'SHORT', self.rs)
        before = ps.hash_hedge_line(hh_row, self.s, model_state=TOP)
        self.assertIsNotNone(before)
        self.assertIn('Сумма (USDT)', before)
        self.assertIn('Тейк — Лимит, стоп — Рынок', before)
        for o, acct, reserved in ((TOP, {'positions': []}, 0), (WEAK, {'positions': []}, 0),
                                  (TOP, {'positions': [1, 2]}, 0)):
            plan = ps.bingx_growth_plan(hh_row, o, self.s, self.rs, acct, reserved=reserved)
            txt = ps.format_message(hh_row, sizing, 'DOWNTREND', self.rs, model_state=o, bingx=plan)
            self.assertIn(before, txt)


class BingxGrowthPrepareTests(unittest.TestCase):
    def run_prepare(self, rows, state, acct=None):
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'), \
                mock.patch.object(ps, 'ACCOUNT', acct):
            return ps.prepare('/tmp', {'trades': rows}, {'trades': []}, state, {}, NOW, None, copy.deepcopy(S))

    @staticmethod
    def top_state():
        sent = {}
        for i in range(12):
            sent[f'h{i}'] = {'ts': NOW - 3 * ps.DAY_MS, 'strategy': 'OI_PRICE_EXPANSION_PROXY_SHORT_1H',
                             'symbol': f'H{i}', 'status': 'closed', 'r': 1.0 if i % 3 else -0.5,
                             'closed_ms': NOW - 2 * ps.DAY_MS, 'risk_pct': 1.5, 'grade': 'A'}
        return {'notified': {}, 'public_signals': {'sent': sent, 'virtual': {}, 'paper': {}, 'skip_log': [],
                                                   'seen_skips': {}}},

    def signals(self, notes):
        return [v for k, v in notes if k.startswith('PUBLIC_SIGNAL')]

    def test_prepare_top_signal_uses_growth_and_counts_run(self):
        st = self.top_state()[0]
        rows = [row(symbol='AAA', rid='a'), row(symbol='BBB', rid='b'), row(symbol='CCC', rid='c')]
        notes, _ = self.run_prepare(rows, st, acct={'ok': True, 'positions': [], 'open_symbols': set()})
        sig = self.signals(notes)
        self.assertEqual(len(sig), 3)
        self.assertIn('BingX разгон 5%', sig[0])
        self.assertIn('BingX разгон 5%', sig[1])
        self.assertIn('BingX: не входить', sig[2])      # третий топ-сигнал в запуске — лимит 2

    def test_prepare_two_real_positions_flags_limit(self):
        st = self.top_state()[0]
        acct = {'ok': True, 'positions': [{'sym': 'ONDO'}, {'sym': 'XRP'}], 'open_symbols': {'ONDO', 'XRP'}}
        notes, _ = self.run_prepare([row(symbol='AAA', rid='a')], st, acct=acct)
        sig = self.signals(notes)
        self.assertEqual(len(sig), 1)
        self.assertIn('BingX: не входить', sig[0])


if __name__ == '__main__':
    unittest.main()
