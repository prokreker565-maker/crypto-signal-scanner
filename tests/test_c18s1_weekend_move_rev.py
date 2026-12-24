"""Цикл 18: бумажная модель c18s1_weekend_move_rev (C18S1_WEEKEND_MOVE_REV_1H_PAPER), только research_paper_*.json."""
import datetime, json, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_research_papers import H1, rp, ps, bars_from, flat_alt, FakeEnv

D1 = rp.D1
CORE = ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'LTC', 'SUI']
# 2026-12-14 00:00 UTC — понедельник
MON0 = int(datetime.datetime(2026, 12, 14, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
FRI20 = MON0 - 52 * H1          # 2026-12-11 20:00 UTC


def utc(y, m, d, h):
    return int(datetime.datetime(y, m, d, h, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)


class Settings(unittest.TestCase):
    def test_registered_paper_only_never_live(self):
        self.assertEqual(rp.N_WKREV, 'C18S1_WEEKEND_MOVE_REV_1H_PAPER')
        self.assertIn(rp.N_WKREV, rp.MODELS)
        d = ps.DEFAULTS['research_papers']
        self.assertEqual(d['c18s1_weekend_move_rev'], rp.DEFAULT['c18s1_weekend_move_rev'])
        self.assertEqual(rp.DEFAULT['c18s1_weekend_move_rev'],
                         {'enabled': True, 'k': 2.0, 'xh': 12, 'tpf': 0.7, 'sl_move': 0.6, 'sl_sigma': 0.5,
                          'ref_ffill_bars': 60, 'max_hold_bars': 24})
        for key in ('active_models', 'paper_only_models', 'low_priority_models'):
            self.assertNotIn(rp.N_WKREV, ps.DEFAULTS[key])
        self.assertNotIn(rp.N_WKREV, ps.active_models(ROOT))

    def test_dow_helper_matches_calendar(self):
        self.assertEqual(((FRI20 // D1) + 3) % 7, 4)
        self.assertEqual(((MON0 // D1) + 3) % 7, 0)
        self.assertEqual((FRI20 // H1) % 24, 20)


class Signal(unittest.TestCase):
    cfg = rp.DEFAULT['c18s1_weekend_move_rev']

    def grid(self, last_t, move, n=800, drop_fri=False):
        """Плоский ряд ~100 (чередование ±0.2%), закрытие бара Пт 20:00 = 100, последний бар = 100·(1+move)."""
        t0 = last_t - (n - 1) * H1
        closes = flat_alt(n, amp=0.002, base=100.0)
        closes[-1] = 100.0 * (1 + move)
        bars = bars_from(closes, t0=t0)
        for b in bars:
            if b['t'] == FRI20:
                b['c'] = 100.0
        if drop_fri:
            bars = [b for b in bars if b['t'] != FRI20]
        return rp.Grid(bars)

    def test_long_after_weekend_drop(self):
        g = self.grid(MON0 + 2 * H1, -0.06)
        sig, why = rp.signal_weekend_move_rev(g, g.n - 1, self.cfg)
        self.assertEqual((sig['side'], why), ('LONG', 'SIGNAL'))
        s = rp.sigma_d(g, g.n - 1)
        dist = abs(g.c[-1] / 100.0 - 1)
        self.assertAlmostEqual(dist, 0.06, places=9)
        self.assertAlmostEqual(sig['tp_frac'], 0.7 * dist, places=12)
        self.assertAlmostEqual(sig['sl_frac'], 0.6 * dist + 0.5 * s, places=12)
        self.assertEqual(sig['max_bars'], 24)
        self.assertEqual(sig['ind']['fri20_open_ms'], FRI20)
        row = rp.make_row(rp.N_WKREV, 'BTC', '1h', sig, g, g.n - 1, g.t(g.n - 1) + H1, set(CORE))
        self.assertAlmostEqual(row['entry'], 94.0, places=9)
        self.assertAlmostEqual(row['take'], 94.0 * (1 + 0.7 * dist), places=9)
        self.assertAlmostEqual(row['stop'], 94.0 * (1 - (0.6 * dist + 0.5 * s)), places=9)

    def test_short_after_weekend_rally(self):
        g = self.grid(MON0 + 5 * H1, 0.06)
        sig, why = rp.signal_weekend_move_rev(g, g.n - 1, self.cfg)
        self.assertEqual((sig['side'], why), ('SHORT', 'SIGNAL'))
        s = rp.sigma_d(g, g.n - 1)
        row = rp.make_row(rp.N_WKREV, 'ETH', '1h', sig, g, g.n - 1, 0, set(CORE))
        self.assertLess(row['take'], row['entry'])
        self.assertGreater(row['stop'], row['entry'])
        self.assertAlmostEqual(row['stop'], 106.0 * (1 + 0.6 * 0.06 + 0.5 * s), places=9)

    def test_small_move_no_signal(self):
        g = self.grid(MON0 + 3 * H1, -0.005)
        self.assertEqual(rp.signal_weekend_move_rev(g, g.n - 1, self.cfg), (None, 'MOVE_TOO_SMALL'))

    def test_non_monday_and_late_monday_skipped(self):
        for last_t in (utc(2026, 12, 12, 3),          # суббота
                       utc(2026, 12, 13, 10),         # воскресенье
                       utc(2026, 12, 11, 21),         # пятница
                       utc(2026, 12, 15, 2),          # вторник
                       MON0 + 12 * H1,                # Пн 12:00 — окно 00–11 закрыто
                       MON0 + 20 * H1):
            g = self.grid(last_t, -0.08)
            self.assertEqual(rp.signal_weekend_move_rev(g, g.n - 1, self.cfg), (None, 'NOT_MONDAY_SESSION'), last_t)

    def test_monday_hours_0_to_8_allowed_9_to_11_ref_expired_like_ffill60(self):
        for h in (0, 8):
            g = self.grid(MON0 + h * H1, -0.08)
            self.assertEqual(rp.signal_weekend_move_rev(g, g.n - 1, self.cfg)[1], 'SIGNAL', h)
        for h in (9, 10, 11):                          # смещение от Пт 20:00 > 60 баров → ref = NaN в исследовании
            g = self.grid(MON0 + h * H1, -0.08)
            self.assertEqual(rp.signal_weekend_move_rev(g, g.n - 1, self.cfg), (None, 'NO_FRI_REF'), h)

    def test_missing_friday_bar_no_ref(self):
        g = self.grid(MON0 + 2 * H1, -0.08, drop_fri=True)
        self.assertEqual(rp.signal_weekend_move_rev(g, g.n - 1, self.cfg), (None, 'NO_FRI_REF'))


class Exits(unittest.TestCase):
    cfg = rp.DEFAULT

    def row(self, side='LONG'):
        g = Signal.grid(self, MON0 + 2 * H1, -0.06 if side == 'LONG' else 0.06)
        sig, _ = rp.signal_weekend_move_rev(g, g.n - 1, rp.DEFAULT['c18s1_weekend_move_rev'])
        return rp.make_row(rp.N_WKREV, 'BTC', '1h', sig, g, g.n - 1, 0, set(CORE))

    def bar(self, row, k, o, h, l, c):
        return {'t': row['signal_open_ms'] + k * H1, 'o': o, 'h': h, 'l': l, 'c': c}

    def test_take_profit(self):
        r = self.row('LONG')
        tp = r['take']
        rp.step_bar(r, 'ib', self.bar(r, 1, 94.0, tp + 0.1, 93.9, tp), self.cfg)
        self.assertEqual((r['ib']['status'], r['ib']['reason']), ('closed', 'take'))
        self.assertAlmostEqual(r['ib']['exit'], tp, places=9)

    def test_stop_loss_short(self):
        r = self.row('SHORT')
        sl = r['stop']
        rp.step_bar(r, 'ib', self.bar(r, 1, 106.0, sl + 0.1, 105.5, sl), self.cfg)
        self.assertEqual((r['ib']['status'], r['ib']['reason']), ('closed', 'stop'))

    def test_both_hit_stop_first(self):
        r = self.row('LONG')
        rp.step_bar(r, 'ib', self.bar(r, 1, 94.0, r['take'] + 1, r['stop'] - 1, 94.0), self.cfg)
        self.assertEqual(r['ib']['reason'], 'both_stop_first')

    def test_time_exit_after_24_bars(self):
        r = self.row('LONG')
        for k in range(1, 24):
            rp.step_bar(r, 'ib', self.bar(r, k, 94.0, 94.2, 93.8, 94.0), self.cfg)
            rp.step_bar(r, 'co', self.bar(r, k, 94.0, 94.2, 93.8, 94.0), self.cfg)
            self.assertEqual(r['ib']['status'], 'open', k)
        rp.step_bar(r, 'ib', self.bar(r, 24, 94.0, 94.2, 93.8, 94.1), self.cfg)
        rp.step_bar(r, 'co', self.bar(r, 24, 94.0, 94.2, 93.8, 94.1), self.cfg)
        self.assertEqual((r['ib']['reason'], r['ib']['bars']), ('time_exit', 24))
        self.assertEqual(r['co']['reason'], 'time_exit')

    def test_close_only_variant_ignores_intrabar_touch(self):
        r = self.row('LONG')
        rp.step_bar(r, 'co', self.bar(r, 1, 94.0, r['take'] + 0.5, 93.9, 94.0), self.cfg)
        self.assertEqual(r['co']['status'], 'open')


class Integration(unittest.TestCase):
    def run_scan(self, td, last_t, move, syms=('BTC',)):
        n = 800
        t0 = last_t - (n - 1) * H1
        series = {}
        for s in syms:
            closes = flat_alt(n, amp=0.002, base=100.0)
            closes[-1] = 100.0 * (1 + move)
            bars = bars_from(closes, t0=t0)
            for b in bars:
                if b['t'] == FRI20:
                    b['c'] = 100.0
            series[s] = bars
        env = FakeEnv(series, ext_mode='451')
        cfg = dict(rp.DEFAULT, core11=list(CORE))
        mkt = {(s, '1h'): b for s, b in series.items()}
        now_ms = last_t + H1 + 60_000
        return rp.scan(td, mkt, list(syms), now_ms, cfg, env.fetch, env.ext, sleep=lambda _: None)

    def test_scan_records_paper_entry_on_monday(self):
        with tempfile.TemporaryDirectory() as td:
            info = self.run_scan(td, MON0 + 2 * H1, -0.06)
            self.assertEqual(info['status'], 'OK')
            self.assertEqual(info['entries'].get(rp.N_WKREV), 1)
            led = json.loads((Path(td) / rp.LEDGER_FILE).read_text(encoding='utf-8'))
            rows = [r for r in led['trades'] if r['strategy'] == rp.N_WKREV]
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]['symbol'], rows[0]['side'], rows[0]['status']), ('BTC', 'LONG', 'open'))
            self.assertEqual(rows[0]['max_bars'], 24)
            summ = json.loads((Path(td) / rp.SUMMARY_FILE).read_text(encoding='utf-8'))
            self.assertIn(rp.N_WKREV, summ['summary'])
            self.assertIn(rp.N_WKREV, led['summary'])
            self.assertEqual(info['summary'][rp.N_WKREV]['total'], 1)

    def test_scan_skips_non_core_symbol_and_weekend(self):
        with tempfile.TemporaryDirectory() as td:
            info = self.run_scan(td, MON0 + 2 * H1, -0.06, syms=('BTC', 'PEPE'))
            self.assertEqual(info['entries'].get(rp.N_WKREV), 1)
            led = json.loads((Path(td) / rp.LEDGER_FILE).read_text(encoding='utf-8'))
            self.assertEqual([r['symbol'] for r in led['trades'] if r['strategy'] == rp.N_WKREV], ['BTC'])
        with tempfile.TemporaryDirectory() as td:
            info = self.run_scan(td, utc(2026, 12, 13, 4), -0.06)
            self.assertEqual(info['entries'].get(rp.N_WKREV, 0), 0)
            self.assertGreaterEqual(info['skips'].get(rp.N_WKREV, {}).get('NOT_MONDAY_SESSION', 0), 1)


if __name__ == '__main__':
    unittest.main()
