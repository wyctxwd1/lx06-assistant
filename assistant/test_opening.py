"""Silent first-sentence preparation. No live model, microphones or devices."""

import base64
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from speech_service import SpeechOptions, SpeechService
from voice_turn import Turn

HEAD = "南京有很多值得慢慢走的老街。"
TAIL = "沿着城墙再走一会儿就能看见玄武湖。"


class Packets:
    streaming = True

    def __init__(self):
        self.packets = []

    def send(self, op, n=0, text=""):
        if op == "pcm":
            text = base64.b64decode(text, validate=True)[0]
        self.packets.append((op, n, text))
        return True


class TestOpening(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, LX06_PANEL="0", LX06_KEYS=str(self.home)))
        self.service = SpeechService(self.home, SpeechOptions("deepseek", "stella"))
        self.addCleanup(self.service.close)
        self.service.share(self)
        self.turn = Turn("随便聊聊", self.home)
        self.turn.controller = SimpleNamespace(speech=self.service, suspended=None)
        self.turn.direct_reply = True
        self.turn.spoken = HEAD + TAIL
        self.player = Packets()
        self.started = threading.Event()
        self.paused = threading.Event()
        self.paused.set()
        self.log = []
        self.wrong_header = self.fail_tail = False

    def request(self, job, cancel, deadline, *, audio):
        text = job["text"]
        self.log.append(text)
        if text == HEAD:
            self.started.set()
            if not self.paused.wait(2):
                raise RuntimeError
        if text == TAIL and self.fail_tail:
            raise TimeoutError
        val = {HEAD: 1, TAIL: 2}.get(text, 3)
        audio(base64.b64encode(bytes([val]) * 3840).decode("ascii"))
        return {"bytes": 3841 if self.wrong_header and text == HEAD else 3840}

    def start(self):
        self.turn.preview(HEAD)
        self.assertTrue(self.started.wait(1))
        self.assertEqual(self.player.packets, [])
        self.assertEqual(self.log, [HEAD])

    def play(self):
        self.assertTrue(self.service.start(self.player, 3, self.turn))
        self.service.sender.shutdown(wait=True)
        self.paused.set()
        self.service.primer.shutdown(wait=True)
        return [(k, v) for k, n, v in self.player.packets if n == 3]

    def test_one_prefix_only_waits_for_final_then_sends_in_order(self):
        self.start()
        self.turn.preview(TAIL)
        self.assertEqual(self.play(), [("stream", ""), ("pcm", 1), ("pcm", 2), ("finish", "7680")])
        self.assertEqual(self.log, [HEAD, TAIL])
        self.assertFalse(self.turn.opening.use)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_fragment_or_tiny_clause_is_not_requested(self):
        for phrase in ("短句。", HEAD[:-1] + "，", "半句还没有说完当然得等一等", "长" * 35 + "。"):
            self.assertIsNone(self.service.prepare_opening(phrase, self.turn.cancel))
        self.assertEqual(self.log, [])

    def test_changed_answer_throws_away_unheard_sentence(self):
        self.start()
        self.turn.spoken = "换个话题。"
        self.assertEqual(self.play(), [("stream", ""), ("pcm", 3), ("finish", "3840")])
        self.assertEqual(self.log, [HEAD, self.turn.spoken])

    def test_replanned_answer_never_reuses_even_matching_text(self):
        self.start()
        self.turn.direct_reply = False
        self.assertEqual(self.play(), [("stream", ""), ("pcm", 3), ("finish", "3840")])
        self.assertEqual(self.log, [HEAD, HEAD + TAIL])

    def test_tool_path_never_reaches_playback(self):
        def replan():
            self.start()
            self.turn.direct_reply = False
            return {"resume": True}

        with patch("voice_turn.Agent") as mock:
            mock.return_value.run.side_effect = replan
            self.assertTrue(self.turn.run())
        self.service.primer.shutdown(wait=True)
        self.assertIsNone(self.turn.opening)
        self.assertEqual(self.player.packets, [])

    def test_cancel_before_approval_releases_blocked_producer(self):
        self.start()
        self.turn.abort()
        self.assertFalse(self.service.start(self.player, 3, self.turn))
        self.service.primer.shutdown(wait=True)
        self.assertEqual(self.player.packets, [])

    def test_terminal_failure_prevents_late_header(self):
        self.paused.clear()
        self.fail_tail = True
        self.start()
        self.assertEqual(self.play(), [("stream", ""), ("failed", "")])

    def test_byte_mismatch_never_joins_tail_or_replays(self):
        self.wrong_header = True
        self.start()
        self.assertEqual(self.play(), [("stream", ""), ("pcm", 1), ("failed", "")])
        self.assertEqual(self.log, [HEAD, TAIL])

    def test_inactive_cloud_does_not_create_preparation_jobs(self):
        plain = SpeechService(self.home, SpeechOptions())
        self.addCleanup(plain.close)
        self.assertIsNone(plain.prepare_opening(HEAD, self.turn.cancel))
        self.assertIsNone(plain.primer)
