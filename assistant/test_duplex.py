"""Run with .venv/bin/python -B -m unittest test_duplex. No cloud or live microphone."""

import os
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path
import numpy as np
from test_dialog import synth
from duplex_audio import FrontEnd, Speech, power, pcm, looks_like_echo
from duplex import Conversation, Turn, announce
import assistant as app
import speaker_link


def detect(wave, level, play=False):
    f = FrontEnd()
    sp = Speech()
    x = wave.astype("float32") * level / power(wave.astype("float32"))
    n = (len(x) + 24000) // 320 * 320
    y = np.zeros((n, 8), dtype=np.float32)
    if play:
        far = np.frombuffer(synth("我们来谈谈天气，今天可以出门走走。"), "<i2").astype(np.float32)
        far = far / np.max(np.abs(far)) * 1500
        far = np.resize(far, n)
        y[:, 6:] = far[:, None]
        y[:, :6] = np.convolve(far, f.h, "full")[:n, None]
    for i, lag in enumerate([0, 1, 2, 4, 2, 1]):
        y[5600 + lag : 5600 + lag + len(x), i] += x
    for i in range(0, n, 320):
        o, hit, ref = f.process(pcm(y[i : i + 320]))
        state = sp.frame(o, hit, ref, f.laststats["neural"])
        if state == "end":
            return sp.finish()
    return b""


class SignalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = np.frombuffer(synth("那如果再加三呢"), "<i2")

    def test_speech_and_overlap(self):
        for volume, far in [(12, False), (65, True)]:
            with self.subTest(level=volume, playback=far):
                y = detect(self.raw, volume, far)
                self.assertTrue(y)
                self.assertIn("再加三", app.transcribe(y).replace("3", "三"))

    def test_no_voice(self):
        for level, play in [(0, False), (0, True), (9, False)]:
            with self.subTest(level=level, echo=play):
                self.assertFalse(detect(np.random.default_rng(20).normal(size=32000), level, play))

    def test_bounds(self):
        self.assertTrue(looks_like_echo("今天适合去哪里玩", "那你想知道今天适合去哪里玩吗"))
        self.assertFalse(looks_like_echo("等一下改成北京", "上海有很多地方可以参观"))
        self.assertLess(len(announce("这是正文。" * 100)), 145)
        with self.assertRaises(ValueError):
            speaker_link.command("bad", "invalid")
        with self.assertRaises(ValueError):
            speaker_link.command("lx06-voice.abcdef", "../../bad")
        with self.assertRaises(ValueError):
            FrontEnd(np.ones(12))

    def test_sparse_noise_cannot_extend_turn_forever(self):
        x = np.zeros(320)
        for burst in (1, 2, 3, 4):
            segment = Speech()
            for _ in range(31):
                segment.frame(x, True, True, True)
            for n in range(60):
                result = segment.frame(x, n % 15 < burst, False, n < 10)
                if result == "end":
                    break
            self.assertEqual(result, "end")
            self.assertLess(n, 45)
            self.assertGreaterEqual(n, 27)

    def test_sustained_voice_survives_neural_dropout(self):
        x = np.zeros(320)
        s = Speech()
        for n in range(105):
            self.assertNotEqual(s.frame(x, True, n < 30, n < 30), "end")
        for i in range(10):
            self.assertNotEqual(s.frame(x, False, False, False), "end")

    def test_speech_limit(self):
        sp = Speech()
        x = np.zeros(320)
        events = [sp.frame(x, True, False) for i in range(1500)]
        self.assertIn("start", events)
        self.assertIn("end", events)


class Signal:
    count = 0
    laststats = {"neural": True, "voice": 60}

    def process(self, data):
        self.count += 1
        return np.zeros(320), data == b"voice", False


class Player:
    def __init__(self, events):
        self.events = iter(events)
        self.sent = []

    def event(self, timeout):
        time.sleep(0.001)
        return next(self.events, dict(kind="closed"))

    def send(self, op, n, text=""):
        self.sent.append((op, n, text))
        return True


