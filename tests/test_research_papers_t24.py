"""T-24: бумажные модели c11s1_asia_vwap и c12s2_mkt_oi_flush (только research_paper_*.json, без Telegram)."""
import json, math, tempfile, unittest
from pathlib import Path

from test_research_papers import (ROOT, H1, rp, ps, bars_from, aligned_t0, range_series, long_row, FakeEnv, make_market,
                                  flat_alt)

CORE = ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'LTC', 'SUI']


class Settings(unittest.TestCase):
    def test_new_models_registered_with_flags_and_never_live(self):
        self.assertIn(rp.N_ASIA, rp.MODELS)
        self.assertIn(rp.N_OIF, rp.MODELS)
        d = ps.DEFAULTS['research_papers']
        for k in ('c11s1_asia_vwap', 'c12s2_mkt_oi_flush'):
            self.assertTrue(d[k]['enabled'])
            self.assertEqual(d[k], rp.DEFAULT[k])
        for name in (rp.N_ASIA, rp.N_OIF):
            self.assertNotIn(name, ps.DEFAULTS['active_models'])
            self.assertNotIn(name, ps.active_models(ROOT))
        self.assertEqual(rp.OI_PATH, '/futures/data/openInterestHist')
        self.assertTrue(rp.OI_FILE.endswith('.json'))


class AsiaSignal(unittest.TestCase):
    cfg = rp.DEFAULT['c11s1_asia_vwap']

    def grid(self, move, last_hour):
        c = range_series(move)
        return rp.Grid(bars_from(c, t0=aligned_t0(len(c), last_hour)))

    def test_long_short_only_in_asia_hours(self):
        g = self.grid(-0.15, 2)
        s, why = rp.signal_asia(g, len(g.c) - 1, self.cfg)
        self.assertEqual((s['side'], why), ('LONG', 'SIGNAL'))
        self.assertAlmostEqual(s['sl_frac'], 1.5 * s['tp_frac'])
        self.assertEqual(s['force_exit_hour'], 7)
        self.assertLess(s['ind']['er72'], 0.3)
        g = self.grid(0.15, 4)
        self.assertEqual(rp.signal_asia(g, len(g.c) - 1, self.cfg)[0]['side'], 'SHORT')
        g = self.grid(-0.15, 5)
        self.assertEqual(rp.signal_asia(g, len(g.c) - 1, self.cfg), (None, 'NOT_ASIA_HOUR'))
        g = self.grid(0.0, 1)
        self.assertEqual(rp.signal_asia(g, len(g.c) - 1, self.cfg)[1], 'INSIDE_BAND')

    def test_session_exit_at_close_of_0700_bar_and_stop_first(self):
        r, t = long_row(max_bars=24)
        t = (t // (24 * H1)) * 24 * H1 + 5 * H1                 # вход на закрытии бара 05:00 → бары 06:00, 07:00
        for v in ('ib', 'co'):
            r[v]['eval_t'] = t
        r['signal_open_ms'], r['force_exit_hour'] = t, 7
        b6 = {'t': t + H1, 'o': 100, 'h': 100.5, 'l': 99.5, 'c': 100.2}
        b7 = {'t': t + 2 * H1, 'o': 100.2, 'h': 100.6, 'l': 99.6, 'c': 100.4}
        for v in ('ib', 'co'):
            self.assertFalse(rp.step_bar(r, v, b6, rp.DEFAULT))
            self.assertTrue(rp.step_bar(r, v, b7, rp.DEFAULT))
            self.assertEqual((r[v]['reason'], r[v]['exit'], r[v]['exit_t']), ('session_exit', 100.4, t + 3 * H1))
        r, t = long_row(max_bars=24)
        r['force_exit_hour'] = (t // H1 + 1) % 24
        rp.step_bar(r, 'ib', {'t': t + H1, 'o': 100, 'h': 104, 'l': 97, 'c': 101}, rp.DEFAULT)
        self.assertEqual(r['ib']['reason'], 'both_stop_first')


def oi_market(drop):
    """11 монет: последние 24 бара падение ~ -6% (ret_z < -1); OI за 24 ч падает на drop."""
    n = 800
    t0 = aligned_t0(n, 10)
    grids, oi = {}, {}
    for s in CORE:
        c = flat_alt(n - 24, amp=0.002) + [100 * (1 - 0.0025 * k) for k in range(1, 25)]
        grids[s] = rp.Grid(bars_from(c, t0=t0))
        last = t0 + (n - 1) * H1
        oi[s] = {str(last + H1 - k * H1): 1000.0 * (1 - drop * (24 - k) / 24 if k <= 24 else 1.0) for k in range(0, 40)}
        oi[s] = {k: v for k, v in oi[s].items()}
    return grids, oi, t0 + (n - 1) * H1


class OiFlush(unittest.TestCase):
    cfg = rp.DEFAULT['c12s2_mkt_oi_flush']

    def test_median_condition(self):
        grids, oi, t = oi_market(0.10)
        lo, st = rp.oi_flush_state(grids, oi, CORE, t, self.cfg)
        self.assertTrue(lo)
        self.assertAlmostEqual(st['oi_med'], math.log(0.9), places=6)
        self.assertLess(st['ret_z_med'], -1)
        self.assertEqual(len(st['ok']), 11)
        grids, oi, t = oi_market(0.02)
        self.assertFalse(rp.oi_flush_state(grids, oi, CORE, t, self.cfg)[0])

    def test_oi_ffill_limit_3(self):
        s = {str(10 * H1): 5.0}
        self.assertEqual(rp.oi_at(s, 13 * H1), 5.0)
        self.assertIsNone(rp.oi_at(s, 14 * H1))

    def test_451_recorded_cleanly_no_rows(self):
        bars, md, now = make_market({s: range_series(0.0) for s in CORE})
        env = FakeEnv(bars, ext_mode='451')
        with tempfile.TemporaryDirectory() as root:
            info = rp.scan(root, md, CORE, now, json.loads(json.dumps(rp.DEFAULT)), env.fetch, env.ext, sleep=lambda s: None)
            self.assertEqual(info['oi_status'], 'BLOCKED_HTTP_451')
            self.assertEqual(info['skips'][rp.N_OIF].get('OI_HTTP_451'), 1)
            led = json.loads(Path(root, rp.LEDGER_FILE).read_text())
            self.assertEqual([r for r in led['trades'] if r['strategy'] == rp.N_OIF], [])
            self.assertTrue(all('/futures/data/' in u for u, _ in env.ext_calls if 'okx.com' not in u and 'open-api.bingx.com' not in u))
            self.assertTrue(Path(root, rp.OI_FILE).exists())


if __name__ == '__main__':
    unittest.main()
