import unittest
from pathlib import Path

import public_signals as ps

HH = dict(ps.DEFAULTS['hash_hedge'])


def _row(strategy='MTF_LAB_WEEKLY_FLIP_SHORT_1H', side='SHORT', ref=100.0, stop=103.0, take=95.5):
    return {'side': side, 'symbol': 'SOL', 'frame': '1h', 'strategy': strategy,
            'reference_close': ref, 'stop': stop, 'take': take}


class HashHedgeSizingTests(unittest.TestCase):
    def render(self, row=None, s=None, top_tier=True, limit=None):
        s = s or ps.load_settings()
        row = row or _row()
        sz = ps.size_position(row['reference_close'], row['stop'], row['side'], s)
        return ps.format_message(row, sz, 'DOWNTREND', s, grade={'grade': 'A', 'score': 7}, limit=limit,
                                 top_tier=top_tier)

    def test_defaults_match_settings_json(self):
        self.assertEqual(ps.load_settings()['hash_hedge'], ps.DEFAULTS['hash_hedge'])
        self.assertEqual(HH['max_notional_usd'], 9900.0)
        self.assertEqual(HH['risk_pct'], 1.0)
        self.assertEqual(HH['max_leverage'], 5.0)

    def test_top_model_gets_line_with_fee_adjusted_risk(self):
        z = ps.hash_hedge_sizing(100.0, 103.0, HH)          # стоп 3%
        eff = 0.03 + 0.0006
        self.assertAlmostEqual(z['notional'], 100.0 / eff, places=6)
        self.assertAlmostEqual(z['margin'], z['notional'] / 5.0, places=9)
        self.assertLessEqual(z['actual_risk_usd'], 100.0 + 1e-9)
        self.assertFalse(z['capped'])
        txt = self.render()
        self.assertIn(f"\n\n<b>Hash Hedge $10k</b>\n<b>Сумма (USDT): ${z['margin']:.0f}</b> (в поле «Сумма» · 5x, изолированная)\n"
                      f"Позиция с 5x: {z['notional']:.0f} USDT · риск $100\n"
                      f"Тейк — Лимит, стоп — Рынок", txt)
        self.assertIn('<b>Ставить: $', txt)                # строки BingX на месте

    def test_long_side_same_math(self):
        a = ps.hash_hedge_sizing(100.0, 97.0, HH)
        b = ps.hash_hedge_sizing(100.0, 103.0, HH)
        self.assertAlmostEqual(a['notional'], b['notional'], places=9)

    def test_non_top_model_has_no_line(self):
        # С allowed_models блок зависит от модели, а не от top_tier: модель вне списка — без блока даже при top_tier=True.
        txt = self.render(row=_row(strategy='VWAP_RANGE_REV_1H'), top_tier=False)
        self.assertNotIn('Hash Hedge $10k', txt)
        self.assertNotIn('Hash Hedge $10k', self.render(row=_row(strategy='VWAP_RANGE_REV_1H'), top_tier=True))
        # Без списка — прежнее правило: не топ-модель без блока.
        s = dict(ps.load_settings(), hash_hedge={k: v for k, v in HH.items() if k != 'allowed_models'})
        self.assertNotIn('Hash Hedge $10k', self.render(s=s, top_tier=False))

    def test_top_models_only_false_shows_for_all(self):
        # top_models_only действует только без allowed_models (fallback).
        base = {k: v for k, v in HH.items() if k != 'allowed_models'}
        s = dict(ps.load_settings(), hash_hedge=dict(base, top_models_only=False))
        self.assertIn('<b>Hash Hedge $10k</b>', self.render(s=s, top_tier=False))

    def test_tight_stop_hits_9900_cap(self):
        # стоп ~2% (минимум сканера min_stop_pct=2): 100 / 0.0206 ≈ 4854 — не упирается;
        # проверяем потолок на гипотетически узком стопе 0.5%
        z = ps.hash_hedge_sizing(100.0, 100.5, HH)
        self.assertTrue(z['capped'])
        self.assertEqual(z['notional'], 9900.0)
        self.assertAlmostEqual(z['margin'], 1980.0, places=9)
        self.assertAlmostEqual(z['actual_risk_usd'], 9900.0 * (0.005 + 0.0006), places=6)
        self.assertLess(z['actual_risk_usd'], 100.0)
        txt = self.render(row=_row(ref=100.0, stop=100.5, take=99.0))
        self.assertIn(f"<b>Hash Hedge $10k</b>\n<b>Сумма (USDT): $1980</b> (в поле «Сумма» · 5x, изолированная)\n"
                      f"Позиция с 5x: 9900 USDT · риск ${z['actual_risk_usd']:.2f}\n"
                      f"Тейк — Лимит, стоп — Рынок", txt)
        self.assertLessEqual(z['notional'], 9985.02)

    def test_cap_via_max_margin_pct_fallback(self):
        cfg = {k: v for k, v in HH.items() if k != 'max_notional_usd'}
        cfg['max_margin_pct'] = 19.8
        z = ps.hash_hedge_sizing(100.0, 100.5, cfg)
        self.assertAlmostEqual(z['notional'], 9900.0, places=6)

    def test_disabled_or_invalid_omits_line(self):
        s = dict(ps.load_settings(), hash_hedge=dict(HH, enabled=False))
        self.assertNotIn('Hash Hedge $10k', self.render(s=s))
        for entry, sl in ((0, 103.0), (100.0, 0), (-1, 103.0), (100.0, 100.0), (None, 103.0), ('x', 103.0),
                          (float('nan'), 103.0)):
            self.assertIsNone(ps.hash_hedge_sizing(entry, sl, HH))
        self.assertIsNone(ps.hash_hedge_line({'reference_close': 100.0, 'stop': 0}, ps.load_settings(), top_tier=True))
        self.assertIsNone(ps.hash_hedge_line({'reference_close': 100.0}, ps.load_settings(), top_tier=True))

    def test_limit_price_not_used_market_entry(self):
        lim = {'price': 99.5, 'valid_bars': 2}
        self.assertEqual(ps.hash_hedge_line(_row(), ps.load_settings(), limit=lim, top_tier=True),
                         ps.hash_hedge_line(_row(), ps.load_settings(), top_tier=True))

    def test_top_tier_matches_weighting_basis(self):
        s = ps.load_settings()
        now = 1_800_000_000_000
        def res(rs):
            return [{'r': r, 'closed_ms': now - i * 3_600_000} for i, r in enumerate(rs)]
        top = [1.5] * 13 + [-1.0] * 7          # PF = 19.5/7 ≈ 2.79, avg > 0, n = 20
        mid = [1.0] * 11 + [-1.0] * 9          # PF ≈ 1.22
        few = [1.5] * 5 + [-1.0] * 2           # n = 7 < 10
        neg = [-1.0] * 20
        models = ['TOP', 'MID', 'FEW', 'NEG']
        w = ps.compute_weights(models, {'TOP': res(top), 'MID': res(mid), 'FEW': res(few), 'NEG': res(neg)},
                               None, now, s)
        self.assertEqual(w['TOP']['basis'], 'top_pf')
        for m in models:
            self.assertEqual(ps.is_top_tier_model(w[m], s), w[m]['basis'] == 'top_pf', m)
        self.assertTrue(ps.is_top_tier_model({'n': 12, 'pf': 1.8, 'avg_r': 0.2}, s))   # без basis — по статистике
        self.assertFalse(ps.is_top_tier_model({'n': 9, 'pf': 3.0, 'avg_r': 0.5}, s))
        self.assertFalse(ps.is_top_tier_model({'basis': 'top_pf', 'paused': True}, s))
        self.assertFalse(ps.is_top_tier_model(None, s))


