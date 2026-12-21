"""Защита дня и понижения этапа по просадке считают только сделки по отправленным сигналам сканера (13.12.2026).
Ручные сделки пользователя защиту не включают."""
import unittest
from unittest import mock

import public_signals as ps
from test_bingx_account import acct, row, NOW, H

DAY = 86_400_000
S = dict(ps.DEFAULTS, daily_report_telegram=False, majors_only=dict(ps.DEFAULTS['majors_only'], auto=False),
         protection=dict(ps.DEFAULTS['protection'], disabled_until=None))
SIG_TS = NOW - 3 * H


def sent_entry(sym='SOL', side='SHORT', ts=SIG_TS, sid=None):
    sid = sid or f'{sym}:1h:OI_PRICE_EXPANSION_PROXY_SHORT_1H:{ts}'
    return sid, {'ts': ts, 'strategy': 'OI_PRICE_EXPANSION_PROXY_SHORT_1H', 'symbol': sym, 'side': side, 'entry': 100.0,
                 'stop': 103.0, 'risk_pct': 1.0, 'grade': 'A', 'status': 'closed', 'r': -1.0, 'closed_ms': ts + H}


def trade(sym='SOL', side='SHORT', entry_t=SIG_TS + 10 * 60_000, pnl=-3.0, closed=True, exit_t=None):
    return {'sym': sym, 'side': side, 'entry_t': entry_t, 'entry': 100.0, 'qty': 1.0, 'notional': 100.0,
            'exit_t': (exit_t if exit_t is not None else NOW - H) if closed else None, 'exit': 103.0 if closed else None,
            'pnl': pnl, 'closed': closed}


