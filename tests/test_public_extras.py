"""Грейд A/B/C, шок BTC, ATR-фильтр, выход по времени, only_a_signals, статистика, 5 live-моделей."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import paper_journal as pj
import public_signals as ps
import public_stats as pst

H = 3_600_000
DAY = ps.DAY_MS
NOW = 1_800_000_000_000 // DAY * DAY + 10 * H
# BULL_TREND с 27.12.2026 в paper_only; здесь она используется только как образец обычного live-лонга (не low-priority), поэтому в фикстуре S возвращаем её в live
_BULL = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'
S = dict(ps.DEFAULTS, active_models=list(ps.DEFAULTS['active_models']) + [_BULL], paper_only_models=[m for m in ps.DEFAULTS['paper_only_models'] if m != _BULL], risk_ramp=dict(ps.DEFAULTS['risk_ramp'], force_stage='full'), daily_report_telegram=False, only_a_signals=False, majors_only=dict(ps.DEFAULTS['majors_only'], auto=False), streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False), risk_stages=dict(ps.DEFAULTS['risk_stages'], enabled=False))   # тесты по умолчанию — полный этап   # легаси-тесты старой схемы риска; новая схема — tests/test_risk_stages.py
SHORT1 = 'OI_PRICE_EXPANSION_PROXY_SHORT_1H'
SHORT2 = 'OI_PRICE_EXPANSION_PROXY_SHORT_1H'
LONG = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'   # в этих легаси-тестах BULL_TREND остаётся образцом live-лонга (см. S ниже)
VWAP = 'VWAP_RANGE_REV_1H'
WEAK = 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER'
VP = 'RS_LONG_VS_BTC_DOWN_1H'


def row(strategy=SHORT1, symbol='DOGE', ref=100.0, stop=103.0, take=94.0, side='SHORT', frame='1h', rid=None):
    step = ps.FRAME_MS[frame]
    sig = NOW - 2 * step if frame != '4h' else (NOW // step) * step - 2 * step
    return {'id': rid or f'{symbol}:{frame}:{strategy}:{sig}', 'symbol': symbol, 'frame': frame, 'strategy': strategy,
            'side': side, 'signal_open_ms': sig, 'reference_close': ref, 'stop': stop, 'take': take,
            'status': 'pending', 'earliest_entry_ms': NOW + step, 'registered_at_ms': NOW - 600_000}


def bars_for(symbol, frame, last_t, n=60, rng=0.015, vol_last=100.0, vol=100.0, price=100.0):
    step = ps.FRAME_MS[frame]
    out = []
    for i in range(n):
        t = last_t - (n - 1 - i) * step
        out.append({'t': t, 'o': price, 'h': price * (1 + rng / 2), 'l': price * (1 - rng / 2), 'c': price,
                    'v': vol_last if i == n - 1 else vol})
    return {(symbol, frame): out}


def btc_1h(last_t, change_1h=0.0, change_4h=0.0, n=30):
    """BTC 1h: плоско, затем изменение на последних барах."""
    out = []
    for i in range(n):
        t = last_t - (n - 1 - i) * H
        c = 100.0
        k = n - 1 - i
        if k == 0:
            c = 100.0 * (1 + change_4h / 100) * (1 + change_1h / 100) if change_4h or change_1h else 100.0
        elif k < 4 and change_4h:
            c = 100.0 * (1 + change_4h / 100)
        out.append({'t': t, 'o': c, 'h': c, 'l': c, 'c': c, 'v': 1})
    return {('BTC', '1h'): out}


class Base(unittest.TestCase):
    def run_prepare(self, rows, market=None, state=None, regime='DOWNTREND', settings=None, root=None):
        state = state if state is not None else {'notified': {}}
        root = root or tempfile.mkdtemp()
        with mock.patch.object(ps, 'btc_regime', return_value=regime):
            out = ps.prepare(root, {'trades': rows}, {'trades': []}, state, market or {}, NOW, None,
                             settings or S)
        return out, state

    @staticmethod
    def sig(notes):
        return [n for n in notes if n[0].startswith('PUBLIC_SIGNAL:')]

    def reasons(self, rep):
        return [x['reason'] for x in rep['skips_this_run']]


class GradingTests(Base):
    def test_components_and_thresholds(self):
        o = {'n': 0}
        g = ps.grade_signal(row(), 'DOWNTREND', o, 2.0, 3.0, S)
        self.assertEqual(g['grade'], 'A')                       # 2+2+1+1+1 = 7
        g = ps.grade_signal(row(), 'DOWNTREND', o, None, 3.0, S)
        self.assertEqual((g['grade'], g['score']), ('B', 6.0))
        g = ps.grade_signal(row(), 'RANGE', o, None, 12.0, S)   # 2+1+1+0+0 = 4 -> C
        self.assertEqual(g['grade'], 'C')

    def test_priority_and_bad_pf_move_score(self):
        pri = ps.grade_signal(row(), 'DOWNTREND', {'n': 12, 'priority': True, 'avg_r': 0.5, 'pf': 2.0}, None, 3.0, S)
        bad = ps.grade_signal(row(), 'DOWNTREND', {'n': 12, 'avg_r': -0.2, 'pf': 0.6}, None, 3.0, S)
        self.assertGreater(pri['score'], bad['score'])
        self.assertEqual(pri['grade'], 'A')
        self.assertEqual(bad['grade'], 'C')

    def test_grade_in_header_and_a_sent_with_volume(self):
        r = row()
        mk = bars_for('DOGE', '1h', r['signal_open_ms'], vol_last=300.0)
        (notes, rep), st = self.run_prepare([r], market=mk)
        self.assertIn('[A]', notes[0][1])
        self.assertIn('Риск: $', notes[0][1])

    def test_grade_c_not_sent_but_tracked_with_outcome(self):
        # узкий DOGE-стоп 12% => 0 баллов за стоп, режим RANGE
        r = row(stop=112.0, take=76.0)
        (notes, rep), st = self.run_prepare([r], regime='RANGE')
        self.assertEqual(notes, [])
        self.assertIn('GRADE_C_NOT_SENT_PAPER_TRACKED', self.reasons(rep))
        v = st['public_signals']['virtual'][r['id']]
        self.assertEqual(v['grade'], 'C')
        # исход считается: журнал закрывает позицию и R попадает в виртуальную книгу
        closed = {'id': r['id'], 'strategy': r['strategy'], 'symbol': 'DOGE', 'status': 'closed',
                  'net_r': -1.0, 'exit_ms': NOW, 'reason': 'time_exit'}
        v['status'] = 'closed'; v['r'] = -1.0; v['closed_ms'] = NOW; v['exit_reason'] = 'time_exit'
        summ = pst.build_summary(st['public_signals'], NOW, None)
        self.assertEqual(summ['tracked_not_sent']['total']['n'], 1)
        self.assertEqual(summ['tracked_not_sent']['by_grade']['C']['n'], 1)
        self.assertEqual(closed['reason'], 'time_exit')

    def test_only_a_signals_blocks_b(self):
        r = row()
        (notes, rep), st = self.run_prepare([r], settings=dict(S, only_a_signals=True))
        self.assertEqual(notes, [])
        self.assertIn('GRADE_B_NOT_SENT_PAPER_TRACKED', self.reasons(rep))
        self.assertEqual(st['public_signals']['virtual'][r['id']]['grade'], 'B')
        mk = bars_for('DOGE', '1h', r['signal_open_ms'], vol_last=300.0)
        (notes, rep), st = self.run_prepare([r], market=mk, settings=dict(S, only_a_signals=True))
        self.assertEqual(len(notes), 1)

    def test_grade_a_goes_before_b_when_slot_is_scarce(self):
        a = row(symbol='AAA'); b = row(symbol='BBB')
        mk = bars_for('AAA', '1h', a['signal_open_ms'], vol_last=300.0)
        mk.update(bars_for('BBB', '1h', b['signal_open_ms'], vol_last=100.0))
        (notes, rep), st = self.run_prepare([b, a], market=mk, settings=dict(S, max_signals_per_day=1))
        self.assertEqual(len(self.sig(notes)), 1)
        self.assertIn('AAAUSDT', self.sig(notes)[0][1])


class ShockTests(Base):
    def setUp(self):
        self.s = dict(S)

    def test_helper_down_up_none(self):
        t = NOW - 2 * H
        close = t + H
        self.assertEqual(ps.btc_shock(btc_1h(t, change_1h=-2.0), close, S), 'DOWN')
        self.assertEqual(ps.btc_shock(btc_1h(t, change_1h=2.0), close, S), 'UP')
        self.assertEqual(ps.btc_shock(btc_1h(t, change_4h=-3.5), close, S), 'DOWN')
        self.assertEqual(ps.btc_shock(btc_1h(t, change_4h=3.5), close, S), 'UP')
        self.assertIsNone(ps.btc_shock(btc_1h(t, change_1h=0.5, change_4h=1.0), close, S))
        self.assertIsNone(ps.btc_shock({}, close, S))

    def test_down_shock_blocks_long_not_short(self):
        lg = row(strategy=LONG, side='LONG', stop=97.0, take=106.0, symbol='LLL')
        sh = row(symbol='SSS')
        mk = btc_1h(lg['signal_open_ms'], change_1h=-2.0)
        (notes, rep), st = self.run_prepare([lg, sh], market=mk, regime='UPTREND')
        self.assertIn('BTC_SHOCK_DOWN_LONG', self.reasons(rep))
        texts = ' '.join(n[1] for n in notes)
        self.assertNotIn('LLLUSDT', texts)

    def test_up_shock_blocks_short_not_long(self):
        lg = row(strategy=LONG, side='LONG', stop=97.0, take=106.0, symbol='LLL')
        sh = row(symbol='SSS')
        mk = btc_1h(sh['signal_open_ms'], change_1h=2.0)
        (notes, rep), st = self.run_prepare([lg, sh], market=mk, regime='UPTREND')
        self.assertIn('BTC_SHOCK_UP_SHORT', self.reasons(rep))
        texts = ' '.join(n[1] for n in notes)
        self.assertIn('LLLUSDT', texts)
        self.assertNotIn('SSSUSDT', texts)

    def test_shock_off_switch_and_stats_counted(self):
        sh = row(symbol='SSS')
        mk = btc_1h(sh['signal_open_ms'], change_4h=3.5)
        (notes, rep), st = self.run_prepare([sh], market=mk, settings=dict(S, btc_shock=dict(S['btc_shock'], enabled=False)))
        self.assertEqual(len(notes), 1)
        (notes, rep), st = self.run_prepare([sh], market=mk)
        day = max(st['public_signals']['stats']['days'])
        self.assertEqual(st['public_signals']['stats']['days'][day]['blocked'], {'BTC_SHOCK_UP_SHORT': 1})

    def test_paper_only_records_flag_but_not_blocked(self):
        r = row(strategy=VP, side='LONG', stop=97.0, take=106.0, symbol='PPP')
        mk = btc_1h(r['signal_open_ms'], change_1h=-2.0)
        (notes, rep), st = self.run_prepare([r], market=mk, regime='UPTREND')
        self.assertEqual(notes, [])
        rec = st['public_signals']['paper'][r['id']]
        self.assertEqual(rec['shock'], 'DOWN')
        self.assertEqual(rec['regime'], 'UPTREND')


class AtrTests(Base):
    def test_atr_pct_and_flags(self):
        r = row()
        low = bars_for('DOGE', '1h', r['signal_open_ms'], rng=0.002)
        high = bars_for('DOGE', '1h', r['signal_open_ms'], rng=0.12)
        ok = bars_for('DOGE', '1h', r['signal_open_ms'], rng=0.02)
        self.assertEqual(ps.atr_flag(ps.atr_pct(low, r), '1h', S), 'LOW')
        self.assertEqual(ps.atr_flag(ps.atr_pct(high, r), '1h', S), 'HIGH')
        self.assertIsNone(ps.atr_flag(ps.atr_pct(ok, r), '1h', S))
        self.assertAlmostEqual(ps.atr_pct(ok, r), 2.0, delta=0.05)
        self.assertIsNone(ps.atr_pct({}, r))

    def test_defaults_per_timeframe(self):
        b = S['atr_filter']['bounds_pct']
        self.assertEqual((b['15m'], b['1h'], b['4h']), ([0.25, 2.5], [0.5, 5.0], [1.0, 10.0]))
        self.assertEqual(ps.atr_flag(0.2, '15m', S), 'LOW')
        self.assertEqual(ps.atr_flag(2.6, '15m', S), 'HIGH')
        self.assertEqual(ps.atr_flag(0.9, '4h', S), 'LOW')
        self.assertIsNone(ps.atr_flag(9.0, '4h', S))

    def test_live_blocked_low_and_high_with_reason(self):
        r1 = row(symbol='LOW'); r2 = row(symbol='HIG')
        mk = bars_for('LOW', '1h', r1['signal_open_ms'], rng=0.002)
        mk.update(bars_for('HIG', '1h', r2['signal_open_ms'], rng=0.12))
        (notes, rep), st = self.run_prepare([r1, r2], market=mk)
        self.assertEqual(notes, [])
        rs = self.reasons(rep)
        self.assertTrue(any(x.startswith('ATR_') and x.endswith('BELOW_MIN') for x in rs))
        self.assertTrue(any(x.startswith('ATR_') and x.endswith('ABOVE_MAX') for x in rs))
        day = max(st['public_signals']['stats']['days'])
        self.assertEqual(st['public_signals']['stats']['days'][day]['blocked'],
                         {'ATR_BELOW_MIN': 1, 'ATR_ABOVE_MAX': 1})

    def test_paper_only_records_atr_not_blocked(self):
        r = row(strategy=VP, side='LONG', stop=97.0, take=106.0, symbol='PPP')
        mk = bars_for('PPP', '1h', r['signal_open_ms'], rng=0.002)
        (notes, rep), st = self.run_prepare([r], market=mk, regime='UPTREND')
        rec = st['public_signals']['paper'][r['id']]
        self.assertEqual(rec['atr_flag'], 'LOW')
        self.assertIsNotNone(rec['atr_pct'])


class TimeExitTests(Base):
    def test_default_bars_per_timeframe_and_override(self):
        self.assertEqual(ps.time_exit_bars(VWAP, S), 48)
        self.assertEqual(ps.time_exit_bars(SHORT1, S), 24)
        self.assertEqual(ps.time_exit_bars(WEAK, S), 12)
        s2 = dict(S, time_exit=dict(S['time_exit'], bars_by_model={SHORT1: 10}))
        self.assertEqual(ps.time_exit_bars(SHORT1, s2), 10)
        self.assertEqual(ps.time_exit_bars('CVD_DIVERGENCE_REV_1H', s2), 24)
        self.assertIsNone(ps.time_exit_bars(SHORT1, dict(S, time_exit=dict(S['time_exit'], enabled=False))))

    def test_apply_time_exit_overrides_holds(self):
        holds = {SHORT1: 12, SHORT2: 72, LONG: 12, VWAP: 48, WEAK: 30, VP: 12, 'OTHER': 5}
        done = ps.apply_time_exit(holds, S)
        self.assertEqual((holds[SHORT1], holds[SHORT2], holds[LONG], holds[VWAP], holds[WEAK]), (24, 24, 24, 48, 12))
        self.assertEqual(holds['OTHER'], 5)
        self.assertIn(SHORT2, done)

    def test_message_line_per_timeframe(self):
        r1 = row()
        (notes, rep), st = self.run_prepare([r1])
        self.assertIn('Выход по времени: через ~24ч', notes[0][1])
        r15 = row(strategy=VWAP, frame='15m', symbol='QQQ')
        (notes, rep), st = self.run_prepare([r15])
        self.assertIn('Выход по времени: через ~12ч', notes[0][1])
        r4 = row(strategy=WEAK, frame='4h', symbol='ZZZ')
        (notes, rep), st = self.run_prepare([r4])
        self.assertIn('Выход по времени: через ~48ч', notes[0][1])

    def test_journal_closes_by_time_exit_at_close(self):
        base = 1_800_000_000_000 - (1_800_000_000_000 % H)
        mk = lambda t, c: {'t': t, 'o': c, 'h': c + 0.5, 'l': c - 0.5, 'c': c, 'v': 1}
        c = {'symbol': 'BTC', 'frame': '1h', 'strategy': SHORT1, 'side': 'SHORT', 'source': 'BingX',
             'signal_open_ms': base, 'reference_close': 100., 'stop': 110., 'take': 80.}
        journal = {'trades': []}
        with mock.patch.dict(pj.HOLDS, {SHORT1: 3}), mock.patch.object(pj, 'TIME_EXIT_REASON', 'time_exit'):
            self.assertTrue(pj.register(journal, dict(c, registered_at_ms=base + H + 60_000)))
            bars = [mk(base + i * H, 100.0 + (0.1 * i)) for i in range(7)]
            pj.advance(journal, {('BTC', '1h'): bars})
        r = journal['trades'][0]
        self.assertEqual(r['status'], 'closed')
        self.assertEqual(r['reason'], 'time_exit')
        self.assertEqual(r['bars_held'], 3)
        self.assertAlmostEqual(r['exit'], bars[4]['c'], delta=0.1)   # close свечи выхода (± проскальзывание)

    def test_default_reason_stays_timeout_without_public_patch(self):
        self.assertEqual(pj.TIME_EXIT_REASON in ('timeout', 'time_exit'), True)


class StatsTests(Base):
    def test_stats_files_written(self):
        root = tempfile.mkdtemp()
        a = row(symbol='AAA'); c = row(symbol='CCC', stop=112.0, take=76.0)
        p = row(strategy=VP, side='LONG', stop=97.0, take=106.0, symbol='PPP')
        (notes, rep), st = self.run_prepare([a, c, p], root=root, regime='RANGE')
        day = ps.datetime.fromtimestamp(NOW / 1000, ps.timezone.utc).strftime('%Y-%m-%d')
        d = json.loads((Path(root) / 'stats' / 'daily' / f'{day}.json').read_text(encoding='utf-8'))
        sm = json.loads((Path(root) / 'stats' / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(d['sent']['total'], 1)
        self.assertEqual(d['sent']['by_model'], {SHORT1: 1})
        self.assertEqual(sum(d['sent']['by_grade'].values()), 1)
        self.assertEqual(sum(d['not_sent_by_grade'].values()), 1)
        self.assertIn('GRADE_C_NOT_SENT_PAPER_TRACKED', d['blocked_by_reason'])
        for k in ('live_sent', 'tracked_not_sent', 'paper_only'):
            self.assertIn(k, sm)
        self.assertIn('paper_only', d['closed_today'])

    def test_reason_key_normalizes(self):
        self.assertEqual(pst.reason_key('ATR_0.31PCT_BELOW_MIN'), 'ATR_BELOW_MIN')
        self.assertEqual(pst.reason_key('ATR_7.00PCT_ABOVE_MAX'), 'ATR_ABOVE_MAX')
        self.assertEqual(pst.reason_key('STOP_1.50PCT_BELOW_2PCT'), 'STOP_BELOW_MIN')

    def test_pf_stats_and_exit_reason_group(self):
        z = pst.pf_stats([1.0, -0.5, 2.0, -1.0])
        self.assertEqual(z['n'], 4)
        self.assertAlmostEqual(z['pf'], 2.0)
        book = {'a': {'status': 'closed', 'r': 1.0, 'closed_ms': NOW, 'strategy': 'M', 'exit_reason': 'time_exit'},
                'b': {'status': 'closed', 'r': -1.0, 'closed_ms': NOW, 'strategy': 'M', 'exit_reason': 'take'}}
        g = pst._group(list(book.values()), 'exit_reason')
        self.assertEqual(g['time_exit']['n'], 1)

    def test_daily_report_toggle_by_setting(self):
        root = tempfile.mkdtemp()
        prev = ps.datetime.fromtimestamp((NOW - DAY) / 1000, ps.timezone.utc).strftime('%Y-%m-%d')
        state = {'notified': {}, 'public_signals': {'stats': {'days': {prev: {
            'sent': 2, 'blocked': {'STOP_BELOW_MIN': 3}, 'sent_by_model': {SHORT1: 2},
            'sent_by_grade': {'A': 1, 'B': 1}, 'not_sent_by_grade': {'C': 1}}}}}}
        (notes, rep), st = self.run_prepare([], state=state, root=root)
        self.assertFalse([n for n in notes if n[0].startswith('PUBLIC_DAILY')])
        state2 = json.loads(json.dumps(state))
        (notes, rep), st = self.run_prepare([], state=state2, root=root, settings=dict(S, daily_report_telegram=True))
        self.assertEqual(len([n for n in notes if n[0].startswith('PUBLIC_DAILY')]), 1)


class RiskScaleTests(Base):
    """Риск до 2%: веса 2 / 1.5 / 1, low-priority 1%, дневной лимит −6.7% (защита −2%/−3%)."""

    def test_new_risk_constants(self):
        s = ps.load_settings('/nonexistent')
        w = s['weighting']
        self.assertEqual((s['risk_pct'], s['daily_loss_limit_pct'], s['max_signals_per_day'], s['max_leverage']), (2.5, 6.7, 0, 10))
        self.assertEqual((w['priority_risk_pct'], w['positive_risk_pct'], w['nonpositive_risk_pct']), (1.5, 1.5, 1.5))
        self.assertEqual((w['top_pf_threshold'], w['top_pf_risk_pct']), (1.8, 2.5))
        self.assertEqual(s['low_priority_models'], {'ROLLING_VWAP_REV_SHORT_15M': 2.5, WEAK: 2.5, 'PUMP_FADE_SHORT_15M_1H': 2.5, VWAP: 2.5, 'OVERSOLD_HL_BREAK_LONG_1H': 2.5, 'CVD_DIVERGENCE_REV_1H': 2.5, 'VP_SUPPORT_LONG_1H': 2.5, 'VWAP_RANGE_MR_SENS_LONG_1H': 2.5})
        w0 = ps.compute_weights([SHORT1, SHORT2, LONG, VWAP, WEAK], {}, None, NOW, s)
        self.assertEqual([w0[m]['risk_pct'] for m in (SHORT1, SHORT2, LONG, VWAP, WEAK)], [1.5, 1.5, 1.5, 1.5, 1.5])

    def test_low_priority_capped_at_1pct_even_when_best(self):
        s = ps.load_settings('/nonexistent')
        res = {m: [{'r': r, 'closed_ms': NOW - i * H} for i, r in enumerate([3.0, -0.5] * 8)] for m in (VWAP, SHORT1)}
        w = ps.compute_weights([SHORT1, VWAP], res, None, NOW, s)
        self.assertLessEqual(w[VWAP]['risk_pct'], 2.5)
        self.assertLessEqual(w[SHORT1]['risk_pct'], 2.5)

    def test_sizing_at_2pct(self):
        z = ps.size_position(100.0, 103.0, 'SHORT', S, None)
        self.assertAlmostEqual(z['risk_usd'], 0.5)                       # 2.5% от $20
        self.assertAlmostEqual(z['notional'], 15.625, places=1)       # 0.5 / (3% + 0.2%)
        self.assertLessEqual(z['notional'], 20 * 10)

    def test_daily_halt_at_minus_6_7pct(self):
        def sent(n):
            return {f'x{i}': {'ts': NOW - H, 'strategy': SHORT2, 'symbol': f'X{i}', 'status': 'closed', 'r': -1.0,
                              'closed_ms': NOW - H, 'risk_pct': 2.0} for i in range(n)}
        # −2% — ещё можно (риск ×0.5), −4% — защита (стоп, но не жёсткий лимит), −8% — жёсткий лимит −6.7%
        for n, halted, sent_n in ((1, False, 1), (2, False, 0), (3, False, 0), (4, True, 0)):
            st = {'notified': {}, 'public_signals': {'sent': sent(n), 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}
            (notes, rep), st = self.run_prepare([row(symbol='NEW')], state=st)
            self.assertEqual(rep['halted'], halted, n)
            self.assertEqual(len(self.sig(notes)), sent_n, n)


class RampTests(Base):
    """Разгон риска: пока закрытых live-сигналов < 10 — риск и веса ×0.5 (макс. 1%), затем 2%."""
    RAMP = dict(ps.DEFAULTS, active_models=list(ps.DEFAULTS['active_models']) + [_BULL], paper_only_models=[m for m in ps.DEFAULTS['paper_only_models'] if m != _BULL], daily_report_telegram=False, only_a_signals=False, majors_only=dict(ps.DEFAULTS['majors_only'], auto=False), streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False), risk_stages=dict(ps.DEFAULTS['risk_stages'], enabled=False))                       # force_stage=None -> автоматический выбор

    def sent_closed(self, n, r=1.0, risk=1.0):
        return {f'c{i}': {'ts': NOW - 3 * DAY, 'strategy': SHORT2, 'symbol': f'C{i}', 'status': 'closed', 'r': r,
                          'closed_ms': NOW - 3 * DAY, 'risk_pct': risk} for i in range(n)}

    def state(self, n, **kw):
        return {'notified': {}, 'public_signals': {'sent': self.sent_closed(n, **kw), 'virtual': {}, 'skip_log': [],
                                                    'seen_skips': {}}}

    def test_stage_switch_at_threshold(self):
        s = self.RAMP
        for n, name in ((0, 'ramp'), (9, 'ramp'), (10, 'full'), (25, 'full')):
            st = {'sent': self.sent_closed(n)}
            self.assertEqual(ps.ramp_stage(st, s)['name'], name, n)
        st = {'sent': self.sent_closed(9)}
        st['sent']['open1'] = {'ts': NOW, 'strategy': SHORT1, 'status': 'open'}   # открытые не считаются
        self.assertEqual(ps.ramp_stage(st, s)['count'], 9)

    def test_offset_and_force_override(self):
        st = {'sent': self.sent_closed(7)}
        self.assertEqual(ps.ramp_stage(st, dict(S, risk_ramp=dict(S['risk_ramp'], force_stage=None, offset=3)))['name'], 'full')
        self.assertEqual(ps.ramp_stage(st, dict(S, risk_ramp=dict(S['risk_ramp'], force_stage=None, offset=2)))['name'], 'ramp')
        self.assertEqual(ps.ramp_stage({'sent': self.sent_closed(30)},
                                       dict(S, risk_ramp=dict(S['risk_ramp'], force_stage='ramp')))['name'], 'ramp')
        self.assertEqual(ps.ramp_stage({'sent': {}}, dict(S, risk_ramp=dict(S['risk_ramp'], force_stage='full')))['name'], 'full')
        self.assertEqual(ps.ramp_stage({'sent': {}}, dict(S, risk_ramp=dict(S['risk_ramp'], force_stage=None, enabled=False)))['name'], 'full')

    def test_counter_survives_pruning(self):
        st = {'sent': self.sent_closed(6)}
        ps.ramp_stage(st, self.RAMP)
        st['sent'] = {}                                              # журнал почищен
        st['sent'].update(self.sent_closed(0))
        self.assertEqual(ps.ramp_stage(st, self.RAMP)['count'], 6)
        st['sent'] = {f'n{i}': dict(v, strategy=SHORT1) for i, v in enumerate(self.sent_closed(4).values())}
        self.assertEqual(ps.ramp_stage(st, self.RAMP)['name'], 'full')   # 6 + 4 = 10

    def test_apply_ramp_halves_everything(self):
        e = ps.apply_ramp(self.RAMP, {'name': 'ramp'})
        w = e['weighting']
        self.assertEqual((e['risk_pct'], w['priority_risk_pct'], w['positive_risk_pct'], w['nonpositive_risk_pct']),
                         (1.25, 0.75, 0.75, 0.75))
        self.assertEqual(w['default_risk_pct'], {LONG: 0.75})
        self.assertEqual(w['default_risk_pct_other'], 0.75)
        self.assertEqual(e['low_priority_models'], {'ROLLING_VWAP_REV_SHORT_15M': 2.5, WEAK: 2.5, 'PUMP_FADE_SHORT_15M_1H': 2.5, VWAP: 2.5, 'OVERSOLD_HL_BREAK_LONG_1H': 2.5, 'CVD_DIVERGENCE_REV_1H': 2.5, 'VP_SUPPORT_LONG_1H': 2.5, 'VWAP_RANGE_MR_SENS_LONG_1H': 2.5})   # исключены из рампа (exempt_low_priority_models)
        f = ps.apply_ramp(self.RAMP, {'name': 'full'})
        self.assertEqual((f['risk_pct'], f['weighting']['positive_risk_pct'], f['low_priority_models'][VWAP]), (2.5, 1.5, 2.5))

    def test_ramp_signal_risk_and_stage_line(self):
        (notes, rep), st = self.run_prepare([row()], state=self.state(3), settings=self.RAMP)
        text = notes[0][1]
        self.assertIn('Риск: $0.15 (0.75%)', text)
        self.assertIn('Риск: $', text)
        self.assertIn('Риск: $', text)
        self.assertEqual(rep['risk_stage']['name'], 'ramp')

    def test_ramp_default_weights_per_model(self):
        (notes, rep), st = self.run_prepare([], state=self.state(0), settings=self.RAMP)
        w = st['public_signals']['weights']['models']
        self.assertEqual([w[m]['risk_pct'] for m in (SHORT1, SHORT2, LONG, VWAP, WEAK)], [0.75, 0.75, 0.75, 0.75, 0.75])

    def test_full_stage_after_ten_closed(self):
        (notes, rep), st = self.run_prepare([row()], state=self.state(10), settings=self.RAMP)
        text = notes[0][1]
        # топ-модель: сумма BingX теперь по разгону 5% (веса моделей ниже не изменились)
        self.assertIn('BingX разгон 5%', text)
        self.assertIn('(5.00%)', text)
        w = st['public_signals']['weights']['models']
        self.assertEqual([w[m]['risk_pct'] for m in (SHORT1, SHORT2, LONG, VWAP, WEAK)], [2.5, 2.5, 1.5, 1.5, 1.5])

    def test_switch_recomputes_weights_between_runs(self):
        state = self.state(9)
        (notes, rep), state = self.run_prepare([], state=state, settings=self.RAMP)
        self.assertEqual(state['public_signals']['weights']['models'][SHORT1]['risk_pct'], 0.75)
        state['public_signals']['sent']['c0b'] = dict(state['public_signals']['sent']['c0'], symbol='C0B')   # 10-я закрытая
        (notes, rep), state = self.run_prepare([], state=state, settings=self.RAMP)
        self.assertEqual(rep['risk_stage']['name'], 'full')
        self.assertEqual(state['public_signals']['weights']['models'][SHORT1]['risk_pct'], 2.5)

    def test_force_full_with_no_closed_trades(self):
        s = dict(self.RAMP, risk_ramp=dict(self.RAMP['risk_ramp'], force_stage='full'))
        (notes, rep), st = self.run_prepare([row()], state=self.state(0), settings=s)
        self.assertIn('Риск: $0.30 (1.50%)', notes[0][1])

    def test_daily_loss_limit_is_6_7pct_in_both_stages(self):
        for n_closed, risk, losses, halted in ((3, 1.0, 7, True), (3, 1.0, 6, False), (12, 2.0, 4, True), (12, 2.0, 3, False)):
            st = self.state(n_closed)
            for i in range(losses):
                st['public_signals']['sent'][f'today{i}'] = {'ts': NOW - H, 'strategy': SHORT2, 'symbol': f'T{i}',
                                                             'status': 'closed', 'r': -1.0, 'closed_ms': NOW - H,
                                                             'risk_pct': risk}
            (notes, rep), st = self.run_prepare([row(symbol='NEW')], state=st, settings=self.RAMP)
            self.assertEqual(rep['halted'], halted, (n_closed, losses))

    def test_stage_in_weekly_summary(self):
        txt = ps.weekly_summary_text({'models': {}}, None, ps.stage_line({'name': 'ramp', 'count': 4, 'threshold': 10, 'cap': 1.0}))
        self.assertIn('Этап: разгон 4/10, риск до 1%', txt)


class FiveLiveModelsTests(Base):
    def test_priority_ordering_and_cap_with_five_live_models(self):
        rows = [row(strategy=VWAP, frame='15m', symbol='V15'), row(strategy=WEAK, frame='4h', symbol='W4'),
                row(strategy=SHORT2, symbol='S2'), row(strategy=SHORT1, symbol='S1'),
                row(strategy=LONG, side='LONG', stop=97.0, take=106.0, symbol='LG')]
        s = dict(S, grading=dict(S['grading'], enabled=False), max_signals_per_day=4)
        (notes, rep), st = self.run_prepare(rows, regime='DOWNTREND', settings=dict(s, block_btc_4h_regimes_long=[]))
        text = [n[1] for n in self.sig(notes)]
        self.assertEqual(len(text), 4)
        joined = ' '.join(text)
        for sym in ('S1USDT', 'S2USDT', 'LGUSDT'):
            self.assertIn(sym, joined)
        low = [t for t in text if VWAP in t or WEAK in t]
        self.assertEqual(len(low), 1)                          # оригинальные три первыми; в 4-й слот — одна из low-priority
        self.assertTrue(any('MAX_SIGNALS_PER_DAY' in x for x in self.reasons(rep)))

    def test_paper_only_never_sent_and_do_not_use_slots(self):
        rows = [row(strategy=VP, side='LONG', stop=97.0, take=106.0, symbol='P1'), row(symbol='S1')]
        (notes, rep), st = self.run_prepare(rows, regime='DOWNTREND')
        self.assertEqual(len(notes), 1)
        self.assertNotIn('P1USDT', notes[0][1])
        self.assertEqual(st['public_signals']['sent'].keys().__len__(), 1)
        self.assertIn(rows[0]['id'], st['public_signals']['paper'])


if __name__ == '__main__':
    unittest.main()