class TelegramBoldPayloadTests(unittest.TestCase):
    def test_plain_messages_unchanged(self):
        for txt in ('🔴 SHORT SOL-USDT · 1h [A]', '⚠️ WR < 45% · PF > 1.3 & ещё', ''):
            self.assertEqual(ps.telegram_text_payload(txt), {'text': txt})

    def test_bold_message_html_and_escaped(self):
        msg = 'Стоп: 1 < 2 & PF > 1\n<b>Hash Hedge $10k:</b> Кол-во 2930 USDT'
        p = ps.telegram_text_payload(msg)
        self.assertEqual(p['parse_mode'], 'HTML')
        self.assertEqual(p['text'], 'Стоп: 1 &lt; 2 &amp; PF &gt; 1\n<b>Hash Hedge $10k:</b> Кол-во 2930 USDT')

    def test_scanner_uses_payload_helper(self):
        src = (Path(__file__).resolve().parent.parent / 'scanner.py').read_text(encoding='utf-8')
        self.assertIn('public_signals.telegram_text_payload(text)', src)

    def test_rendered_line_bold(self):
        s = ps.load_settings()
        row = _row()
        sz = ps.size_position(row['reference_close'], row['stop'], row['side'], s)
        txt = ps.format_message(row, sz, 'DOWNTREND', s, top_tier=True)
        self.assertIn('\n<b>Hash Hedge $10k</b>\n<b>Сумма (USDT): $', txt)
        self.assertEqual(ps.telegram_text_payload(txt)['parse_mode'], 'HTML')



