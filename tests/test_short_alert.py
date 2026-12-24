import unittest
import public_signals as ps


class ShortAlertFormatTests(unittest.TestCase):
    """Новый формат алерта (24.12.2026): направление — инструмент, плечо, вход, своя маржа жирным, тейк, стоп, остальное."""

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
        lines = [l for l in txt.split('\n') if l]
        self.assertLessEqual(len(txt.splitlines()), 20)
        self.assertEqual(lines[0], '🟢 <b>ЛОНГ — XMRUSDT</b>')
        self.assertEqual(lines[1], f"Плечо: {sz['leverage']:g}x (изолированная)")
        self.assertEqual(lines[2], 'Вход (лимит): 370.29 (отмена через 2ч)')
        self.assertEqual(lines[3], f"<b>Ставить: ${sz['margin']:.2f}</b> (позиция с {sz['leverage']:g}x: ${sz['notional']:.2f})")
        self.assertTrue(lines[4].startswith('<b>Тейк: 384.7'))
        self.assertTrue(lines[5].startswith('<b>Стоп: 361.29</b>'))
        self.assertIn('✂️', txt)
        for junk in ('ТОРГОВЫЙ СИГНАЛ', 'maker', 'Этап риска', '4H:', 'Funding', '— ОК', 'Баланс', 'ликвидация'):
            self.assertNotIn(junk, txt)

    def test_cancel_note_15m(self):
        txt, _ = self.render(frame='15m')
        self.assertIn('Вход (лимит): 370.29 (отмена через 30 мин)', txt)

    def test_market_entry_without_limit(self):
        txt, _ = self.render(limit=False)
        self.assertIn('Вход (рынок): ≈ 370.29', txt)
        self.assertNotIn('По рынку: сумма', txt)


if __name__ == '__main__':
    unittest.main()