def state_with(sent):
    return {'notified': {}, 'public_signals': {'sent': dict(sent), 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}


def prep(rows, account, state=None, settings=None, regime='DOWNTREND'):
    import io, tempfile
    from contextlib import redirect_stdout
    state = state if state is not None else {'notified': {}}
    with mock.patch.object(ps, 'btc_regime', return_value=regime), mock.patch.object(ps, 'ACCOUNT', account), \
            mock.patch.object(ps, 'grade_signal', return_value={'grade': 'A', 'score': 8, 'parts': {}}), \
            redirect_stdout(io.StringIO()):
        out = ps.prepare(tempfile.mkdtemp(), {'trades': rows}, {'trades': []}, state, {}, NOW, None, settings or S)
    return out, state


def signals(notes):
    return [n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]


def prot_notes(notes):
    return [n for n in notes if n[0].startswith(('PUBLIC_PROTECT', 'PUBLIC_HALT'))]


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.sid, self.e = sent_entry()
        self.ps = {'sent': {self.sid: self.e}}

    def m(self, trades):
        return ps.signal_trades(self.ps, {'trades': trades}, S)

    def test_same_symbol_side_and_window(self):
        self.assertEqual(len(self.m([trade()])), 1)

    def test_manual_other_symbol_or_side_ignored(self):
        self.assertEqual(self.m([trade(sym='PEPE')]), [])
        self.assertEqual(self.m([trade(side='LONG')]), [])

    def test_outside_window_ignored(self):
        # 1h: окно = (2 + 1) × 1ч = 3ч после отправки сигнала
        self.assertEqual(len(self.m([trade(entry_t=SIG_TS + 3 * H - 60_000)])), 1)
        self.assertEqual(self.m([trade(entry_t=SIG_TS + 3 * H + 60_000)]), [])
        self.assertEqual(self.m([trade(entry_t=SIG_TS - 6 * 60_000)]), [])          # раньше сигнала более чем на 5 мин
        self.assertEqual(len(self.m([trade(entry_t=SIG_TS - 4 * 60_000)])), 1)

    def test_one_trade_per_signal(self):
        got = self.m([trade(), trade(entry_t=SIG_TS + 30 * 60_000)])
        self.assertEqual(len(got), 1)

    def test_no_history_returns_none(self):
        self.assertIsNone(ps.signal_trades(self.ps, {'trades': None}, S))
        self.assertIsNone(ps.signal_trades(self.ps, None, S))


class ProtectionTests(unittest.TestCase):
    def run_day(self, trades, sent=None, pnl_today=-20.0, **kw):
        sid, e = sent_entry()
        st = state_with(sent if sent is not None else {sid: e})
        a = acct(equity=100.0, pnl_today=pnl_today, closed_trades=3, peak_equity=100.0, trades=trades, **kw)
        (notes, rep), st = prep([row()], a, state=st)
        return notes, rep, st

    def test_manual_loss_does_not_trigger(self):
        notes, rep, st = self.run_day([trade(sym='PEPE', side='LONG', pnl=-20.0)])
        self.assertEqual(len(signals(notes)), 1)
        self.assertEqual(prot_notes(notes), [])
        self.assertFalse(rep['halted'])

    def test_signal_loss_triggers_reduce(self):
        # база = equity − pnl_today = 120; убыток по сигналу −3 → −2.5% ≤ −2% → ×0.5
        notes, rep, st = self.run_day([trade(pnl=-3.0), trade(sym='PEPE', pnl=-17.0)])
        self.assertEqual(len(signals(notes)), 1)
        self.assertIn('Защита: риск ×0.5', signals(notes)[0][1])
        self.assertTrue(any('сигналам сканера' in n[1] for n in prot_notes(notes)))

    def test_signal_loss_triggers_stop(self):
        notes, rep, st = self.run_day([trade(pnl=-6.0)])           # −6/120 = −5% ≤ −4%
        self.assertEqual(signals(notes), [])
        self.assertIn('PROTECTION_STOP', [x['reason'] for x in rep['skips_this_run']])

    def test_open_signal_position_unrealized_not_counted(self):
        notes, rep, st = self.run_day([trade(pnl=-20.0, closed=False)])
        self.assertEqual(len(signals(notes)), 1)
        self.assertEqual(prot_notes(notes), [])

    def test_closed_before_today_not_counted(self):
        day0 = NOW // DAY * DAY
        notes, rep, st = self.run_day([trade(pnl=-20.0, exit_t=day0 - 60_000)])
        self.assertEqual(len(signals(notes)), 1)
        self.assertEqual(prot_notes(notes), [])

    def test_active_protection_lifted_when_signal_pnl_above_threshold(self):
        # защита уже объявлена сегодня; на следующем запуске пересчёт по новому правилу снимает ×0.5
        sid, e = sent_entry()
        st = state_with({sid: e})
        day = ps._utc_key(NOW)
        st['notified']['PUBLIC_PROTECT_REDUCE:' + day] = NOW - H
        a = acct(equity=100.0, pnl_today=-2.5 * 100 / 97.5, closed_trades=3, peak_equity=100.0,
                 trades=[trade(sym='PEPE', pnl=-2.5)])
        (notes, rep), st = prep([row()], a, state=st)
        self.assertEqual(len(signals(notes)), 1)
        self.assertNotIn('×0.5', signals(notes)[0][1])
        self.assertNotIn('Защита', signals(notes)[0][1])

    def test_no_history_falls_back_to_scanner_results(self):
        # истории сделок нет: используется собственный учёт сканера по отправленным сигналам
        sid, e = sent_entry()
        e = dict(e, closed_ms=NOW - H, r=-3.0, risk_pct=1.0)        # −3% по сигналам
        st = state_with({sid: e})
        a = acct(equity=100.0, pnl_today=0.0, closed_trades=3, peak_equity=100.0)
        (notes, rep), st = prep([row()], a, state=st)
        self.assertIn('Защита: риск ×0.5', signals(notes)[0][1])
        # ручной убыток счёта при этом не важен
        st = state_with({})
        a = acct(equity=100.0, pnl_today=-20.0, closed_trades=3, peak_equity=100.0)
        (notes, rep), st = prep([row()], a, state=st)
        self.assertEqual(len(signals(notes)), 1)

    def test_active_pause_lifted_when_signal_pnl_above_threshold(self):
        # пауза (STOP) уже объявлена сегодня из-за ручных сделок; следующий запуск пересчитывает по сигналам и снимает её
        sid, e = sent_entry()
        st = state_with({sid: e})
        day = ps._utc_key(NOW)
        st['notified']['PUBLIC_PROTECT_STOP:' + day] = NOW - H
        st['notified']['PUBLIC_PROTECT_REDUCE:' + day] = NOW - H
        a = acct(equity=100.0, pnl_today=-6.2 * 100 / 93.8, closed_trades=3, peak_equity=100.0,
                 trades=[trade(sym='PEPE', side='LONG', pnl=-6.2)])
        (notes, rep), st = prep([row()], a, state=st)
        self.assertEqual(len(signals(notes)), 1)
        self.assertFalse(rep['halted'])
        self.assertNotIn('PROTECTION_STOP', [x['reason'] for x in rep['skips_this_run']])
        self.assertEqual(prot_notes(notes), [])

    def test_manual_loss_does_not_halt_or_stop(self):
        notes, rep, st = self.run_day([trade(sym='PEPE', side='LONG', pnl=-20.0)], pnl_today=-20.0)
        self.assertEqual(len(signals(notes)), 1)
        self.assertFalse(rep['halted'])
        self.assertNotIn('PROTECTION_STOP', [x['reason'] for x in rep['skips_this_run']])

    def test_signal_loss_triggers_daily_halt(self):
        notes, rep, st = self.run_day([trade(pnl=-8.0)])           # −8/120 ≈ −6.7% ≤ −6% (или ≤ −3% стоп при понижении этапа)
        self.assertEqual(signals(notes), [])
        self.assertTrue(rep['halted'] or rep['protection_tier'] == 'STOP' or
                        'PROTECTION_STOP' in [x['reason'] for x in rep['skips_this_run']])

    def test_disabled_flag_restores_account_pnl(self):
        s = dict(S, protection=dict(S['protection'], signal_only=dict(ps.DEFAULTS['protection']['signal_only'], enabled=False)))
        sid, e = sent_entry()
        a = acct(equity=100.0, pnl_today=-2.5 * 100 / 97.5, closed_trades=3, peak_equity=100.0, trades=[])
        (notes, rep), st = prep([row()], a, state=state_with({sid: e}), settings=s)
        self.assertIn('Защита: риск ×0.5', signals(notes)[0][1])


class StageTests(unittest.TestCase):
    def test_stage2_needs_profit_on_signal_trades(self):
        sid, e = sent_entry()
        base = dict(equity=80.0, closed_trades=12, peak_equity=80.0, net_pnl_since=50.0)
        # прибыль только ручная → этап 1
        (notes, rep), st = prep([row()], acct(trades=[trade(sym='PEPE', pnl=50.0)], **base), state=state_with({sid: e}))
        self.assertNotIn('Этап риска 2', signals(notes)[0][1])
        # прибыль по сделке сигнала → этап 2
        (notes, rep), st = prep([row()], acct(trades=[trade(pnl=5.0)], **base), state=state_with({sid: e}))
        self.assertIn('Этап риска 2', signals(notes)[0][1])

    def test_drawdown_only_from_signal_trades(self):
        sid, e = sent_entry()
        # счёт в просадке 20% от пика из-за ручных сделок → этап не понижается
        (notes, rep), st = prep([row()], acct(equity=80.0, closed_trades=3, peak_equity=100.0, trades=[trade(sym='PEPE', pnl=-20.0)]),
                                state=state_with({sid: e}))
        self.assertNotIn('понижен до 1%', signals(notes)[0][1])
        # просадка ≥15% по сделкам сигналов (база = deposit_usd), закрытым вчера → понижение этапа, без дневной защиты
        dep = float(ps.DEFAULTS['deposit_usd'])
        (notes, rep), st = prep([row()], acct(equity=80.0, closed_trades=3, peak_equity=80.0,
                                              trades=[trade(pnl=-0.2 * dep, exit_t=NOW // DAY * DAY - 2 * H)]),
                                state=state_with({sid: e}))
        self.assertIn('понижен до 10%', signals(notes)[0][1])


if __name__ == '__main__':
    unittest.main()
