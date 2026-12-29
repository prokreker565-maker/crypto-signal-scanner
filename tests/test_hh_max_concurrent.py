"""Hash Hedge: не больше hash_hedge.max_concurrent (3) одновременно открытых позиций.
При занятом лимите блок Hash Hedge нового сигнала говорит «не входить», сам сигнал, BingX и бумажный учёт не меняются,
в public_signals.sent сигнал помечается hh_blocked_reason."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import public_signals as ps
import test_public_extras as tx

NOW = tx.NOW
H = tx.H
HH_MODEL = 'OI_PRICE_EXPANSION_REAL_OI_SHORT_1H'
BLOCK_TEXT = '<b>Hash Hedge: не входить (уже 3 открытые позиции)</b>'


def hh_sent(sym, hours_ago=2, status=None, model=HH_MODEL, journal='open', **extra):
    sid = f'{sym}:1h:{model}:{NOW - int(hours_ago * H)}'
    v = {'ts': NOW - int(hours_ago * H), 'strategy': model, 'symbol': sym, 'side': 'SHORT',
         'entry': 100.0, 'stop': 103.0}
    if status:
        v['status'] = status
    v.update(extra)
    trade = {'id': sid, 'symbol': sym, 'strategy': model, 'status': journal} if journal else None
    return sid, v, trade


class HashHedgeConcurrentCapTests(unittest.TestCase):
    def setUp(self):
        self.s = ps.load_settings()

    def run_prepare(self, rows, prior=(), settings=None):
        sent, trades = {}, []
        for sid, v, t in prior:
            sent[sid] = dict(v)
            if t:
                trades.append(dict(t))
        state = {'notified': {}, 'public_signals': {'sent': sent}}
        with mock.patch.object(ps, 'btc_regime', return_value='DOWNTREND'), \
                mock.patch.object(ps, 'grade_signal', return_value={'grade': 'A', 'score': 8.0, 'parts': {}}):
            notes, rep = ps.prepare('/tmp/t56_hh_cap_test', {'trades': list(rows) + trades}, {'trades': []},
                                    state, {}, NOW, None, settings or self.s)
        return notes, rep, state

    @staticmethod
    def sig(notes):
        return [txt for k, txt in notes if k.startswith('PUBLIC_SIGNAL:')]

    def new_row(self, symbol='SOL'):
        return tx.row(strategy=HH_MODEL, symbol=symbol, side='SHORT', ref=100.0, stop=103.0, take=94.0)

    def test_settings_and_default(self):
        self.assertEqual(self.s['hash_hedge']['max_concurrent'], 3)
        self.assertEqual(ps.DEFAULTS['hash_hedge']['max_concurrent'], 3)
        self.assertEqual(self.s['hash_hedge'], ps.DEFAULTS['hash_hedge'])
        self.assertEqual(self.s['bingx_growth'], {'enabled': True, 'risk_pct': 5.0, 'max_concurrent': 2,
                                                  'top_models_only': True})

    def test_open_count_rules(self):
        items = [hh_sent('SOL'),                                   # открыт
                 hh_sent('ETH', status='closed'),                  # закрыт
                 hh_sent('BTC', hh_blocked_reason='MAX_CONCURRENT'),   # было «не входить» — не позиция
                 hh_sent('DOGE', model='OVERSOLD_HL_BREAK_LONG_1H'),   # модель не для HH
                 hh_sent('SPACECOIN', model='PUMP_FADE_SHORT_15M_1H'),  # монеты нет в списке HH
                 hh_sent('XRP', hours_ago=60, journal=None),       # нет в журнале и старше 48 ч
                 hh_sent('ADA', journal='closed')]                 # журнал уже закрыл
        sent = {sid: v for sid, v, _ in items}
        index = {sid: t for sid, _, t in items if t}
        self.assertEqual(ps.hash_hedge_open_ids(sent, self.s, index, NOW), [items[0][0]])

    def test_two_open_still_gets_sizing(self):
        prior = [hh_sent('ETH'), hh_sent('BTC')]
        notes, rep, st = self.run_prepare([self.new_row('SOL')], prior)
        msgs = self.sig(notes)
        self.assertEqual(len(msgs), 1, rep['skips_this_run'])
        self.assertIn('Hash Hedge', msgs[0])
        self.assertIn('Сумма', msgs[0])
        self.assertNotIn('не входить', msgs[0])
        rec = [v for k, v in st['public_signals']['sent'].items() if v['symbol'] == 'SOL'][0]
        self.assertNotIn('hh_blocked_reason', rec)

    def test_three_open_blocks_hh_block_but_sends_signal(self):
        prior = [hh_sent('ETH'), hh_sent('BTC'), hh_sent('XRP')]
        notes, rep, st = self.run_prepare([self.new_row('SOL')], prior)
        msgs = self.sig(notes)
        self.assertEqual(len(msgs), 1, rep['skips_this_run'])
        self.assertIn(BLOCK_TEXT, msgs[0])
        self.assertNotIn('Сумма (USDT)', msgs[0])
        self.assertIn('Стоп:', msgs[0])
        rec = [v for k, v in st['public_signals']['sent'].items() if v['symbol'] == 'SOL'][0]
        self.assertEqual(rec['hh_blocked_reason'], 'MAX_CONCURRENT')
        self.assertEqual(rec['hh_open_at_send'], 3)

    def test_same_run_fourth_hh_signal_is_blocked(self):
        rows = [self.new_row(x) for x in ('SOL', 'ETH', 'BTC', 'XRP')]
        notes, rep, st = self.run_prepare(rows)
        msgs = self.sig(notes)
        self.assertEqual(len(msgs), 4, rep['skips_this_run'])
        blocked = [m for m in msgs if BLOCK_TEXT in m]
        self.assertEqual(len(blocked), 1)
        marked = [v for v in st['public_signals']['sent'].values() if v.get('hh_blocked_reason')]
        self.assertEqual(len(marked), 1)

    def test_non_hh_signal_unaffected_when_cap_full(self):
        prior = [hh_sent('ETH'), hh_sent('BTC'), hh_sent('XRP')]
        row = tx.row(strategy='OVERSOLD_HL_BREAK_LONG_1H', symbol='SOL', side='LONG', ref=100.0, stop=97.0, take=106.0)
        notes, rep, st = self.run_prepare([row], prior)
        msgs = self.sig(notes)
        self.assertEqual(len(msgs), 1, rep['skips_this_run'])
        self.assertNotIn('Hash Hedge', msgs[0])


if __name__ == '__main__':
    unittest.main()
