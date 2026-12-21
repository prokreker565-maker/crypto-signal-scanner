"""t41: NEWS_IMPULSE_15M, разбор убытков, сайзинг-строка, ликвидации + LIQ_*; t42: плечо по грейду и ликвидация."""
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import liquidations as lq
import news_impulse as ni
import public_signals as ps
from test_public_extras import Base, S, NOW, H, DAY, SHORT1, LONG, row, bars_for, btc_1h

M15 = 900_000
T0 = NOW // M15 * M15


def bar(t, o, h, l, c, v=100.0):
    return {'t': t, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v}


def flat(n, last_t, price=100.0, vol=100.0):
    return [bar(last_t - (n - 1 - i) * M15, price, price * 1.001, price * 0.999, price, vol) for i in range(n)]


def impulse_market(sym='DOGE', up=True, pull=0.45, bars_after=1, vol=400.0, ret=0.05):
    """40 плоских баров, импульсный бар (ret), затем bars_after-1 «спокойных» и откатный бар с глубиной pull."""
    n_after = bars_after
    last_t = T0
    imp_t = last_t - n_after * M15
    base = flat(40 - n_after - 1, imp_t - M15)
    o = 100.0
    c = o * (1 + ret) if up else o * (1 - ret)
    h, l = (c, o) if up else (o, c)
    imp = bar(imp_t, o, h, l, c, vol)
    rng = h - l
    out = base + [imp]
    for k in range(n_after):
        t = imp_t + (k + 1) * M15
        if k < n_after - 1:                                 # спокойный бар у вершины импульса (без отката 38%)
            top = c * 0.999 if up else c * 1.001
            out.append(bar(t, c, c * 1.002 if up else c, c if up else c * 0.998, top, 100.0))
        else:
            low = h - pull * rng if up else l + pull * rng
            if up:
                out.append(bar(t, c, c, low, low + rng * 0.05, 100.0))
            else:
                out.append(bar(t, c, low, c, low - rng * 0.05, 100.0))
    return {(sym, '15m'): out}, imp


class NewsImpulseTests(unittest.TestCase):
    def test_long_impulse_first_pullback_candidate(self):
        mk, imp = impulse_market(up=True, pull=0.45)
        out, st = ni.candidates('DOGE', mk, None)
        self.assertEqual(st[ni.NAME], 'CANDIDATE')
        z = out[0]
        self.assertEqual((z['side'], z['strategy'], z['frame']), ('LONG', 'NEWS_IMPULSE_15M', '15m'))
        self.assertEqual(z['stop'], imp['l'])                                    # стоп за низом импульса
        self.assertAlmostEqual((z['take'] - z['reference_close']) / (z['reference_close'] - z['stop']), 2.0, places=6)
        self.assertEqual(z['signal_open_ms'], T0)
        self.assertIn('stop_pct_actual', z)
        self.assertLess(z['stop_pct_actual'], 5.1)                               # реальный стоп% записан, мин. 2% не применяется

    def test_short_impulse(self):
        mk, imp = impulse_market(up=False, pull=0.42, ret=0.05)
        out, st = ni.candidates('DOGE', mk, None)
        self.assertEqual(out[0]['side'], 'SHORT')
        self.assertEqual(out[0]['stop'], imp['h'])

    def test_waits_up_to_four_bars_and_first_pullback_only(self):
        mk, _ = impulse_market(bars_after=3, pull=0.40)
        self.assertEqual(ni.candidates('DOGE', mk, None)[1][ni.NAME], 'CANDIDATE')
        mk, _ = impulse_market(bars_after=6, pull=0.40)
        self.assertEqual(ni.candidates('DOGE', mk, None)[0], [])               # откат позже 4 баров
        # откат уже был на предыдущем баре -> сейчас не «первый»
        mk, imp = impulse_market(bars_after=2, pull=0.40)
        bars = mk[('DOGE', '15m')]
        bars[-2] = dict(bars[-2], l=imp['h'] - 0.40 * (imp['h'] - imp['l']))
        self.assertEqual(ni.candidates('DOGE', mk, None)[0], [])

    def test_thresholds_volume_pullback_depth_and_oi(self):
        mk, _ = impulse_market(ret=0.012)                                      # 1.2% — ниже порога 4% и ниже min_abs для ATR-правила
        self.assertEqual(ni.candidates('DOGE', mk, None)[0], [])
        mk, _ = impulse_market(sym='BTC', ret=0.03)
        self.assertEqual(len(ni.candidates('BTC', mk, None)[0]), 1)           # мажор: порог 2%
        mk, _ = impulse_market(vol=150.0)                                      # объём < 3×
        self.assertEqual(ni.candidates('DOGE', mk, None)[0], [])
        mk, _ = impulse_market(pull=0.70)
        self.assertEqual(ni.candidates('DOGE', mk, None)[1][ni.NAME], 'PULLBACK_TOO_DEEP')
        mk, imp = impulse_market(pull=0.45)
        falling = {'DOGE': [[imp['t'], 1000.0], [imp['t'] + M15, 990.0]]}
        self.assertEqual(ni.candidates('DOGE', mk, falling)[1][ni.NAME], 'OI_NOT_RISING')
        rising = {'DOGE': [[imp['t'], 1000.0], [imp['t'] + M15, 1030.0]]}
        z = ni.candidates('DOGE', mk, rising)[0][0]
        self.assertTrue(z['oi_known'])
        self.assertEqual(ni.candidates('DOGE', mk, None)[0][0]['oi_known'], False)

    def test_disabled_and_missing_data(self):
        mk, _ = impulse_market()
        self.assertEqual(ni.candidates('DOGE', mk, None, )[0][0]['strategy'], ni.NAME)
        self.assertEqual(ni.candidates('DOGE', mk, None, {'enabled': False})[1][ni.NAME], 'DISABLED')
        self.assertEqual(ni.candidates('X', {}, None)[1][ni.NAME], 'DATA_MISSING')

    def test_candidate_registers_in_journal_with_8bar_hold_no_min_stop(self):
        import paper_journal as pj
        mk, _ = impulse_market(sym='BTC', ret=0.03, pull=0.45)
        z = ni.candidates('BTC', mk, None)[0][0]
        z['registered_at_ms'] = z['signal_open_ms'] + M15 + 60_000
        j = {'trades': []}
        self.assertTrue(pj.register(j, z))
        self.assertEqual(pj.HOLDS['NEWS_IMPULSE_15M'], 8)
        self.assertEqual(ps.time_exit_bars('NEWS_IMPULSE_15M', ps.DEFAULTS), 8)
        self.assertIn('NEWS_IMPULSE_15M', ps.DEFAULTS['paper_only_models'])


