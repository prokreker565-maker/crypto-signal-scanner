"""Unit tests for BTC+ETH+SOL intrabar-verified kline-only live models (both sides):
  1) MR_VWAP_ADX_MEAN_1H   (batch100 f14 mr_vwap_adx_mean: z=1, vw=12, ADX14 < 25, SL 1.5x, 48h)
  2) C7S1_NAKED_POC_V2_1H  (cycle7_s1.t6 c7s1_naked_poc_v2: z=2.0, ER72 < 0.15, h0=0, SL 1.5x,
                           H=24 + flat at close of the 23:00 UTC bar)
"""
import json
import os
import random
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import paper_journal as pj
import public_signals as ps
import research_papers as rp

H1 = rp.H1
MR = rp.N_MR_VWAP_ADX
C7 = rp.N_C7_NAKED_POC
START = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
ROOT = os.path.join(os.path.dirname(__file__), '..')


def _make(n, seed, start=START):
    """Mean-reverting synthetic 1h series (deterministic)."""
    rng = random.Random(seed)
    bars, px, t, level = [], 100.0, start, 100.0
    for k in range(n):
        if k % 200 == 0:
            level = px
        ret = (level - px) * 0.02 / px + rng.gauss(0, 0.006)
        o = px
        c = px * (1 + ret)
        h = max(o, c) * (1 + abs(rng.gauss(0, 0.003)))
        l = min(o, c) * (1 - abs(rng.gauss(0, 0.003)))
        bars.append({'t': t, 'o': o, 'h': h, 'l': l, 'c': c, 'v': rng.uniform(50, 500)})
        px = c
        t += H1
    return bars


# (seed, index) of known signals found on the synthetic series
CASES = {
    (MR, 'LONG'): (0, 488),
    (MR, 'SHORT'): (0, 724),
    (C7, 'LONG'): (0, 497),
    (C7, 'SHORT'): (1, 585),
}


def _case(model, side):
    seed, i = CASES[(model, side)]
    bars = _make(800, seed)
    return bars, rp.Grid(bars), i


def _signal(model, g, i, cfg=None):
    if model == MR:
        return rp.signal_mr_vwap_adx(g, i, cfg or rp.DEFAULT['mr_vwap_adx_mean'])
    return rp.signal_c7_naked_poc(g, i, cfg or rp.DEFAULT['c7s1_naked_poc_v2'])


def _cand(model, sym, g, i):
    sig, why = _signal(model, g, i)
    if not sig:
        return None, why
    mc = rp.DEFAULT['mr_vwap_adx_mean' if model == MR else 'c7s1_naked_poc_v2']
    return rp._bes_candidate(model, sym, g, i, sig, mc)


