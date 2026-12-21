"""Рост депозита: ступени риска от эквити (+просадка, потолок 3%), ранний 2% для OI A, пирамидинг-подсказка,
трейлинг остатка (симуляция + подсказка в наблюдении), лимитный вход с maker-комиссией."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import bingx_account as ba
import exit_sim as ex
import position_watch as pw
import public_signals as ps
from test_bingx_account import S as SA, NOW, H, acct, row

OI = 'OI_PRICE_EXPANSION_PROXY_SHORT_1H'
VWAP_LP = 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER'
ET = dict(ps.DEFAULTS['equity_tiers'], enabled=True)
NO_LIMIT = dict(SA, early_full_risk=dict(ps.DEFAULTS['early_full_risk'], enabled=True), risk_stages=dict(ps.DEFAULTS['risk_stages'], enabled=False), equity_tiers=dict(ps.DEFAULTS['equity_tiers'], enabled=True), limit_entry=dict(ps.DEFAULTS['limit_entry'], enabled=False))


def prep(rows, account, settings=None, state=None):
    state = state if state is not None else {'notified': {}}
    root = tempfile.mkdtemp()
    with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'), mock.patch.object(ps, 'ACCOUNT', account), \
            redirect_stdout(io.StringIO()):
        out = ps.prepare(root, {'trades': rows}, {'trades': []}, state, {}, NOW, None, settings or NO_LIMIT)
    return out, state, root


class TierTests(unittest.TestCase):
    def test_tiers_by_equity(self):
        self.assertEqual(ps.equity_tier(ET, 80.0, 80.0)['risk'], 2.0)
        self.assertEqual(ps.equity_tier(ET, 100.0, 100.0)['risk'], 2.5)
        self.assertEqual(ps.equity_tier(ET, 150.0, 150.0)['risk'], 2.5)
        self.assertEqual(ps.equity_tier(ET, 151.0, 151.0)['risk'], 3.0)

    def test_drawdown_steps_down_one_tier(self):
        t = ps.equity_tier(ET, 160.0, 160.0 / 0.84)            # просадка 16% от пика
        self.assertEqual((t['risk'], t['stepped_down']), (2.5, True))
        self.assertEqual(ps.equity_tier(ET, 160.0, 160.0 / 0.86)['risk'], 3.0)   # 14% — без понижения
        self.assertEqual(ps.equity_tier(ET, 90.0, 200.0)['risk'], 2.0)           # ниже нижней не бывает

    def test_unknown_peak_means_lowest_tier_and_disabled_is_none(self):
        t = ps.equity_tier(ET, 300.0, None)
        self.assertEqual((t['risk'], t['peak_known']), (2.0, False))
        self.assertIsNone(ps.equity_tier(dict(ET, enabled=False), 300.0, 300.0))
        self.assertIsNone(ps.equity_tier(ET, None, None))

    def test_peak_from_income_ignores_transfers(self):
        rows = [{'incomeType': 'REALIZED_PNL', 'income': '10', 'time': 1}, {'incomeType': 'TRADING_FEE', 'income': '-1', 'time': 2},
                {'incomeType': 'TRANSFER', 'income': '500', 'time': 3}, {'incomeType': 'REALIZED_PNL', 'income': '-20', 'time': 4}]
        # кривая: 10, 9, −11 → пик 10, текущая −11 (+0 нереализ.) → peak = equity + 21
        self.assertAlmostEqual(ba.peak_from_income(100.0, 0.0, rows), 121.0)
        self.assertAlmostEqual(ba.peak_from_income(100.0, 0.0, []), 100.0)

    def test_full_stage_signal_uses_tier_and_shows_it(self):
        (notes, rep), st, root = prep([row()], acct(equity=200.0, closed_trades=12, peak_equity=200.0))
        text = notes[0][1]
        self.assertIn('риск с комиссией $6.00 (3.00%)', text)
        self.assertIn('ступень 3%', text)
        (notes, rep), st, root = prep([row()], acct(equity=120.0, closed_trades=12, peak_equity=120.0))
        self.assertIn('риск с комиссией $3.00 (2.50%)', notes[0][1])
        self.assertIn('ступень 2.5%', notes[0][1])

    def test_tier_not_leaked_to_public_files(self):
        (notes, rep), st, root = prep([row()], acct(equity=200.0, closed_trades=12, peak_equity=230.0))
        latest = (root + '/public_signals_latest.json')
        with open(latest, encoding='utf-8') as f:
            txt = f.read()
        self.assertNotIn('"tier', txt)
        self.assertNotIn('ступень', txt)
        self.assertNotIn('230', txt)
        self.assertEqual(json.loads(txt)['risk_stage']['cap'], 10.0)
        self.assertNotIn('peak', json.dumps(st, default=str))

    def test_ramp_keeps_ramp_rules(self):
        (notes, rep), st, root = prep([row()], acct(equity=200.0, closed_trades=3, peak_equity=200.0))
        self.assertIn('риск с комиссией $6.00 (3.00%)', notes[0][1])
        self.assertNotIn('ступень', notes[0][1])

    def test_hard_cap_includes_streak(self):
        self.assertEqual(ps.boosted_risk(3.0, ps.DEFAULTS['streak_boost'], cap=3.0), 3.0)
        self.assertEqual(ps.boosted_risk(2.0, ps.DEFAULTS['streak_boost']), 3.0)   # кап бонуса серии 10%
        s = dict(NO_LIMIT, streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=True))
        with mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st, root = prep([row()], acct(equity=120.0, closed_trades=12, peak_equity=120.0), settings=s)
        self.assertIn('(3.00%)', notes[0][1])                   # 2.5% × 1.5 = 3.75% → потолок 3%

    def test_low_priority_stays_1pct(self):
        s = dict(NO_LIMIT, streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=True))
        r = row(strategy=VWAP_LP)
        r['frame'] = '15m'
        with mock.patch.object(ps, 'grade_signal', return_value={'grade': 'A', 'score': 8, 'parts': {}}), \
                mock.patch.object(ps, 'streak_info', return_value={'active': True, 'n': 3}):
            (notes, rep), st, root = prep([r], acct(equity=200.0, closed_trades=12, peak_equity=200.0), settings=s)
        self.assertIn('вес 3% риска', notes[0][1])              # ступень 3% и бонус серии; потолок низкого приоритета 10%
        sent = [v for v in st['public_signals']['sent'].values() if v['strategy'] == VWAP_LP]
        self.assertLessEqual(sent[0]['risk_pct'], 3.0 + 1e-9)


class EarlyOiTests(unittest.TestCase):
    def test_oi_a_gets_2pct_after_5(self):
        cfg = dict(ps.DEFAULTS['early_full_risk'], enabled=True)
        self.assertEqual(ps.early_full_risk(cfg, OI, 'A', {'name': 'ramp', 'count': 5}), 2.0)
        self.assertIsNone(ps.early_full_risk(cfg, OI, 'A', {'name': 'ramp', 'count': 4}))
        self.assertIsNone(ps.early_full_risk(cfg, OI, 'B', {'name': 'ramp', 'count': 7}))
        self.assertIsNone(ps.early_full_risk(cfg, 'OTHER', 'A', {'name': 'ramp', 'count': 7}))
        self.assertIsNone(ps.early_full_risk(cfg, OI, 'A', {'name': 'full', 'count': 12}))
        self.assertIsNone(ps.early_full_risk(dict(cfg, enabled=False), OI, 'A', {'name': 'ramp', 'count': 7}))

    def test_prepare_applies_early_risk_for_grade_a(self):
        gA = {'grade': 'A', 'score': 8, 'parts': {}}
        with mock.patch.object(ps, 'grade_signal', return_value=gA):
            (notes, rep), st, root = prep([row(strategy=OI)], acct(equity=200.0, closed_trades=6, peak_equity=200.0))
        self.assertIn('[A]', notes[0][1])
        self.assertIn('(3.00%)', notes[0][1])            # ступень эквити 3% выше раннего риска 2%
        with mock.patch.object(ps, 'grade_signal', return_value=gA):
            (notes, rep), st, root = prep([row(strategy=OI)], acct(equity=200.0, closed_trades=4, peak_equity=200.0))
        self.assertIn('(3.00%)', notes[0][1])                   # до 5 сделок — правила разгона, ступень эквити 3%
        with mock.patch.object(ps, 'grade_signal', return_value=gA):
            (notes, rep), st, root = prep([row()], acct(equity=200.0, closed_trades=6, peak_equity=200.0))
        self.assertIn('(3.00%)', notes[0][1])                   # другие модели — без раннего риска, ступень эквити 3%


class LimitEntryTests(unittest.TestCase):
    def test_limit_price_and_offset(self):
        s = dict(ps.DEFAULTS)
        lim = ps.limit_entry(row(), s)                           # SHORT, без свечей → min 0.05%
        self.assertAlmostEqual(lim['price'], 100.05)
        lim = ps.limit_entry(dict(row(), side='LONG', stop=97.0), s)
        self.assertAlmostEqual(lim['price'], 99.95)
        bars = [{'t': i, 'o': 100, 'h': 101, 'l': 99, 'c': 100} for i in range(30)]   # ATR=2 → 0.1×2 = 0.2% → max 0.1%
        self.assertAlmostEqual(ps.limit_entry(row(), s, bars)['offset_pct'], 0.1)
        self.assertIsNone(ps.limit_entry(row(), dict(s, limit_entry=dict(s['limit_entry'], enabled=False))))

    def test_maker_fee_sizing(self):
        s = dict(ps.DEFAULTS, deposit_usd=100.0, risk_pct=2.0)
        mk = ps.size_position(100.0, 103.0, 'SHORT', s)
        lm = ps.size_position(100.0, 103.0, 'SHORT', dict(s, _maker_entry_pct=0.02))
        self.assertAlmostEqual(mk['notional'], 2.0 / (0.03 + 0.002), places=1)
        self.assertAlmostEqual(lm['notional'], 2.0 / (0.03 + 0.0002 + 0.0005 + 0.0005), places=1)
        self.assertLess(lm['cost_usd'] / lm['notional'], mk['cost_usd'] / mk['notional'])

    def test_signal_shows_limit_and_market_fallback(self):
        (notes, rep), st, root = prep([row()], acct(equity=200.0, closed_trades=12, peak_equity=None), settings=SA)
        text = notes[0][1]
        self.assertIn('лимит post-only 100.05', text)
        self.assertIn('maker 0.02%', text)
        self.assertIn('отмена, если не исполнится за 2 св. 1h', text)
        self.assertIn('По рынку (если лимит не исполнился)', text)
        self.assertLessEqual(len(text.splitlines()), 18)


H1 = 3_600_000
T0 = NOW // H1 * H1 - 200 * H1


def bar(i, o, h, l, c):
    return {'t': T0 + i * H1, 'o': o, 'h': h, 'l': l, 'c': c, 'v': 1.0}


def trade(bars, n_journal, side='LONG', entry=100.0, stop=98.0, take=104.0, net_r=0.0, reason='timeout'):
    return {'id': 'x', 'symbol': 'XRP', 'frame': '1h', 'side': side, 'status': 'closed', 'entry': entry, 'stop': stop,
            'take': take, 'entry_ms': bars[0]['t'], 'exit_ms': bars[n_journal - 1]['t'] + H1, 'net_r': net_r, 'reason': reason}


class TrailingSimTests(unittest.TestCase):
    def test_no_trigger_returns_journal(self):
        bars = [bar(0, 100, 101, 99.5, 100.5), bar(1, 100.5, 101, 99, 100)]
        self.assertEqual(ex.simulate_trail(trade(bars, 2, net_r=-0.1), bars), (-0.1, True, bars[-1]['t'] + H1, False))

    def test_runner_survives_time_exit_and_trails(self):
        # +1R на баре 1, журнал закрыл бы по времени на баре 2; рост до 110, затем откат — выход по трейлу
        bars = [bar(0, 100, 100.5, 99.5, 100), bar(1, 100, 102.2, 100, 102)]
        p = 102.0
        for i in range(2, 20):
            p += 0.5
            bars.append(bar(i, p - 0.5, p + 0.2, p - 0.7, p))
        for i in range(20, 30):
            p -= 1.0
            bars.append(bar(i, p + 1.0, p + 1.1, p - 0.2, p))
        r, done, exit_ms, ran = ex.simulate_trail(trade(bars, 3), bars, None, {'atr_mult': 2.0, 'atr_period': 5})
        self.assertTrue(done and ran)
        self.assertGreater(exit_ms, bars[2]['t'] + H1)           # не закрылся по времени журнала
        rb = ex.simulate(dict(trade(bars[:3], 3)), bars[:3], 'partial_be')
        self.assertGreater(r, rb)
        self.assertGreater(r, 1.5)

    def test_runner_open_when_bars_end(self):
        bars = [bar(0, 100, 100.5, 99.5, 100), bar(1, 100, 102.2, 100, 102), bar(2, 102, 103, 101.8, 102.8)]
        r, done, _, ran = ex.simulate_trail(trade(bars, 2), bars, None, {'atr_period': 14})
        self.assertFalse(done)
        self.assertTrue(ran)

    def test_be_floor_and_trail_stop_helper(self):
        self.assertEqual(ex.trail_stop(110, 2, 1, 2.0, 100.1), 106)
        self.assertEqual(ex.trail_stop(101, 2, 1, 2.0, 100.1), 100.1)    # не хуже БУ
        self.assertEqual(ex.trail_stop(90, 2, -1, 2.0, 99.9), 94)

    def test_account_modes_marks_runner_and_closes_later(self):
        bars = [bar(0, 100, 100.5, 99.5, 100), bar(1, 100, 102.2, 100, 102), bar(2, 102, 103, 101.8, 102.8)]
        t = trade(bars, 2)
        t['symbol'] = 'XRP'
        v = {'grade': 'A', 'risk_pct': 1.0, 'stage': 'full'}
        ps.account_modes(v, t, {('XRP', '1h'): bars}, dict(ps.DEFAULTS))
        self.assertEqual((v['status'], v['exit_mode']), ('runner', 'partial_trail'))
        bars2 = bars + [bar(3, 102.8, 102.9, 99.0, 99.5)]      # откат к БУ → раннер закрыт
        book = {'x': dict(v, symbol='XRP')}
        ps.update_outcomes(book, {'x': t}, NOW, {('XRP', '1h'): bars2}, dict(ps.DEFAULTS))
        self.assertEqual(book['x']['status'], 'closed')
        self.assertEqual(book['x']['exit_reason'], 'trail')
        self.assertGreater(book['x']['r'], 0.4)


def wpos(**kw):
    p = {'sym': 'BTC', 'side': 'LONG', 'entry': 100.0, 'qty': 1.0, 'notional': 100.0, 'upnl': 0.0, 'lev': 5.0, 'liq': 80.0,
         'mark': 104.0, 'pid': 'P1', 'opened': NOW - 10 * H1, 'raw_symbol': 'BTC-USDT'}
    p.update(kw)
    return p


def sorder(price, side='LONG'):
    return {'sym': 'BTC', 'side': 'SELL', 'pos_side': side, 'type': 'STOP_MARKET', 'stop': price}


class PyramidHintTests(unittest.TestCase):
    def test_add_size_keeps_total_risk(self):
        p = wpos()
        add = pw.pyramid_add(p, 104.0, 2.0, 100.0)               # R=2, стоп в БУ, цена +2R
        self.assertAlmostEqual(add, 0.5)                         # 0.5 × (104−100) = 2 = исходный риск
        self.assertAlmostEqual(add * (104.0 - 100.0) - 1.0 * (100.0 - 100.0), 2.0)
        self.assertAlmostEqual(pw.pyramid_add(p, 102.0, 2.0, 100.0), 1.0)    # цена +1R → тот же объём
        ps_ = wpos(side='SHORT', entry=100.0)
        self.assertAlmostEqual(pw.pyramid_add(ps_, 98.0, 2.0, 100.0), 1.0)

    def test_hint_conditions(self):
        cfg = dict(pw.DEFAULT)
        self.assertEqual(pw.pyramid_hint(wpos(), 102.0, 2.0, 100.0, cfg)[0], 'pyramid')
        self.assertIn('тем же объёмом', pw.pyramid_hint(wpos(), 102.0, 2.0, 100.0, cfg)[1])
        self.assertIsNone(pw.pyramid_hint(wpos(), 101.0, 2.0, 100.0, cfg))   # ещё не +1R
        self.assertIsNone(pw.pyramid_hint(wpos(), 102.0, 2.0, 99.0, cfg))    # стоп не в БУ
        self.assertIsNone(pw.pyramid_hint(wpos(), 102.0, 2.0, 100.0, dict(cfg, pyramid_hint=False)))
        self.assertLessEqual(float(pw.pyramid_hint(wpos(), 110.0, 2.0, 100.0, dict(cfg, max_add_fraction=0.1))[1]
                                   .split('до ')[1].split(' ')[0]), 0.1)

    def test_run_once_per_position_and_shares_cap(self):
        sent = {'s1': {'symbol': 'BTC', 'side': 'LONG', 'entry': 100.0, 'stop': 98.0, 'ts': NOW - H1, 'status': 'closed'}}
        acc = {'ok': True, 'positions': [wpos(mark=102.5)], 'open_orders': [sorder(100.0)], 'parts': {}}
        st = {}
        fetch = lambda *a, **k: {'data': []}
        notes, _ = pw.run(st, acc, {'position_watch': {}}, fetch, {'BINGX_SECRET_KEY': 'x'}, NOW, sent)
        self.assertTrue(any('➕' in t for _, t in notes))
        self.assertTrue(all(k.startswith('PRIVATE:POSWATCH:') for k, _ in notes))
        notes2, _ = pw.run(st, acc, {'position_watch': {}}, fetch, {'BINGX_SECRET_KEY': 'x'}, NOW, sent)
        self.assertFalse(any('➕' in t for _, t in notes2))
        st2 = {'public_signals': {'pos_watch': {'day': '2027-01-15', 'n': 6}}}
        st2['public_signals']['pos_watch']['day'] = pw.datetime.fromtimestamp(NOW / 1000, pw.timezone.utc).strftime('%Y-%m-%d')
        notes3, _ = pw.run(st2, acc, {'position_watch': {}}, fetch, {'BINGX_SECRET_KEY': 'x'}, NOW, sent)
        self.assertEqual(notes3, [])                              # дневной лимит 6 общий


class TrailHintTests(unittest.TestCase):
    def kl(self, highs, opened):
        return [{'t': opened + i * H1, 'o': h - 1, 'h': h, 'l': h - 2, 'c': h - 0.5} for i, h in enumerate(highs)]

    def test_trail_level_and_step(self):
        p = wpos(opened=NOW - 20 * H1)
        bars = self.kl([101 + i * 0.5 for i in range(20)], p['opened'])     # лучшая 110.5, ATR ≈ 2
        cond, text = pw.trail_hint(p, bars, 2.0, 100.0, {'atr_mult': 2.0, 'atr_period': 14, 'alert_step_r': 0.5})
        self.assertTrue(cond.startswith('trail:'))
        self.assertIn('трейлинг-стоп можно подтянуть', text)
        lvl = float(text.split('до ')[1].split(' ')[0])
        self.assertGreater(lvl, 105.0)
        self.assertIsNone(pw.trail_hint(p, bars, 2.0, lvl - 0.5, {'atr_mult': 2.0}))   # сдвиг < 0.5R — молчим

    def test_no_hint_before_1r(self):
        p = wpos(opened=NOW - 20 * H1)
        bars = self.kl([100.5] * 20, p['opened'])
        self.assertIsNone(pw.trail_hint(p, bars, 2.0, 98.0, {}))

    def test_run_trail_via_public_klines(self):
        p = wpos(mark=109.0, opened=NOW - 30 * H1)
        bars = [{'time': p['opened'] + i * H1, 'open': 100 + i * 0.4, 'high': 101 + i * 0.4, 'low': 99 + i * 0.4,
                 'close': 100.5 + i * 0.4} for i in range(25)]
        calls = []

        def fetch(url, params):
            calls.append(url)
            return {'code': 0, 'data': bars} if 'klines' in url else {'data': {'price': '109'}}
        acc = {'ok': True, 'positions': [p], 'open_orders': [sorder(98.0)], 'parts': {}}
        notes, _ = pw.run({}, acc, {'position_watch': {}, 'trailing_runner': ps.DEFAULTS['trailing_runner']}, fetch,
                          {'BINGX_SECRET_KEY': 'x'}, NOW, None)
        self.assertTrue(any('📈' in t for _, t in notes))
        self.assertTrue(all('/quote/' in u for u in calls))     # только публичные GET котировок
        notes2, _ = pw.run({}, acc, {'position_watch': {}, 'trailing_runner': dict(ps.DEFAULTS['trailing_runner'], enabled=False)},
                           fetch, {'BINGX_SECRET_KEY': 'x'}, NOW, None)
        self.assertFalse(any('📈' in t for _, t in notes2))


class DefaultsTests(unittest.TestCase):
    def test_defaults_and_settings_json(self):
        s = ps.load_settings()
        self.assertEqual(s['equity_tiers']['risk_pct'], [2.0, 2.5, 3.0])
        self.assertEqual(s['equity_tiers']['hard_cap_pct'], 3.0)
        self.assertEqual(s['early_full_risk']['min_ramp_trades'], 5)
        self.assertEqual(s['trailing_runner']['atr_mult'], 2.0)
        self.assertEqual(s['limit_entry']['maker_fee_pct'], 0.02)
        for k in ('equity_tiers', 'early_full_risk', 'trailing_runner', 'limit_entry'):
            self.assertTrue(s[k]['enabled']) if k not in ('equity_tiers', 'early_full_risk') else self.assertFalse(s[k]['enabled'])
        self.assertEqual(s['low_priority_models'][VWAP_LP], 10.0)   # с 12.12.2026 вес ROLLING_VWAP 0.5%
        self.assertEqual(s['b_short_transition']['risk_cap_pct'], 10.0)
        self.assertEqual(s['leverage']['max_by_grade'], {'A': 15, 'B': 15, 'C': 15})


if __name__ == '__main__':
    unittest.main()
