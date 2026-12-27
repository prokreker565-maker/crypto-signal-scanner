import json, math, os, re, sys, tempfile, unittest, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import research_papers as rp
import public_signals as ps

H1 = rp.H1
# 2026-12-14 00:00 UTC (кратно 24 ч): бар i с индексом ≡ 23 (mod 24) от T0 — это 23:00 UTC
T0 = 1_797_206_400_000 - 800 * H1 + H1
assert (T0 // H1) % 24 == 0 or True


def bars_from(closes, t0=T0, hl=0.001, vol=1000.0):
    out, prev = [], closes[0]
    for k, c in enumerate(closes):
        o = prev
        out.append({'t': t0 + k * H1, 'o': o, 'h': max(o, c) * (1 + hl), 'l': min(o, c) * (1 - hl), 'c': c, 'v': vol})
        prev = c
    return out


def aligned_t0(n, last_hour=23):
    """t0 так, чтобы последний из n баров был баром с UTC-часом last_hour."""
    end = (1_797_206_400_000 // (24 * H1)) * 24 * H1 + last_hour * H1
    return end - (n - 1) * H1


def flat_alt(n, amp=0.008, base=100.0):
    return [base * (1 + (amp if k % 2 else -amp)) for k in range(n)]


def range_series(last_move=0.0, n=800):
    """Спокойные 700 баров, затем 99 баров боковой качки ±2% (ER72 мал), последний бар — выброс last_move от 100."""
    out = flat_alt(700, amp=0.002) + flat_alt(n - 701, amp=0.02) + [100.0]
    out[-1] = 100 * (1 + last_move)
    return out


class SettingsAndIsolation(unittest.TestCase):
    def test_defaults_match_module_and_each_model_has_flag(self):
        d = ps.DEFAULTS['research_papers']
        self.assertEqual(d, rp.DEFAULT)
        for k in ('vwap_range_mr_sens', 'mt_m1trend_d1dip', 'c9s2_retail_vs_trend'):
            self.assertIn('enabled', d[k])
        self.assertTrue(d['enabled'])
        self.assertIn('research_papers', ps.NESTED)
        doc = json.loads((ROOT / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(doc['research_papers'], d)

    def test_models_never_live_nor_in_live_lists(self):
        s = ps.DEFAULTS
        for name in rp.MODELS:
            for key in ('active_models', 'paper_only_models'):
                self.assertNotIn(name, s[key])
            self.assertNotIn(name, s['low_priority_models'])
            self.assertNotIn(name, ps.active_models(ROOT))

    def test_scanner_wiring_does_not_feed_candidates_or_telegram(self):
        src = (ROOT / 'scanner.py').read_text(encoding='utf-8')
        m = re.search(r'research_papers\.scan\(.*', src)
        self.assertIsNotNone(m)
        i = src.index('research_papers.scan(')
        block = src[src.rfind('    try:', 0, i):src.index('print(http_retry.STATS', i)]
        self.assertNotIn('probe_candidates.', block.replace('probe_candidates/Telegram', ''))
        self.assertNotIn('send_telegram', block.lower())
        self.assertIn("_pub_settings['research_papers']", block)

    def test_module_is_get_only_no_orders_no_secrets(self):
        src = (ROOT / 'research_papers.py').read_text(encoding='utf-8')
        for bad in ('post=', 'POST', '/trade/order', 'placeOrder', 'api_key', 'API_KEY', 'SECRET', 'telegram', 'TELEGRAM'):
            self.assertNotIn(bad, src)

    def test_state_files_are_state_branch_compatible(self):
        for f in (rp.LEDGER_FILE, rp.BARS_FILE, rp.LSR_FILE, rp.SUMMARY_FILE):
            self.assertRegex(f, r'^[^/]+\.json$')
            self.assertFalse(re.match(r'^(requirements|cmc_rank_snapshot|settings)', f))


class Indicators(unittest.TestCase):
    def test_sigma_and_vwap_er(self):
        g = rp.Grid(bars_from(flat_alt(800)))
        i = g.n - 1
        s1 = rp.sig1(g, i)
        self.assertTrue(0.012 < s1 < 0.02)                   # ±0.8% альтернирование → |ret|≈1.6%
        self.assertAlmostEqual(rp.sigma_d(g, i), s1 * math.sqrt(24), places=12)
        self.assertLess(rp.er_n(g, i, 72), 0.05)
        vw = rp.vwap_n(g, i, 12)
        self.assertTrue(99 < vw < 101)

    def test_sigma_needs_min_periods(self):
        g = rp.Grid(bars_from(flat_alt(300)))
        self.assertIsNone(rp.sig1(g, g.n - 1))               # < 360 доходностей

    def test_rsi2_matches_ewm_alpha_half(self):
        closes = [10, 11, 12, 11, 9, 8.5]
        up = dn = None
        for k in range(1, len(closes)):
            d = closes[k] - closes[k - 1]
            u, w = max(d, 0), max(-d, 0)
            up = u if up is None else .5 * up + .5 * u
            dn = w if dn is None else .5 * dn + .5 * w
        self.assertAlmostEqual(rp.rsi2(closes), 100 - 100 / (1 + up / dn), places=12)
        self.assertEqual(rp.rsi2([1, 2, 3, 4]), 100.0)
        self.assertIsNone(rp.rsi2([1, 2]))

    def test_zscore_uses_sample_std_and_min_periods(self):
        series = {k: math.log(1 + (k % 5)) for k in range(720)}
        z = rp.zscore_lsr(series, 719)
        xs = list(series.values())
        m = sum(xs) / 720
        sd = math.sqrt(sum((x - m) ** 2 for x in xs) / 719)
        self.assertAlmostEqual(z, (series[719] - m) / sd, places=12)
        self.assertIsNone(rp.zscore_lsr({k: 0.1 * (k % 3) for k in range(200)}, 199))


class VwapModel(unittest.TestCase):
    def build(self, last_move):
        return rp.Grid(bars_from(range_series(last_move)))

    def test_long_short_and_inside_band(self):
        cfg = rp.DEFAULT['vwap_range_mr_sens']
        g = self.build(-0.15)
        sig, why = rp.signal_vwap(g, g.n - 1, cfg)
        self.assertEqual(why, 'SIGNAL')
        self.assertEqual(sig['side'], 'LONG')
        self.assertLess(sig['ind']['dev_sigma'], -1.0)
        self.assertAlmostEqual(sig['sl_frac'], 1.5 * sig['tp_frac'], places=12)
        self.assertGreater(sig['tp_px'], g.c[-1])           # TP = VWAP на входе, выше цены
        self.assertEqual(sig['max_bars'], 48)
        g = self.build(0.15)
        sig, why = rp.signal_vwap(g, g.n - 1, cfg)
        self.assertEqual(sig['side'], 'SHORT')
        g = self.build(0.0)
        self.assertEqual(rp.signal_vwap(g, g.n - 1, cfg)[1], 'INSIDE_BAND')

    def test_trend_blocks_entry(self):
        closes = [100 * (1.004 ** k) for k in range(800)]     # монотонный рост → ER≈1
        g = rp.Grid(bars_from(closes))
        self.assertEqual(rp.signal_vwap(g, g.n - 1, rp.DEFAULT['vwap_range_mr_sens'])[1], 'NOT_RANGE')

    def test_er_threshold_is_strict(self):
        cfg = dict(rp.DEFAULT['vwap_range_mr_sens'], er_max=0.0)
        g = self.build(-0.15)
        self.assertEqual(rp.signal_vwap(g, g.n - 1, cfg)[1], 'NOT_RANGE')


class DipModel(unittest.TestCase):
    def series(self, trend, drop):
        n = 800
        closes = [100 * (1 + trend) ** k for k in range(n)]
        for k in range(n - 48, n):                          # два последних дня — падение
            closes[k] = closes[n - 49] * (1 - drop * (k - (n - 49)) / 48)
        return rp.Grid(bars_from(closes, t0=aligned_t0(n, 23)))

    def test_long_after_two_down_days_in_uptrend(self):
        g = self.series(0.0004, 0.06)
        sig, why = rp.signal_dip(g, g.n - 1, rp.DEFAULT['mt_m1trend_d1dip'])
        self.assertEqual(why, 'SIGNAL')
        self.assertEqual(sig['side'], 'LONG')
        self.assertLess(sig['ind']['rsi2_daily'], 10)
        self.assertGreater(sig['ind']['ret30d'], 0)
        self.assertEqual(sig['max_bars'], 96)
        self.assertIsNone(sig['tp_px'])
        self.assertAlmostEqual(sig['sl_frac'], 3 * sig['sigma_d'], places=12)

    def test_short_after_two_up_days_in_downtrend(self):
        n = 800
        closes = [100 * (1 - 0.0004) ** k for k in range(n)]
        for k in range(n - 48, n):
            closes[k] = closes[n - 49] * (1 + 0.06 * (k - (n - 49)) / 48)
        g = rp.Grid(bars_from(closes, t0=aligned_t0(n, 23)))
        sig, why = rp.signal_dip(g, g.n - 1, rp.DEFAULT['mt_m1trend_d1dip'])
        self.assertEqual((why, sig['side']), ('SIGNAL', 'SHORT'))
        self.assertGreater(sig['ind']['rsi2_daily'], 90)

    def test_only_at_2300_utc_close(self):
        n = 800
        closes = [100 * 1.0004 ** k for k in range(n)]
        g = rp.Grid(bars_from(closes, t0=aligned_t0(n, 22)))
        self.assertEqual(rp.signal_dip(g, g.n - 1, rp.DEFAULT['mt_m1trend_d1dip'])[1], 'NOT_DAY_CLOSE')

    def test_no_dip_in_calm_trend(self):
        g = self.series(0.0004, 0.0)
        self.assertEqual(rp.signal_dip(g, g.n - 1, rp.DEFAULT['mt_m1trend_d1dip'])[1], 'NO_DIP')

    def test_daily_chain_needs_complete_days(self):
        g = rp.Grid(bars_from([100 * 1.0004 ** k for k in range(800)], t0=aligned_t0(800, 23)))
        chain = rp.daily_closes(g, g.n - 1)
        self.assertEqual(len(chain), 33)                     # 800 ч = 33 полных суток + неполный первый день (8 баров) отброшен
        self.assertAlmostEqual(chain[-1], g.c[-1])


def c9_series(pull=True):
    n = 800
    closes = [100 * 1.0005 ** k for k in range(n)]
    if pull:                                              # откат за 24 ч, но выше SMA720 и выше цены 720 ч назад
        for k in range(n - 24, n):
            closes[k] = closes[n - 25] * (1 - 0.03 * (k - (n - 25)) / 24)
    return rp.Grid(bars_from(closes))


def lsr_for(g, last_ratio, prev_ratio=1.0, base=1.0):
    out = {}
    for i in range(g.n):
        v = base * (1 + 0.05 * math.sin(i))
        if i == g.n - 1:
            v = last_ratio
        if i == g.n - 2:
            v = prev_ratio
        out[str(g.t(i) + H1)] = v
    return out


class C9Model(unittest.TestCase):
    cfg = rp.DEFAULT['c9s2_retail_vs_trend']

    def test_long_onset_when_retail_short_in_uptrend(self):
        g = c9_series()
        lx = rp.lsr_hourly(g, lsr_for(g, 0.55))
        sig, why = rp.signal_c9(g, g.n - 1, self.cfg, lx)
        self.assertEqual((why, sig['side']), ('SIGNAL', 'LONG'))
        self.assertLess(sig['ind']['lsr_z'], -1)
        self.assertAlmostEqual(sig['tp_frac'], sig['sl_frac'], places=12)
        self.assertAlmostEqual(sig['tp_frac'], 1.5 * sig['sigma_d'], places=12)
        self.assertEqual(sig['max_bars'], 72)

    def test_not_onset_when_condition_already_true_previous_bar(self):
        g = c9_series()
        lx = rp.lsr_hourly(g, lsr_for(g, 0.55, prev_ratio=0.55))
        self.assertEqual(rp.signal_c9(g, g.n - 1, self.cfg, lx)[1], 'NOT_ONSET')

    def test_no_signal_when_z_neutral_or_no_pullback_or_downtrend(self):
        g = c9_series()
        lx = rp.lsr_hourly(g, lsr_for(g, 1.0))
        self.assertEqual(rp.signal_c9(g, g.n - 1, self.cfg, lx)[1], 'NO_SIGNAL_Z')
        g2 = c9_series(pull=False)
        lx2 = rp.lsr_hourly(g2, lsr_for(g2, 0.55))
        self.assertEqual(rp.signal_c9(g2, g2.n - 1, self.cfg, lx2)[1], 'NO_TREND_PULLBACK')

    def test_short_in_downtrend_when_retail_long(self):
        n = 800
        closes = [100 * 0.9995 ** k for k in range(n)]
        for k in range(n - 24, n):
            closes[k] = closes[n - 25] * (1 + 0.03 * (k - (n - 25)) / 24)
        g = rp.Grid(bars_from(closes))
        lx = rp.lsr_hourly(g, lsr_for(g, 1.8))
        sig, why = rp.signal_c9(g, g.n - 1, self.cfg, lx)
        self.assertEqual((why, sig['side']), ('SIGNAL', 'SHORT'))
        self.assertGreater(sig['ind']['lsr_z'], 1)

    def test_missing_lsr_is_skipped_with_reason(self):
        g = c9_series()
        self.assertEqual(rp.signal_c9(g, g.n - 1, self.cfg, None)[1], 'NO_LSR')
        self.assertEqual(rp.signal_c9(g, g.n - 1, self.cfg, rp.lsr_hourly(g, {}))[1], 'NO_Z')

    def test_lsr_alignment_uses_snapshot_at_bar_close_and_ffill_limit_3(self):
        g = c9_series()
        have = {str(g.t(0) + H1): 2.0}
        lx = rp.lsr_hourly(g, have)
        self.assertAlmostEqual(lx[0], math.log(2.0))
        self.assertEqual([lx[k] is not None for k in (1, 2, 3, 4)], [True, True, True, False])


def long_row(entry=100.0, stop=98.0, take=103.0, max_bars=5):
    t = 1_000_000 * H1
    base = {'status': 'open', 'eval_t': t}
    return {'side': 'LONG', 'entry': entry, 'stop': stop, 'take': take, 'sl_frac': (entry - stop) / entry, 'max_bars': max_bars,
            'signal_open_ms': t, 'ib': dict(base), 'co': dict(base), 'status': 'open'}, t


class Exits(unittest.TestCase):
    cfg = rp.DEFAULT

    def bar(self, t, k, o, h, l, c):
        return {'t': t + k * H1, 'o': o, 'h': h, 'l': l, 'c': c}

    def test_intrabar_take_and_close_only_differ(self):
        r, t = long_row()
        b = self.bar(t, 1, 100, 103.5, 99.5, 101)          # high достиг TP, close — нет
        rp.step_bar(r, 'ib', b, self.cfg)
        rp.step_bar(r, 'co', b, self.cfg)
        self.assertEqual((r['ib']['status'], r['ib']['reason'], r['ib']['exit']), ('closed', 'take', 103.0))
        self.assertEqual(r['co']['status'], 'open')

    def test_stop_first_when_both_hit_in_one_candle(self):
        r, t = long_row()
        rp.step_bar(r, 'ib', self.bar(t, 1, 100, 104, 97, 101), self.cfg)
        self.assertEqual((r['ib']['reason'], r['ib']['exit']), ('both_stop_first', 98.0))
        self.assertLess(r['ib']['r_a'], -1.0)                 # −1R минус издержки

    def test_gap_through_stop_fills_at_open(self):
        r, t = long_row()
        rp.step_bar(r, 'ib', self.bar(t, 1, 96, 97, 95, 96.5), self.cfg)
        self.assertEqual((r['ib']['reason'], r['ib']['exit']), ('stop', 96))

    def test_close_only_uses_closes_and_exits_at_close(self):
        r, t = long_row()
        rp.step_bar(r, 'co', self.bar(t, 1, 100, 100.5, 97, 99), self.cfg)
        self.assertEqual(r['co']['status'], 'open')
        rp.step_bar(r, 'co', self.bar(t, 2, 99, 99.5, 96, 97.5), self.cfg)
        self.assertEqual((r['co']['reason'], r['co']['exit']), ('stop', 97.5))

    def test_time_exit_at_close_of_max_bar_and_short_mirror(self):
        r, t = long_row(max_bars=3)
        for k in (1, 2, 3):
            rp.step_bar(r, 'ib', self.bar(t, k, 100, 100.5, 99.5, 100.2), self.cfg)
        self.assertEqual((r['ib']['reason'], r['ib']['bars'], r['ib']['exit']), ('time_exit', 3, 100.2))
        s, t = long_row()
        s.update(side='SHORT', stop=102.0, take=97.0)
        rp.step_bar(s, 'ib', self.bar(t, 1, 100, 100.5, 96.5, 99), self.cfg)
        self.assertEqual((s['ib']['reason'], s['ib']['exit']), ('take', 97.0))

    def test_costs_and_r_units(self):
        r, t = long_row()
        rp.step_bar(r, 'ib', self.bar(t, 1, 100, 103.5, 99.5, 101), self.cfg)
        gross = 0.03
        self.assertAlmostEqual(r['ib']['gross_pct'], 3.0, places=4)
        self.assertAlmostEqual(r['ib']['net_a_pct'], (gross - 2 * 0.0007) * 100, places=4)
        self.assertAlmostEqual(r['ib']['r_a'], (gross - 0.0014) / 0.02, places=3)
        self.assertAlmostEqual(r['ib']['r_b'], (gross - 0.0024) / 0.02, places=3)

    def test_dip_without_take_only_stop_or_time(self):
        r, t = long_row(take=None)
        rp.step_bar(r, 'ib', self.bar(t, 1, 100, 120, 99, 110), self.cfg)
        self.assertEqual(r['ib']['status'], 'open')

    def test_bars_are_not_reprocessed(self):
        r, t = long_row()
        b = self.bar(t, 1, 100, 100.5, 99.5, 100)
        rp.step_bar(r, 'ib', b, self.cfg)
        ev = r['ib']['eval_t']
        rp.step_bar(r, 'ib', b, self.cfg)
        self.assertEqual(r['ib']['eval_t'], ev)


class FakeEnv:
    """BingX fetch: свечи по символам; Binance ext: либо данные, либо ошибка."""

    def __init__(self, bars, ext_mode='ok', ratio_fn=None):
        self.bars, self.ext_mode, self.ratio_fn = bars, ext_mode, ratio_fn
        self.calls, self.ext_calls = [], []

    def fetch(self, url, params=None):
        self.calls.append((url, params))
        sym = params['symbol'][:-5]
        rows = [{'time': b['t'], 'open': b['o'], 'high': b['h'], 'low': b['l'], 'close': b['c'], 'volume': b['v']}
                for b in self.bars[sym]][-int(params['limit']):]
        return {'code': 0, 'data': list(reversed(rows))}

    def ext(self, url, params=None):
        self.ext_calls.append((url, dict(params)))
        if self.ext_mode == '451':
            raise urllib.error.HTTPError(url, 451, 'blocked', {}, None)
        if self.ext_mode == '400':
            raise urllib.error.HTTPError(url, 400, 'bad', {}, None)
        sym = params['symbol'][:-4]
        end = params.get('endTime') or 10 ** 15
        ts = sorted(t for t in self.ratio_fn(sym) if t <= end)[-int(params['limit']):]
        return [{'symbol': params['symbol'], 'longShortRatio': str(self.ratio_fn(sym)[t]), 'timestamp': t} for t in ts]


def make_market(closes_by_sym, n=800, last_hour=21):
    t0 = aligned_t0(n, last_hour)
    bars = {s: bars_from(c, t0=t0) for s, c in closes_by_sym.items()}
    md = {(s, '1h'): b[-500:] for s, b in bars.items()}
    now_ms = bars[next(iter(bars))][-1]['t'] + H1 + 120_000      # через 2 мин после закрытия последнего бара
    return bars, md, now_ms


class ScanEndToEnd(unittest.TestCase):
    def cfg(self, **kw):
        c = json.loads(json.dumps(rp.DEFAULT))
        c.update(kw)
        return c

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def ledger(self):
        return json.loads(Path(self.root, rp.LEDGER_FILE).read_text())

    def test_vwap_entry_registered_with_core11_tag_and_isolated_files(self):
        sig = range_series(0.0)
        spike = range_series(-0.15)
        bars, md, now = make_market({'BTC': spike, 'ZZZ': sig})
        env = FakeEnv(bars)
        info = rp.scan(self.root, md, ['BTC', 'ZZZ'], now, self.cfg(), env.fetch, env.ext, sleep=lambda s: None)
        self.assertEqual(info['status'], 'OK')
        self.assertNotIn('candidates', info)                        # ничего не возвращается в probe_candidates
        rows = [r for r in self.ledger()['trades'] if r['strategy'] == rp.N_VWAP]
        self.assertEqual([(r['symbol'], r['side'], r['in_core11']) for r in rows], [('BTC', 'LONG', True)])
        r = rows[0]
        self.assertEqual(r['entry'], 85.0)
        self.assertGreater(r['take'], 85.0)
        self.assertAlmostEqual((r['entry'] - r['stop']), 1.5 * (r['take'] - r['entry']), places=6)
        self.assertEqual(r['max_bars'], 48)
        self.assertEqual(r['entry_t'], r['signal_open_ms'] + H1)
        self.assertEqual(r['status'], 'open')
        files = set(os.listdir(self.root))
        self.assertTrue({rp.LEDGER_FILE, rp.BARS_FILE, rp.LSR_FILE, rp.SUMMARY_FILE} <= files)
        self.assertNotIn('paper_log.json', files)

    def test_second_run_same_bar_is_idempotent_and_advances_positions(self):
        spike = range_series(-0.15)
        bars, md, now = make_market({'BTC': spike})
        env = FakeEnv(bars)
        cfg = self.cfg()
        rp.scan(self.root, md, ['BTC'], now, cfg, env.fetch, env.ext, sleep=lambda s: None)
        n1 = len(self.ledger()['trades'])
        rp.scan(self.root, md, ['BTC'], now + 900_000, cfg, env.fetch, env.ext, sleep=lambda s: None)
        self.assertEqual(len(self.ledger()['trades']), n1)
        # следующий бар: цена вернулась к VWAP → take (внутрибарно) должен закрыть позицию
        row = [r for r in self.ledger()['trades'] if r['strategy'] == rp.N_VWAP][0]
        nxt = dict(bars['BTC'][-1])
        nxt.update(t=nxt['t'] + H1, o=85.0, h=row['take'] * 1.001, l=84.9, c=row['take'] * 0.999)
        bars['BTC'] = bars['BTC'] + [nxt]
        md = {('BTC', '1h'): bars['BTC'][-500:]}
        rp.scan(self.root, md, ['BTC'], now + H1, cfg, env.fetch, env.ext, sleep=lambda s: None)
        row = [r for r in self.ledger()['trades'] if r['strategy'] == rp.N_VWAP][0]
        self.assertEqual((row['ib']['status'], row['ib']['reason']), ('closed', 'take'))
        self.assertEqual(row['co']['status'], 'open')                 # по закрытию тейк ещё не достигнут
        self.assertEqual(row['status'], 'closed')

    def test_c9_skips_with_reason_when_binance_blocked(self):
        c9 = c9_series().c
        bars, md, now = make_market({'BTC': c9})
        env = FakeEnv(bars, ext_mode='451')
        info = rp.scan(self.root, md, ['BTC'], now, self.cfg(), env.fetch, env.ext, sleep=lambda s: None)
        self.assertEqual(info['lsr_blocked'], 'HTTP_451')
        self.assertEqual(info['skips'][rp.N_C9].get('LSR_HTTP_451'), 1)
        self.assertEqual([r for r in self.ledger()['trades'] if r['strategy'] == rp.N_C9], [])
        self.assertEqual(len([u for u, _ in env.ext_calls if 'fapi.binance.com' in u and rp.OI_PATH not in u]), 1)   # после блокировки LSR больше не стучимся
        self.assertEqual(len([u for u, _ in env.ext_calls if rp.OI_PATH in u]), 1)       # OI (c12s2): одна попытка, затем блок

    def test_c9_enters_when_lsr_available_and_caches_public_data(self):
        g = c9_series()
        bars, md, now = make_market({'BTC': [b for b in g.c]})
        t0 = bars['BTC'][0]['t']
        have = lsr_for(g, 0.55)
        mapping = {int(k) - g.t0 + t0: v for k, v in have.items()}      # сдвиг по сетке make_market
        env = FakeEnv(bars, ratio_fn=lambda s: mapping)
        info = rp.scan(self.root, md, ['BTC'], now, self.cfg(), env.fetch, env.ext, sleep=lambda s: None)
        rows = [r for r in self.ledger()['trades'] if r['strategy'] == rp.N_C9]
        self.assertEqual([(r['side'], r['symbol'], r['in_core11']) for r in rows], [('LONG', 'BTC', True)])
        self.assertAlmostEqual(rows[0]['take'] - rows[0]['entry'], rows[0]['entry'] - rows[0]['stop'], places=6)
        self.assertEqual(rows[0]['max_bars'], 72)
        cache = json.loads(Path(self.root, rp.LSR_FILE).read_text())
        self.assertGreater(len(cache['v']['BTC']), 700)
        self.assertEqual(set(cache), {'v'})                           # только публичные ряды, ничего другого
        self.assertTrue(all(url.startswith('https://fapi.binance.com/futures/data/') for url, _ in env.ext_calls
                           if 'okx.com' not in url and 'open-api.bingx.com' not in url))  # свежий OI: OKX/BingX GET

    def test_unsupported_symbol_is_remembered_and_skipped(self):
        c9 = c9_series().c
        bars, md, now = make_market({'BTC': c9})
        env = FakeEnv(bars, ext_mode='400')
        info = rp.scan(self.root, md, ['BTC'], now, self.cfg(), env.fetch, env.ext, sleep=lambda s: None)
        self.assertEqual(info['skips'][rp.N_C9].get('LSR_SYMBOL_UNSUPPORTED'), 1)
        self.assertIn('BTC', json.loads(Path(self.root, rp.LSR_FILE).read_text()).get('bad', {}))

    def test_disabled_flags(self):
        spike = range_series(-0.15)
        bars, md, now = make_market({'BTC': spike})
        env = FakeEnv(bars)
        cfg = self.cfg(enabled=False)
        self.assertEqual(rp.scan(self.root, md, ['BTC'], now, cfg, env.fetch, env.ext)['status'], 'DISABLED')
        self.assertEqual(os.listdir(self.root), [])
        cfg = self.cfg()
        cfg['vwap_range_mr_sens']['enabled'] = False
        rp.scan(self.root, md, ['BTC'], now, cfg, env.fetch, env.ext, sleep=lambda s: None)
        self.assertEqual([r for r in self.ledger()['trades'] if r['strategy'] == rp.N_VWAP], [])

    def test_errors_never_propagate(self):
        info = rp.scan('/nonexistent/zzz', {}, ['BTC'], 1_800_000_000_000, rp.DEFAULT, lambda *a, **k: 1 / 0, lambda *a, **k: 1 / 0,
                       sleep=lambda s: None)
        self.assertTrue(info['status'] == 'OK' or info['status'].startswith('ERROR_'))

    def test_summary_splits_long_short_and_core11(self):
        rows = []
        for side, core, r in (('LONG', True, -1.0), ('SHORT', True, 2.0), ('SHORT', False, -1.0)):
            row, _ = long_row()
            row.update(strategy=rp.N_C9, side=side, in_core11=core, symbol='X')
            row['ib'].update(status='closed', r_a=r, r_b=r - 0.1)
            row['co'].update(status='closed', r_a=r, r_b=r - 0.1)
            rows.append(row)
        s = rp.summarize(rows)[rp.N_C9]
        self.assertEqual(s['LONG']['intrabar']['n_closed'], 1)
        self.assertEqual(s['SHORT']['intrabar']['n_closed'], 2)
        self.assertEqual(s['SHORT']['intrabar']['sum_r_a'], 1.0)
        self.assertEqual(s['in_core11']['intrabar']['n_closed'], 2)
        self.assertEqual(s['outside_core11']['intrabar']['n_closed'], 1)


if __name__ == '__main__':
    unittest.main()
