"""CVD-прокси: метрики, провайдер с фолбэком, аннотации (не блокируют), paper-модель CVD_DIVERGENCE_REV_1H."""
import tempfile
import json
import unittest
from unittest import mock

import cvd_flow as cf
import public_signals as ps

H = 3_600_000
DAY = ps.DAY_MS
NOW = 1_800_000_000_000 // DAY * DAY + 10 * H
S = dict(ps.DEFAULTS, risk_ramp=dict(ps.DEFAULTS['risk_ramp'], force_stage='full'), daily_report_telegram=False, only_a_signals=False, majors_only=dict(ps.DEFAULTS['majors_only'], auto=False), streak_boost=dict(ps.DEFAULTS['streak_boost'], enabled=False), risk_stages=dict(ps.DEFAULTS['risk_stages'], enabled=False))   # тесты по умолчанию — полный этап   # легаси-тесты старой схемы риска; новая схема — tests/test_risk_stages.py
CFG = S['cvd']
T0 = NOW - 100 * H


def kl(t, c, v=100.0, tb=50.0):
    return [t, str(c), str(c), str(c), str(c), str(v), t + H - 1, '0', 1, str(tb), '0', '0']


def rows_from(closes, tb, last_t, v=100.0):
    n = len(closes)
    return [{'t': last_t - (n - 1 - i) * H, 'c': closes[i], 'v': v, 'tb': tb(i) if callable(tb) else tb}
            for i in range(n)]


class MetricsTests(unittest.TestCase):
    def test_parse_and_slope_divergence_both_sides(self):
        arr = [kl(T0 + i * H, 100 + i) for i in range(3)]
        self.assertEqual(len(cf.parse_klines(arr + [[1, 2]])), 3)
        up = rows_from([100 + i * 0.5 for i in range(40)], 30.0, T0)           # цена растёт, продают по рынку
        m = cf.metrics(up, T0, '1h', 12, CFG)
        self.assertAlmostEqual(m['cvd_slope'], -0.4)
        self.assertEqual(m['cvd_div'], 'BEARISH')
        dn = rows_from([100 - i * 0.5 for i in range(40)], 70.0, T0)           # цена падает, покупают
        m = cf.metrics(dn, T0, '1h', 12, CFG)
        self.assertAlmostEqual(m['cvd_slope'], 0.4)
        self.assertEqual(m['cvd_div'], 'BULLISH')
        flat = rows_from([100.0] * 40, 70.0, T0)
        self.assertEqual(cf.metrics(flat, T0, '1h', 12, CFG)['cvd_div'], 'NONE')
        self.assertIsNone(cf.metrics(up, T0 + H, '1h', 12, CFG))                  # нет бара якоря
        self.assertIsNone(cf.metrics(up[:5], up[4]['t'], '1h', 12, CFG))          # мало истории

    def test_agreement(self):
        self.assertEqual(cf.agreement('LONG', 0.1), 'AGREE')
        self.assertEqual(cf.agreement('SHORT', 0.1), 'DISAGREE')
        self.assertEqual(cf.agreement('SHORT', -0.1), 'AGREE')
        self.assertEqual(cf.agreement('LONG', None), 'NA')


