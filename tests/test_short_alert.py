import unittest
import public_signals as ps


class ShortAlertFormatTests(unittest.TestCase):
    def render(self, frame='1h', limit=True, exit_lines=None):
        s = dict(ps.DEFAULTS, deposit_usd=26.9)
        row = {'side': 'LONG', 'symbol': 'XMR', 'frame': frame, 'strategy': 'OVERSOLD_HL_BREAK_LONG_1H',
               'reference_close': 370.29, 'stop': 361.29, 'take': 384.70}
        sz = ps.size_position(370.29, 361.29, 'LONG', s)
        lim = {'price': 370.29, 'valid_bars': 2, 'market': {'notional': 19.64}} if limit else None
        return ps.format_message(row, sz, 'UPTREND', s, grade={'grade': 'A', 'score': 7}, limit=lim,
                                 exit_lines=exit_lines), sz

    def test_short_and_fields_explicit(self):
        txt, sz = self.render(exit_lines=['✂️ При 379.29 (1:1): закрыть 50%, стоп в БУ 370.7'])
        lines = txt.split('\n')
        self.assertLessEqual(len(lines), 8)
        self.assertEqual(lines[0], '🟢 LONG XMR-USDT · 1h [A]')
        self.assertEqual(lines[1], 'Лимит: 370.29 (отмена через 2ч)')
        self.assertTrue(lines[3].startswith(f"Сумма (USDT): ${sz['notional']:.2f}"))
        self.assertTrue(lines[4].startswith(f"Маржа ({sz['leverage']:g}x изол.): ${sz['margin']:.2f}"))
        self.assertIn('✂️', txt)
        for junk in ('ТОРГОВЫЙ СИГНАЛ', 'maker', 'Этап риска', '4H:', 'Funding', '— ОК', 'Баланс', 'ликвидация'):
            self.assertNotIn(junk, txt)

    def test_cancel_note_15m(self):
        txt, _ = self.render(frame='15m')
        self.assertIn('Лимит: 370.29 (отмена через 30 мин)', txt)

    def test_market_entry_without_limit(self):
        txt, _ = self.render(limit=False)
        self.assertIn('Вход: по рынку ≈ 370.29', txt)
        self.assertNotIn('По рынку: сумма', txt)


if __name__ == '__main__':
    unittest.main()

