import re
import unittest

import public_signals as ps


def _row(side='SHORT', symbol='SOL', frame='1h', strategy='OI_PRICE_EXPANSION_REAL_OI_SHORT_1H', ref=100.0, stop=103.0, take=95.5):
    return {'side': side, 'symbol': symbol, 'frame': frame, 'strategy': strategy,
            'reference_close': ref, 'stop': stop, 'take': take}


def _render(row=None, top_tier=False, limit=None, time_exit=24, s=None, **kw):
    s = s or ps.load_settings()
    row = row or _row()
    sz = ps.size_position(row['reference_close'], row['stop'], row['side'], s)
    if limit:
        limit = dict(limit, market=sz)
        sz = ps.size_position(limit['price'], row['stop'], row['side'], dict(s, _maker_entry_pct=0.02))
    return ps.format_message(row, sz, 'DOWNTREND', s, grade={'grade': 'A', 'score': 7}, limit=limit,
                             time_exit=time_exit, top_tier=top_tier, **kw), sz


def _idx(txt, needle):
    i = txt.find(needle)
    assert i >= 0, f'{needle!r} not in message:\n{txt}'
    return i


class SignalOrderTests(unittest.TestCase):
    def assert_order(self, txt, needles):
        pos = [_idx(txt, n) for n in needles]
        self.assertEqual(pos, sorted(pos), f'wrong order {list(zip(needles, pos))}\n{txt}')

    def test_non_top_tier_limit_entry_order(self):
        # модель вне allowed_models Hash Hedge — обычный алерт BingX без блока HH
        txt, sz = _render(row=_row(strategy='VWAP_RANGE_REV_1H'), limit={'price': 100.05, 'valid_bars': 2})
        self.assert_order(txt, [
            '🔴 <b>ШОРТ — SOLUSDT</b>',
            'Плечо: ',
            'Вход (лимит): 100.05 (отмена через 2ч)',
            '<b>Ставить: $',
            '(позиция с ',
            '<b>Тейк: ',
            '<b>Стоп: ',
            'Модель: ',
            'Выход по времени: ',
        ])
        self.assertNotIn('Hash Hedge', txt)
        lev = sz['leverage']
        self.assertIn(f"<b>Ставить: ${sz['margin']:.2f}</b> (позиция с {lev:g}x: ${sz['notional']:.2f})", txt)
        self.assertLess(sz['margin'], sz['notional'])
        self.assertTrue(txt.rstrip().endswith('Выход по времени: через ~24ч (24 свечи 1h)'))

    def test_top_tier_market_entry_order_with_hash_hedge(self):
        s = dict(ps.load_settings(), limit_entry=dict(ps.load_settings()['limit_entry'], enabled=False))
        txt, sz = _render(top_tier=True, s=s)
        self.assert_order(txt, [
            '🔴 <b>ШОРТ — SOLUSDT</b>',
            'Плечо: ',
            'Вход (рынок): ≈ 100',
            '<b>Ставить: $',
            '(позиция с ',
            '<b>Тейк: ',
            '<b>Стоп: ',
            'Модель: ',
            '<b>Hash Hedge $10k</b>',
            '<b>Сумма (USDT): $',
            'Позиция с 5x: 3',   # строка Hash Hedge (BingX-количество в монетах стоит выше, в блоке «остальное»)
            'USDT · риск',
            'Выход по времени: ',
        ])
        z = ps.hash_hedge_sizing(100.0, 103.0, s['hash_hedge'])
        self.assertIn(f"\n\n<b>Hash Hedge $10k</b>\n<b>Сумма (USDT): ${z['margin']:.0f}</b> (в поле «Сумма» · 5x, изолированная)\n"
                      f"Позиция с 5x: {z['notional']:.0f} USDT · риск $100\n"
                      f"Тейк — Лимит, стоп — Рынок\n\nВыход по времени:", txt)

    def test_long_header_and_blocks_separated_by_blank_lines(self):
        txt, _ = _render(row=_row(side='LONG', symbol='BTC', stop=97.0, take=104.5))
        self.assertTrue(txt.startswith('🟢 <b>ЛОНГ — BTCUSDT</b>\n\nПлечо: '))
        blocks = txt.split('\n\n')
        self.assertEqual(blocks[1][:7], 'Плечо: ')
        self.assertTrue(blocks[2].startswith('Вход ('))
        self.assertTrue(blocks[3].startswith('<b>Ставить: $'))
        self.assertTrue(blocks[4].startswith('<b>Тейк: '))
        self.assertTrue(blocks[5].startswith('<b>Стоп: '))
        self.assertNotIn('\n\n\n', txt)

    def test_take_and_stop_bold(self):
        txt, _ = _render()
        self.assertRegex(txt, r'<b>Тейк: 95\.5 \(1\.5R\)</b>')
        self.assertRegex(txt, r'<b>Стоп: 103</b> \(\+3\.00%\)')

    def test_time_exit_missing_or_invalid_omitted(self):
        for te in (None, 0, -3, 'x'):
            txt, _ = _render(time_exit=te)
            self.assertNotIn('Выход по времени', txt)
            self.assertFalse(txt.endswith('\n'))

    def test_time_exit_by_timeframe(self):
        self.assertEqual(ps.time_exit_line(48, '15m'), 'Выход по времени: через ~12ч (48 свечей 15m)')
        self.assertEqual(ps.time_exit_line(12, '4h'), 'Выход по времени: через ~48ч (12 свечей 4h)')
        self.assertEqual(ps.time_exit_line(1, '1h'), 'Выход по времени: через ~1ч (1 свеча 1h)')
        self.assertEqual(ps.time_exit_line(21, '1h'), 'Выход по времени: через ~21ч (21 свеча 1h)')


class SignalHtmlSafetyTests(unittest.TestCase):
    def test_payload_escapes_and_keeps_bold_tags(self):
        row = _row(symbol='A<B&C', strategy='MODEL <x> & y')
        # список монет Hash Hedge здесь не проверяется: разрешаем тестовый символ, чтобы блок HH был в сообщении
        s0 = ps.load_settings()
        s = dict(s0, hash_hedge=dict(s0['hash_hedge'], allowed_symbols=list(s0['hash_hedge']['allowed_symbols']) + ['A<B&C'],
                                            allowed_models=list(s0['hash_hedge']['allowed_models']) + ['MODEL <x> & y']))
        txt, _ = _render(row=row, top_tier=True, s=s)
        p = ps.telegram_text_payload(txt)
        self.assertEqual(p['parse_mode'], 'HTML')
        self.assertIn('A&lt;B&amp;CUSDT', p['text'])
        self.assertIn('MODEL &lt;x&gt; &amp; y', p['text'])
        stripped = p['text'].replace('<b>', '').replace('</b>', '')
        self.assertNotIn('<', stripped)
        self.assertNotIn('>', stripped)
        self.assertIsNone(re.search(r'&(?!(amp|lt|gt);)', stripped))
        self.assertEqual(p['text'].count('<b>'), p['text'].count('</b>'))
        self.assertGreaterEqual(p['text'].count('<b>'), 5)   # заголовок, ставить, тейк, стоп, HH x2

    def test_bold_tags_balanced_in_plain_signal(self):
        txt, _ = _render(row=_row(strategy='VWAP_RANGE_REV_1H'))   # без блока Hash Hedge
        p = ps.telegram_text_payload(txt)
        self.assertEqual(p['parse_mode'], 'HTML')
        self.assertEqual(p['text'].count('<b>'), 4)
        self.assertEqual(p['text'].count('</b>'), 4)


if __name__ == '__main__':
    unittest.main()