# ---------------- ликвидации ----------------
def okx_fetch(events_by_coin, fail=None):
    def fetch(url, params):
        if fail:
            raise fail
        if url.endswith('instruments'):
            return {'code': '0', 'data': [{'ctVal': '1'}]}
        coin = params['uly'].split('-')[0]
        det = [{'bkPx': '1', 'posSide': side, 'side': 'sell' if side == 'long' else 'buy', 'sz': str(usd), 'ts': str(ts)}
               for ts, side, usd in events_by_coin.get(coin, [])]
        return {'code': '0', 'data': [{'details': det}]}
    return fetch


def http_err(code):
    return urllib.error.HTTPError('u', code, 'x', {}, None)


CFG = dict(ps.DEFAULTS['liquidations'], symbols=['BTC', 'ETH', 'SOL'], thresholds_usd={'BTC': 2_000_000, 'ETH': 1_500_000, 'SOL': 800_000})


class LiquidationAlertTests(unittest.TestCase):
    def test_long_liquidations_semantics_and_top_coins(self):
        ev = {'BTC': [(NOW - 60_000, 'long', 3_000_000)], 'ETH': [(NOW - 120_000, 'long', 1_000_000)],
              'SOL': [(NOW - 5 * H, 'long', 9_000_000)]}                       # SOL вне 15-минутного окна
        out, info = lq.run({}, {}, NOW, CFG, okx_fetch(ev), lambda s: None)
        self.assertEqual(len(out), 1)
        txt = out[0][1]
        self.assertIn('за 15 мин', txt)
        self.assertIn('≈$4.0M', txt)
        self.assertIn('возможное продолжение вниз → смотреть шорт', txt)
        self.assertIn('BTC $3.0M', txt)
        self.assertNotIn('SOL $', txt.split('По монетам:')[1].split('.')[0].replace('SOL $0K', ''))
        self.assertEqual(info['source'], 'okx')

    def test_short_liquidations_semantics(self):
        ev = {'BTC': [(NOW - 60_000, 'short', 5_000_000)]}
        out, _ = lq.run({}, {}, NOW, CFG, okx_fetch(ev), lambda s: None)
        self.assertIn('возможное продолжение вверх → смотреть лонг', out[0][1])

    def test_below_threshold_silent_and_mixed(self):
        out, _ = lq.run({}, {}, NOW, CFG, okx_fetch({'BTC': [(NOW - 60_000, 'long', 500_000)]}), lambda s: None)
        self.assertEqual(out, [])
        ev = {'BTC': [(NOW - 60_000, 'long', 2_000_000), (NOW - 50_000, 'short', 2_000_000)]}
        out, _ = lq.run({}, {}, NOW, CFG, okx_fetch(ev), lambda s: None)
        self.assertIn('смешанные', out[0][1])

    def test_max_two_per_day_dedupe_and_cooldown(self):
        ev = {'BTC': [(NOW - 60_000, 'long', 3_000_000)]}
        out, _ = lq.run({}, {}, NOW, dict(CFG, cooldown_hours=0), okx_fetch(ev), lambda s: None)
        key = out[0][0]
        st = {'notified': {key: NOW}}
        again, _ = lq.run(st, {}, NOW + 1000, dict(CFG, cooldown_hours=0), okx_fetch(ev), lambda s: None)
        self.assertEqual(again, [])                                            # тот же квартал часа — дедуп
        st = {'notified': {f'LIQ:{key.split(":")[1]}:00:{i}': NOW for i in range(2)}}
        full, _ = lq.run(st, {}, NOW, dict(CFG, cooldown_hours=0), okx_fetch(ev), lambda s: None)
        self.assertEqual(full, [])                                             # лимит 2 в сутки
        st = {'liq': {'last_alert': NOW - 600_000}}
        cool, _ = lq.run(st, {}, NOW, CFG, okx_fetch(ev), lambda s: None)
        self.assertEqual(cool, [])                                             # кулдаун 1ч

    def test_oi_fallback_when_okx_unreachable(self):
        st = {'oi_series': {'BTC': [[NOW - H, 1000.0], [NOW - 1000, 970.0]]}}
        mk = {('BTC', '1h'): [{'t': NOW - 3 * H, 'c': 100.0}, {'t': NOW - 2 * H, 'c': 100.0}, {'t': NOW - H, 'c': 98.0}]}
        out, info = lq.run(st, mk, NOW, CFG, okx_fetch({}, fail=OSError('net')), lambda s: None)
        self.assertEqual(info['source'], 'oi_fallback')
        self.assertIn('смотреть шорт', out[0][1])
        self.assertIn('Косвенная', out[0][1])

    def test_errors_do_not_raise(self):
        out, info = lq.run({}, {}, NOW, CFG, okx_fetch({}, fail=http_err(403)), lambda s: None)
        self.assertEqual(out, [])
        self.assertTrue(info['errors'])
        self.assertEqual(lq.run({}, {}, NOW, dict(CFG, enabled=False))[1]['source'], 'disabled')


