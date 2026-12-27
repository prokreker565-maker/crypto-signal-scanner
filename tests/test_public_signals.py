import unittest
from unittest import mock

import public_signals as ps

H = 3_600_000
H4 = 4 * H
NOW = 1_800_000_000_000 // DAY * DAY + 10 * H if (DAY := ps.DAY_MS) else 0
S = dict(ps.DEFAULTS, active_models=list(ps.DEFAULTS['active_models']) + ['MTF_LAB_WEEKLY_FLIP_SHORT_1H'], risk_ramp=dict(ps.DEFAULTS['risk_ramp'], force_stage='full'), daily_report_telegram=False, only_a_signals=False, majors_only=dict(ps.DEFAULTS['majors_only'], auto=False), streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False), risk_stages=dict(ps.DEFAULTS['risk_stages'], enabled=False))   # тесты по умолчанию — полный этап   # легаси-тесты старой схемы риска; новая схема — tests/test_risk_stages.py
# легаси-тесты: рыночный вход и без ступеней эквити (новые функции покрыты в test_growth_upgrades.py)
S = dict(S, limit_entry=dict(ps.DEFAULTS['limit_entry'], enabled=False), equity_tiers=dict(ps.DEFAULTS['equity_tiers'], enabled=False))


def row(strategy='OI_PRICE_EXPANSION_PROXY_SHORT_1H', ref=100.0, stop=103.0, take=94.0, symbol='DOGE', rid=None,
        status='pending', side='SHORT'):
    sig = NOW - 2 * H
    return {'id': rid or f'{symbol}:1h:{strategy}:{sig}', 'symbol': symbol, 'frame': '1h', 'strategy': strategy,
            'side': side, 'signal_open_ms': sig, 'reference_close': ref, 'stop': stop, 'take': take,
            'status': status, 'earliest_entry_ms': NOW + H, 'registered_at_ms': NOW - 600_000}