class HashHedgeAllowedSymbolsTests(unittest.TestCase):
    def render(self, symbol, s=None, top_tier=True):
        s = s or ps.load_settings()
        row = dict(_row(), symbol=symbol)
        sz = ps.size_position(row['reference_close'], row['stop'], row['side'], s)
        return ps.format_message(row, sz, 'DOWNTREND', s, grade={'grade': 'A', 'score': 7}, top_tier=top_tier)

    def test_settings_allowed_symbols_official_list(self):
        import json
        raw = json.loads((Path(__file__).resolve().parent.parent / 'settings.json').read_text(encoding='utf-8'))
        lst = raw['hash_hedge']['allowed_symbols']
        self.assertTrue(lst)
        self.assertEqual(len(lst), 135)
        self.assertEqual(lst, sorted(set(lst)))
        self.assertTrue(all(x == x.upper() and 'USDT' not in x for x in lst))
        for c in ('BTC', 'ETH', 'SOL', 'PEPE', 'SHIB', 'BONK', 'FLOKI'):
            self.assertIn(c, lst)
        for c in ('ALLO', 'BLESS'):
            self.assertNotIn(c, lst)
        self.assertEqual(ps.load_settings()['hash_hedge']['allowed_symbols'], lst)

    def test_listed_coins_get_block(self):
        for sym in ('SOL', 'SOLUSDT', 'SOL-USDT', 'BTC-USDT', 'btc/usdt', 'ETHUSDT', '1000PEPE', '1000PEPE-USDT',
                    '1000SHIB-USDT', '1000BONK', 'FLOKI-USDT'):
            self.assertIn('<b>Hash Hedge $10k</b>', self.render(sym), sym)

    def test_unlisted_coins_omit_block_but_keep_bingx_alert(self):
        for sym in ('ALLO', 'ALLOUSDT', 'ALLO-USDT', 'BLESS', 'BLESSUSDT', 'BLESS-USDT'):
            txt = self.render(sym)
            self.assertNotIn('Hash Hedge $10k', txt, sym)
            self.assertIn(f"\u2014 {sym}USDT</b>", txt)      # обычный алерт BingX на месте
            self.assertIn('<b>Ставить: $', txt)
            self.assertIn('<b>Стоп: ', txt)

    def test_backward_compatible_without_allowed_symbols(self):
        base = {k: v for k, v in HH.items() if k != 'allowed_symbols'}
        for hh in (base, dict(base, allowed_symbols=[]), dict(base, allowed_symbols=None)):
            s = dict(ps.load_settings(), hash_hedge=hh)
            for sym in ('ALLO', 'BLESSUSDT', 'SOL'):
                self.assertIn('<b>Hash Hedge $10k</b>', self.render(sym, s=s), (hh, sym))
        self.assertTrue(ps.is_hash_hedge_symbol('ALLO', {}))
        self.assertTrue(ps.is_hash_hedge_symbol('ALLO', None))

    def test_normalize_and_helper(self):
        for sym in ('BTC', 'btc', 'BTCUSDT', 'BTC-USDT', 'BTC/USDT', 'BTC_USDT', 'BTC/USDT:USDT'):
            self.assertEqual(ps.normalize_hash_hedge_symbol(sym), 'BTC', sym)
        self.assertEqual(ps.normalize_hash_hedge_symbol('1000PEPE-USDT'), '1000PEPE')
        cfg = ps.load_settings()['hash_hedge']
        self.assertTrue(ps.is_hash_hedge_symbol('1000BONK-USDT', cfg))
        self.assertFalse(ps.is_hash_hedge_symbol('ALLOUSDT', cfg))
        self.assertFalse(ps.is_hash_hedge_symbol('', cfg))


ALLOWED_6 = ["OI_PRICE_EXPANSION_REAL_OI_SHORT_1H", "MTF_LAB_WEEKLY_FLIP_SHORT_1H", "VWAP_RANGE_MR_SENS_LONG_1H",
             "PUMP_FADE_SHORT_15M_1H", "C9S1_HOURNORM_CLIMAX_LONG_1H", "C8S1_WEEKEND_VWAP_LONG_1H",
             "MR_VWAP_ADX_MEAN_1H", "C7S1_NAKED_POC_V2_1H"]