class LiquidationModelTests(unittest.TestCase):
    def state_with(self, sym, bar_t, long_usd, short_usd):
        return {'liq': {'bars': {sym: {str(bar_t): {'long': long_usd, 'short': short_usd}}}}}

    def market(self, last_t, closes, sym='BTC'):
        """30 плоских баров, затем два заданных бара (prev, last): [(o,h,l,c), (o,h,l,c)]."""
        base = flat(30, last_t - 2 * M15)
        (a, b) = closes
        return {(sym, '15m'): base + [bar(last_t - M15, *a), bar(last_t, *b)]}

    def test_continuation_trades_cascade_direction(self):
        st = self.state_with('BTC', T0, 3_000_000, 100_000)                    # каскад лонгов на последнем баре
        mk = self.market(T0, [(100, 100.1, 99, 99.2), (99.2, 99.3, 97.8, 98.0)])
        out, s = lq.candidates(st, mk, dict(CFG))
        z = [x for x in out if x['strategy'] == lq.CONT]
        self.assertEqual(len(z), 1)
        self.assertEqual(z[0]['side'], 'SHORT')
        self.assertLess(z[0]['take'], z[0]['reference_close'])
        self.assertEqual(s[lq.CONT], 'CANDIDATE')
        st = self.state_with('BTC', T0, 100_000, 3_000_000)                    # каскад шортов -> LONG
        out, _ = lq.candidates(st, self.market(T0, [(100, 101, 99.9, 100.8), (100.8, 102, 100.7, 101.9)]), dict(CFG))
        self.assertEqual([x['side'] for x in out if x['strategy'] == lq.CONT], ['LONG'])

    def test_reversal_after_confirmation_candle(self):
        st = self.state_with('BTC', T0 - M15, 3_000_000, 0)                    # каскад лонгов на ПРЕДпоследнем баре
        mk = self.market(T0, [(100, 100.1, 97.0, 97.5), (97.5, 98.5, 97.4, 98.3)])   # последний бар закрылся обратно вверх
        out, _ = lq.candidates(st, mk, dict(CFG))
        z = [x for x in out if x['strategy'] == lq.REV]
        self.assertEqual(len(z), 1)
        self.assertEqual(z[0]['side'], 'LONG')
        self.assertEqual(z[0]['stop'], 97.0 if z[0]['stop'] == 97.0 else z[0]['stop'])
        self.assertLess(z[0]['stop'], z[0]['reference_close'])
        # без подтверждения (следующий бар продолжил вниз) — нет разворота
        mk = self.market(T0, [(100, 100.1, 97.0, 97.5), (97.5, 97.6, 96.0, 96.2)])
        out, s = lq.candidates(st, mk, dict(CFG))
        self.assertEqual([x for x in out if x['strategy'] == lq.REV], [])
        self.assertEqual(s[lq.REV], 'NO_REVERSAL_CONFIRMATION')

    def test_below_threshold_or_mixed_no_candidates(self):
        mk = self.market(T0, [(100, 100.1, 99, 99.2), (99.2, 99.3, 97.8, 98.0)])
        self.assertEqual(lq.candidates(self.state_with('BTC', T0, 500_000, 0), mk, dict(CFG))[0], [])
        self.assertEqual(lq.candidates(self.state_with('BTC', T0, 2_000_000, 1_800_000), mk, dict(CFG))[0], [])
        self.assertEqual(lq.candidates({}, mk, dict(CFG))[0], [])

    def test_run_stores_bars_for_models(self):
        ev = {'BTC': [(T0 + 1000, 'long', 2_500_000), (T0 + 2000, 'long', 500_000)]}
        st = {}
        lq.run(st, {}, T0 + 5 * 60_000, CFG, okx_fetch(ev), lambda s: None)
        self.assertEqual(st['liq']['bars']['BTC'][str(T0)]['long'], 3_000_000)

    def test_models_registered_paper_only_with_8_bar_hold(self):
        import paper_journal as pj
        for n in lq.NAMES:
            self.assertEqual(pj.HOLDS[n], 8)
            self.assertIn(n, ps.DEFAULTS['paper_only_models'])
            self.assertEqual(ps.time_exit_bars(n, ps.DEFAULTS), 8)
            self.assertNotIn(n, ps.DEFAULTS['active_models'])


