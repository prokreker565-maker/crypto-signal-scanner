"""Цикл 14: бумажные модели c14s1_wk_open_magnet и c14s2_top_acct_vs_pos (только research_paper_*.json, без Telegram)."""
import datetime, io, json, math, tempfile, unittest, urllib.error, zipfile
from pathlib import Path

from test_research_papers import (ROOT, H1, rp, ps, bars_from, flat_alt, FakeEnv, make_market)

D1 = rp.D1
CORE = ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'LTC', 'SUI']
# 2026-12-14 00:00 UTC — понедельник (dow == 0)
MON0 = int(datetime.datetime(2026, 12, 14, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def make_zip(rows):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        lines = ['create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio']
        for ts, acct, pos in rows:
            lines.append(f'{ts},BTCUSDT,100,10000,{acct},{pos},1.5,1.0')
        zf.writestr('BTCUSDT-metrics.csv', '\n'.join(lines) + '\n')
    return buf.getvalue()


class Settings(unittest.TestCase):
    def test_c14_models_registered_with_flags_and_never_live(self):
        self.assertIn(rp.N_WK, rp.MODELS)
        self.assertIn(rp.N_WHALE, rp.MODELS)
        d = ps.DEFAULTS['research_papers']
        for k in ('c14s1_wk_open_magnet', 'c14s2_top_acct_vs_pos'):
            self.assertTrue(d[k]['enabled'])
            self.assertEqual(d[k], rp.DEFAULT[k])
        for name in (rp.N_WK, rp.N_WHALE):
            self.assertNotIn(name, ps.DEFAULTS['active_models'])
            self.assertNotIn(name, ps.DEFAULTS['paper_only_models'])
            self.assertNotIn(name, ps.active_models(ROOT))
        self.assertTrue(rp.WHALE_FILE.endswith('.json'))
        self.assertTrue(rp.VISION_BASE.startswith('https://data.binance.vision/'))


class WkOpenMagnet(unittest.TestCase):
    cfg = rp.DEFAULT['c14s1_wk_open_magnet']

    def build_grid(self, last_t, stretch_pct, rev_bar=True):
        n = 800
        t0 = last_t - (n - 1) * H1
        closes = flat_alt(n - 2, amp=0.002, base=100.0)
        if stretch_pct < 0:
            c_prev = 100.0 * (1 + stretch_pct - (0.005 if rev_bar else -0.005))
            c_last = 100.0 * (1 + stretch_pct)
        else:
            c_prev = 100.0 * (1 + stretch_pct + (0.005 if rev_bar else -0.005))
            c_last = 100.0 * (1 + stretch_pct)
        closes += [c_prev, c_last]
        bars = bars_from(closes, t0=t0)
        wk_start = ((last_t // D1) - ((last_t // D1 + 3) % 7)) * D1
        for b in bars:
            if b['t'] == wk_start:
                b['o'] = 100.0
        return rp.Grid(bars)

    def test_long_short_and_reversal_color_and_day_filters(self):
        g = self.build_grid(MON0 + 6 * H1, -0.10, rev_bar=True)
        s, why = rp.signal_wk_open(g, g.n - 1, self.cfg)
        self.assertEqual((s['side'], why), ('LONG', 'SIGNAL'))
        self.assertAlmostEqual(s['tp_frac'], 0.7 * abs(100.0 / g.c[-1] - 1), places=10)
        self.assertAlmostEqual(s['sl_frac'], 1.5 * abs(100.0 / g.c[-1] - 1), places=10)
        self.assertEqual(s['max_bars'], 24)

        g_no_rev = self.build_grid(MON0 + 6 * H1, -0.10, rev_bar=False)
        self.assertEqual(rp.signal_wk_open(g_no_rev, g_no_rev.n - 1, self.cfg), (None, 'NO_REV_BAR'))

        g_sh = self.build_grid(MON0 + 2 * D1 + 12 * H1, 0.10, rev_bar=True)
        s_sh, why_sh = rp.signal_wk_open(g_sh, g_sh.n - 1, self.cfg)
        self.assertEqual((s_sh['side'], why_sh), ('SHORT', 'SIGNAL'))

        g_early = self.build_grid(MON0 + 5 * H1, -0.10, rev_bar=True)
        self.assertEqual(rp.signal_wk_open(g_early, g_early.n - 1, self.cfg), (None, 'TOO_EARLY_MON'))

        g_thu = self.build_grid(MON0 + 3 * D1 + 10 * H1, -0.10, rev_bar=True)
        self.assertEqual(rp.signal_wk_open(g_thu, g_thu.n - 1, self.cfg), (None, 'NOT_WEEK_DAY'))

        s_all, why_all = rp.signal_wk_open(g_thu, g_thu.n - 1, dict(self.cfg, days='all'))
        self.assertEqual((s_all['side'], why_all), ('LONG', 'SIGNAL'))


class WhaleSkew(unittest.TestCase):
    cfg = rp.DEFAULT['c14s2_top_acct_vs_pos']

    def make_sym_days(self, end_day_ms, last_pos=3.0, last_acct=1.0, n_days=30):
        out = {}
        for k in range(n_days - 1, 0, -1):
            d_s = rp._day_str(end_day_ms - k * D1)
            pos = 1.0 + (0.02 if k % 2 else -0.02)
            out[d_s] = [pos, 1.0]
        out[rp._day_str(end_day_ms)] = [last_pos, last_acct]
        return out

    def test_zip_parser_picks_last_valid_row(self):
        raw = make_zip([
            ('2026-12-20 00:00:00', '1.5', '1.8'),
            ('2026-12-20 23:55:00', '2.0', '2.6'),
            ('2026-12-20 23:59:00', '0', '2.5'),
        ])
        self.assertEqual(rp.parse_vision_metrics_zip(raw), (2.6, 2.0))

    def test_publication_lag_and_ffill_limit_48h(self):
        day_d = MON0
        sym_days = self.make_sym_days(day_d, last_pos=3.0, last_acct=1.0, n_days=20)
        z_before, d_before = rp.whale_daily_z(sym_days, day_d + D1 + 6 * H1, self.cfg)
        self.assertEqual(d_before, rp._day_str(day_d - D1))
        self.assertLess(abs(z_before), 1.5)
        z_on, d_on = rp.whale_daily_z(sym_days, day_d + D1 + 7 * H1, self.cfg)
        self.assertEqual(d_on, rp._day_str(day_d))
        self.assertGreater(z_on, 3.0)
        z_48, _ = rp.whale_daily_z(sym_days, day_d + D1 + 7 * H1 + 48 * H1, self.cfg)
        z_49, _ = rp.whale_daily_z(sym_days, day_d + D1 + 7 * H1 + 49 * H1, self.cfg)
        self.assertIsNotNone(z_48)
        self.assertIsNone(z_49)

    def test_signal_long_short_and_edge_trigger(self):
        n = 800
        day_d = MON0
        last_t = day_d + D1 + 8 * H1
        t0 = last_t - (n - 1) * H1
        c_long = flat_alt(n - 1, amp=0.002, base=100.0) + [90.0]
        g_long = rp.Grid(bars_from(c_long, t0=t0))
        sym_days_pos = self.make_sym_days(day_d, last_pos=3.0, last_acct=1.0, n_days=25)
        sig, why = rp.signal_whale(g_long, g_long.n - 1, self.cfg, sym_days_pos)
        self.assertEqual((sig['side'], why), ('LONG', 'SIGNAL'))
        self.assertAlmostEqual(sig['tp_frac'], sig['sigma_d'], places=10)
        self.assertAlmostEqual(sig['sl_frac'], sig['sigma_d'], places=10)
        self.assertEqual(sig['max_bars'], 48)

        c_dup = flat_alt(n - 2, amp=0.002, base=100.0) + [90.0, 89.5]
        g_dup = rp.Grid(bars_from(c_dup, t0=t0))
        self.assertEqual(rp.signal_whale(g_dup, g_dup.n - 1, self.cfg, sym_days_pos), (None, 'NOT_ONSET'))

        c_sh = flat_alt(n - 1, amp=0.002, base=100.0) + [110.0]
        g_sh = rp.Grid(bars_from(c_sh, t0=t0))
        sym_days_neg = self.make_sym_days(day_d, last_pos=0.33, last_acct=1.0, n_days=25)
        sig_s, why_s = rp.signal_whale(g_sh, g_sh.n - 1, self.cfg, sym_days_neg)
        self.assertEqual((sig_s['side'], why_s), ('SHORT', 'SIGNAL'))

    def test_scan_fetches_vision_zip_and_records_in_summary_no_http_451(self):
        with tempfile.TemporaryDirectory() as td:
            n = 800
            day_d = MON0
            last_t = day_d + D1 + 7 * H1
            t0 = last_t - (n - 1) * H1
            now_ms = last_t + H1 + 60_000
            c_btc = flat_alt(n - 1, amp=0.002, base=100.0) + [90.0]
            bars = bars_from(c_btc, t0=t0)
            mkt = {('BTC', '1h'): bars}
            env = FakeEnv({'BTC': bars}, ext_mode='451')

            def fake_bytes(url):
                if rp._day_str(day_d) in url:
                    return make_zip([('2026-12-14 23:55:00', '1.0', '3.0')])
                return make_zip([('2026-12-01 23:55:00', '1.0', '1.02' if url[-6] in '02468' else '0.98')])

            cfg = dict(rp.DEFAULT, core11=['BTC'],
                       c14s2_top_acct_vs_pos=dict(rp.DEFAULT['c14s2_top_acct_vs_pos'], metrics_workers=1))
            info = rp.scan(td, mkt, ['BTC'], now_ms, cfg, env.fetch, env.ext, sleep=lambda _: None, fetch_bytes=fake_bytes)
            self.assertEqual(info['status'], 'OK')
            self.assertEqual(info['whale_status'], 'OK')
            self.assertGreaterEqual(info['whale_fetched'], 15)
            self.assertEqual(info['entries'].get(rp.N_WHALE), 1)
            summ = json.loads((Path(td) / rp.SUMMARY_FILE).read_text(encoding='utf-8'))
            self.assertIn(rp.N_WK, summ['summary'])
            self.assertIn(rp.N_WHALE, summ['summary'])
            self.assertEqual(summ['whale_status'], 'OK')
            self.assertTrue((Path(td) / rp.WHALE_FILE).exists())


if __name__ == '__main__':
    unittest.main()
