"""daily_protection.enabled=false: дневная защита выключена целиком (−2% ×0.5, пауза −3%, дневной лимит,
режим «только мажоры», включая уже взведённый за сутки флаг). Кнопка «Снять паузу» снимает и majors_flags.protect."""
import unittest

import public_signals as ps
import test_public_extras as tx
import test_protection_report as tp

NOW = tx.NOW
DAY_KEY = ps._utc_key(NOW)


def off(s):
    return dict(s, daily_protection={'enabled': False})


class DailyProtectionSwitchTests(tp.ProtectionTests):
    def test_settings_file_disables_daily_protection(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        self.assertIs(ps.load_settings(str(root))['daily_protection']['enabled'], False)
        self.assertIs(ps.DEFAULTS['daily_protection']['enabled'], True)

    def test_off_allows_signal_after_stop_and_hard_limit(self):
        for n in (1, 3, 4, 6):                                   # −2%, −3%, −7.2%, −10.8%
            (notes, rep), st = self.go(tp.closed_sent(n, -0.9 if n != 3 else -0.5, 2.0), settings=off(tp.S))
            self.assertEqual(len(self.sig(notes)), 1, n)
            self.assertFalse(rep['halted'], n)
            self.assertIsNone(rep['protection_tier'], n)
            self.assertNotIn('Защита', self.sig(notes)[0][1])
            self.assertEqual([k for k, _ in notes if k.startswith(('PUBLIC_HALT', 'PUBLIC_PROTECT'))], [])

    def test_off_ignores_sticky_majors_flag_from_protection(self):
        s = off(dict(tp.S, majors_only=dict(tp.S['majors_only'], auto=True)))
        st = tp.state_with(tp.closed_sent(3, -0.5, 2.0))
        st['public_signals']['majors_flags'] = {'day': DAY_KEY, 'protect': True}
        (notes, rep), st = self.run_prepare([tx.row(symbol='DOGE', rid='dd')], state=st, settings=s)
        self.assertNotIn('MAJORS_ONLY', self.reasons(rep))
        self.assertEqual(len(self.sig(notes)), 1)

    def test_on_keeps_sticky_majors_flag(self):
        s = dict(tp.S, daily_protection={'enabled': True}, majors_only=dict(tp.S['majors_only'], auto=True))
        st = tp.state_with({})
        st['public_signals']['majors_flags'] = {'day': DAY_KEY, 'protect': True}
        (notes, rep), st = self.run_prepare([tx.row(symbol='DOGE', rid='dd')], state=st, settings=s)
        self.assertIn('MAJORS_ONLY', self.reasons(rep))


class ResumeButtonClearsMajorsTests(unittest.TestCase):
    def test_resume_clears_protect_flag_same_day_only(self):
        from test_pause_buttons_and_history import _SeqOpener
        updates = {'ok': True, 'result': [{'update_id': 7, 'callback_query': {
            'id': 'cq', 'data': f'pause_resume:{DAY_KEY}', 'message': {'message_id': 1, 'chat': {'id': 42}}}}]}
        opener = _SeqOpener([updates, {'ok': True}, {'ok': True}, {'ok': True}])
        state = {'notified': {}, 'public_signals': {'majors_flags': {'day': DAY_KEY, 'protect': True, 'shock': True}}}
        res = ps.poll_telegram_callbacks(state, env={'TELEGRAM_BOT_TOKEN': 'tok', 'TELEGRAM_CHAT_ID': '42'}, opener=opener)
        self.assertEqual(res['processed'], 1)
        self.assertEqual(state['public_signals']['majors_flags'], {'day': DAY_KEY, 'shock': True})


if __name__ == '__main__':
    unittest.main()