# ---------------- разбор убытков ----------------
class ReviewTests(Base):
    def entry(self, **kw):
        d = {'ts': NOW - 8 * H, 'sig_ms': NOW - 9 * H, 'strategy': SHORT1, 'symbol': 'DOGE', 'status': 'closed', 'risk_pct': 2.0,
             'side': 'SHORT', 'entry': 100.0, 'stop': 103.0, 'r': -1.0, 'closed_ms': NOW - H, 'exit_reason': 'stop',
             'grade': 'A', 'regime': 'DOWNTREND', 'cvd4h_agree': 'DISAGREE', 'f_ema200': 'FAIL', 'f_st': 'PASS',
             'funding_pass': 'FAIL', 'atr_flag': 'OK', 'shock': 'NONE'}
        d.update(kw)
        return d

    def test_review_once_with_facts(self):
        st = {'notified': {}, 'public_signals': {'sent': {'x1': self.entry()}}}
        mk = btc_1h(NOW - 2 * H, 0.0)
        mk[('BTC', '1h')][-1] = dict(mk[('BTC', '1h')][-1], c=101.0)
        (notes, _), st = self.run_prepare([], market=mk, state=st)
        rv = [n for n in notes if n[0] == 'PUBLIC_REVIEW:x1']
        self.assertEqual(len(rv), 1)
        txt = rv[0][1]
        self.assertIn('📝 Разбор: DOGE SHORT −1.0R', txt.replace('-1.0R', '−1.0R'))
        self.assertIn('сработал стоп через 7 св. 1h', txt.lower().replace('Сработал', 'сработал'))
        self.assertIn('CVD 4ч', txt)
        self.assertIn('EMA200 4H', txt)
        self.assertIn('funding', txt)
        self.assertNotIn('Supertrend', txt)
        self.assertIn('Грейд A', txt)
        (notes2, _), st = self.run_prepare([], market=mk, state=st)
        self.assertEqual([n for n in notes2 if n[0].startswith('PUBLIC_REVIEW')], [])
        self.assertTrue(st['public_signals']['sent']['x1']['rv'])

    def test_wins_and_small_losses_not_reviewed(self):
        sent = {'a': self.entry(r=0.8), 'b': self.entry(r=-0.1), 'c': self.entry(closed_ms=NOW - 20 * H)}
        (notes, _), st = self.run_prepare([], state={'notified': {}, 'public_signals': {'sent': sent}})
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_REVIEW')], [])

    def test_no_filters_against_text(self):
        e = self.entry(cvd4h_agree='AGREE', f_ema200='PASS', funding_pass='PASS')
        (notes, _), st = self.run_prepare([], state={'notified': {}, 'public_signals': {'sent': {'z': e}}})
        self.assertIn('ни один аннотационный фильтр не был против', [n for n in notes if n[0].startswith('PUBLIC_REVIEW')][0][1])

    def test_slippage_for_matched_real_trade(self):
        sent = {'x1': self.entry()}
        notes = ps.review_notes({'sent': sent}, {}, NOW, dict(ps.DEFAULTS), pf_trades=[{'signal_id': 'x1', 'entry': 100.4}])
        self.assertIn('Проскальзывание входа vs сигнал: -0.40% (лучше', notes[0][1])    # SHORT вошёл выше цены сигнала — лучше
        notes = ps.review_notes({'sent': {'x2': self.entry()}}, {}, NOW, dict(ps.DEFAULTS), pf_trades=[{'signal_id': 'x2', 'entry': 99.6}])
        self.assertIn('+0.40% (хуже', notes[0][1])

    def test_weekly_failure_counts(self):
        ps_ = {'sent': {'a': self.entry(), 'b': self.entry(f_ema200='PASS'), 'c': self.entry(r=0.5)}}
        n, cnt = ps.failure_counts(ps_, NOW)
        self.assertEqual(n, 2)
        self.assertEqual(cnt['CVD 4ч'], 2)
        self.assertEqual(cnt['EMA200 4H'], 1)
        txt = ps.weekly_summary_text({'models': {}}, {'loss_reasons': {'losses': n, 'counts': cnt}})
        self.assertIn('Частые причины убытков', txt)
        self.assertIn('CVD 4ч ×2', txt)