class ProviderTests(unittest.TestCase):
    def good(self, host, symbol, frame, limit, timeout):
        return [kl(T0 + i * H, 100 + i) for i in range(60)]

    def test_fallback_to_second_host_and_cache(self):
        calls = []

        def fetch(host, *a):
            calls.append(host)
            if 'fapi' in host:
                raise OSError('HTTP 451')
            return self.good(host, *a)
        p = cf.Provider(CFG, fetch=fetch)
        self.assertEqual(len(p.get('BTC', '1h')), 60)
        self.assertEqual(p.source, 'binance_spot_mirror')
        p.get('BTC', '1h')
        self.assertEqual(len(calls), 2)                                      # второй вызов — из кэша

    def test_unavailable_returns_none_and_circuit_breaker(self):
        def boom(*a):
            raise OSError('HTTP 400')
        p = cf.Provider(CFG, fetch=boom)
        for s in ('A', 'B', 'C'):
            self.assertIsNone(p.get(s, '1h'))
        self.assertTrue(p.disabled)
        n = p.fetches
        self.assertIsNone(p.get('D', '1h'))
        self.assertEqual(p.fetches, n)                                      # после 3 неудач запросов больше нет
        self.assertTrue(p.summary()['errors'])

    def test_budget_and_disabled(self):
        p = cf.Provider(dict(CFG, max_fetches_per_run=1), fetch=self.good)
        self.assertIsNotNone(p.get('A', '1h'))
        self.assertIsNone(p.get('B', '1h'))
        self.assertIsNone(cf.Provider(dict(CFG, enabled=False), fetch=self.good).get('A', '1h'))

    def test_annotate_none_without_provider_or_data(self):
        row = {'symbol': 'X', 'frame': '1h', 'side': 'SHORT', 'signal_open_ms': T0}
        self.assertEqual(cf.annotate(None, row, CFG), {})
        p = cf.Provider(CFG, fetch=lambda *a: (_ for _ in ()).throw(OSError('x')))
        self.assertEqual(cf.annotate(p, row, CFG), {})


def synth(flip=False, cvd_ok=True):
    """80 часовых баров: два свинга (56 и 70), CVD расходится с ценой, на 79-м баре подтверждение разворота."""
    closes = [110.0] * 44
    closes += [110 - 0.8 * i for i in range(12)]            # 44..55 вниз
    closes += [100.0]                                       # 56 свинг-1
    closes += [101 + 1.7 * i for i in range(7)]             # 57..63 вверх
    closes += [111 - 2.2 * i for i in range(6)]             # 64..69 вниз
    closes += [96.0]                                        # 70 свинг-2 (ниже свинга-1)
    closes += [97 + 0.5 * i for i in range(8)]              # 71..78 вверх
    closes += [102.0]                                       # 79 подтверждение
    assert len(closes) == 80
    if flip:
        closes = [220 - c for c in closes]
    t0 = T0 - 79 * H
    bars, rows = [], []
    for i, c in enumerate(closes):
        o = c
        if i == 79:
            o = (220 - 100.2) if flip else 100.2
        bars.append({'t': t0 + i * H, 'o': o, 'h': max(o, c) * 1.003, 'l': min(o, c) * 0.997, 'c': c, 'v': 100.0})
        up_delta = (57 <= i <= 70) and cvd_ok
        tb = (80.0 if up_delta else 50.0) if not flip else (20.0 if up_delta else 50.0)
        rows.append({'t': bars[-1]['t'], 'c': c, 'v': 100.0, 'tb': tb})
    return bars, rows


class ModelTests(unittest.TestCase):
    def test_bullish_divergence_candidate(self):
        bars, rows = synth()
        z, st = cf.divergence_signal('ETH', bars, rows)
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual((z['strategy'], z['side'], z['frame']), ('CVD_DIVERGENCE_REV_1H', 'LONG', '1h'))
        frac = (z['reference_close'] - z['stop']) / z['reference_close']
        self.assertGreaterEqual(frac, 0.02)
        self.assertAlmostEqual(z['take'] - z['reference_close'], 2 * (z['reference_close'] - z['stop']))
        self.assertLess(z['stop'], min(b['l'] for b in bars[68:72]))        # стоп за свингом

    def test_bearish_divergence_candidate(self):
        bars, rows = synth(flip=True)
        z, st = cf.divergence_signal('ETH', bars, rows)
        self.assertEqual(st, 'CANDIDATE')
        self.assertEqual(z['side'], 'SHORT')
        self.assertGreater(z['stop'], max(b['h'] for b in bars[68:72]))
        self.assertAlmostEqual(z['reference_close'] - z['take'], 2 * (z['stop'] - z['reference_close']))

    def test_no_signal_without_divergence_or_data(self):
        bars, rows = synth(cvd_ok=False)
        self.assertEqual(cf.divergence_signal('ETH', bars, rows)[1], 'CHECKED_NO_SIGNAL')
        bars, rows = synth()
        self.assertEqual(cf.divergence_signal('ETH', bars, rows[30:])[1], 'CVD_DATA_MISSING')
        self.assertEqual(cf.divergence_signal('ETH', bars, [])[1], 'DATA_MISSING')

    def test_latest_graceful_when_cvd_unavailable(self):
        bars, rows = synth()
        p = cf.Provider(CFG, fetch=lambda *a: (_ for _ in ()).throw(OSError('451')))
        out, st = cf.latest('ETH', {('ETH', '1h'): bars}, p)
        self.assertEqual(out, [])
        self.assertEqual(st['CVD_DIVERGENCE_REV_1H'], 'CVD_UNAVAILABLE')
        self.assertEqual(cf.latest('ETH', {}, p)[1]['CVD_DIVERGENCE_REV_1H'], 'NATIVE_DATA_MISSING')

    def test_latest_with_provider_returns_candidate(self):
        bars, rows = synth()
        raw = [kl(r['t'], r['c'], r['v'], r['tb']) for r in rows]
        p = cf.Provider(CFG, fetch=lambda *a: raw)
        out, st = cf.latest('ETH', {('ETH', '1h'): bars}, p)
        self.assertEqual(len(out), 1)