class SignalTests(unittest.TestCase):
    def test_long_and_short_signals_both_models(self):
        for (model, side) in CASES:
            bars, g, i = _case(model, side)
            sig, why = _signal(model, g, i)
            self.assertEqual(why, 'SIGNAL', (model, side))
            self.assertEqual(sig['side'], side)

    def test_mr_exact_rules_tp_sl(self):
        for side in ('LONG', 'SHORT'):
            bars, g, i = _case(MR, side)
            cand, why = _cand(MR, 'BTC', g, i)
            self.assertEqual(why, 'CANDIDATE')
            px = g.c[i]
            vw = rp.vwap_n(g, i, 12)
            sd = rp.sigma_d(g, i)
            dev = (px / vw - 1.0) / sd
            self.assertLess(rp.adx_n(g, i, 14), 25.0)
            self.assertTrue(dev < -1.0 if side == 'LONG' else dev > 1.0)
            dist = abs(vw / px - 1.0)
            self.assertAlmostEqual(cand['take'], vw, places=9)          # fixed_take = 12h VWAP
            if side == 'LONG':
                self.assertAlmostEqual(cand['stop'], px * (1 - 1.5 * dist), places=9)
                self.assertLess(cand['stop'], px)
            else:
                self.assertAlmostEqual(cand['stop'], px * (1 + 1.5 * dist), places=9)
                self.assertGreater(cand['stop'], px)
            self.assertTrue(cand['fixed_take'])
            self.assertEqual(cand['max_hold_bars'], 48)
            self.assertEqual(cand['frame'], '1h')
            self.assertAlmostEqual(cand['reward_r'], 1 / 1.5, places=3)

    def test_c7_exact_rules_tp_sl_and_day23_exit(self):
        for side in ('LONG', 'SHORT'):
            bars, g, i = _case(C7, side)
            cand, why = _cand(C7, 'ETH', g, i)
            self.assertEqual(why, 'CANDIDATE')
            px = g.c[i]
            poc = rp.prev_day_poc(g, i)
            sd = rp.sigma_d(g, i)
            dev = (px / poc - 1.0) / sd
            self.assertLess(rp.er_n(g, i, 72), 0.15)
            self.assertTrue(dev < -2.0 if side == 'LONG' else dev > 2.0)
            hr = datetime.fromtimestamp(g.t(i) / 1000, timezone.utc).hour
            self.assertTrue(0 <= hr <= 20)
            dist = abs(poc / px - 1.0)
            self.assertAlmostEqual(cand['take'], poc, places=9)          # fixed_take = naked POC
            if side == 'LONG':
                self.assertAlmostEqual(cand['stop'], px * (1 - 1.5 * dist), places=9)
            else:
                self.assertAlmostEqual(cand['stop'], px * (1 + 1.5 * dist), places=9)
            # entry at open of hour hr+1 ... exit at close of the 23:00 UTC bar => 23-hr bars; H=24 never binds
            self.assertEqual(cand['max_hold_bars'], 23 - hr)
            self.assertEqual(cand['force_exit_utc'], 'DAY_23_UTC')
            self.assertTrue(cand['fixed_take'])

    def test_no_signal_cases(self):
        # MR: inside band when z is huge; not range when ADX max is 0
        bars, g, i = _case(MR, 'LONG')
        self.assertEqual(_signal(MR, g, i, dict(rp.DEFAULT['mr_vwap_adx_mean'], z=50.0))[1], 'INSIDE_BAND')
        self.assertEqual(_signal(MR, g, i, dict(rp.DEFAULT['mr_vwap_adx_mean'], adx_max=0.0))[1], 'NOT_RANGE')
        # MR: flat series -> no sigma / no deviation
        flat = [{'t': START + k * H1, 'o': 100.0, 'h': 100.0, 'l': 100.0, 'c': 100.0, 'v': 10.0} for k in range(500)]
        gf = rp.Grid(flat)
        self.assertIsNone(_signal(MR, gf, gf.n - 1)[0])
        # MR: too little history
        gs = rp.Grid(_make(100, 0))
        self.assertEqual(_signal(MR, gs, gs.n - 1)[1], 'NO_SIGMA')

        # C7: hour filter 21..23 UTC
        bars, g, i = _case(C7, 'LONG')
        hr = datetime.fromtimestamp(g.t(i) / 1000, timezone.utc).hour
        j = i + (21 - hr) if hr < 21 else i
        self.assertEqual(datetime.fromtimestamp(g.t(j) / 1000, timezone.utc).hour, 21)
        self.assertEqual(_signal(C7, g, j)[1], 'OUT_OF_HOURS')
        self.assertEqual(_signal(C7, g, i, dict(rp.DEFAULT['c7s1_naked_poc_v2'], z=50.0))[1], 'INSIDE_BAND')
        self.assertEqual(_signal(C7, g, i, dict(rp.DEFAULT['c7s1_naked_poc_v2'], er_max=0.0))[1], 'NOT_RANGE')
        # C7: POC already traded today -> no signal
        poc = rp.prev_day_poc(g, i)
        g2 = rp.Grid([dict(b) for b in bars])
        g2.l[i] = min(g2.l[i], poc)
        g2.h[i] = max(g2.h[i], poc)
        self.assertEqual(_signal(C7, g2, i)[1], 'POC_TOUCHED')

    def test_prev_day_poc_uses_previous_utc_day_only(self):
        bars = _make(800, 3)
        g = rp.Grid(bars)
        i = 600
        day0 = (g.t(i) // 86_400_000) * 86_400_000
        base = rp.prev_day_poc(g, i)
        self.assertIsNotNone(base)
        # changing today's bars must not change the POC
        g3 = rp.Grid([dict(b) for b in bars])
        for k in range(g3.n):
            if g3.t(k) >= day0:
                g3.h[k] *= 1.5
                g3.v[k] *= 10
        self.assertAlmostEqual(rp.prev_day_poc(g3, i), base, places=12)
        # POC lies inside previous day's range
        prev = [k for k in range(g.n) if day0 - 86_400_000 <= g.t(k) < day0]
        self.assertGreaterEqual(base, min(g.l[k] for k in prev))
        self.assertLessEqual(base, max(g.h[k] for k in prev))

    def test_no_lookahead_truncation_invariance(self):
        for (model, side), (seed, i) in CASES.items():
            bars = _make(800, seed)
            full = rp.Grid(bars)
            cut = rp.Grid(bars[:i + 1])
            s_full, _ = _signal(model, full, i)
            s_cut, _ = _signal(model, cut, cut.n - 1)
            self.assertIsNotNone(s_full)
            self.assertEqual(s_full['side'], s_cut['side'])
            self.assertAlmostEqual(s_full['tp_px'], s_cut['tp_px'], places=12)
            self.assertAlmostEqual(s_full['sl_frac'], s_cut['sl_frac'], places=12)
            self.assertEqual(s_full['max_bars'], s_cut['max_bars'])
            # future bars appended after i do not change the decision either
            fut = rp.Grid(bars[:i + 1] + [dict(b, c=b['c'] * 1.3, h=b['h'] * 1.3, l=b['l'] * 1.3) for b in bars[i + 1:i + 20]])
            s_fut, _ = _signal(model, fut, i)
            self.assertEqual(s_fut['side'], s_full['side'])
            self.assertAlmostEqual(s_fut['tp_px'], s_full['tp_px'], places=12)


class JournalAndCacheTests(unittest.TestCase):
    def test_models_registered_and_fixed_take_and_hold_kept(self):
        for (model, side) in CASES:
            bars, g, i = _case(model, side)
            cand, why = _cand(model, 'SOL', g, i)
            self.assertEqual(why, 'CANDIDATE')
            c = pj.with_full_stop_policy(cand)
            self.assertAlmostEqual(c['take'], cand['take'], places=12)
            journal = {'trades': []}
            audit = {}
            self.assertTrue(pj.register(journal, c, audit=audit), audit)
            rec = journal['trades'][0]
            self.assertEqual(rec['strategy'], model)
            self.assertEqual(rec['side'], side)
            self.assertEqual(rec['max_hold_bars'], cand['max_hold_bars'])
            self.assertAlmostEqual(rec['take'], cand['take'], places=12)
            # same model/coin overlap blocked
            self.assertFalse(pj.register(journal, dict(c, signal_open_ms=c['signal_open_ms'] + H1)))

    def test_journal_time_exit_after_max_hold(self):
        bars, g, i = _case(C7, 'LONG')
        cand, _ = _cand(C7, 'SOL', g, i)
        n = cand['max_hold_bars']
        journal = {'trades': []}
        self.assertTrue(pj.register(journal, pj.with_full_stop_policy(cand)))
        px = cand['reference_close']
        lo, hi = sorted((cand['stop'], cand['take']))
        mid = (lo + hi) / 2
        feed = [{'t': cand['signal_open_ms'] + k * H1, 'o': mid, 'h': mid * 1.0001, 'l': mid * 0.9999, 'c': mid, 'v': 1.0}
                for k in range(1, n + 1)]
        self.assertTrue(lo < mid < hi)
        pj.advance(journal, {('SOL', '1h'): feed})
        tr = journal['trades'][0]
        self.assertEqual(tr['status'], 'closed')
        self.assertEqual(tr['bars_held'], n)

    def test_live_candidates_read_cache_without_http(self):
        bars, g, i = _case(MR, 'LONG')
        end = bars[i]['t']
        part = bars[:i + 1]
        with tempfile.TemporaryDirectory() as tmp:
            rows = [[b['t'], b['o'], b['h'], b['l'], b['c'], b['v']] for b in part[:-3]]
            with open(os.path.join(tmp, rp.BARS_FILE), 'w', encoding='utf-8') as f:
                json.dump({'bars': {'BTC': rows}}, f)
            with mock.patch.object(rp.urllib.request, 'urlopen', side_effect=AssertionError('HTTP not allowed')):
                cands, info = rp.live_btc_eth_sol_candidates(tmp, {('BTC', '1h'): part[-3:]}, ['BTC'], end + H1 + 60_000,
                                                             rp.DEFAULT)
        self.assertEqual(info['status'], 'OK')
        self.assertEqual(info['errors'], [])
        self.assertIn(MR, [c['strategy'] for c in cands])
        self.assertEqual([c['side'] for c in cands if c['strategy'] == MR], ['LONG'])


def _row(model, side, symbol):
    bars, g, i = _case(model, side)
    cand, why = _cand(model, symbol, g, i)
    assert why == 'CANDIDATE', why
    t = cand['signal_open_ms']
    cand.update(id=f"{symbol}:1h:{model}:{t}", status='pending',
                registered_at_ms=t + H1 + 60_000, earliest_entry_ms=t + 2 * H1)
    return cand


class PublicIntegrationTests(unittest.TestCase):
    def test_settings_and_defaults(self):
        with open(os.path.join(ROOT, 'settings.json'), encoding='utf-8') as f:
            sfile = json.load(f)
        for cfg in (ps.DEFAULTS, sfile):
            for m in (MR, C7):
                self.assertIn(m, cfg['active_models'])
                self.assertNotIn(m, cfg['low_priority_models'])
                self.assertNotIn(m, cfg['paper_only_models'])
                self.assertEqual(cfg['allow_btc_4h_regimes_long_by_model'].get(m), ['DOWNTREND', 'TRANSITION'])
                self.assertEqual(cfg['b_long_by_model']['models'].get(m), ['DOWNTREND', 'TRANSITION'])
                self.assertIn(m, cfg['hash_hedge']['allowed_models'])
            self.assertEqual(len(cfg['hash_hedge']['allowed_models']), 7)
            self.assertEqual(len(cfg['active_models']), 14)
            self.assertEqual(cfg['time_exit']['bars_by_model'][MR], 48)
            self.assertEqual(cfg['time_exit']['bars_by_model'][C7], 24)
            self.assertEqual(cfg['block_btc_4h_regimes_short'], ['UNKNOWN'])
            self.assertIn('mr_vwap_adx_mean', cfg['research_papers'])
            self.assertIn('c7s1_naked_poc_v2', cfg['research_papers'])

    def _prepare(self, row, regime, grade='A'):
        now = row['registered_at_ms'] + 60_000
        st = {'notified': {}, 'public_signals': {'sent': {}, 'virtual': {}, 'skip_log': [], 'seen_skips': {}}}
        s = ps.load_settings()
        s = dict(s, deposit_usd=1000.0)
        with mock.patch.object(ps, 'btc_regime', return_value=regime), \
             mock.patch.object(ps, 'btc_shock', return_value=None), \
             mock.patch.object(ps, 'atr_pct', return_value=1.5), \
             mock.patch.object(ps, 'grade_signal', return_value={'grade': grade, 'score': 7.0 if grade == 'A' else 5.5, 'parts': {}}):
            notes, _rep = ps.prepare('/tmp', {'trades': [row]}, {'trades': []}, st, {}, now, None, s)
        return [n for n in notes if n[0].startswith('PUBLIC_SIGNAL:')], st

    def test_long_not_blocked_in_downtrend_or_transition(self):
        for model in (MR, C7):
            for regime in ('DOWNTREND', 'TRANSITION', 'UPTREND'):
                sigs, st = self._prepare(_row(model, 'LONG', 'BTC'), regime)
                self.assertEqual(len(sigs), 1, (model, regime, st['public_signals'].get('skip_log')))

    def test_short_not_blocked_in_uptrend_or_transition(self):
        for model in (MR, C7):
            for regime in ('UPTREND', 'TRANSITION', 'DOWNTREND'):
                sigs, st = self._prepare(_row(model, 'SHORT', 'ETH'), regime)
                self.assertEqual(len(sigs), 1, (model, regime, st['public_signals'].get('skip_log')))

    def test_time_exit_in_alert(self):
        row = _row(MR, 'LONG', 'SOL')
        sigs, _ = self._prepare(row, 'UPTREND')
        self.assertIn('48', sigs[0][1])
        row = _row(C7, 'SHORT', 'SOL')
        sigs, st = self._prepare(row, 'UPTREND')
        n = row['max_hold_bars']
        self.assertEqual(st['public_signals']['sent'][row['id']]['max_hold_bars'], n)

    def test_hash_hedge_block_on_allowed_symbols_only(self):
        s = ps.load_settings()
        for model in (MR, C7):
            for side in ('LONG', 'SHORT'):
                for sym in ('BTC', 'ETH', 'SOL', 'AAVE'):
                    line = ps.hash_hedge_line(_row(model, side, sym), s)
                    self.assertIsNotNone(line, (model, side, sym))
                    self.assertIn('Hash Hedge', line)
                    self.assertIn('Сумма (USDT)', line)
                self.assertIsNone(ps.hash_hedge_line(_row(model, side, 'ALLO'), s))
        # models outside the whitelist still get no block
        self.assertIsNone(ps.hash_hedge_line(dict(_row(MR, 'LONG', 'BTC'), strategy='VWAP_RANGE_REV_1H'), s))


if __name__ == '__main__':
    unittest.main()
