"""Event summaries and endpoint rules. No raw recordings or network."""

import unittest

from duplex_audio import Speech
from voice_report import report


class VoiceEvents(unittest.TestCase):
    def events(self, *kinds):
        return [
            dict(event=kind, pid=4, t=1700000010, answer="不可展示的私密内容", tool="arbitrary")
            for kind in kinds
        ]

    def test_last_interruption_stays_within_the_same_worker(self):
        rows = self.events("hold", "speech_discard", "release")
        rows.extend(dict(r, pid=19) for r in self.events("replaced", "playing"))
        text = report(rows)
        self.assertIn("声音太短", text)
        self.assertNotIn("不可展示", text)
        self.assertNotIn("arbitrary", text)
        rows += self.events("hold", "replaced", "playing")
        self.assertIn("已切换到新回答", report(rows))
        rows += self.events("hold", "resumed", "release")
        self.assertIn("已发送原位续播", report(rows))

    def test_timers_and_receipts_are_not_conflated(self):
        rows = self.events("model", "model", "ds_asr", "device", "device", "device")
        for r, ms in zip(rows, [441, 639, 316]):
            r["ms"] = ms
        rows[3].update(ok=True, verified=True)
        rows[4].update(ok=True, verified=False)
        rows[5].update(ok=False)
        text = report(rows)
        self.assertIn("规划 0.54 秒", text)
        self.assertIn("有状态回读 1 次，仅受理 1 次，无可靠回执 1 次", text)

    def test_drop_transient_after_both_detectors_quiet(self):
        s = Speech()
        for _ in range(6):
            s.frame(None, True, True, True)
        self.assertTrue(s.started)
        for _ in range(9):
            self.assertFalse(s.frame(None, False, False, False))
        self.assertEqual(s.frame(None, False, False, False), "discard")

    def test_short_burst_waits_for_later_neural_window(self):
        # 20 ms packets vs 32 ms model hops. Voice activity can lead the
        # neural vote by as much as three packets depending on the phase.
        for delay in (1, 2, 3):
            with self.subTest(delay=delay):
                s = Speech()
                for _ in range(5):
                    self.assertFalse(s.frame(None, True, True, False))
                for _ in range(delay - 1):
                    self.assertFalse(s.frame(None, False, True, False))
                self.assertEqual(s.frame(None, False, True, True), "start")
        s = Speech()
        for _ in range(5):
            s.frame(None, True, True, False)
        for _ in range(4):
            self.assertFalse(s.frame(None, False, True, False))
        self.assertFalse(s.frame(None, False, True, True))

    def test_do_not_drop_short_clause_mid_question(self):
        s = Speech()
        for _ in range(6):
            s.frame(None, True, True, True)
        for _ in range(19):
            self.assertFalse(s.frame(None, False, False, True))
        for _ in range(6):
            self.assertFalse(s.frame(None, True, False, True))
        for _ in range(45):
            event = s.frame(None, False, False, False)
            if event:
                break
        self.assertEqual(event, "end")