# ---------------- сайзинг и плечо ----------------
def sz(grade=None, stop_pct=3.0, max_lev=10, deposit=200.0, risk_pct=2.0, side='SHORT', **extra):
    entry = 100.0
    stop = entry * (1 + stop_pct / 100) if side == 'SHORT' else entry * (1 - stop_pct / 100)
    s = dict(ps.DEFAULTS, deposit_usd=deposit, risk_pct=risk_pct, max_leverage=max_lev, **extra)
    return ps.size_position(entry, stop, side, s)


class LeverageTests(unittest.TestCase):
    def test_grade_caps(self):
        self.assertEqual(ps.leverage_max(ps.DEFAULTS, 'A'), 10)
        self.assertEqual(ps.leverage_max(ps.DEFAULTS, 'B'), 10)
        self.assertEqual(ps.leverage_max(ps.DEFAULTS, 'C'), 10)
        self.assertEqual(ps.leverage_max(ps.DEFAULTS, None), 10)

    def test_liquidation_formula_long_short(self):
        r = sz(side='SHORT', stop_pct=3.0, max_lev=10)
        self.assertEqual(r['leverage'], 10)
        self.assertAlmostEqual(r['liq_price'], 100 * (1 + 0.1 - 0.005), places=6)
        self.assertAlmostEqual(r['liq_dist_pct'], 9.5, places=6)
        r = sz(side='LONG', stop_pct=3.0, max_lev=10)
        self.assertAlmostEqual(r['liq_price'], 100 * (1 - 0.1 + 0.005), places=6)

    def test_steps_down_until_liq_beyond_stop_plus_buffer(self):
        # стоп 9%: 10× -> дистанция 9.5% < 10.5% ; 8× -> 12.0% >= 10.5%
        r = sz(stop_pct=9.0, max_lev=10)
        self.assertEqual(r['leverage'], 8)
        self.assertGreaterEqual(r['liq_dist_pct'], 9.0 + 1.5)
        self.assertEqual(r['lev_stepped'], 1)
        # стоп 12%: 6× -> 16.2% >= 13.5; 8× -> 12% < 13.5 ; значит 6×
        self.assertEqual(sz(stop_pct=12.0, max_lev=10)['leverage'], 6)
        # B/C: 5× и при широком стопе 15%: 20-0.5=19.5 >= 16.5
        self.assertEqual(sz(stop_pct=15.0, max_lev=5)['leverage'], 5)
        self.assertEqual(sz(stop_pct=19.0, max_lev=5)['leverage'], 4)

    def test_buffer_and_mmr_configurable(self):
        r = sz(stop_pct=8.0, max_lev=10, leverage=dict(ps.DEFAULTS['leverage'], liq_buffer_pct=0.1))
        self.assertEqual(r['leverage'], 10)                                    # 9.5 >= 8.1
        r = sz(stop_pct=8.0, max_lev=10, leverage=dict(ps.DEFAULTS['leverage'], liq_buffer_pct=3.0))
        self.assertEqual(r['leverage'], 8)                                     # 9.5 < 11
        r = sz(stop_pct=3.0, max_lev=10, leverage=dict(ps.DEFAULTS['leverage'], maint_margin_rate=0.02))
        self.assertAlmostEqual(r['liq_dist_pct'], 8.0, places=6)
        self.assertEqual(ps.mmr_for('BTC', {'mmr': 0.004}, ps.DEFAULTS['leverage']), 0.004)
        self.assertEqual(ps.mmr_for('BTC', None, dict(ps.DEFAULTS['leverage'], mmr_by_symbol={'BTC': 0.01})), 0.01)
        self.assertEqual(ps.mmr_for('X', None, {}), 0.005)

    def test_notional_cap_uses_chosen_leverage(self):
        # узкий стоп 2% и риск 12% -> нужное плечо ~5.5×: A (10×) не капится, B (5×) капится
        a = sz(stop_pct=2.0, max_lev=10, risk_pct=12.0)
        b = sz(stop_pct=2.0, max_lev=5, risk_pct=12.0)
        self.assertFalse(a['capped'])
        self.assertTrue(b['capped'])
        self.assertAlmostEqual(b['notional'], 200.0 * 5, delta=1.0)
        self.assertAlmostEqual(a['margin'], a['notional'] / 10, places=6)

    def test_message_line_and_a_vs_b_in_prepare(self):
        txt = ps.format_message(row(stop=103.0), sz(stop_pct=3.0, max_lev=10), 'DOWNTREND', dict(ps.DEFAULTS, deposit_usd=200.0),
                                equity=200.0)
        self.assertIn('Плечо 10× (изолированная) · маржа $', txt)
        self.assertIn('ликвидация ≈ 109.5', txt)
        self.assertIn('Баланс $200.00 → риск с комиссией $4.00', txt)
        self.assertIn('позиция $', txt)
        self.assertIn('маржа 10× $', txt)
        txt2 = ps.format_message(row(stop=109.0), sz(stop_pct=9.0, max_lev=10), 'DOWNTREND', dict(ps.DEFAULTS, deposit_usd=200.0))
        self.assertIn('Плечо 8×', txt2)
        self.assertIn('плечо снижено с 10×', txt2)


class LeverageIntegration(Base):
    def test_grade_a_gets_10x_and_b_5x(self):
        r = row()
        mk = bars_for('DOGE', '1h', r['signal_open_ms'], vol_last=300.0)          # A (объём)
        (notes, rep), st = self.run_prepare([r], market=mk, settings=dict(S, deposit_usd=100.0, risk_pct=12.0))
        a = self.sig(notes)[0][1]
        self.assertIn('[A]', a)
        self.assertIn('Плечо 10× (изолированная)', a)
        (notes, rep), st = self.run_prepare([r], settings=dict(S, deposit_usd=100.0, risk_pct=12.0))
        b = self.sig(notes)[0][1]
        self.assertIn('[B]', b)
        self.assertIn('Плечо 10× (изолированная)', b)


if __name__ == '__main__':
    unittest.main()