class FakeProvider:
    def __init__(self, rows):
        self.rows = rows
        self.disabled = False

    def get(self, symbol, frame):
        return self.rows

    def summary(self):
        return {'enabled': True, 'fetches': 1, 'ok': 1, 'source': 'fake', 'errors': []}


def row(strategy='OI_PRICE_EXPANSION_PROXY_SHORT_1H', side='SHORT', symbol='DOGE', stop=103.0, take=94.0):
    sig = NOW - 2 * H
    return {'id': f'{symbol}:1h:{strategy}:{sig}', 'symbol': symbol, 'frame': '1h', 'strategy': strategy,
            'side': side, 'signal_open_ms': sig, 'reference_close': 100.0, 'stop': stop, 'take': take,
            'status': 'pending', 'earliest_entry_ms': NOW + H, 'registered_at_ms': NOW - 600_000}


class AnnotationTests(unittest.TestCase):
    def run_prepare(self, rows, provider, regime='DOWNTREND'):
        state = {'notified': {}}
        with mock.patch.object(ps, 'btc_regime', return_value=regime), mock.patch.object(ps, 'CVD_PROVIDER', provider):
            out = ps.prepare(tempfile.mkdtemp(), {'trades': rows}, {'trades': []}, state, {}, NOW, None, S)
        return out, state

    def rising_sell_rows(self):
        sig = NOW - 2 * H
        return rows_from([100 + 0.5 * i for i in range(40)], 30.0, sig)

    def test_live_signal_annotated_and_never_blocked(self):
        r = row()
        (notes, rep), st = self.run_prepare([r], FakeProvider(self.rising_sell_rows()))
        self.assertEqual(len([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]), 1)
        rec = st['public_signals']['sent'][r['id']]
        self.assertEqual((rec['cvd_agree'], rec['cvd_div']), ('AGREE', 'BEARISH'))
        self.assertLess(rec['cvd_slope'], 0)
        # лонг против CVD: помечен DISAGREE, но НЕ блокируется
        lg = row(strategy='BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H', side='LONG', symbol='LNG', stop=97.0, take=106.0)
        (notes, rep), st = self.run_prepare([lg], FakeProvider(self.rising_sell_rows()), regime='UPTREND')
        self.assertEqual(st['public_signals']['sent'][lg['id']]['cvd_agree'], 'DISAGREE')
        self.assertEqual(len([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]), 1)

    def test_no_provider_or_failing_provider_does_not_break_signals(self):
        r = row()
        (notes, rep), st = self.run_prepare([r], None)
        self.assertEqual(len(notes), 1)
        self.assertNotIn('cvd_agree', st['public_signals']['sent'][r['id']])
        bad = FakeProvider(None)
        (notes, rep), st = self.run_prepare([row()], bad)
        self.assertEqual(len(notes), 1)

    def test_cvd_model_promoted_and_paper_only_tracked_never_sent(self):
        s = ps.load_settings('.')
        self.assertIn('CVD_DIVERGENCE_REV_1H', s['active_models'])
        self.assertNotIn('CVD_DIVERGENCE_REV_1H', s['paper_only_models'])
        r = row(strategy='RS_LONG_VS_BTC_DOWN_1H', side='LONG', symbol='PPP', stop=97.0, take=106.0)
        (notes, rep), st = self.run_prepare([r], FakeProvider(self.rising_sell_rows()), regime='UPTREND')
        self.assertEqual(notes, [])
        rec = st['public_signals']['paper'][r['id']]
        self.assertEqual(rec['cvd_agree'], 'DISAGREE')
        self.assertEqual(st['public_signals']['sent'], {})

    def run_prepare_funding(self, rows, funding, enforce=False, regime='DOWNTREND'):
        state = {'notified': {}}
        s = dict(S, funding_filter=dict(S['funding_filter'], enforce_live=enforce))
        with mock.patch.object(ps, 'btc_regime', return_value=regime), mock.patch.object(ps, 'FUNDING', funding):
            out = ps.prepare(tempfile.mkdtemp(), {'trades': rows}, {'trades': []}, state, {}, NOW, None, s)
        return out, state

    def test_funding_annotated_on_live_and_paper_not_blocking_by_default(self):
        r = row()                                  # SHORT, funding отрицательный -> FAIL, но отправляется
        (notes, rep), st = self.run_prepare_funding([r], {r['symbol']: {'pct8h': -0.02}})
        self.assertEqual(len([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')]), 1)
        rec = st['public_signals']['sent'][r['id']]
        self.assertEqual((rec['funding_pass'], rec['funding_pct8h']), ('FAIL', -0.02))
        p = row(strategy='RS_LONG_VS_BTC_DOWN_1H', side='LONG', symbol='PPP', stop=97.0, take=106.0)
        (notes, rep), st = self.run_prepare_funding([p], {'PPP': {'pct8h': 0.09}}, regime='UPTREND')
        self.assertEqual(st['public_signals']['paper'][p['id']]['funding_pass'], 'FAIL')
        self.assertEqual(notes, [])

    def test_enforce_live_blocks_only_live_models(self):
        r = row()
        (notes, rep), st = self.run_prepare_funding([r], {r['symbol']: {'pct8h': -0.02}}, enforce=True)
        self.assertEqual([n for n in notes if n[0].startswith('PUBLIC_SIGNAL')], [])
        self.assertIn('FUNDING_FAIL_SHORT', json.dumps(rep['skips_this_run']))
        p = row(strategy='RS_LONG_VS_BTC_DOWN_1H', side='LONG', symbol='PPP', stop=97.0, take=106.0)
        (notes, rep), st = self.run_prepare_funding([p], {'PPP': {'pct8h': 0.09}}, enforce=True, regime='UPTREND')
        self.assertIn(p['id'], st['public_signals']['paper'])         # paper не блокируется


if __name__ == '__main__':
    unittest.main()


class DeadHostTests(unittest.TestCase):
    def test_451_host_skipped_after_first_failure(self):
        import urllib.error
        calls = []
        rows = [[i * 3_600_000, '1', '1', '1', '1', '10', i * 3_600_000 + 1, '0', 1, '5', '0', '0'] for i in range(40)]

        def fetch(host, symbol, frame, limit, timeout):
            calls.append(host)
            if 'fapi' in host:
                raise urllib.error.HTTPError(host, 451, 'x', {}, None)
            return rows
        prov = cf.Provider({'enabled': True}, fetch=fetch)
        if prov is None:
            self.skipTest('Provider без fetch-параметра')
        prov.get('BTC', '1h'); prov.get('ETH', '1h')
        self.assertEqual(sum(1 for c in calls if 'fapi' in c), 1)
        self.assertEqual(prov.summary()['source'], 'binance_spot_mirror')
