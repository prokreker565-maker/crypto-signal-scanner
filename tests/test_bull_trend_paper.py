"""BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H возвращена в paper (27.12.2026, решение владельца после 0/8, −8.44R за неделю).
В Telegram не отправляется, но остаётся в бумажном учёте."""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import public_signals as ps

ROOT = Path(__file__).resolve().parents[1]
BULL = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'
H = 3_600_000
NOW = 1_800_000_000_000 // ps.DAY_MS * ps.DAY_MS + 10 * H


class BullTrendBackToPaperTests(unittest.TestCase):
    def test_bull_trend_is_paper_only_in_settings_and_defaults(self):
        with open(os.path.join(ROOT, 'settings.json'), encoding='utf-8') as f:
            sfile = json.load(f)
        for cfg in (sfile, ps.DEFAULTS, ps.load_settings(str(ROOT))):
            self.assertIn(BULL, cfg['paper_only_models'])
            self.assertNotIn(BULL, cfg['active_models'])
        self.assertIn(BULL, ps.active_models(str(ROOT)))          # сканер по-прежнему регистрирует её в бумажном журнале
        self.assertNotIn(BULL, ps.live_models(str(ROOT)))

    def test_bull_trend_signal_tracked_on_paper_and_never_sent(self):
        s = dict(ps.load_settings(str(ROOT)), daily_report_telegram=False,
                 majors_only=dict(ps.DEFAULTS['majors_only'], auto=False))
        sig = NOW - 2 * H
        r = {'id': f'LNG:1h:{BULL}:{sig}', 'symbol': 'LNG', 'frame': '1h', 'strategy': BULL, 'side': 'LONG',
             'signal_open_ms': sig, 'reference_close': 100.0, 'stop': 97.0, 'take': 106.0, 'status': 'pending',
             'earliest_entry_ms': NOW + H, 'registered_at_ms': NOW - 600_000}
        st = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'paper': {}, 'skip_log': [], 'seen_skips': {}}}
        with mock.patch.object(ps, 'btc_regime', return_value='UPTREND'), \
                mock.patch.object(ps, 'btc_shock', return_value=None), \
                mock.patch.object(ps, 'grade_signal', return_value={'grade': 'A', 'score': 7.5, 'parts': {}}):
            notes, rep = ps.prepare('/tmp', {'trades': [r]}, {'trades': []}, st, {}, NOW, None, s)
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')], [])
        self.assertEqual(st['public_signals']['sent'], {})
        rec = st['public_signals']['paper'][r['id']]
        self.assertEqual((rec['strategy'], rec['side'], rec['paper_only']), (BULL, 'LONG', True))

    def test_hash_hedge_and_bingx_growth_untouched(self):
        s = ps.load_settings(str(ROOT))
        self.assertEqual(len(s['hash_hedge']['allowed_models']), 7)
        self.assertNotIn(BULL, s['hash_hedge']['allowed_models'])
        self.assertEqual((s['bingx_growth']['enabled'], s['bingx_growth']['risk_pct'], s['bingx_growth']['max_concurrent']),
                         (True, 5.0, 2))


if __name__ == '__main__':
    unittest.main()
