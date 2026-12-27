"""Replay speech hand-offs without a speaker, network, stored chats, or devices."""

import os
import socket
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import skills
from agent import Agent
from agent_tools import TOOLS
from conversation_policy import STORY_PAUSE, held_content
from duplex import Conversation, Turn
from model_session import WakeCloud
from test_admission import Link
from test_agent import TV, call
from test_duplex import Player, Signal, audioEvents


class Flow(TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        self.enterContext(patch.dict(os.environ, LX06_PANEL="0", LX06_KEYS=d.name))
        self.enterContext(patch("assistant.audio.remote", side_effect=AssertionError("hardware")))
        self.model = self.enterContext(
            patch("assistant.respond", return_value={"answer": "你说的那半句话，我还记得。"})
        )
        self.send = Mock(return_value=skills.Outcome("模拟已受理。", accepted=True))
        self.c = Conversation(
            self.home,
            lambda *_: None,
            frontend=Signal(),
            recognize=lambda _: "",
            agent=True,
            execute=self.send,
            acquire=lambda: True,
            receipt=lambda *_: None,
        )
        self.c.gate.set()
        self.addCleanup(self.c.close)
        self.p = Player([])

    def speak(self, q):
        self.assertTrue(self.c.accept(self.p, q))
        self.finish()
        self.c.mode = "playing"
        self.c.held = True

    def finish(self):
        self.assertTrue(self.c.pending.result(timeout=2))
        self.assertTrue(self.c.poll(self.p))

    def questions(self):
        return [
            m["content"] for m in self.model.call_args.kwargs["step"]["messages"] if m["role"] == "user"
        ]

    def test_opening_has_content_and_no_acknowledgement(self):
        # Module boundaries down to the first command on the real bridge.
        responses = iter(["说到我时，别人就接过去了。", "我说完了。"])
        self.c.asr = lambda _: next(responses)
        # Long-form listening deliberately holds a pause longer than 800 ms.
        thought = audioEvents() + [{"kind": "audio", "pcm": b"quiet"}] * 26
        link = Link("ready", thought + thought + [{"kind": "noop"}] * 36)
        link.prelisten = True
        with patch("duplex.SpeakerLink.connect", return_value=link):
            self.c.launch("先听我说完，开会时我很少能讲完。", "d0", "folder", lambda _: True)
        self.assertEqual([z[:2] for z in link.sent], [("listen", 0), ("speak", 1)])
        self.assertIn("开会时", self.questions()[-1])
        self.assertIn("接过去", self.questions()[-1])
        self.assertNotIn("我说完了", self.questions()[-1])
        self.model.assert_called_once()
        self.send.assert_not_called()

    def test_hold_with_story_at_either_edge(self):
        for text, body in [
            ("先听我说完，我今天在排练。", "我今天在排练"),
            ("我有点堵，你先别回答，让我讲完。", "我有点堵"),
            ("请先听我讲完我刚接了个电话", "我刚接了个电话"),
            ("我今天有点烦，先听我说说", "我今天有点烦"),
            ("我还没说完", ""),
            ("我希望他能等我说完", None),
            ("同事说，先听我说完", None),
            ("他说“请你听我说完”。", None),
            ("你不用回答这个问题，继续说吧", None),
            ("先听我说完这句话是什么意思", None),
            ("等等，换个地方说", None),
        ]:
            self.assertEqual(held_content(text), body, text)

    def test_talking_over_music_or_controls_cannot_commit(self):
        self.speak("介绍苏州")
        self.model.reset_mock()
        self.c.accept(self.p, "先听我说完，当时他一直在催我。")
        self.c.accept(self.p, "打开电视，放一首好听的歌。")
        self.c.accept(self.p, "所以我没把话讲下去。")
        self.assertTrue(self.c.listening_long)
        self.assertTrue(self.c.suspended)
        self.model.assert_not_called()
        self.c.accept(self.p, "我说完了。")
        self.finish()
        step = self.model.call_args.kwargs["step"]
        self.assertEqual(step["tools"], [])
        self.assertNotIn("playback", step)
        self.assertIn("他一直在催我", self.questions()[-1])
        self.assertIn("没把话", self.questions()[-1])
        self.assertFalse(self.c.listening_long)
        self.assertEqual(
            [item[:2] for item in self.p.sent], [("speak", 1), ("interrupt", 1), ("speak", 2)]
        )
        self.assertFalse(self.c.action)
        self.send.assert_not_called()

    def test_timeout_after_full_thought_is_not_device_authority(self):
        self.c.accept(self.p, "先听我说完")
        self.c.accept(self.p, "把电视打开")
        now = time.monotonic()
        self.assertAlmostEqual(self.c.deadline - now, STORY_PAUSE, delta=0.25)
        self.assertTrue(self.c.wait_tick(now + 4, now + 60))
        self.model.assert_not_called()
        self.model.side_effect = [{"calls": [TV]}, {"answer": "这段我听到了。"}]
        self.assertTrue(self.c.wait_tick(now + 13, now + 60))
        self.finish()
        self.send.assert_not_called()
        self.assertFalse(self.c.action)
        self.assertFalse(self.c.listening_long)
        self.c.completed(time.monotonic())
        self.model.side_effect = [{"calls": [TV]}, {"answer": "收到。"}]
        self.speak("打开电视")
        self.send.assert_called_once()

    def test_finish_question_inside_account_does_not_cut_it_short(self):
        self.c.accept(self.p, "请先听我说完。")
        self.c.accept(self.p, "同事先问我你怎么看，又不肯听答案。")
        self.c.accept(self.p, "可能我也有责任。")
        self.model.assert_not_called()
        self.c.accept(self.p, "你觉得呢？")
        self.finish()
        self.model.assert_called_once()
        self.assertIn("不肯听答案", self.questions()[-1])

    def test_story_cancel_and_privacy(self):
        self.c.accept(self.p, "让我先讲完，第一段不该留。")
        self.c.accept(self.p, "算了")
        self.assertFalse(self.c.fragment)
        self.assertFalse(self.c.listening_long)
        self.speak("讲个笑话")
        self.assertEqual(self.questions(), ["讲个笑话"])
        self.send.assert_not_called()
        self.assertFalse(list(self.home.iterdir()))

    def test_continue_search_correction_without_old_playback_losing_it(self):
        self.speak("介绍苏州")
        queries = ["查一下南京博物院周六几点开门", "改到礼拜天", "我问的是下午"]
        obsolete = []
        for q in queries[:-1]:
            self.assertTrue(self.c.accept(self.p, q))
            self.c.pending.result(2)
            obsolete.append(self.c.turn)
        self.speak(queries[-1])
        self.assertTrue(all(t.cancel.is_set() for t in obsolete))
        self.assertEqual(self.questions(), ["介绍苏州"] + queries)
        self.assertEqual(self.c.turn.query, queries[-1])
        self.assertEqual([s[:2] for s in self.p.sent], [("speak", 1), ("interrupt", 1), ("speak", 2)])
        self.assertFalse(self.c.suspended)

    def test_during_slow_response_late_planner_does_not_act(self):
        gate = threading.Event()
        entered = threading.Event()

        def late(*args, **kw):
            q = args[0]
            if q == "打开电视":
                entered.set()
                gate.wait(1.5)
                return {"calls": [TV]}
            return {"answer": "好。"}

        self.model.side_effect = late
        self.c.new_turn("打开电视")
        old = self.c.pending
        self.assertTrue(entered.wait(1))
        try:
            self.speak("你听错了，我说的是天气。")
        finally:
            gate.set()
        old.result(2)
        self.send.assert_not_called()
        self.assertEqual(self.questions(), ["打开电视", "你听错了，我说的是天气。"])
        self.assertEqual(len(self.p.sent), 1)
        self.assertNotIn("pending", self.c.book)

    def test_pending_action_is_not_a_grant(self):
        self.c.new_turn("打开电视").result(2)
        self.model.side_effect = [{"calls": [TV]}, {"answer": "还没操作。"}]
        self.speak("我说的是明天。")
        self.send.assert_not_called()
        self.assertEqual(self.c.turn.query, "我说的是明天。")

    def test_clear_withholds_old_question(self):
        self.speak("原话一")
        self.c.accept(self.p, "原话二")
        self.c.pending.result(2)
        self.c.accept(self.p, "这段别记")
        self.assertFalse(self.c.revisions)
        self.assertFalse(self.c.book)
        self.assertFalse(self.c.fragment)

    def test_whole_utterance_always_beats_proposed_substring(self):
        for text in [
            "打开电视，嗯，还是算了。",
            "打开电视，算了算了。",
            "你觉得我应该打开电视吗？",
            "现在打开电视会不会影响大家？",
            "他问我能不能打开电视。",
            "我今天跟同事说打开电视。",
            "他叫我打开电视。",
            "我准备自己去打开电视。",
            "有没有必要打开电视？",
            "我在犹豫要不要打开电视。",
            "打开电视，撤回。",
        ]:
            req = Agent(Turn(text, self.home), self.c)
            with self.subTest(text=text):
                self.assertNotIn("home_switch", req.available())
                self.assertIn("read_home", req.available())
                with self.assertRaises(ValueError):
                    TOOLS["home_switch"].plan(req, dict(device="tv", power="on", quote="打开电视"))
        for directive in ("帮我打开电视", "你能帮我打开电视吗", "打开电视就继续讲"):
            req = Agent(Turn(directive, self.home), self.c)
            self.assertIn("home_switch", req.available())
            self.assertEqual(
                TOOLS["home_switch"]
                .plan(req, dict(device="tv", power="on", quote="打开电视"))
                .data.action,
                "tv_on",
            )

    def test_cancel_covered_for_all_effect_families(self):
        req = Agent(Turn("放一首歌，再设个五分钟倒计时。算了，暂时都别弄了。", self.home), self.c)
        allowed = req.available()
        self.assertFalse(any(t.policy.writes for t in allowed.values()))
        self.assertIn("read_alarms", allowed)

    def test_time_and_room_are_only_slots_while_an_actual_question_is_pending(self):
        for value, action, target, utterance in [
            ("明早七点", "alarm", "set_alarm", "请叫我起床"),
            ("七点半", "alarm", "set_alarm", "明早叫我起床"),
            ("17:25", "alarm", "set_alarm", "设个闹钟"),
            ("五分钟", "timer", "set_timer", "设个倒计时"),
            ("客厅的", "light", "home_switch", "把灯关掉"),
        ]:
            for approved in (False, True):
                book = {
                    "pending": {
                        "question": utterance,
                        "field": action,
                        "until": time.monotonic() + (15 if approved else -1),
                    }
                }
                req = Agent(Turn(value, self.home, book), self.c)
                with self.subTest(value=value, approved=approved):
                    self.assertEqual(target in req.available(), approved)
                    if not approved:
                        self.assertFalse(any(t.policy.writes for t in req.available().values()))
        self.c.book["pending"] = {
            "question": "设个闹钟",
            "field": "alarm",
            "until": time.monotonic() + 20,
        }
        self.c.accept(self.p, "算了")
        self.assertNotIn("pending", self.c.book)
        self.assertNotIn(
            "set_alarm", Agent(Turn("明早七点", self.home, self.c.book), self.c).available()
        )

    def test_hours_lookup_is_not_door_control(self):
        for question in ("南京博物院这周日几点开门", "图书馆开门时间", "今天动物园开门吗"):
            req = Agent(Turn(question, self.home), self.c)
            job = TOOLS["search_public"].plan(req, dict(query=question))
            self.assertNotIn("开门", job.data)
            self.assertEqual(job.kind, "web")
        for question in (
            "帮我开门",
            "家门几点开门",
            "把门锁打开",
            "小区大门开门时间",
            "图书馆门禁开门时间",
            "我家的地址和图书馆开门时间",
            "图书馆几点开门，如何开锁",
            "博物馆开门时间，门禁卡密码",
        ):
            req = Agent(Turn(question, self.home), self.c)
            with self.subTest(q=question), self.assertRaises(ValueError):
                TOOLS["search_public"].plan(req, dict(query=question))

    def test_a_public_correction_requires_fresh_proof_and_disallows_a_late_bare_claim(self):
        before = Turn("我是说这周日", self.home)
        before.inherit_unanswered(("查一下南京博物院这周六几点开门",))
        plan = Agent(before, self.c, True)
        self.assertTrue(plan.requires_evidence)
        self.model.side_effect = [
            {"answer": "周日肯定开着。"},
            {"calls": [call(1, "search_public", query="南京博物院周日几点开门")]},
            {"answer": "模拟查证。", "links": ["https://example.org/fixture"]},
        ]
        result = plan.run()
        self.assertEqual(result["answer"], "模拟查证。")
        self.assertEqual(self.model.call_args.args[0], "南京博物院周日几点开放")
        self.send.assert_not_called()

    def test_cancel_private_or_change_topic_does_not_require_old_lookup(self):
        for current in ("不用查了，换个话题", "你先听我说完", "我说的是我家的电视", "我想听个故事"):
            turn = Turn(current, self.home)
            turn.inherit_unanswered(("帮我查一下博物院票价",))
            self.assertFalse(Agent(turn, self.c).requires_evidence)

    def test_long_account_is_not_an_early_instruction(self):
        self.c.accept(self.p, "先听我把话说完")
        for i in range(4):
            self.assertTrue(self.c.accept(self.p, "说到这里让我停一停。" * 16))
        self.model.assert_not_called()
        self.c.accept(self.p, "我说完了")
        self.finish()
        self.assertGreater(len(self.questions()[-1]), 500)
        self.assertEqual(self.model.call_args.kwargs["step"]["tools"], [])
        self.send.assert_not_called()

    def captured(self, *texts):
        self.c.input_clear.clear()
        for q in texts:
            result = Future()
            result.set_result(q)
            self.c.captures.append(result)
        self.assertTrue(self.c.poll(self.p))

    def test_undecodable_interruption_vetoes_pending_effect_not_next_turn(self):
        cmd = call(21, "home_switch", device="tv", power="on", quote="打开电视", after="report")
        self.model.return_value = {"calls": [cmd]}
        held = threading.Event()
        action = self.c.inline_action

        def observe(*args):
            held.set()
            return action(*args)

        self.c.inline_action = observe
        self.c.input_clear.clear()
        self.c.new_turn("打开电视")
        self.assertTrue(held.wait(1))
        token = self.c.turn.action_cancel
        self.captured("")
        self.finish()
        self.assertTrue(token.is_set())
        self.assertIn("没听清", self.c.turn.spoken)
        self.send.assert_not_called()
        self.c.completed(time.monotonic())
        self.speak("打开电视")
        self.send.assert_called_once()
        self.assertIsNot(self.c.turn.action_cancel, token)

    def test_gap_before_or_after_never_authorizes_partial_command(self):
        self.c.listen()
        for pair in (("", "打开电视"), ("打开电视", ""), ("打开电视", "。")):
            self.captured(*pair)
            self.assertFalse(self.c.pending)
            self.send.assert_not_called()
            self.model.assert_not_called()
            self.assertTrue(self.c.input_clear.is_set())
        self.captured("一切", "照旧。")
        self.finish()
        self.assertEqual(self.c.turn.query, "一切，照旧。")

    def test_missing_text_does_not_cut_off_harmless_pending_reply(self):
        self.c.new_turn("我想听个故事").result(timeout=2)
        self.captured("")
        self.finish()
        self.assertFalse(self.c.turn.cancel.is_set())
        self.assertEqual([x[0] for x in self.p.sent], ["speak"])
        self.send.assert_not_called()

    def test_empty_input_before_media_handoff_blocks_the_transfer(self):
        self.model.return_value = {"calls": [call(12, "music", action="play_music", title="")]}
        self.c.new_turn("放首歌").result(timeout=2)
        self.assertEqual(self.c.turn.skill.action, "play_music")
        self.captured("。")
        self.finish()
        self.assertFalse(self.c.action)
        self.assertFalse(self.c.turn.skill)
        self.c.commit_action()
        self.send.assert_not_called()

    def test_interrupted_mijia_check_cannot_fall_back_to_native(self):
        self.c.new_turn("举个例子").result(timeout=2)
        self.c.devices = Mock()

        def changed(*args):
            self.c.turn.action_cancel.set()
            return None

        self.c.devices.apply.side_effect = changed
        out = self.c.inline_action(skills.Skill("tv_on"), self.c.turn.action_cancel)
        self.assertFalse(out.accepted or out.verified)
        self.send.assert_not_called()


class ColdStart(TestCase):
    def test_cancellation_preempts_stalled_handshake(self):
        with tempfile.TemporaryDirectory() as td, ThreadPoolExecutor(1) as pool:
            client = WakeCloud(Path(td))
            cancel = threading.Event()
            local, peer = socket.socketpair()
            with local, peer:
                local.setblocking(False)
                future = pool.submit(
                    client._ack, local, b"A", threading.Event(), cancel, time.monotonic() + 5
                )
                cancel.set()
                with self.assertRaises(InterruptedError):
                    future.result(timeout=0.4)
                peer.settimeout(0.04)
                with self.assertRaises(TimeoutError):
                    peer.recv(1)
            client.close()

    def test_deadline_and_ack_are_checked_before_issuing_any_body(self):
        with tempfile.TemporaryDirectory() as td:
            client = WakeCloud(Path(td))
            local, peer = socket.socketpair()
            boot = threading.Event()
            with local, peer:
                local.setblocking(False)
                with self.assertRaises(TimeoutError):
                    client._ack(local, b"M", boot, threading.Event(), time.monotonic() + 0.025)
                peer.sendall(b"T")
                with self.assertRaises(ConnectionError):
                    client._ack(local, b"M", boot, threading.Event(), time.monotonic() + 0.1)
                self.assertFalse(boot.is_set())
                peer.sendall(b"M")
                client._ack(local, b"M", boot, threading.Event(), time.monotonic() + 0.1)
                self.assertTrue(boot.is_set())
            client.close()
