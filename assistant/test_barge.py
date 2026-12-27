"""Synthetic voice only. Two interruptions on one frontend and a delayed echo control."""

import unittest
from unittest.mock import patch
import tempfile
import os
import numpy as np
from test_dialog import synth
from test_duplex import Signal, Player, audioEvents
import assistant
from duplex_audio import FrontEnd, Speech, pcm, power
from duplex import Conversation


class BargeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref = np.frombuffer(
            synth("这里是江南水乡。苏州的园林很漂亮，走到桥边就能看到白墙黑瓦。南京也有悠久的历史。"),
            "<i2",
        ).astype(np.float32)

    def mix(self, frontend, text, level, shift, offset):
        v = np.frombuffer(synth(text), "<i2").astype(np.float32) if text else np.ones(32000, np.float32)
        near = np.pad(v, (16000, 23040))
        n = len(near) // 320 * 320
        near = near[:n] * level / power(v)
        ref = np.resize(np.roll(self.ref, offset), n) * 1400 / max(abs(self.ref))
        mic = np.roll(np.convolve(ref, frontend.h, "full")[:n], shift)
        y = np.zeros((n, 8), np.float32)
        y[:, :6] = mic[:, None]
        y[:, 6:] = ref[:, None]
        for a, b in enumerate((0, 1, 2, 4, 2, 1)):
            y[:, a] += np.roll(near, b)
        segment = Speech()
        starts = 0
        recognized = []
        for k in range(0, n, 320):
            o, hit, active = frontend.process(pcm(y[k : k + 320]))
            event = segment.frame(o, hit, active, frontend.laststats["neural"])
            if event == "start":
                starts += 1
            if event == "end":
                recognized.append(assistant.transcribe(segment.finish()))
            if event in ("end", "discard"):
                segment = Speech()
        return starts, recognized

    def test_quiet_second_interruption(self):
        f = FrontEnd()
        for i, (phrase, place) in enumerate([("等等改成南京", "南京"), ("换成上海", "上海")]):
            starts, words = self.mix(f, phrase, 22, 0, i * 16000)
            self.assertEqual(starts, 1)
            self.assertTrue(any(place in text for text in words), words)

    def test_noise_tail_after_interruption(self):
        s = Speech()
        x = np.zeros(320)
        for i in range(45):
            s.frame(x, True, i < 14, True)
        for i in range(65):
            if s.frame(x, i % 3 != 0, False, False) == "end":
                break
        self.assertEqual(i, 44)

    def test_echo_delay(self):
        for shift in (0, 1, 3):
            self.assertEqual(self.mix(FrontEnd(), "", 0, shift, 0), (0, []))

    def test_two_consecutive_turns(self):
        tape = []
        for i in (1, 2):
            tape += (
                [dict(kind="playing", n=i)]
                + audioEvents()
                + [dict(kind="tick")] * 55
                + [dict(kind="done", n=i)]
            )
        tape += [dict(kind="playing", n=3), dict(kind="done", n=3)]
        p = Player(tape)
        replies = iter(["等等改成南京", "换成上海"])
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(os.environ, LX06_PANEL="0"),
            patch("assistant.audio.remote", side_effect=AssertionError("No SSH")),
            patch(
                "assistant.respond",
                side_effect=[{"answer": "苏州。"}, {"answer": "南京。"}, {"answer": "上海。"}],
            ),
        ):
            c = Conversation(
                d, lambda _: None, frontend=Signal(), recognize=lambda _: next(replies), agent=True
            )
            try:
                c.new_turn("介绍苏州").result(timeout=2)
                c.interact(p, c.turn)
                self.assertEqual(
                    [a[:2] for a in p.sent],
                    [
                        ("speak", 1),
                        ("hold", 1),
                        ("interrupt", 1),
                        ("speak", 2),
                        ("hold", 2),
                        ("interrupt", 2),
                        ("speak", 3),
                    ],
                )
                self.assertEqual(p.sent[-1][2], "上海。")
            finally:
                c.close()