EXCLUDED = ("VWAP_RANGE_REV_1H", "CVD_DIVERGENCE_REV_1H")


class HashHedgeAllowedModelsTests(unittest.TestCase):
    def render(self, strategy, symbol='SOL', s=None, top_tier=False, model_state=None):
        s = s or ps.load_settings()
        row = dict(_row(strategy=strategy), symbol=symbol)
        sz = ps.size_position(row['reference_close'], row['stop'], row['side'], s)
        return ps.format_message(row, sz, 'DOWNTREND', s, grade={'grade': 'A', 'score': 7}, top_tier=top_tier,
                                 model_state=model_state)

    def assert_bingx_alert(self, txt, symbol='SOL'):
        self.assertIn(f"\u2014 {symbol}USDT</b>", txt)
        self.assertIn('<b>Ставить: $', txt)
        self.assertIn('<b>Тейк: ', txt)
        self.assertIn('<b>Стоп: ', txt)

    def test_settings_allowed_models_six(self):
        import json
        raw = json.loads((Path(__file__).resolve().parent.parent / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(raw['hash_hedge']['allowed_models'], ALLOWED_6)
        self.assertEqual(ps.DEFAULTS['hash_hedge']['allowed_models'], ALLOWED_6)
        self.assertEqual(ps.load_settings()['hash_hedge']['allowed_models'], ALLOWED_6)
        for m in EXCLUDED:
            self.assertNotIn(m, ALLOWED_6)
            self.assertIn(m, ps.load_settings()['active_models'])   # обычные алерты BingX этих моделей остаются

    def test_excluded_models_get_bingx_alert_without_hash_hedge(self):
        for m in EXCLUDED:
            for top in (True, False):          # даже если rolling basis = top_pf
                txt = self.render(m, top_tier=top)
                self.assertNotIn('Hash Hedge', txt, (m, top))
                self.assert_bingx_alert(txt)
                self.assertIn(f"Модель: {m}", txt)

    def test_allowed_models_get_block_regardless_of_basis(self):
        for m in ALLOWED_6:
            for top in (True, False):          # basis default / avg_r_positive тоже получают блок
                txt = self.render(m, top_tier=top)
                self.assertIn('<b>Hash Hedge $10k</b>', txt, (m, top))
                self.assertIn('\nТейк — Лимит, стоп — Рынок', txt, m)
                self.assert_bingx_alert(txt)

    def test_allowed_models_not_on_disallowed_symbols(self):
        for m in ALLOWED_6:
            for sym in ('ALLO', 'ALLO-USDT', 'BLESS'):
                txt = self.render(m, symbol=sym, top_tier=True)
                self.assertNotIn('Hash Hedge', txt, (m, sym))
                self.assertIn('<b>Ставить: $', txt)

    def test_paused_or_paper_allowed_model_has_no_block(self):
        m = ALLOWED_6[0]
        for st in ({'paused': True}, {'paper': True}):
            self.assertNotIn('Hash Hedge', self.render(m, top_tier=True, model_state=st), st)
        self.assertIn('<b>Hash Hedge $10k</b>', self.render(m, model_state={'paused': False, 'basis': 'default'}))

    def test_fallback_to_top_pf_without_allowed_models(self):
        base = {k: v for k, v in HH.items() if k != 'allowed_models'}
        for hh in (base, dict(base, allowed_models=[]), dict(base, allowed_models=None)):
            s = dict(ps.load_settings(), hash_hedge=hh)
            self.assertIsNone(ps.hash_hedge_allowed_models(hh))
            for m in ALLOWED_6 + list(EXCLUDED):
                self.assertIn('<b>Hash Hedge $10k</b>', self.render(m, s=s, top_tier=True), (hh, m))
                self.assertNotIn('Hash Hedge', self.render(m, s=s, top_tier=False), (hh, m))
            self.assertNotIn('Hash Hedge', self.render(ALLOWED_6[0], symbol='ALLO', s=s, top_tier=True))

    def test_bingx_part_unchanged_for_excluded_model(self):
        # Часть алерта BingX у исключённой модели совпадает с алертом без блока Hash Hedge вообще.
        s_off = dict(ps.load_settings(), hash_hedge=dict(HH, enabled=False))
        for m in EXCLUDED:
            self.assertEqual(self.render(m, top_tier=True), self.render(m, s=s_off, top_tier=True))


if __name__ == '__main__':
    unittest.main()
