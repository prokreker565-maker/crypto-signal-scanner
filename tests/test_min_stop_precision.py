import unittest

from test_bingx_account import acct
from test_risk_stages import prep, grade
from test_oversold_hl_live import vrow, sigs


class MinStopPrecisionTests(unittest.TestCase):
    def run_signal(self, side, px, distance):
        row = vrow(side=side, stop_pct=distance)
        direction = 1 if side == 'SHORT' else -1
        row['reference_close'] = px
        row['stop'] = px * (1 + direction * distance / 100)
        row['take'] = px * (1 - direction * distance / 100 * 2)
        with grade('A'):
            (notes, rep), st, _ = prep([row], acct(equity=100.0, closed_trades=3), regime='UPTREND')
        return sigs(notes), rep.get('skips_this_run', [])

    def test_exact_minimum_is_not_rejected(self):
        for side, direction in [('SHORT', 1), ('LONG', -1)]:
            for px in [1.6528, 29.2] + [i / 100 for i in range(1, 16)]:
                with self.subTest(side=side, px=px):
                    notes, skips = self.run_signal(side, px, 2.0)
                    self.assertFalse(any('BELOW_2PCT' in x['reason'] for x in skips), skips)

    def test_long_boundary_sends(self):
        prices = [i / 100 for i in range(1, 200) if abs(i / 100 * (1 - .02) - i / 100) / (i / 100) * 100 < 2]
        notes, skips = self.run_signal('LONG', prices[0], 2.0)
        self.assertEqual(len(notes), 1, skips)

    def test_actually_smaller_stop_is_rejected(self):
        for side in ['LONG', 'SHORT']:
            for distance in [1.0, 1.99, 1.9999]:
                with self.subTest(side=side, distance=distance):
                    notes, skips = self.run_signal(side, 29.2, distance)
                    self.assertEqual(notes, [])
                    self.assertTrue(any('BELOW_2PCT' in x['reason'] for x in skips), skips)
