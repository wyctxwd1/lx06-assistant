"""Offline fixtures for the fixed read-only speaker tools. No SSH or API use."""
import unittest
from unittest.mock import patch
import native
from pathlib import Path

class TestSpeakerReadings(unittest.TestCase):
    def test_actions(self):
        samples={
            'services':(b'11111',"红外"),'night_mode':(b'night\nnight\nnight\n',"夜间模式"),
            'hourly_chime':(b'OFF\n',"已关闭"),'playback':(b'0\n0\n',"空闲"),
            'audio_frontend':(b'1111',"回声消除"),'firmware':(b'1.94.41\n',"1.94.41")}
        self.assertEqual(set(native.READERS), set(samples))
        for name,(raw,want) in samples.items():
            with self.subTest(name=name),patch.object(native.audio,'remote',return_value=raw) as req:
                self.assertIn(want,native.read(name))
                req.assert_called_once_with(native.GUARD+native.READERS[name][0])
            for invalid in (b'',b'not-a-real-result',raw+b' unwanted output'):
                with patch.object(native.audio,'remote',return_value=invalid):
                    with self.assertRaises(ValueError):native.read(name)
    def test_rejects_unlisted(self):
        with patch.object(native.audio,'remote') as req:
            for invalid in ('', 'ac_on', 'alarm_create', 'reboot', 'get_password', 'night_mode; date','volume\n'):
                with self.assertRaises(ValueError):native.read(invalid)
            req.assert_not_called()
    def test_names_exposed(self):
        tools=(Path(__file__).parent.parent/'sources/assistant/native.go').read_text()
        for k in native.READERS:self.assertIn('"'+k+'"',tools)
    def test_state_disambiguation(self):
        self.assertNotIn('都在运行',native.readiness('10111'))
        self.assertNotIn('其他进程在运行',native.readiness('00000'))
        self.assertIn('响铃',native.playback('1\n1'))
        self.assertNotIn('声源定位',native.frontend('1011'))

if __name__=="__main__": unittest.main()
