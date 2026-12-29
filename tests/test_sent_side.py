"""Сторона в записи public_signals.sent должна совпадать с направлением сигнала.

Раньше в запись писалась переменная side из предыдущего цикла по кандидатам — она хранила сторону
последнего обработанного кандидата, поэтому часть сигналов сохранялась с чужой стороной
(например CATI PUMP_FADE_SHORT со side LONG)."""
import unittest

import portfolio
import position_watch
import public_signals as ps
from test_bingx_account import acct, NOW
from test_oversold_hl_live import OS, vrow
from test_pump_fade_live import PUMP, prow
from test_risk_stages import S, grade, prep


def tiny_long(symbol='LLL', later=True):
    """Лонг-кандидат, который отсеется по минимальному стопу, но успеет задать переменную side в цикле фильтров."""
    r = vrow(symbol=symbol, stop_pct=0.5)
    r['registered_at_ms'] = NOW - (30_000 if later else 120_000)
    return r


class SentSideTests(unittest.TestCase):
    def test_short_keeps_short_when_last_candidate_is_long(self):
        short = prow(symbol='CATI')
        short['registered_at_ms'] = NOW - 60_000
        with grade('A'):
            (notes, _), st, _ = prep([short, tiny_long()], acct(equity=100.0), settings=dict(S, only_a_signals=False))
        sent = st['public_signals']['sent']
        self.assertIn(short['id'], sent)
        self.assertEqual(sent[short['id']]['side'], 'SHORT')
        msg = [n for n in notes if n[0] == 'PUBLIC_SIGNAL:' + short['id']]
        self.assertEqual(len(msg), 1)
        self.assertIn('ШОРТ', msg[0][1].upper())

    def test_long_keeps_long_when_last_candidate_is_short(self):
        lng = vrow(symbol='VVV')
        lng['registered_at_ms'] = NOW - 60_000
        bad_short = prow(symbol='SSS', stop=100.5)
        bad_short['registered_at_ms'] = NOW - 30_000
        with grade('A'):
            (_, _), st, _ = prep([lng, bad_short], acct(equity=100.0), settings=dict(S, only_a_signals=False))
        sent = st['public_signals']['sent']
        self.assertIn(lng['id'], sent)
        self.assertEqual(sent[lng['id']]['side'], 'LONG')

    def test_levels_win_over_row_side(self):
        self.assertEqual(ps.side_from_levels(0.04735, 0.05126, 'LONG'), 'SHORT')
        self.assertEqual(ps.side_from_levels(100.0, 97.0, 'SHORT'), 'LONG')
        self.assertEqual(ps.side_from_levels(100.0, 100.0, 'SHORT'), 'SHORT')
        self.assertEqual(ps.side_from_levels(None, 1.0, 'LONG'), 'LONG')
        cati = {'side': 'LONG', 'entry': 0.04735, 'stop': 0.05126333, 'take': 0.04148}
        self.assertEqual(ps.record_side(cati), 'SHORT')


class ReadersUseLevelsTests(unittest.TestCase):
    CATI = {'ts': NOW - 60_000, 'strategy': PUMP, 'symbol': 'CATI', 'side': 'LONG', 'entry': 0.04735,
            'stop': 0.05126333, 'take': 0.04148, 'sig_ms': NOW - 3_600_000}

    def test_portfolio_signal_view(self):
        view = portfolio.signal_view({'c': dict(self.CATI)})
        self.assertEqual(view[0]['side'], 'SHORT')

    def test_position_watch_signal_stop(self):
        pos = {'sym': 'CATI', 'side': 'SHORT', 'entry': 0.04735}
        self.assertAlmostEqual(position_watch.signal_stop(pos, {'c': dict(self.CATI)}, NOW), 0.05126333)
        pos_long = {'sym': 'CATI', 'side': 'LONG', 'entry': 0.04735}
        self.assertIsNone(position_watch.signal_stop(pos_long, {'c': dict(self.CATI)}, NOW))
