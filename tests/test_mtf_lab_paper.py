"""MTF_LAB_WEEKLY_FLIP_SHORT_1H переведена в paper (30.12.2026, решение владельца).
В Telegram не отправляется, но остаётся в бумажном учёте."""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import public_signals as ps

ROOT = Path(__file__).resolve().parents[1]
MTF = 'MTF_LAB_WEEKLY_FLIP_SHORT_1H'
H = 3_600_000
NOW = 1_800_000_000_000 // ps.DAY_MS * ps.DAY_MS + 10 * H


class MtfLabToPaperTests(unittest.TestCase):
    def test_mtf_lab_is_paper_only_in_settings_and_defaults(self):
        with open(os.path.join(ROOT, 'settings.json'), encoding='utf-8') as f:
            sfile = json.load(f)
        for cfg in (sfile, ps.DEFAULTS, ps.load_settings(str(ROOT))):
            self.assertIn(MTF, cfg['paper_only_models'])
            self.assertNotIn(MTF, cfg['active_models'])
        self.assertIn(MTF, ps.active_models(str(ROOT)))          # сканер по-прежнему регистрирует её в бумажном журнале
        self.assertNotIn(MTF, ps.live_models(str(ROOT)))

    def test_mtf_lab_signal_tracked_on_paper_and_never_sent(self):
        s = dict(ps.load_settings(str(ROOT)), daily_report_telegram=False,
                 majors_only=dict(ps.DEFAULTS['majors_only'], auto=False))
        sig = NOW - 2 * H
        r = {'id': f'LNG:1h:{MTF}:{sig}', 'symbol': 'LNG', 'frame': '1h', 'strategy': MTF, 'side': 'SHORT',
             'signal_open_ms': sig, 'reference_close': 100.0, 'stop': 103.0, 'take': 94.0, 'status': 'pending',
             'earliest_entry_ms': NOW + H, 'registered_at_ms': NOW - 600_000}
        st = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'paper': {}, 'skip_log': [], 'seen_skips': {}}}
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'), \
                mock.patch.object(ps, 'btc_shock', return_value=None), \
                mock.patch.object(ps, 'grade_signal', return_value={'grade': 'A', 'score': 7.5, 'parts': {}}):
            notes, rep = ps.prepare('/tmp', {'trades': [r]}, {'trades': []}, st, {}, NOW, None, s)
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')], [])
        self.assertEqual(st['public_signals']['sent'], {})
        rec = st['public_signals']['paper'][r['id']]
        self.assertEqual((rec['strategy'], rec['side'], rec['paper_only']), (MTF, 'SHORT', True))

    def test_removed_from_hash_hedge_whitelist(self):
        with open(ROOT / 'settings.json', encoding='utf-8') as f:
            sfile = json.load(f)
        for cfg in (sfile, ps.DEFAULTS, ps.load_settings(str(ROOT))):
            allowed = cfg['hash_hedge']['allowed_models']
            self.assertEqual(len(allowed), 7)
            self.assertNotIn(MTF, allowed)
            row = {'side': 'SHORT', 'symbol': 'SOL', 'frame': '1h', 'strategy': MTF,
                   'reference_close': 100.0, 'stop': 103.0, 'take': 95.5}
            self.assertFalse(ps.hash_hedge_model_ok(row, ps.load_settings(str(ROOT)), top_tier=True,
                                                     model_state={'paused': False, 'basis': 'top_pf'}))

    def test_adaptive_weights_cannot_resume_live(self):
        base = ps.load_settings(str(ROOT))
        for prev_paused in (True, False):
            for weighting in (True, False):
                with self.subTest(prev_paused=prev_paused, weighting=weighting):
                    s = dict(base, daily_report_telegram=False,
                             majors_only=dict(ps.DEFAULTS['majors_only'], auto=False),
                             weighting=dict(base['weighting'], enabled=weighting))
                    virtual = {
                        f'old_{i}': {'ts': NOW - (i + 2) * H, 'strategy': MTF, 'symbol': f'S{i}',
                                     'side': 'SHORT', 'status': 'closed', 'r': 1.5,
                                     'closed_ms': NOW - (i + 1) * H}
                        for i in range(20)
                    }
                    weights = {'day': 'old', 'settings_sig': 'old', 'models': {
                        MTF: {'paused': prev_paused, 'priority': False, 'risk_pct': 2.5,
                              'basis': 'top_pf', 'paper': False, 'status': 'пауза' if prev_paused else 'активна',
                              'n': 20, 'pf': 5.0, 'avg_r': 1.5}}}
                    st = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': virtual, 'paper': {},
                          'skip_log': [], 'seen_skips': {}, 'weights': weights}}
                    for day in range(3):
                        now = NOW + day * ps.DAY_MS
                        sig = now - 2 * H
                        r = {'id': f'LNG:1h:{MTF}:{sig}', 'symbol': 'LNG', 'frame': '1h', 'strategy': MTF,
                             'side': 'SHORT', 'signal_open_ms': sig, 'reference_close': 100.0,
                             'stop': 103.0, 'take': 94.0, 'status': 'pending',
                             'earliest_entry_ms': now + H, 'registered_at_ms': now - 600_000}
                        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'),                                 mock.patch.object(ps, 'btc_shock', return_value=None),                                 mock.patch.object(ps, 'grade_signal', return_value={'grade': 'A', 'score': 7.5, 'parts': {}}):
                            notes, _ = ps.prepare('/tmp', {'trades': [r]}, {'trades': []}, st, {}, now, None, s)
                        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')], [])
                        self.assertEqual(st['public_signals']['sent'], {})
                        self.assertTrue(st['public_signals']['paper'][r['id']]['paper_only'])
                        if weighting:
                            w = st['public_signals']['weights']['models'][MTF]
                            self.assertTrue(w['paper'])
                            self.assertEqual(w['risk_pct'], 0.0)


if __name__ == '__main__':
    unittest.main()
