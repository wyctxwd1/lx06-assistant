"""Feature checks for natively paused playback and a device reference held only in RAM."""

import os
import tempfile
import time
from unittest import TestCase
from unittest.mock import Mock, patch

import skills
from agent import Agent, history
from duplex import Conversation, Turn
from recall import snapshot
from test_agent import MORE, TV, call
from test_duplex import Player, Signal


class Continuity(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, LX06_PANEL="0"))
        self.enterContext(patch("assistant.audio.remote", side_effect=AssertionError("no real device")))
        self.model = self.enterContext(patch("assistant.respond"))
        self.effect = Mock(return_value=skills.Outcome("仅提交。", accepted=True))
        self.c = Conversation(
            temp.name,
            lambda _: None,
            frontend=Signal(),
            recognize=lambda _: "",
            agent=True,
            execute=self.effect,
            acquire=lambda: True,
            memo=None,
        )
        self.c.gate.set()
        self.addCleanup(self.c.close)
        self.p = Player([])
        self.long = "苏州有许多园林，假山之间有小桥流水，试着沿河走走，看看园子外的古城。" * 6
        self.model.return_value = {"answer": self.long}
        self.c.new_turn("介绍一下苏州").result(timeout=3)
        self.assertTrue(self.c.poll(self.p))
        self.c.mode = "playing"
        self.c.held = True
        self.original = self.c.turn

    def test_exact_pause_then_continue(self):
        self.assertEqual(self.c.turn.spoken, self.long)
        self.c.accept(self.p, "让我想想")
        self.assertEqual(self.c.mode, "waiting")
        self.c.accept(self.p, "继续")
        self.assertIs(self.c.turn, self.original)
        self.assertEqual([r[0] for r in self.p.sent], ["speak", "release"])
        self.assertFalse(self.c.held)
        self.model.assert_called_once()
        self.effect.assert_not_called()

    def test_wait_tool_is_silent_then_model_resumes_the_same_player(self):
        self.model.side_effect = [{"calls": [call(1, "wait_for_speaker")]}, {"calls": [MORE]}]
        self.assertTrue(self.c.accept(self.p, "等我喝口水，一会儿再讲。"))
        self.c.pending.result(timeout=2)
        self.assertTrue(self.c.poll(self.p))
        self.assertEqual([f[0] for f in self.p.sent], ["speak"])
        self.assertIs(self.c.suspended[0], self.original)
        self.assertEqual(self.c.mode, "waiting")
        self.assertTrue(self.c.held)
        self.assertFalse(self.c.wait_tick(self.c.deadline + 1, self.c.deadline + 1))
        self.assertEqual([f[0] for f in self.p.sent], ["speak"])
        self.assertTrue(self.c.accept(self.p, "还是接着刚才那段继续吧。"))
        self.c.pending.result(timeout=2)
        self.assertTrue(self.c.poll(self.p))
        self.assertIs(self.c.turn, self.original)
        self.assertEqual([f[:2] for f in self.p.sent], [("speak", 1), ("release", 1)])
        self.effect.assert_not_called()

    def test_waiting_and_a_device_command_cannot_share_one_plan(self):
        self.model.side_effect = [
            {"calls": [TV, call(2, "wait_for_speaker")]},
            {"answer": "你想先等一会儿吗？"},
        ]
        self.assertTrue(self.c.accept(self.p, "先停几秒，之后再说开电视的事"))
        self.c.pending.result(timeout=2)
        self.assertTrue(self.c.poll(self.p))
        self.effect.assert_not_called()
        self.assertNotIn(("release", 1, ""), self.p.sent)

    def test_wait_then_new_topic_never_releases_the_previous_audio(self):
        self.model.side_effect = [{"calls": [call(1, "wait_for_speaker")]}, {"answer": "上海有外滩。"}]
        for q in ("我需要一点时间，等我想想啊", "换成介绍一下上海"):
            self.assertTrue(self.c.accept(self.p, q))
            self.c.pending.result(timeout=2)
            self.assertTrue(self.c.poll(self.p))
        self.assertEqual([f[:2] for f in self.p.sent], [("speak", 1), ("interrupt", 1), ("speak", 2)])
        self.assertFalse(self.c.suspended)
        self.effect.assert_not_called()

    def test_pause_tool_unavailable_without_decoder_and_after_resume_attempt(self):
        task = Turn("先等我一下", self.c.home)
        self.assertNotIn("wait_for_speaker", Agent(task, self.c, False).available())
        paused = Agent(task, self.c, True)
        self.assertIn("wait_for_speaker", paused.available())
        paused.loop = 1
        self.assertNotIn("wait_for_speaker", paused.available())

    def test_confirmed_boundary_omits_unheard_suffix_during_pause(self):
        self.original.played_chars = 11
        self.model.return_value = {"calls": [call(1, "wait_for_speaker")]}
        self.assertTrue(self.c.accept(self.p, "等我去拿个杯子再继续讲"))
        self.c.pending.result(timeout=2)
        self.assertTrue(self.c.poll(self.p))
        prior = self.model.call_args.kwargs["step"]["messages"][-2]["content"]
        self.assertEqual(prior, self.original.spoken[:11])
        self.assertEqual(self.original.spoken, self.long)

    def test_short_pause_is_reversible_and_stop_ends_the_session(self):
        self.assertTrue(self.c.accept(self.p, "先停一下"))
        self.assertTrue(self.c.accept(self.p, "继续"))
        self.assertIs(self.original, self.c.turn)
        self.assertFalse(self.c.accept(self.p, "停止收音"))
        self.model.assert_called_once()

    def test_follow_reference_after_resume(self):
        self.c.accept(self.p, "等一下")
        self.model.return_value = {"calls": [TV, MORE]}
        self.c.accept(self.p, "打开电视然后接着说")
        self.c.pending.result(timeout=3)
        self.assertTrue(self.c.poll(self.p))
        self.assertEqual(self.p.sent[-1][:2], ("release", 1))
        self.c.completed(time.monotonic())
        self.assertEqual(self.c.book["recent_task"]["subjects"], ["tv"])
        self.assertNotIn("recent_task", snapshot(self.c.book))
        read = call(4, "read_home", device="tv", field="power")
        self.model.return_value = {"calls": [read]}
        with patch("home_port.Home.read", return_value="开着。") as check:
            self.c.accept(self.p, "那它现在开着吗")
            self.c.pending.result(timeout=3)
            self.c.poll(self.p)
            self.assertIn(" tv", self.model.call_args.kwargs["step"]["messages"][0]["content"])
            check.assert_called_once()
        self.effect.assert_called_once()

    def test_no_reference_after_expiry(self):
        self.c.book["recent_task"] = {"subjects": ["tv"], "until": time.monotonic() - 1}
        self.assertFalse(Agent(Turn("它呢", self.c.home, self.c.book), self.c).recent)

    def test_incomplete_then_cancelled(self):
        self.c.accept(self.p, "其实我觉得")
        self.assertTrue(self.c.suspended)
        self.c.accept(self.p, "算了")
        self.assertIsNone(self.c.suspended)
        self.assertEqual(self.p.sent[-1][:2], ("interrupt", 1))
        self.assertFalse(self.c.fragment)
        self.assertFalse(self.c.held)
        self.assertTrue(self.original.cancel.is_set())

    def test_long_form_marks_remainder_as_unheard(self):
        self.c.interrupt(self.p)
        self.model.return_value = {"answer": self.long * 3}
        self.c.new_turn("继续讲").result(timeout=2)
        self.c.poll(self.p)
        self.c.completed(time.monotonic())
        last = history(self.c.book)[-1]
        self.assertTrue(last["Interrupted"])
        self.assertEqual(last["Cursor"], len(self.c.turn.spoken))
        self.assertTrue(self.c.remainder)
        self.assertLessEqual(len(self.c.turn.spoken), 300)

    def test_only_clear_on_off_in_current_wake(self):
        from types import SimpleNamespace

        from agent_tools import home

        for q, recent, key, allow in [
            ("那把它关了吧", ("tv",), "tv", True),
            ("请把电视关了", (), "tv", True),
            ("把它关了", (), "tv", False),
            ("把它关了", ("tv", "ac"), "tv", False),
            ("把它关了", ("ac",), "tv", False),
            ("它关了", ("tv",), "tv", False),
            ("我发现电视关了", (), "tv", False),
            ("它关了吗", ("tv",), "tv", False),
            ("我没叫你把电视关了", ("tv",), "tv", False),
        ]:
            with self.subTest(q=q, recent=recent):
                req = SimpleNamespace(q=q, restricted=False, recent=recent)
                if allow:
                    self.assertEqual(home(req, key, "off", q).data.action, "tv_off")
                else:
                    with self.assertRaises(ValueError):
                        home(req, key, "off", q)

    def test_interrupted_tool_receipts_cannot_start_a_new_story(self):
        self.c.accept(self.p, "等一下")
        explicit = {**TV, "args": TV["args"][:-1] + ', "after": "continue"}'}
        self.model.side_effect = [{"calls": [explicit]}, {"answer": "做完了，之前的酒店呢？"}]
        self.c.accept(self.p, "打开电视")
        self.c.pending.result(timeout=3)
        self.c.poll(self.p)
        self.assertEqual(self.p.sent[-1][:2], ("release", 1))
        self.assertIs(self.c.turn, self.original)

    def test_followup_lookup_without_new_sources_is_not_an_answer(self):
        query = "再帮我查两家别的呢"
        need = call(7, "search_public", query="长沙地铁周边酒店")
        book = {
            "Active": "A",
            "Topics": [{"Name": "A", "Turns": [{"Q": "长沙住宿", "A": "前两家", "Public": True}]}],
        }
        for second in ({"answer": "未经查证的推荐"}, {"calls": [TV]}, {"calls": [need]}):
            with self.subTest(second=second):
                self.model.reset_mock()
                self.model.side_effect = [
                    {"answer": "假称查到两家。"},
                    second,
                    {"answer": "真实查询结果", "links": ["https://example.org"]},
                ]
                result = Agent(Turn(query, self.c.home, book), self.c).run()
                repair = self.model.call_args_list[1].kwargs["step"]
                names = {x["function"]["name"] for x in repair["tools"]}
                self.assertEqual(names, {"search_public", "clarify"})
                self.assertNotIn("假称", result["answer"])
                self.assertEqual(bool(result["links"]), second == {"calls": [need]})
                self.effect.assert_not_called()
        from agent import wants_evidence

        self.assertFalse(wants_evidence("不用上网查，就看看我们刚才说的", history(book)))
        self.assertFalse(wants_evidence("帮我查一下音箱的状态", history(book)))
        self.assertTrue(wants_evidence("再找几家别的呢", history(book)))