def downtrend_market(n=80, step=-0.01):
    start = (NOW // H4) * H4 - n * H4
    bars, price = [], 100.0
    for i in range(n):
        price *= 1 + step
        bars.append({'t': start + i * H4, 'c': price, 'o': price, 'h': price, 'l': price, 'v': 1})
    return {('BTC', '4h'): bars}


class SizingTests(unittest.TestCase):
    def test_basic_sizing_matches_formula(self):
        z = ps.size_position(100.0, 103.0, 'SHORT', S, None)
        self.assertIsNone(z['skip'])
        self.assertAlmostEqual(z['risk_usd'], 0.5)             # 2.5% от $20 (потолок risk_pct)
        self.assertAlmostEqual(z['notional'], 0.5 / (0.03 + 0.002), places=1)
        self.assertAlmostEqual(z['margins'][10], z['notional'] / 10, places=1)
        self.assertEqual(list(z['margins']), [10])             # показывается плечо 10x
        self.assertFalse(z['capped'])

    def test_over_max_leverage_is_skipped(self):
        z = ps.size_position(100.0, 100.1, 'SHORT', dict(S, risk_pct=10), None)   # риск 2% и стоп 0.1% -> ~33x > 10x
        self.assertEqual(z['skip'], 'NEEDS_OVER_MAX_LEVERAGE')

    def test_position_capped_at_deposit_times_15(self):
        z = ps.size_position(100.0, 100.4, 'SHORT', dict(S, risk_pct=12), None)   # по плану ~20x -> режем до 10x
        self.assertIsNone(z['skip'])
        self.assertTrue(z['capped'])
        self.assertAlmostEqual(z['notional'], 20 * 10, places=1)
        self.assertAlmostEqual(z['margins'][10], 20.0, places=1)
        self.assertLess(z['real_risk_usd'], z['risk_usd'])
        self.assertAlmostEqual(z['real_risk_usd'], 200 * 0.006, places=2)
        self.assertEqual(z['warn_leverage'], [])

    def test_never_above_5x_even_when_not_capped(self):
        for stop in (102.0, 103.0, 110.0):
            z = ps.size_position(100.0, stop, 'SHORT', S, None)
            self.assertLessEqual(z['notional'], 20 * 15 + 1e-6)

    def test_bingx_min_order_and_rounding(self):
        c = {'min_qty': 50.0, 'min_usdt': 2.0, 'qty_precision': 0}
        z = ps.size_position(1.0, 1.03, 'SHORT', S, c)       # ~50 монет -> ок по минимуму / округление вниз
        self.assertTrue(z['skip'] in (None, 'BELOW_BINGX_MIN'))
        c2 = {'min_qty': 1000.0, 'min_usdt': 2.0, 'qty_precision': 0}
        self.assertEqual(ps.size_position(1.0, 1.03, 'SHORT', S, c2)['skip'], 'BELOW_BINGX_MIN')
        c3 = {'min_qty': 0.0001, 'min_usdt': 2.0, 'qty_precision': 4}
        z3 = ps.size_position(50000.0, 51500.0, 'SHORT', S, c3)
        self.assertIsNone(z3['skip'])
        self.assertAlmostEqual(round(z3['qty'], 4), z3['qty'], places=9)

    def test_wrong_side_stop(self):
        self.assertEqual(ps.size_position(100.0, 99.0, 'SHORT', S, None)['skip'], 'STOP_ON_WRONG_SIDE')

    def test_contract_map(self):
        m = ps.contract_map({'data': [{'symbol': 'DOGE-USDT', 'tradeMinQuantity': 42, 'tradeMinUSDT': 2,
                                       'quantityPrecision': 0}]})
        self.assertEqual(m['DOGE'], {'min_qty': 42.0, 'min_usdt': 2.0, 'qty_precision': 0})


class PrepareTests(unittest.TestCase):
    def run_prepare(self, rows, market=None, state=None, regime='DOWNTREND', settings=None, paper_extra=None, tmp='/tmp'):
        state = state if state is not None else {'notified': {}}
        paper = {'trades': rows + (paper_extra or [])}
        with mock.patch.object(ps, 'btc_regime', return_value=regime):
            out = ps.prepare(tmp, paper, {'trades': []}, state, market or {}, NOW, None, settings or S)
        return out, state

    def test_allowed_model_sends_message_with_sizing(self):
        (notes, rep), st = self.run_prepare([row()])
        self.assertEqual(len(notes), 1)
        text = notes[0][1]
        for part in ('🔴 <b>ШОРТ — DOGEUSDT</b>', 'DOGEUSDT', 'OI_PRICE_EXPANSION_PROXY_SHORT_1H', 'Стоп: 103',
                     '3.00%', 'Тейк: 95.5', '(1.5R)', '(позиция с 10x: $9.38)', '<b>Ставить: $0.94</b>', 'Кол-во: 0.09375 DOGE', 'Плечо: 10x',
                     'Риск: $0.30 (1.50%)', 'не проверен'):
            self.assertIn(part, text)
        self.assertNotIn('15×', text)

    def test_message_is_concise(self):
        (notes, rep), st = self.run_prepare([row()])
        self.assertLessEqual(len(notes[0][1].splitlines()), 22)

    def test_no_duplicate_while_same_symbol_model_open(self):
        first = row(rid='DOGE:first')
        state = {'notified': {}}
        (notes, _), state = self.run_prepare([first], state=state)
        self.assertEqual(len(notes), 1)
        # первая сделка ещё открыта в журнале, пришёл новый сигнал той же пары
        opened = dict(first, status='open')
        second = row(rid='DOGE:second')
        (notes, rep), state = self.run_prepare([opened, second], state=state)
        self.assertEqual(notes, [])
        self.assertEqual(rep['skips_this_run'][0]['reason'], 'DUPLICATE_OPEN_TRADE_SAME_SYMBOL_MODEL')
        # после закрытия — можно снова
        closed = dict(first, status='closed')
        third = row(rid='DOGE:third')
        (notes, rep), state = self.run_prepare([closed, third], state=state)
        self.assertEqual(len(notes), 1)
        # другая монета той же модели не блокируется
        other = row(rid='SOL:one', symbol='SOL')
        (notes, rep), state = self.run_prepare([opened, other], state=state)
        self.assertEqual(len(notes), 1)

    def test_other_models_are_not_sent(self):
        (notes, rep), st = self.run_prepare([row(strategy='BREAK_RETEST_SHORT_1H')])
        self.assertEqual(notes, [])

    def test_btc_unknown_skipped_with_reason(self):
        (notes, rep), st = self.run_prepare([row(rid='aUNKNOWN')], regime='UNKNOWN')
        self.assertEqual(notes, [])
        self.assertEqual(rep['skips_this_run'][0]['reason'], 'BTC_4H_UNKNOWN_SHORT')

    def test_btc_transition_allows_short(self):
        # с 11.12.2026 шорт в режиме TRANSITION разрешён (блок только UNKNOWN)
        self.assertEqual(ps.DEFAULTS['block_btc_4h_regimes_short'], ['UNKNOWN'])
        (notes, rep), st = self.run_prepare([row(rid='aTRANSITION')], regime='TRANSITION')
        # фильтр режима больше не отклоняет шорт в TRANSITION (дальше может сработать грейд: TRANSITION даёт 0 баллов режима)
        reasons = [x['reason'] for x in rep['skips_this_run']]
        self.assertNotIn('BTC_4H_TRANSITION_SHORT', reasons)

    def test_btc_downtrend_and_range_allowed(self):
        for regime in ('DOWNTREND', 'RANGE'):
            (notes, rep), st = self.run_prepare([row(rid='b' + regime)], regime=regime)
            self.assertEqual(len(notes), 1)

    def test_long_model_regime_rules(self):
        lm = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'
        for regime, ok in (('UPTREND', True), ('RANGE', True), ('DOWNTREND', False), ('TRANSITION', False), ('UNKNOWN', False)):
            r = row(strategy=lm, ref=100.0, stop=97.0, take=106.0, side='LONG', rid='L' + regime)
            (notes, rep), st = self.run_prepare([r], regime=regime)
            self.assertEqual(len(notes), 1 if ok else 0, regime)
            if ok:
                self.assertIn('🟢 <b>ЛОНГ — DOGEUSDT</b>', notes[0][1])
                self.assertIn('🟢', notes[0][1])
                self.assertIn('Риск: $', notes[0][1])
            else:
                self.assertEqual(rep['skips_this_run'][0]['reason'], f'BTC_4H_{regime}_LONG')

    def test_long_model_min_stop(self):
        lm = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'
        r = row(strategy=lm, ref=100.0, stop=99.0, take=102.0, side='LONG', rid='Lstop')
        (notes, rep), st = self.run_prepare([r], regime='UPTREND')
        self.assertEqual(notes, [])

    def test_min_stop_filter(self):
        (notes, rep), st = self.run_prepare([row(stop=101.5)])      # 1.5% < 2%
        self.assertEqual(notes, [])
        self.assertTrue(rep['skips_this_run'][0]['reason'].startswith('STOP_1.50PCT_BELOW_2PCT'))
        (notes, rep), st = self.run_prepare([row(stop=102.0, rid='x2')])   # ровно 2% проходит
        self.assertEqual(len(notes), 1)

    def test_no_duplicate_after_sent(self):
        (notes, rep), st = self.run_prepare([row()])
        (notes2, rep2), st = self.run_prepare([row()], state=st)
        self.assertEqual(notes2, [])

    def test_max_signals_per_day(self):
        rows = [row(rid=f'r{i}', symbol=f'C{i}') for i in range(5)]
        (notes, rep), st = self.run_prepare(rows, settings=dict(S, max_signals_per_day=3))
        self.assertEqual(len([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')]), 3)
        self.assertTrue(any(s['reason'].startswith('MAX_SIGNALS_PER_DAY') for s in rep['skips_this_run']))

    def test_default_cap_disabled_fifth_signal_passes(self):
        s0 = ps.load_settings('/nonexistent')
        self.assertEqual((s0['max_signals_per_day'], s0['daily_loss_limit_pct'], s0['risk_pct'], s0['max_leverage']),
                         (0, 6.7, 2.5, 10))
        rows = [row(rid=f'r{i}', symbol=f'C{i}') for i in range(8)]
        (notes, rep), st = self.run_prepare(rows, settings=dict(S, max_signals_per_day=0))
        sig = [k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')]
        caps = [k for k, _ in notes if k.startswith('PUBLIC_CAP:')]
        self.assertGreaterEqual(len(sig), 5)
        self.assertEqual(len(caps), 0)
        self.assertFalse(any(x['reason'].startswith('MAX_SIGNALS_PER_DAY') for x in rep['skips_this_run']))
        self.assertEqual(rep['signals_sent_today_utc'], len(sig))
        for v in (None, -1):
            (n2, _), _ = self.run_prepare(rows, settings=dict(S, max_signals_per_day=v))
            self.assertEqual(len([k for k, _ in n2 if k.startswith('PUBLIC_SIGNAL')]), len(sig))

    def test_explicit_cap_four_still_works_with_single_notice(self):
        rows = [row(rid=f'r{i}', symbol=f'C{i}') for i in range(8)]
        (notes, rep), st = self.run_prepare(rows, settings=dict(S, max_signals_per_day=4))
        sig = [k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')]
        caps = [k for k, _ in notes if k.startswith('PUBLIC_CAP:')]
        self.assertEqual((len(sig), len(caps)), (4, 1))
        self.assertEqual(sum(1 for x in rep['skips_this_run'] if x['reason'].startswith('MAX_SIGNALS')), 4)
        st['notified'][caps[0]] = NOW
        (notes2, rep2), st = self.run_prepare([row(rid='late', symbol='LATE')], state=st,
                                               settings=dict(S, max_signals_per_day=4))
        self.assertEqual(notes2, [])        # новых сигналов и повторного уведомления нет

    def test_cap_yields_to_higher_weight_models(self):
        st = {'notified': {}, 'public_signals': {'sent': {**closed_entries(SHORT_A, [1.0, -0.5] * 6, prefix='a'),
                                                          **closed_entries(SHORT_B, [2.0, -0.5] * 6, prefix='b')},
                                                 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}
        filler = {f'f{i}': {'ts': NOW - H, 'strategy': SHORT_A, 'symbol': f'F{i}', 'risk_pct': 1.5, 'status': 'closed',
                            'r': 0.0, 'closed_ms': NOW - H} for i in range(2)}        # 2 сигнала из 4 уже ушли сегодня
        st['public_signals']['sent'].update(filler)
        rows = [row(strategy=SHORT_A, symbol='AAA', rid='a'), row(strategy=SHORT_B, symbol='BBB', rid='b'),
                row(strategy=SHORT_A, symbol='CCC', rid='c')]
        (notes, rep), st = self.run_prepare(rows, state=st, settings=dict(S, max_signals_per_day=4))      # осталось 2 места из 4
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')], ['PUBLIC_SIGNAL:b', 'PUBLIC_SIGNAL:a'])

    def test_daily_loss_guard_halts_and_notifies_once(self):
        day0 = NOW // ps.DAY_MS * ps.DAY_MS
        closed = [{'id': f'old{i}', 'status': 'closed', 'net_r': -1.05, 'exit_ms': day0 + H, 'strategy': 'x'}
                  for i in range(4)]               # −4.2R × 2% = −8.4% <= −6.7%
        state = {'notified': {}, 'public_signals': {'sent': {f'old{i}': {'ts': day0 + 1} for i in range(4)},
                                                    'skip_log': [], 'seen_skips': {}}}
        (notes, rep), st = self.run_prepare([row(rid='new1')], state=state, paper_extra=closed,
                                            settings=dict(S, max_signals_per_day=10))
        self.assertTrue(rep['halted'])
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')], [])
        halt = [k for k, _ in notes if k.startswith('PUBLIC_HALT:')]
        self.assertEqual(len(halt), 1)
        st['notified'][halt[0]] = NOW       # как будто отправлено
        (notes2, rep2), st = self.run_prepare([row(rid='new2', symbol='XYZ')], state=st, paper_extra=closed,
                                              settings=dict(S, max_signals_per_day=10))
        self.assertEqual(notes2, [])       # повторное уведомление не приходит

    def test_loss_from_yesterday_does_not_halt(self):
        day0 = NOW // ps.DAY_MS * ps.DAY_MS
        closed = [{'id': f'old{i}', 'status': 'closed', 'net_r': -1.1, 'exit_ms': day0 - H, 'strategy': 'x'}
                  for i in range(4)]
        state = {'notified': {}, 'public_signals': {'sent': {f'old{i}': {'ts': day0 - 2 * H} for i in range(4)},
                                                    'skip_log': [], 'seen_skips': {}}}
        (notes, rep), st = self.run_prepare([row(rid='new1')], state=state, paper_extra=closed)
        self.assertFalse(rep['halted'])
        self.assertEqual(len(notes), 1)

    def test_real_regime_function_with_downtrend_series(self):
        mk = downtrend_market()
        close_ms = mk[('BTC', '4h')][-1]['t'] + H4
        self.assertEqual(ps.btc_regime(mk, close_ms), 'DOWNTREND')
        self.assertEqual(ps.btc_regime({}, close_ms), 'UNKNOWN')

    def test_settings_env_override(self):
        with mock.patch.dict('os.environ', {'DEPOSIT_USD': '200', 'RISK_PCT': '1', 'ACTIVE_MODELS': 'A,B'}):
            s = ps.load_settings('/nonexistent')
        self.assertEqual((s['deposit_usd'], s['risk_pct'], s['active_models']), (200.0, 1.0, ['A', 'B']))


SHORT_A = 'OI_PRICE_EXPANSION_PROXY_SHORT_1H'
SHORT_B = 'MTF_LAB_WEEKLY_FLIP_SHORT_1H'
LONG_C = 'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'


def closed_entries(model, rs, now=NOW, prefix=None, symbol='ZZ'):
    """Закрытые отслеживаемые сигналы модели: R-результаты rs, закрытые за последние сутки(ы)."""
    out = {}
    for i, r in enumerate(rs):
        out[f'{prefix or model}:{i}'] = {'ts': now - 3 * ps.DAY_MS - (i + 3) * H, 'strategy': model, 'symbol': f'{symbol}{i}',
                                         'risk_pct': 2.0, 'status': 'closed', 'r': r,
                                         'closed_ms': now - 2 * ps.DAY_MS - (i + 2) * H}
    return out


class RollingStatsTests(unittest.TestCase):
    W = ps.DEFAULTS['weighting']

    def test_last_window_trades_used_when_enough(self):
        res = [{'r': -1.0, 'closed_ms': NOW - 30 * ps.DAY_MS + i} for i in range(5)] + \
              [{'r': 1.0, 'closed_ms': NOW - i * H} for i in range(20)]
        st = ps.rolling_stats(res, NOW, self.W)
        self.assertEqual((st['n'], st['total_r'], st['pf'], st['wr_pct']), (20, 20.0, 99.0, 100.0))

    def test_fallback_days_when_fewer_than_window(self):
        res = [{'r': -1.0, 'closed_ms': NOW - 20 * ps.DAY_MS}] + [{'r': 2.0, 'closed_ms': NOW - 2 * ps.DAY_MS},
                                                                   {'r': -1.0, 'closed_ms': NOW - H}]
        st = ps.rolling_stats(res, NOW, self.W)       # старше 14 дней не берётся
        self.assertEqual((st['n'], st['total_r'], st['pf']), (2, 1.0, 2.0))
        self.assertAlmostEqual(st['avg_r'], 0.5)

    def test_empty(self):
        st = ps.rolling_stats([], NOW, self.W)
        self.assertEqual((st['n'], st['pf'], st['avg_r']), (0, None, None))


class WeightTests(unittest.TestCase):
    def results(self, **kw):
        return {m: [{'r': r, 'closed_ms': NOW - i * H} for i, r in enumerate(rs)] for m, rs in kw.items()}

    def weights(self, res, prev=None, s=S):
        return ps.compute_weights([SHORT_A, SHORT_B, LONG_C], res, prev, NOW, s)

    def test_defaults_before_ten_trades(self):
        w = self.weights(self.results(**{SHORT_A: [1.0] * 9}))
        self.assertEqual([w[m]['risk_pct'] for m in (SHORT_A, SHORT_B, LONG_C)], [1.5, 1.5, 1.5])
        self.assertFalse(any(o['priority'] for o in w.values()))

    def test_best_gets_priority_others_by_sign(self):
        res = self.results(**{SHORT_A: [1.0, -0.5] * 6,          # avg +0.25
                              SHORT_B: [2.0, -0.5] * 6,          # avg +0.75  -> best
                              LONG_C: [-1.0, 0.5] * 6})          # avg -0.25
        w = self.weights(res)
        self.assertEqual((w[SHORT_B]['risk_pct'], w[SHORT_B]['priority']), (2.5, True))
        self.assertEqual((w[SHORT_A]['risk_pct'], w[SHORT_A]['priority']), (2.5, False))
        self.assertEqual((w[LONG_C]['risk_pct'], w[LONG_C]['priority']), (1.5, False))

    def test_no_priority_if_best_avg_not_positive(self):
        res = self.results(**{SHORT_A: [-1.0, 0.5] * 6, SHORT_B: [-1.0, 0.8] * 6})
        w = self.weights(res)
        self.assertFalse(any(o['priority'] for o in w.values()))
        self.assertEqual((w[SHORT_A]['risk_pct'], w[SHORT_B]['risk_pct']), (1.5, 1.5))

    def test_risk_never_above_cap(self):
        res = self.results(**{SHORT_A: [1.0] * 12})
        w = self.weights(res, s=dict(S, risk_pct=0.6))
        self.assertLessEqual(max(o['risk_pct'] for o in w.values()), 0.6)

    def test_pause_when_pf_below_threshold_and_n_enough(self):
        res = self.results(**{SHORT_A: [-1.0] * 10 + [0.5] * 5})      # n=15, PF = 2.5/10 = 0.25
        w = self.weights(res)
        self.assertTrue(w[SHORT_A]['paused'])
        self.assertEqual(w[SHORT_A]['risk_pct'], 0.0)
        res14 = self.results(**{SHORT_A: [-1.0] * 10 + [0.5] * 4})     # n=14 — ещё рано
        self.assertFalse(self.weights(res14)[SHORT_A]['paused'])

    def test_unpause_hysteresis(self):
        prev = {SHORT_A: {'paused': True}}
        mid = self.results(**{SHORT_A: [1.0] * 4 + [-1.0] * 5})          # PF 0.8..1.0 -> остаётся на паузе
        self.assertTrue(self.weights(mid, prev)[SHORT_A]['paused'])
        ok = self.results(**{SHORT_A: [1.0] * 6 + [-1.0] * 5})           # PF 1.2 >= 1.0 -> снята
        self.assertFalse(self.weights(ok, prev)[SHORT_A]['paused'])
        self.assertTrue(self.weights(self.results(**{SHORT_A: [-1.0] * 3}), prev)[SHORT_A]['paused'])

    def test_weighting_disabled_uses_flat_risk(self):
        s = dict(S, weighting=dict(S['weighting'], enabled=False))
        self.assertEqual(ps.model_weight({'models': {SHORT_A: {'risk_pct': 1.0}}}, SHORT_A, s)['risk_pct'], 2.5)   # веса выключены -> плоский риск = потолок risk_pct


class WeightedPrepareTests(PrepareTests):
    """Наследует хелпер run_prepare; собственные тесты ниже (унаследованные тесты тоже прогоняются повторно)."""

    def state_with(self, **models):
        sent = {}
        for m, rs in models.items():
            sent.update(closed_entries(m, rs, prefix=m))
        return {'notified': {}, 'public_signals': {'sent': sent, 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}

    def test_weights_recomputed_once_per_utc_day(self):
        st = self.state_with(**{SHORT_A: [1.0] * 12})
        (_, rep), st = self.run_prepare([], state=st)
        w1 = st['public_signals']['weights']
        self.assertEqual(w1['models'][SHORT_A]['n'], 12)
        st['public_signals']['sent'].update(closed_entries(SHORT_A, [-1.0] * 12, prefix='new'))
        (_, rep), st = self.run_prepare([], state=st)                 # те же сутки — без пересчёта
        self.assertEqual(st['public_signals']['weights']['models'][SHORT_A]['n'], 12)
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            ps.prepare('/tmp', {'trades': []}, {'trades': []}, st, {}, NOW + ps.DAY_MS, None, S)   # следующие сутки
        self.assertNotEqual(st['public_signals']['weights']['day'], w1['day'])
        self.assertEqual(st['public_signals']['weights']['models'][SHORT_A]['n'], 20)

    def test_priority_marked_and_sized_by_weight(self):
        st = self.state_with(**{SHORT_A: [1.0, -0.5] * 6, SHORT_B: [2.0, -0.5] * 6})   # B лучший
        rows = [row(strategy=SHORT_A, symbol='AAA', rid='a'), row(strategy=SHORT_B, symbol='BBB', rid='b')]
        (notes, rep), st = self.run_prepare(rows, state=st)
        text = {k: v for k, v in notes if k.startswith('PUBLIC_SIGNAL')}
        self.assertIn('</b> ⭐', text['PUBLIC_SIGNAL:b'])
        self.assertNotIn('⭐', text['PUBLIC_SIGNAL:a'])
        self.assertIn('Риск: $', text['PUBLIC_SIGNAL:a'])
        # обе модели с PF ≥ 1.8 — топ: сумма BingX по разгону 5%; приоритет ⭐ у лучшей сохраняется
        self.assertIn('Риск: $1.00 (5.00%)', text['PUBLIC_SIGNAL:b'])
        self.assertIn('BingX разгон 5%', text['PUBLIC_SIGNAL:a'])

    def test_higher_weight_sent_first_and_preferred_when_room_for_one(self):
        st = self.state_with(**{SHORT_A: [1.0, -0.5] * 6, SHORT_B: [2.0, -0.5] * 6})
        rows = [row(strategy=SHORT_A, symbol='AAA', rid='a'), row(strategy=SHORT_B, symbol='BBB', rid='b')]
        (notes, rep), st = self.run_prepare(rows, state=st)
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')], ['PUBLIC_SIGNAL:b', 'PUBLIC_SIGNAL:a'])
        st2 = self.state_with(**{SHORT_A: [1.0, -0.5] * 6, SHORT_B: [2.0, -0.5] * 6})
        (notes, rep), st2 = self.run_prepare(rows, state=st2, settings=dict(S, max_signals_per_day=1))
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')], ['PUBLIC_SIGNAL:b'])
        self.assertTrue(any(x['reason'].startswith('MAX_SIGNALS') for x in rep['skips_this_run']))

    def test_paused_model_not_sent_but_tracked_and_recovers(self):
        st = self.state_with(**{SHORT_A: [-1.0] * 10 + [0.5] * 5})
        (notes, rep), st = self.run_prepare([row(strategy=SHORT_A, rid='p1')], state=st)
        self.assertEqual([k for k, _ in notes if k.startswith('PUBLIC_SIGNAL')], [])
        self.assertIn('p1', st['public_signals']['virtual'])
        self.assertTrue(rep['weights']['models'][SHORT_A]['paused'])
        # виртуальный сигнал закрылся в плюс -> учитывается в результатах
        closed = row(strategy=SHORT_A, rid='p1', status='closed')
        closed.update(net_r=1.9, exit_ms=NOW - 1000)
        (notes, rep), st = self.run_prepare([closed], state=st)
        self.assertEqual(st['public_signals']['virtual']['p1']['r'], 1.9)
        # много выигрышей -> на следующие сутки скользящий PF >= 1.0, пауза снимается
        st['public_signals']['sent'] = closed_entries(SHORT_A, [1.5] * 15, prefix='rec')
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            ps.prepare('/tmp', {'trades': []}, {'trades': []}, st, {}, NOW + ps.DAY_MS, None, S)
        self.assertFalse(st['public_signals']['weights']['models'][SHORT_A]['paused'])

    def test_daily_guard_uses_actual_risk_of_each_signal(self):
        day0 = NOW // ps.DAY_MS * ps.DAY_MS
        sent = {f'o{i}': {'ts': day0 + 1, 'strategy': SHORT_A, 'symbol': 'X', 'risk_pct': 0.5, 'status': 'closed',
                          'r': -1.1, 'closed_ms': day0 + H} for i in range(4)}     # -4.4R * 0.5% = -2.2% > -3%
        st = {'notified': {}, 'public_signals': {'sent': sent, 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}
        (notes, rep), st = self.run_prepare([row(rid='n')], state=st, settings=dict(S, max_signals_per_day=10))
        self.assertFalse(rep['halted'])
        self.assertAlmostEqual(rep['day_result_pct_of_deposit'], -2.2, places=1)

    def test_capped_signal_shows_lower_risk_and_guard_counts_real_risk(self):
        s = dict(S, risk_pct=40, weighting=dict(S['weighting'], default_risk_pct_other=40.0), max_signals_per_day=4)
        r = row(stop=102.0, take=96.0, rid='cap')           # по плану ~20x -> режем до 15x
        (notes, rep), st = self.run_prepare([r], settings=s)
        text = notes[0][1]
        self.assertIn('позиция урезана плечом 10×', text)
        self.assertIn('Риск: $4.40 (22.00%)', text)
        self.assertAlmostEqual(st['public_signals']['sent']['cap']['risk_pct'], 22.0, places=2)

    def test_weights_recomputed_when_settings_change_and_never_above_cap(self):
        st = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'skip_log': [], 'seen_skips': {},
                                                 'weights': {'day': ps.datetime.fromtimestamp(NOW / 1000, ps.timezone.utc).strftime('%Y-%m-%d'),
                                                             'models': {SHORT_A: {'risk_pct': 3.0, 'n': 0, 'paused': False,
                                                                                  'priority': False}}}}}
        (notes, rep), st = self.run_prepare([row()], state=st)      # старые веса (2%) с другими настройками -> пересчёт
        self.assertEqual(st['public_signals']['weights']['models'][SHORT_A]['risk_pct'], 1.5)
        self.assertIn('Риск: $0.30 (1.50%)', notes[0][1])
        self.assertEqual(ps.model_weight({'models': {SHORT_A: {'risk_pct': 3.0}}}, SHORT_A, S)['risk_pct'], 2.5)

    def test_weekly_summary_monday_once(self):
        monday = NOW + 3 * ps.DAY_MS                    # NOW — пятница
        st = self.state_with(**{SHORT_A: [1.0] * 11})
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            notes, rep = ps.prepare('/tmp', {'trades': []}, {'trades': []}, st, {}, monday, None, S)
        weekly = [(k, v) for k, v in notes if k.startswith('PUBLIC_WEEKLY:')]
        self.assertEqual(len(weekly), 1)
        for part in (SHORT_A, 'n=11', 'WR 100%', '+11.0R', 'PF 99.00', 'риск', 'приоритет'):
            self.assertIn(part, weekly[0][1])
        st['notified'][weekly[0][0]] = monday
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            notes2, _ = ps.prepare('/tmp', {'trades': []}, {'trades': []}, st, {}, monday + H, None, S)
        self.assertEqual([k for k, _ in notes2 if k.startswith('PUBLIC_WEEKLY:')], [])
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'):
            notes3, _ = ps.prepare('/tmp', {'trades': []}, {'trades': []}, st, {}, monday + ps.DAY_MS, None, S)
        self.assertEqual([k for k, _ in notes3 if k.startswith('PUBLIC_WEEKLY:')], [])   # вторник

    def test_invalid_trades_are_dropped_from_tracking(self):
        st = {'notified': {}, 'public_signals': {'sent': {'z': {'ts': NOW - H, 'strategy': SHORT_A, 'symbol': 'Q',
                                                               'risk_pct': 2.0}}, 'virtual': {}, 'skip_log': [],
                                                 'seen_skips': {}}}
        inv = row(rid='z', status='invalid')
        (notes, rep), st = self.run_prepare([inv], state=st)
        self.assertNotIn('z', st['public_signals']['sent'])


if __name__ == '__main__':
    unittest.main()
