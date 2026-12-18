"""t43 пирамидинг, t44 partial TP + БУ, режимы выхода, серия побед."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exit_sim as ex
import public_signals as ps
from test_public_extras import Base, S, NOW, H, DAY, SHORT1, LONG, row, bars_for

H1 = 3_600_000
T0 = NOW // H1 * H1 - 20 * H1


def b(i, o, h, l, c):
    return {'t': T0 + i * H1, 'o': o, 'h': h, 'l': l, 'c': c, 'v': 100.0}


def trade(bars, side='LONG', entry=100.0, stop=98.0, take=104.0, net_r=0.0, reason='timeout'):
    return {'id': 'x', 'symbol': 'XRP', 'frame': '1h', 'side': side, 'status': 'closed', 'entry': entry, 'stop': stop, 'take': take,
            'entry_ms': bars[0]['t'], 'exit_ms': bars[-1]['t'] + H1, 'net_r': net_r, 'reason': reason}


class PartialBeTests(unittest.TestCase):
    def test_trigger_then_be_stop(self):
        bars = [b(0, 100, 101, 99.5, 100.5), b(1, 100.5, 102.2, 100.4, 102.0), b(2, 102.0, 102.1, 99.9, 100.0)]
        r = ex.simulate(trade(bars), bars, 'partial_be')
        self.assertGreater(r, 0.40)
        self.assertLess(r, 0.50)                                   # 0.5×(~1R) + 0.5×(≈0 за вычетом комиссий)

    def test_trigger_then_take(self):
        bars = [b(0, 100, 101, 99.5, 100.5), b(1, 100.5, 102.2, 100.4, 102.0), b(2, 102, 104.5, 101.9, 104.0)]
        r = ex.simulate(trade(bars, net_r=1.9, reason='take'), bars, 'partial_be')
        self.assertGreater(r, 1.35)
        self.assertLess(r, 1.5)                                    # 0.5×1R + 0.5×2R
        self.assertEqual(ex.simulate(trade(bars, net_r=1.9), bars, 'plain'), 1.9)

    def test_take_in_trigger_bar_counts_half_at_1r(self):
        bars = [b(0, 100, 104.6, 99.9, 104.2)]
        r = ex.simulate(trade(bars, net_r=1.9, reason='take'), bars, 'partial_be')
        self.assertGreater(r, 1.35)
        self.assertLess(r, 1.5)

    def test_stop_before_trigger_same_as_plain_loss(self):
        bars = [b(0, 100, 100.5, 97.9, 98.0)]
        r = ex.simulate(trade(bars, net_r=-1.1, reason='stop'), bars, 'partial_be')
        self.assertLess(r, -0.95)
        self.assertGreater(r, -1.3)

    def test_same_bar_stop_and_trigger_stop_wins_and_be_applies_next_bar(self):
        bars = [b(0, 100, 102.5, 97.9, 99.0)]                      # и стоп, и +1R в одном баре — консервативно стоп
        self.assertLess(ex.simulate(trade(bars, reason='stop'), bars, 'partial_be'), -0.9)
        # триггер на баре 1; на том же баре откат до БУ НЕ выбивает (стоп в БУ вступает со следующего бара)
        bars = [b(0, 100, 100.6, 99.8, 100.4), b(1, 100.4, 102.2, 100.0, 101.0), b(2, 101.0, 101.2, 100.3, 100.9)]
        r = ex.simulate(trade(bars), bars, 'partial_be')
        self.assertGreater(r, 0.45)                                # остаток закрыт по close последнего бара, а не по БУ

    def test_short_symmetry(self):
        bars = [b(0, 100, 100.5, 99.0, 99.5), b(1, 99.5, 99.6, 97.8, 98.0), b(2, 98.0, 100.2, 97.9, 100.0)]
        r = ex.simulate(trade(bars, side='SHORT', stop=102.0, take=96.0), bars, 'partial_be')
        self.assertGreater(r, 0.40)
        self.assertLess(r, 0.50)

    def test_no_bars_returns_none(self):
        bars = [b(0, 100, 101, 99.5, 100.5)]
        self.assertIsNone(ex.simulate(trade(bars), [], 'partial_be'))
        self.assertIsNone(ex.simulate(dict(trade(bars), status='open'), bars, 'partial_be'))


class PyramidSimTests(unittest.TestCase):
    PATH = [b(0, 100, 100.8, 99.9, 100.6), b(1, 100.6, 102.3, 100.5, 102.2), b(2, 102.2, 104.5, 102.1, 104.3),
            b(3, 104.3, 112.5, 104.2, 112.0)]

    def test_adds_plan_math_and_invariants(self):
        self.assertEqual(ex.adds_plan(1.0, 'full', None), [0.5, 0.5])          # 1×(1+1)=2 ≤ 2.5
        self.assertEqual(ex.adds_plan(2.0, 'full', None), [0.25, 0.0])         # 2%: остаток 0.5% → 0.25 доли, второе — нет
        self.assertEqual(ex.adds_plan(2.0, 'full', {'fit_to_cap': False}), [0.0, 0.0])     # строгий режим: пропуск
        self.assertEqual(ex.adds_plan(1.0, 'ramp', None), [0.25, 0.0])         # ramp: лимит 1.25%
        self.assertEqual(ex.adds_plan(0.5, 'ramp', None), [0.5, 0.5])
        rnd = random.Random(1)
        for _ in range(300):
            init = rnd.uniform(0.2, 3.0)
            for stage in ('full', 'ramp'):
                cap = {'full': 2.5, 'ramp': 1.25}[stage]
                f = ex.adds_plan(init, stage, None)
                self.assertTrue(all(0 <= x <= 0.5 for x in f))
                self.assertLessEqual(init * (1 + sum(f)), max(cap, init) + 1e-9)       # суммарный риск ≤ лимита (если начальный уже ниже)

    def test_two_adds_then_take(self):
        tr = trade(self.PATH, take=112.0, net_r=5.9, reason='take')
        r2 = ex.simulate(tr, self.PATH, 'pyramiding', pyr=None, risk_pct=1.0, stage='full')
        rb = ex.simulate(tr, self.PATH, 'partial_be')
        self.assertGreater(r2, 9.3)
        self.assertLess(r2, 10.8)
        self.assertGreater(r2, rb)

    def test_stop_moves_to_plus_1r_after_add2(self):
        path = self.PATH[:3] + [b(3, 104.3, 104.4, 101.9, 102.0)]               # после +2R откат до уровня +1R (102)
        tr = trade(path, take=112.0, net_r=0.5, reason='stop')
        r = ex.simulate(tr, path, 'pyramiding', risk_pct=1.0, stage='full')
        self.assertGreater(r, 0.3)
        self.assertLess(r, 0.6)                                                  # +1R(начальная) −0.5R(добавление 2) ≈ +0.5R
        self.assertGreater(r, 0)

    def test_open_risk_never_exceeds_initial(self):
        # после добавления 1 стоп в БУ: начальная часть ≈ 0, теряется лишь риск добавления (0.5R) — меньше начального риска
        path = [b(0, 100, 100.8, 99.9, 100.6), b(1, 100.6, 102.3, 100.5, 102.2), b(2, 102.2, 102.3, 99.0, 99.5)]
        r = ex.simulate(trade(path, take=112.0, net_r=-1.0, reason='stop'), path, 'pyramiding', risk_pct=1.0, stage='full')
        self.assertGreater(r, -0.65)                                             # потеря ≈ риск добавления (0.5R), не больше начального
        self.assertLess(r, -0.35)

    def test_add2_not_planned_when_take_at_2r(self):
        path = [b(0, 100, 100.8, 99.9, 100.6), b(1, 100.6, 102.3, 100.5, 102.2), b(2, 102.2, 104.5, 102.1, 104.0)]
        r = ex.simulate(trade(path, take=104.0, reason='take'), path, 'pyramiding', risk_pct=1.0, stage='full')
        rb = ex.simulate(trade(path, take=104.0, reason='take'), path, 'partial_be')
        self.assertIsNotNone(r)
        self.assertGreater(r, rb)                                                # add1 успевает до тейка


def sized(risk_pct=1.0, deposit=1000.0, stop_pct=2.0, lev=10, grade='A', side='LONG'):
    entry = 100.0
    stop = entry * (1 - stop_pct / 100) if side == 'LONG' else entry * (1 + stop_pct / 100)
    s = dict(ps.DEFAULTS, deposit_usd=deposit, risk_pct=risk_pct, max_leverage=lev, _symbol='XRP')
    return ps.size_position(entry, stop, side, s), s, stop


class PlanTests(unittest.TestCase):
    def test_plan_lines_and_invariants(self):
        sz, s, stop = sized(risk_pct=1.0)
        r = {'symbol': 'XRP', 'side': 'LONG', 'reference_close': 100.0, 'stop': stop, 'take': 112.0, 'strategy': SHORT1, 'frame': '1h'}
        plan = ps.pyramid_plan(r, sz, s, 'full', 1000.0)
        self.assertEqual([p['skip'] for p in plan], [None, None])
        self.assertAlmostEqual(plan[0]['trigger'], 102.0, places=6)
        self.assertAlmostEqual(plan[0]['stop'], ex.be_price(100.0, 1), places=6)
        self.assertAlmostEqual(plan[1]['trigger'], 104.0, places=6)
        self.assertAlmostEqual(plan[1]['stop'], 102.0, places=6)
        self.assertAlmostEqual(plan[0]['risk_usd'], 0.5 * sz['real_risk_usd'], delta=0.02 * sz['real_risk_usd'])
        total_pct = sz['real_risk_pct'] * (1 + sum(p['risk_usd'] for p in plan) / sz['real_risk_usd'])
        self.assertLessEqual(total_pct, 2.5 + 0.05)
        parts = [(sz['qty'], 100.0)] + [(p['qty'], p['trigger']) for p in plan]
        self.assertLessEqual(ps.open_risk_usd(parts, plan[1]['stop'], 1), sz['real_risk_usd'])

    def test_skip_when_risk_limit_leverage_or_take(self):
        sz, s, stop = sized(risk_pct=2.5)                                       # лимит исчерпан сразу
        r = {'symbol': 'XRP', 'side': 'LONG', 'reference_close': 100.0, 'stop': stop, 'take': 112.0, 'strategy': SHORT1, 'frame': '1h'}
        plan = ps.pyramid_plan(r, sz, s, 'full', 1000.0)
        self.assertEqual([p['skip'] for p in plan], ['лимит суммарного риска'] * 2)
        sz, s, stop = sized(risk_pct=1.0)
        plan = ps.pyramid_plan(dict(r, stop=stop), dict(sz), s, 'full', sz['notional'] / sz['leverage'])        # номинал у потолка плеча
        self.assertEqual(plan[0]['skip'], 'потолок плеча/номинала')
        plan = ps.pyramid_plan(dict(r, stop=stop, take=104.0), sz, s, 'full', 1000.0)
        self.assertEqual(plan[1]['skip'], 'тейк раньше +2R')

    def test_liq_guard(self):
        self.assertTrue(ps.liq_guard_ok([(1, 100.0)], 100.1, 1, 10, 0.005, 1.5))        # стоп в прибыли
        self.assertFalse(ps.liq_guard_ok([(1, 100.0)], 90.5, 1, 10, 0.005, 1.5))        # стоп 9.5%: ликвидация 9.5% < 9.5+1.5
        self.assertTrue(ps.liq_guard_ok([(1, 100.0)], 97.0, 1, 10, 0.005, 1.5))


class ModeMessageTests(Base):
    def test_partial_be_line_default(self):
        r = row()
        (notes, rep), st = self.run_prepare([r], market=bars_for('DOGE', '1h', r['signal_open_ms'], vol_last=300.0))
        txt = self.sig(notes)[0][1]
        self.assertIn('✂️ При 97 (1:1): закрыть 50%, стоп в БУ', txt)
        self.assertNotIn('➕', txt)

    def test_pyramiding_lines_only_for_A(self):
        r = row()
        s = dict(S, exit_mode='pyramiding', risk_pct=1.0)
        (notes, rep), st = self.run_prepare([r], market=bars_for('DOGE', '1h', r['signal_open_ms'], vol_last=300.0), settings=s)
        txt = self.sig(notes)[0][1]
        self.assertIn('[A]', txt)
        self.assertIn('➕ Добавление 1: при 97 (+1R) → стоп в БУ', txt)
        self.assertIn('➕ Добавление 2:', txt)
        self.assertIn('Тейк для всех частей — исходный', txt)
        self.assertNotIn('✂️', txt)
        self.assertEqual(len(st['public_signals']['sent'][r['id']]['pyr_plan']), 2)
        (notes, rep), st = self.run_prepare([r], settings=s)                        # грейд B: без добавлений
        self.assertNotIn('➕', self.sig(notes)[0][1])

    def test_plain_mode_no_lines(self):
        r = row()
        (notes, rep), st = self.run_prepare([r], settings=dict(S, exit_mode='plain'))
        t = self.sig(notes)[0][1]
        self.assertNotIn('✂️', t)
        self.assertNotIn('➕', t)


class AlertTests(Base):
    def sent(self, **kw):
        d = {'ts': NOW - 3 * H, 'sig_ms': NOW - 4 * H, 'strategy': SHORT1, 'symbol': 'XRP', 'status': 'open', 'risk_pct': 1.0,
             'side': 'LONG', 'entry': 100.0, 'stop': 98.0, 'grade': 'A', 'take': 112.0, 'stage': 'full',
             'pyr_plan': [{'n': 1, 'trigger': 102.0, 'stop': 100.1, 'qty': 1.5, 'usd': 153.0, 'risk_usd': 3.0, 'skip': None},
                          {'n': 2, 'trigger': 104.0, 'stop': 102.0, 'qty': 1.4, 'usd': 145.6, 'risk_usd': 3.0, 'skip': None}]}
        d.update(kw)
        return d

    def mk(self, highs_lows):
        out = []
        for i, (h, l) in enumerate(highs_lows):
            out.append({'t': NOW - 3 * H + i * H, 'o': 100.0, 'h': h, 'l': l, 'c': 100.0, 'v': 1})
        return {('XRP', '1h'): out}

    def run_alerts(self, sent, market, mode='partial_be', **kw):
        st = {'notified': {}, 'public_signals': {'sent': {'x': sent}}}
        (notes, _), st = self.run_prepare([], market=market, state=st, settings=dict(S, exit_mode=mode, **kw))
        return notes, st

    def test_partial_be_alert_once(self):
        notes, st = self.run_alerts(self.sent(), self.mk([(101, 99.5), (102.3, 100.2)]))
        al = [n for n in notes if n[0] == 'PUBLIC_PBE:x']
        self.assertEqual(len(al), 1)
        self.assertIn('достигнуто +1R (102)', al[0][1])
        self.assertIn('стоп перенеси в БУ', al[0][1])
        notes2, _ = self.run_alerts(st['public_signals']['sent']['x'], self.mk([(101, 99.5), (102.3, 100.2)]))
        self.assertEqual([n for n in notes2 if n[0].startswith('PUBLIC_PBE')], [])

    def test_no_alert_if_stopped_first_or_not_reached_or_plain(self):
        self.assertEqual([n for n in self.run_alerts(self.sent(), self.mk([(101, 97.9), (102.5, 100.0)]))[0]
                          if n[0].startswith('PUBLIC_PBE')], [])
        self.assertEqual([n for n in self.run_alerts(self.sent(), self.mk([(101, 99.5), (101.5, 100.0)]))[0]
                          if n[0].startswith('PUBLIC_PBE')], [])
        self.assertEqual([n for n in self.run_alerts(self.sent(), self.mk([(101, 99.5), (102.5, 100.0)]), mode='plain')[0]
                          if n[0].startswith('PUBLIC_')], [])

    def test_bingx_position_noted(self):
        import public_signals as p
        al = p.exit_alerts({'sent': {'x': self.sent()}}, self.mk([(101, 99.5), (102.5, 100.2)]), NOW, dict(ps.DEFAULTS), False, {'XRP'})
        self.assertIn('позиция по этому символу открыта', al[0][1])

    def test_pyramiding_alerts_sequence_and_day_block(self):
        notes, st = self.run_alerts(self.sent(), self.mk([(101, 99.5), (102.5, 100.2)]), mode='pyramiding')
        a1 = [n for n in notes if n[0] == 'PUBLIC_PYR1:x']
        self.assertEqual(len(a1), 1)
        self.assertIn('Можно добавить XRP LONG', a1[0][1])
        self.assertIn('новый общий стоп БУ', a1[0][1])
        self.assertEqual([n for n in notes if n[0] == 'PUBLIC_PYR2:x'], [])
        v = st['public_signals']['sent']['x']
        notes2, st2 = self.run_alerts(v, self.mk([(101, 99.5), (102.5, 100.2), (104.5, 102.4)]), mode='pyramiding')
        a2 = [n for n in notes2 if n[0] == 'PUBLIC_PYR2:x']
        self.assertEqual(len(a2), 1)
        self.assertIn('новый общий стоп +1R', a2[0][1])
        # блокировка защитой: дневной результат ≤ −2% → добавлений нет (флаг не ставится)
        blocked = ps.exit_alerts({'sent': {'x': self.sent()}}, self.mk([(101, 99.5), (102.5, 100.2)]), NOW,
                                 dict(ps.DEFAULTS, exit_mode='pyramiding'), True, set())
        self.assertEqual(blocked, [])
        self.assertTrue(ps.DEFAULTS['pyramiding']['no_adds_day_pct'] == 2.0)

    def test_skipped_plan_item_never_alerts(self):
        sent = self.sent()
        sent['pyr_plan'][0]['skip'] = 'лимит суммарного риска'
        notes, _ = self.run_alerts(sent, self.mk([(101, 99.5), (102.5, 100.2)]), mode='pyramiding')
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_PYR')], [])


class AccountingTests(unittest.TestCase):
    def test_account_modes_sets_r_by_mode(self):
        bars = [b(0, 100, 101, 99.5, 100.5), b(1, 100.5, 102.2, 100.4, 102.0), b(2, 102.0, 102.1, 99.9, 100.0)]
        t = trade(bars, net_r=-0.1, reason='timeout')
        t['symbol'] = 'XRP'
        mk = {('XRP', '1h'): bars}
        v = {'grade': 'A', 'risk_pct': 1.0, 'stage': 'full'}
        ps.account_modes(v, t, mk, dict(ps.DEFAULTS, trailing_runner=dict(ps.DEFAULTS['trailing_runner'], enabled=False)))
        self.assertEqual(v['exit_mode'], 'partial_be')
        self.assertAlmostEqual(v['r'], v['r_pbe'], places=3)
        self.assertIn('r_plain', v); self.assertIn('r_pyr', v)
        self.assertAlmostEqual(v['r_plain'], -0.1)
        v = {'grade': 'A', 'risk_pct': 1.0, 'stage': 'full'}
        ps.account_modes(v, t, mk, dict(ps.DEFAULTS, exit_mode='plain'))
        self.assertEqual(v['r'], v['r_plain'])
        v = {'grade': 'B', 'risk_pct': 1.0}
        ps.account_modes(v, t, mk, dict(ps.DEFAULTS, exit_mode='pyramiding'))
        self.assertNotIn('r_pyr', v)
        self.assertEqual(v['r'], v['r_plain'])                                  # не-A в режиме pyramiding = plain

    def test_modes_summary_for_weekly(self):
        sent = {str(i): {'status': 'closed', 'grade': 'A', 'r': 0.5, 'r_plain': -1.0 if i % 2 else 2.0, 'r_pbe': 0.4, 'r_pyr': 0.9}
                for i in range(4)}
        em = ps.exit_modes_summary({'sent': sent, 'virtual': {}})
        self.assertEqual(em['n'], 4)
        self.assertEqual(em['plain']['total_r'], 2.0)
        txt = ps.weekly_summary_text({'models': {}}, {'exit_modes': em})
        self.assertIn('Режимы выхода', txt)
        self.assertIn('partial_be', txt)
        self.assertIn('pyramiding', txt)
        self.assertIsNone(ps.exit_modes_summary({'sent': {}, 'virtual': {}}))


# ---------------- серия побед ----------------
def ser(*rs):
    return [(1000 + i, r, 'stop' if r < 0 else 'take') for i, r in enumerate(rs)]


class StreakTests(Base):
    CFG = ps.DEFAULTS['streak_boost']

    def test_counting_rules(self):
        self.assertEqual(ps.win_streak(ser(1, 1, 1), self.CFG), 3)
        self.assertEqual(ps.win_streak(ser(-1, 1, 1), self.CFG), 2)
        self.assertEqual(ps.win_streak(ser(1, 1, 1, -1), self.CFG), 0)                    # убыток сбрасывает
        self.assertEqual(ps.win_streak(ser(1, 1, -0.4), self.CFG), 0)
        s = ser(1, 1, 1) + [(2000, 0.03, 'time_exit'), (2001, -0.05, 'timeout')]
        self.assertEqual(ps.win_streak(s, self.CFG), 3)                                    # выход по времени ≈0 не продлевает и не сбрасывает
        self.assertEqual(ps.win_streak(ser(1, 1) + [(2000, 0.03, 'time_exit')], self.CFG), 2)
        self.assertEqual(ps.win_streak(ser(1, 1, 1) + [(3000, -0.2, 'stop')], self.CFG), 0)

    def test_boost_values_and_hard_cap(self):
        c = self.CFG
        self.assertEqual(ps.boosted_risk(1.0, c), 1.5)
        self.assertEqual(ps.boosted_risk(2.0, c), 3.0)                                     # 2×1.5=3, кап 10%
        self.assertAlmostEqual(ps.boosted_risk(1.5, c), 2.25)
        self.assertEqual(ps.boosted_risk(5.0, c), 7.5)
        self.assertEqual(ps.boosted_risk(8.0, c), 10.0)                                   # 8×1.5=12 → кап 10

    def test_real_trades_preferred(self):
        pf = [{'closed': True, 'r': 1.0, 'exit_t': 10}, {'closed': True, 'r': 0.7, 'exit_t': 20}, {'closed': True, 'r': -1.0, 'exit_t': 30},
              {'closed': False, 'r': None, 'exit_t': None}, {'closed': True, 'r': None, 'exit_t': 40}]
        series, src = ps.result_series({'sent': {'a': {'status': 'closed', 'r': 1.0, 'closed_ms': 1}}}, pf)
        self.assertEqual(src, 'account')
        self.assertEqual([r for _, r, _ in series], [1.0, 0.7, -1.0])
        series, src = ps.result_series({'sent': {'a': {'status': 'closed', 'r': 1.0, 'closed_ms': 1}}}, None)
        self.assertEqual(src, 'signals')

    def wins(self, n, last_r=1.0):
        return {f'w{i}': {'ts': NOW - 20 * H, 'strategy': SHORT1, 'symbol': 'AAA', 'status': 'closed', 'risk_pct': 2.0,
                          'r': last_r if i == n - 1 else 1.0, 'closed_ms': NOW - (30 - i) * H, 'exit_reason': 'take'} for i in range(n)}

    def boost_settings(self, **kw):
        return dict(S, streak_boost=dict(S['streak_boost'], enabled=True), **kw)

    def test_signal_boosted_after_three_wins_and_reset(self):
        r = row()
        st = {'notified': {}, 'public_signals': {'sent': self.wins(3)}}
        (notes, _), st = self.run_prepare([r], state=st, settings=self.boost_settings())
        txt = self.sig(notes)[0][1]
        self.assertIn('Серия 3✅ → риск 10%', txt)                                         # full: 10% × 1.5 → кап 10%
        self.assertEqual(st['public_signals']['sent'][r['id']]['streak'], 3)
        sent = self.wins(3, last_r=-1.0)                                                   # последний — убыток
        (notes, _), st = self.run_prepare([row(rid='n2')], state={'notified': {}, 'public_signals': {'sent': sent}},
                                          settings=self.boost_settings())
        self.assertNotIn('Серия', self.sig(notes)[0][1])
        (notes, _), st = self.run_prepare([row(rid='n3')], state={'notified': {}, 'public_signals': {'sent': self.wins(2)}},
                                          settings=self.boost_settings())
        self.assertNotIn('Серия', self.sig(notes)[0][1])

    def test_ramp_boost_1_to_1_5(self):
        ramp = dict(S['risk_ramp'], force_stage='ramp')
        (notes, _), st = self.run_prepare([row()], state={'notified': {}, 'public_signals': {'sent': self.wins(3)}},
                                          settings=self.boost_settings(risk_ramp=ramp))
        self.assertIn('Серия 3✅ → риск 7.5%', self.sig(notes)[0][1])

    def test_protection_overrides_boost(self):
        # дневной убыток ≈ −2% (одна закрытая сегодня потеря 1R при 2%)
        day0 = NOW // DAY * DAY
        sent = self.wins(3)
        sent['today'] = {'ts': day0 + H, 'strategy': SHORT1, 'symbol': 'BBB', 'status': 'closed', 'risk_pct': 2.0, 'r': -1.0,
                         'closed_ms': day0 + 2 * H, 'exit_reason': 'stop'}
        for k, v in sent.items():
            if k != 'today':
                v['closed_ms'] = day0 - H - int(k[1:]) * 1000                              # три победы до сегодняшнего убытка
        (notes, _), st = self.run_prepare([row()], state={'notified': {}, 'public_signals': {'sent': sent}},
                                          settings=self.boost_settings())
        self.assertNotIn('Серия', self.sig(notes)[0][1]) if self.sig(notes) else None
        info = ps.streak_info({'sent': self.wins(3)}, None, dict(ps.DEFAULTS), NOW, -2.5, None, False)
        self.assertFalse(info['active'])
        info = ps.streak_info({'sent': self.wins(3)}, None, dict(ps.DEFAULTS), NOW, -1.0, 'REDUCE', False)
        self.assertFalse(info['active'])
        info = ps.streak_info({'sent': self.wins(3)}, None, dict(ps.DEFAULTS), NOW, 0.0, None, False)
        self.assertTrue(info['active'])
        self.assertEqual(info['n'], 3)
        self.assertFalse(ps.streak_info({'sent': self.wins(3)}, None, dict(ps.DEFAULTS, streak_boost=dict(self.CFG, enabled=False)),
                                        NOW, 0.0, None, False)['active'])


if __name__ == '__main__':
    unittest.main()
