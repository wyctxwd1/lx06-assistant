"""Networkless speech tests, including fragmented streams and provider outages."""

import base64
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import speaker_queries
from duplex import Conversation, Turn
from model_session import SessionModel
from speech_service import SpeechOptions, SpeechService
from test_duplex import Player, Signal

NO_NETWORK = [sys.executable, "-B", "-u", "-c"]


class Access(unittest.TestCase):
    def test_launch_options(self):
        with patch.dict(os.environ, {"LX06_TTS": "stella", "LX06_ASR": "deepseek"}):
            self.assertEqual(SpeechOptions.from_args([]), SpeechOptions())
        for argv in (
            ["--deepseek-asr", "--tide"],
            ["--deepseek-asr", "--stella"],
            ["--deepseek-asr"],
            ["--tide"],
        ):
            self.assertEqual(SpeechOptions.from_args(["--task", *argv]).args, argv)
        for argv in (["--random"], ["--tide", "--stella"], ["--tide", "--tide"]):
            with self.assertRaises(ValueError):
                SpeechOptions.from_args(argv)
        self.assertIn("话音片段", SpeechOptions("deepseek", "stella").notice())

    def test_projected_readings(self):
        self.assertIn("5吉赫兹", speaker_queries.wireless("5180 -46"))
        self.assertIn("2.4", speaker_queries.wireless("2437 -70"))
        for raw in ("600 -22", "5300 +48", "5180 -190", "no data", "", "5180 -49 address"):
            with self.assertRaises(ValueError):
                speaker_queries.wireless(raw)
        self.assertIn(
            "普通话", speaker_queries.tone("AiNiRobot cmn-Hans-CN AiNiRobot XiaoMi XiaoMi_M88")
        )
        with self.assertRaises(ValueError):
            speaker_queries.tone("AiNiRobot cmn-Hans-CN XiaoMi")
        self.assertIn("运行", speaker_queries.mesh("true true"))
        self.assertIn("关闭", speaker_queries.bluetooth("false"))


class VoicePipes(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.home = Path(d.name)
        self.addCleanup(d.cleanup)
        self.enterContext(patch.dict(os.environ, LX06_KEYS=str(self.home), LX06_PANEL="0"))
        self.enterContext(patch("assistant.audio.remote", side_effect=AssertionError("no devices")))

    def client(self, prog):
        s = SessionModel(self.home, NO_NETWORK + [prog])
        self.addCleanup(s.close)
        return s

    def test_candidate_is_optional_single_and_ordered(self):
        model = self.client(
            'import sys\nfor line in sys.stdin:\n print(\'{"preview":"first"}\');print(\'{"answer":"final"}\')'
        )
        seen = []
        for _ in range(2):
            out = model.request({}, threading.Event(), time.monotonic() + 2, preview=seen.append)
            self.assertEqual(out, {"answer": "final"})
        self.assertEqual(seen, ["first", "first"])
        with self.assertRaises(RuntimeError):
            model.request({}, threading.Event(), time.monotonic() + 2)

    def test_cancel_reaps_blocked_worker_and_new_request_isolated(self):
        model = self.client("import sys,time\nsys.stdin.readline()\ntime.sleep(5)")
        c = threading.Event()
        with ThreadPoolExecutor(1) as exe:
            pending = exe.submit(model.request, {}, c, time.monotonic() + 3)
            time.sleep(0.05)
            t = time.monotonic()
            c.set()
            with self.assertRaises(InterruptedError):
                pending.result(timeout=1)
            self.assertLess(time.monotonic() - t, 0.8)
            self.assertIsNone(model.proc)
        model.program = NO_NETWORK + ['import sys\nsys.stdin.readline()\nprint(\'{"answer":"next"}\')']
        self.assertEqual(model.request({}, threading.Event(), time.monotonic() + 2), {"answer": "next"})

    def test_no_audio_replay_after_error(self):
        v = SpeechService(self.home, SpeechOptions("deepseek", "stella"))
        self.addCleanup(v.close)
        v.asr.request = Mock(side_effect=TimeoutError)
        self.assertEqual(v.decode(bytes(6400)), "")
        v.asr.request.assert_not_called()
        with self.assertRaises(TimeoutError):
            v.decode(bytes([1]) * 6400)
        with self.assertRaises(InterruptedError):
            v.decode(bytes([1]) * 6400)
        v.asr.request.assert_called_once()
        self.assertTrue(v.asr_failed.is_set())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_final_length_error_fails_and_never_falls_back(self):
        c = Conversation(
            self.home,
            lambda *_: None,
            frontend=Signal(),
            agent=True,
            execute=Mock(),
            speech=SpeechOptions("deepseek", "stella"),
        )
        self.addCleanup(c.close)
        self.assertFalse(c.preheat)
        self.assertEqual(c.speech.asr.limit, 1300000)
        c.speech.tts.program = NO_NETWORK + [
            'import sys\\nsys.stdin.readline()\\nprint(\'{"audio":"AAAAAA=="}\')\\nprint(\'{"bytes":15}\')'.replace(
                "\\n", "\n"
            )
        ]
        t = Turn("介绍南京", self.home)
        t.local("南京是六朝古都。")
        c.turn = t
        p = Player([])
        p.streaming = True
        self.assertTrue(c.say(p))
        c.speech.sender.shutdown(wait=True)
        self.assertEqual([v[0] for v in p.sent], ["stream", "pcm", "failed"])
        self.assertFalse(list(self.home.iterdir()))

    def test_frame_is_single_packet_of_current_audio(self):
        v = SpeechService(self.home, SpeechOptions("deepseek", "xiaomi"))
        self.addCleanup(v.close)
        v.asr.request = Mock(return_value={"duration": 30000, "text": "上海。"})
        data = bytes([3]) * 960000
        self.assertEqual(v.decode(data), "上海。")
        q = v.asr.request.call_args.args[0]
        self.assertEqual(list(q), ["pcm"])
        self.assertEqual(base64.b64decode(q["pcm"]), data)
        self.assertIsNone(v.tts)

    def test_superseded_audio_frame_dropped(self):
        v = SpeechService(self.home, SpeechOptions("deepseek", "stella"))
        self.addCleanup(v.close)
        p = Player([])
        cancel = threading.Event()

        def late(*args, **kwargs):
            cancel.set()
            kwargs["audio"]("AAAAAA==")

        v.tts.request = late
        v._stream(p, 2, "你好", cancel)
        self.assertEqual(p.sent, [])