def audioEvents():
    return [dict(kind="audio", pcm=b"voice")] * 20 + [dict(kind="audio", pcm=b"quiet")] * 40


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.c = Conversation(
            self.home, lambda stage: None, frontend=Signal(), recognize=lambda _: "改成北京"
        )
        self.addCleanup(self.c.close)
        self.orig = patch.dict(os.environ, {"LX06_PANEL": "0"})
        self.orig.start()
        self.addCleanup(self.orig.stop)

    def answer(self, q, *args, **kwargs):
        history = kwargs["state"] or {"Active": "上海", "Topics": [{"Name": "上海", "Turns": []}]}
        text = "介绍上海" if q == "上海" else "介绍北京"
        history["Topics"][0]["Turns"].append({"Q": q, "A": text})
        return {"source": "test", "answer": text, "state": history}

    def test_old_completion_is_ignored(self):
        tape = (
            [dict(kind="playing", n=1)]
            + audioEvents()
            + [dict(kind="tick")] * 15
            + [dict(kind="done", n=1), dict(kind="playing", n=2), dict(kind="done", n=2)]
        )
        player = Player(tape)
        with patch.object(app, "respond", side_effect=self.answer):
            self.c.new_turn("上海").result()
            self.c.interact(player, self.c.turn)
        self.assertEqual(
            [v[:2] for v in player.sent], [("speak", 1), ("hold", 1), ("interrupt", 1), ("speak", 2)]
        )
        self.assertEqual(self.c.barge_count, 1)
        turns = self.c.book["Topics"][0]["Turns"]
        self.assertTrue(turns[0]["Interrupted"])
        self.assertEqual([i["A"] for i in turns], ["介绍上海", "介绍北京"])
        self.assertFalse(list(self.home.iterdir()))

    def test_cancelled_request_never_commits(self):
        t = Turn("上海", self.home)
        with patch.object(app, "respond", side_effect=self.answer):
            t.run()
        t.abort()
        t.clear()
        self.assertFalse((self.home / "topics.json").exists())

    def test_stop_private_and_native(self):
        for q in ("结束对话", "我的验证码", "小爱同学开灯", "回到原生小爱"):
            self.assertFalse(self.c.accept(Player([]), q))
        self.assertTrue((self.home / "factory.request").exists())
        self.assertFalse((self.home / "xiaomi.once").exists())

    def test_backchannel(self):
        for words in ("嗯", "啊", "哦哦", "继续说", "", "好的"):
            with self.subTest(text=words):
                self.c.asr = lambda _: words
                p = Player(
                    [dict(kind="playing", n=self.c.sequence + 1)]
                    + audioEvents()
                    + [dict(kind="tick")] * 12
                    + [dict(kind="done", n=self.c.sequence + 1)]
                )
                with patch.object(app, "respond", side_effect=self.answer) as call:
                    self.c.new_turn("上海").result()
                    self.c.interact(p, self.c.turn)
                self.assertEqual([a for a, _, _ in p.sent], ["speak", "hold", "release"])
                self.assertEqual(call.call_count, 1)
                self.assertEqual(self.c.barge_count, 0)

    def test_echo_resumes(self):
        p = Player([])
        self.c.mode = "playing"
        self.c.held = True
        self.c.last_response = "上海很好玩"
        self.assertTrue(self.c.accept(p, "上海很好玩", overlap=True))
        self.assertEqual(p.sent, [("release", 0, "")])

    def test_sensitive_reply_and_new_wake_cancel(self):
        for q in ["这是我的密码", "小爱同学我来问了", "不用了"]:
            self.c.asr = lambda _: q
            p = Player(
                [dict(kind="playing", n=self.c.sequence + 1)] + audioEvents() + [dict(kind="tick")] * 15
            )
            with patch.object(app, "respond", side_effect=self.answer) as call:
                self.c.new_turn("上海").result()
                self.c.interact(p, self.c.turn)
                self.assertEqual(call.call_count, 1)
                self.assertFalse(self.c.action)

    def test_pause_then_correct(self):
        p = Player([])
        with patch.object(app, "respond", side_effect=self.answer):
            self.c.new_turn("上海").result()
            self.c.say(p)
            self.c.mode = "playing"
            self.assertTrue(self.c.accept(p, "等一下"))
            self.assertEqual(self.c.mode, "waiting")
            self.assertTrue(self.c.accept(p, "其实我觉得"))
            self.assertFalse(self.c.pending)
            self.assertTrue(self.c.accept(p, "北京更好"))
            self.assertEqual(self.c.turn.query, "其实我觉得，北京更好")
            self.c.pending.result()
            self.assertTrue(self.c.poll(p))
            self.assertEqual(p.sent[-1][-1], "介绍北京")

    def test_clear_interrupt(self):
        p = Player([])
        with patch.object(app, "respond", side_effect=self.answer):
            self.c.new_turn("上海").result()
            self.c.say(p)
            self.c.mode = "playing"
            self.assertTrue(self.c.accept(p, "这段别记"))
        self.assertFalse(self.c.book)
        self.assertFalse(self.c.retry)
        self.assertFalse(self.c.last_full)
        self.assertFalse(list(self.home.iterdir()))

    def test_no_spoken_draft_committed_on_wake(self):
        with patch.object(app, "respond", side_effect=self.answer):
            self.c.new_turn("上海").result()
            self.c.interact(Player([dict(kind="wake")]), self.c.turn)
        self.assertFalse((self.home / "topics.json").exists())


if __name__ == "__main__":
    unittest.main()
