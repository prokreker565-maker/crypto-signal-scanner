"""Свежий OI для c12s2_mkt_oi_flush: OKX rubik 1H (основной), BingX-снимки (резерв), Binance vision (последний резерв)."""
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

import research_papers as rp

H1 = rp.H1
CORE = rp.CORE11


def okx_doc(hour_close, n=40, base=1000.0, drop=0.0):
    """OKX 1H rows: ts = начало часа = hour_close - 1ч; значение падает на drop за последние 24 ч."""
    rows = []
    for k in range(n):
        close = hour_close - k * H1
        back = min(k, 24)
        val = base * (1 - drop * (24 - back) / 24) if k <= 24 else base
        rows.append([str(close - H1), '1', str(val), '1'])
    return {'code': '0', 'data': rows, 'msg': ''}


class Mapping(unittest.TestCase):
    def test_symbol_mapping(self):
        self.assertEqual(rp.okx_inst_id('BTC'), 'BTC-USDT-SWAP')
        self.assertEqual(rp.okx_inst_id('btc-usdt'), 'BTC-USDT-SWAP')
        self.assertEqual(rp.okx_inst_id('SUIUSDT'), 'SUI-USDT-SWAP')
        self.assertEqual(rp.okx_inst_id('1000PEPE'), '1000PEPE-USDT-SWAP')

    def test_parse_shifts_to_hour_close_and_drops_open_hour(self):
        now = 100 * H1 + 5 * 60_000
        doc = {'code': '0', 'data': [['%d' % (100 * H1), '5', '11.5', '1'],      # текущий незакрытый час
                                     ['%d' % (99 * H1), '5', '10.5', '1'],
                                     ['%d' % (98 * H1 + 1), '5', '9', '1'],      # не на часе
                                     ['%d' % (97 * H1), '5', '0', '1']]}         # нулевой OI
        out = rp.parse_okx_oi_history(doc, now)
        self.assertEqual(out, {str(100 * H1): 10.5})

    def test_parse_rejects_errors(self):
        with self.assertRaises(ValueError):
            rp.parse_okx_oi_history({'code': '50011', 'data': []}, 0)
        with self.assertRaises(ValueError):
            rp.parse_okx_oi_history([], 0)


class Refresh(unittest.TestCase):
    def test_refresh_uses_okx_and_coin_units(self):
        calls = []
        now = 500 * H1 + 60_000

        def ext(url, params=None):
            calls.append((url, params))
            return okx_doc(500 * H1)
        cache = {}
        ok, errs = rp.okx_oi_refresh(ext, cache, ['BTC', 'ETH'], now, None)
        self.assertEqual((ok, errs), (2, []))
        self.assertTrue(all(u == rp.OKX_OI_HIST for u, _ in calls))
        self.assertEqual(calls[0][1]['instId'], 'BTC-USDT-SWAP')
        self.assertEqual(calls[0][1]['period'], '1H')
        self.assertEqual(max(int(k) for k in cache['okx']['BTC']), 500 * H1)

    def test_refresh_records_http_errors(self):
        def ext(url, params=None):
            raise urllib.error.HTTPError(url, 429, 'limit', {}, None)
        ok, errs = rp.okx_oi_refresh(ext, {}, ['BTC'], 10 * H1, None)
        self.assertEqual(ok, 0)
        self.assertEqual(errs, ['BTC:HTTP_429'])


class BingxFallback(unittest.TestCase):
    def test_state_series_converted_to_coins(self):
        bars = [{'t': k * H1, 'o': 10, 'h': 10, 'l': 10, 'c': 10.0, 'v': 1} for k in range(0, 50)]
        grids = {'BTC': rp.Grid(bars)}
        rows = [[h * H1 + 2 * 60_000, 1000.0 + h] for h in range(10, 40)]
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'state.json').write_text(json.dumps({'oi_series': {'BTC': rows}}))
            out = rp.bingx_series_from_state(root, grids, ['BTC', 'SUI'])
        self.assertNotIn('SUI', out)
        self.assertAlmostEqual(out['BTC'][str(20 * H1)], 1020.0 / 10.0)

    def test_live_snapshot_only_near_hour_close(self):
        def ext(url, params=None):
            if url.endswith('openInterest'):
                return {'code': 0, 'data': {'symbol': 'BTC-USDT', 'openInterest': '5000', 'time': 30 * H1 + 60_000}}
            return {'code': 0, 'data': {'price': '50'}}
        self.assertEqual(rp.bingx_live_oi_coins(ext, 'BTC', 30 * H1 + 60_000), (30 * H1, 100.0))
        self.assertIsNone(rp.bingx_live_oi_coins(ext, 'BTC', 30 * H1 + 30 * 60_000))


class Selection(unittest.TestCase):
    def test_prefers_okx_then_bingx_then_binance_without_mixing(self):
        t = 200 * H1
        need = t + H1
        cache = {'okx': {'BTC': {str(need): 1.0}},
                 'bingx': {'BTC': {str(need): 2.0}, 'ETH': {str(need): 3.0}},
                 'v': {'BTC': {str(need): 4.0}, 'ETH': {str(need): 5.0}, 'SOL': {str(need - 15 * H1): 6.0}}}
        view, used = rp.select_oi_series(cache, ['BTC', 'ETH', 'SOL', 'XRP'], t, 48)
        self.assertEqual(used, {'BTC': 'okx', 'ETH': 'bingx', 'SOL': 'binance'})
        self.assertEqual(view['BTC'][str(need)], 1.0)
        self.assertEqual(view['SOL'][str(need - 15 * H1)], 6.0)

    def test_stale_okx_yields_to_fresh_fallback(self):
        t = 200 * H1
        cache = {'okx': {'BTC': {str(t + H1 - 10 * H1): 1.0}}, 'v': {'BTC': {str(t + H1): 4.0}}}
        _, used = rp.select_oi_series(cache, ['BTC'], t, 3)
        self.assertEqual(used['BTC'], 'binance')


class ScanIntegration(unittest.TestCase):
    def test_scan_uses_fresh_okx_when_binance_blocked(self):
        from test_research_papers import FakeEnv, make_market
        from test_research_papers_t24 import oi_market
        grids, _, last = oi_market(0.10)
        bars = {s: [{'t': grids[s].t(i), 'o': grids[s].o[i], 'h': grids[s].h[i], 'l': grids[s].l[i],
                     'c': grids[s].c[i], 'v': grids[s].v[i]} for i in range(grids[s].n)] for s in CORE}
        md = {(s, '1h'): b[-500:] for s, b in bars.items()}
        now = last + H1 + 120_000
        env = FakeEnv(bars, ext_mode='451')
        okx_calls = []

        def ext(url, params=None):
            if 'okx.com' in url:
                okx_calls.append(params['instId'])
                sym = params['instId'].split('-')[0]
                doc = okx_doc(last + H1, drop=0.10)
                return doc
            return env.ext(url, params)
        with tempfile.TemporaryDirectory() as root:
            info = rp.scan(root, md, CORE, now, json.loads(json.dumps(rp.DEFAULT)), env.fetch, ext,
                           sleep=lambda s: None)
            self.assertEqual(info['status'], 'OK')
            self.assertEqual(info.get('oi_status'), 'OK_FRESH')
            self.assertEqual(info['oi_sources']['okx'], 11)
            self.assertEqual(len(set(okx_calls)), 11)
            self.assertFalse(any(rp.OI_PATH in u for u, _ in env.ext_calls))
            cache = json.loads(Path(root, rp.OI_FILE).read_text())
            self.assertEqual(len(cache['okx']), 11)


if __name__ == '__main__':
    unittest.main()
