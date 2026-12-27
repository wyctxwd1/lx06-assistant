"""No music playback and no home devices. Virtual transport and clock only."""

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import assistant as app
import skills as sk
from duplex import Conversation
from test_duplex import Signal, Player, audioEvents


class SkillTests(unittest.TestCase):
    def test_music_examples(self):
        for q, a, v in (
            ("我想要听音乐", "play_music", ""),
            ("能放首歌吗", "play_music", ""),
            ("想听一点轻音乐", "play_music", "轻音乐"),
            ("放点古典音乐吧", "play_music", "古典音乐"),
            ("那就放你刚才推荐的第二首", "play_music", "小星星"),
            ("把音量调低一点", "quieter", ""),
            ("帮忙切下一首", "next", ""),
            ("帮我设五分钟倒计时", "timer", "五分钟"),
            ("设明天早上七点的闹钟", "alarm", "明天早上七点"),
            ("帮忙开客厅灯", "living_light_on", ""),
            ("打开电视", "tv_on", ""),
            ("把空调关了", "ac_off", ""),
        ):
            with self.subTest(query=q):
                self.assertEqual(sk.decide(q, {"action": a, "value": v}), sk.Skill(a, v))

    def test_music_not_instructions(self):
        for q in (
            "我感觉好累",
            "我没心情听音乐",
            "别播音乐",
            "先别放歌",
            "我没有说想听音乐",
            "放音乐是什么意思",
            "想听音乐可以怎么办",
            "老师说让我放首歌",
            "翻译我想听歌",
            "他说他想听音乐",
            "推荐几首适合睡觉听的音乐",
            "没有心情听音乐",
            "我想听你说说音乐的历史",
            "如果我想听音乐",
            "放音乐然后给客厅断电",
            "我不想听歌",
            "帮我写一句想听音乐的文案",
            "不知道要不要放点音乐",
            "放歌之前要不要开会员",
            "是不是可以放点音乐",
            "支付了再放歌",
        ):
            with self.subTest(q=q):
                self.assertIsNone(sk.decide(q, {"action": "play_music"}))

    def test_no_untrusted_payload(self):
        for p in [
            {"action": "shell"},
            {"action": "play_music", "value": "随机;关机"},
            {"action": "play_music", "url": "file:///"},
            {"action": "play_music", "value": "换成别的"},
            {"action": "play_music", "value": "全部打开"},
            {"action": "next", "value": "a"},
            {"action": []},
            {"action": "play_music", "value": "开锁"},
            {"action": "timer", "value": "十分钟"},
        ]:
            self.assertIsNone(sk.decide("放一首音乐吧", p))
        self.assertIsNone(sk.decide("我没说要开电视", {"action": "tv_on"}))
        self.assertIsNone(sk.decide("把卧室空调打开", {"action": "ac_on"}))
        self.assertIsNone(sk.decide("打开电视", {"action": "tv_off"}))
        self.assertIsNone(sk.decide("请调高空调温度", {"action": "louder"}))

    def test_fixed_argv(self):
        self.assertEqual(
            sk.packet(sk.Skill("next"), 14), ("control", dict(action="next", media="common"))
        )
        k, v = sk.packet(sk.Skill("play_music", "轻音乐"), 27)
        self.assertEqual((k, v["nlp_text"], v["tts"], v["nlp_execute"]), ("music", "播放轻音乐", 0, 1))
        for act, vol, want in [("quieter", 5, 4), ("louder", 49, 50), ("louder", 24, 27)]:
            self.assertEqual(sk.packet(sk.Skill(act), vol)[1]["volume"], want)
        self.assertIsNone(sk.packet(sk.Skill("louder"), 60))
        self.assertIsNone(sk.packet(sk.Skill("quieter"), 1))

    def test_observed_not_accepted(self):
        for replies, verified, want in [
            ([(3, 27)] + [(1, 27)] * 2, True, True),
            ([(3, 27), (1, 27)] + [(0, 27)] * 7, False, False),
            ([(3, 27)] + [(3, 27)] * 8, False, False),
        ]:
            send = Mock(return_value=True)
            out = sk.perform(
                sk.Skill("play_music"), read=Mock(side_effect=replies), send=send, pause=lambda _: None
            )
            self.assertEqual(out.verified, verified)
            self.assertEqual(out.playing, want)
            self.assertEqual(send.call_count, 1)

    def test_no_repetition(self):
        for state in [(1, 27), (0, 89)]:
            send = Mock()
            sk.perform(sk.Skill("play_music"), read=lambda: state, send=send, pause=lambda _: None)
            send.assert_not_called()
        send = Mock(side_effect=RuntimeError("unknown"))
        out = sk.perform(sk.Skill("play_music"), read=lambda: (3, 27), send=send, pause=lambda _: None)
        self.assertFalse(out.verified)
        self.assertEqual(send.call_count, 1)
        cancel = threading.Event()
        cancel.set()
        read = Mock()
        for skill in (sk.Skill("tv_on"), sk.Skill("timer", "三分钟"), sk.Skill("alarm", "早上八点")):
            sk.perform(skill, confirmed=False, read=read, send=send)
            sk.perform(skill, confirmed=True, read=read, send=send, cancel=cancel)
        read.assert_not_called()
        self.assertEqual(send.call_count, 1)

    def test_no_remote_interpolation(self):
        k, v = sk.packet(sk.Skill("play_music", "流行音乐"), 27)
        with patch.object(app.audio, "remote", return_value=b"0\n") as req:
            sk.rpc(k, v, "wake_one")
            code, data = req.call_args.args
            self.assertNotIn("流行音乐", code)
            self.assertEqual(json.loads(data.splitlines()[1]), v)
            self.assertEqual(subprocess.run(["/bin/sh", "-n"], input=code.encode()).returncode, 0)
            sk.speak_receipt("请检查", "wake_one")
            code, data = req.call_args.args
            self.assertNotIn("请检查", code)
            self.assertGreaterEqual(code.count("same_turn ||"), 2)
            self.assertEqual(subprocess.run(["/bin/sh", "-n"], input=code.encode()).returncode, 0)
            with self.assertRaises(ValueError):
                sk.rpc(k, v, "abc\npayload")

    def test_remote_failure_to_report(self):
        for a, b in [("pause", 2), ("stop_music", 3)]:
            out = sk.perform(
                sk.Skill(a),
                read=Mock(side_effect=[(1, 24), (b, 24), (b, 24)]),
                send=Mock(return_value=True),
                pause=lambda _: None,
            )
            self.assertTrue(out.verified)

    def test_typed(self):
        with (
            patch.object(app, "respond", return_value=dict(operation=dict(action="play_music"))),
            patch.object(sk, "perform", return_value=sk.Outcome("播放中", True, True)) as p,
        ):
            self.assertTrue(app.run("ask", "来首歌")["skip_speech"])
            p.assert_called_once()
        with (
            patch.object(app, "respond", return_value=dict(operation=dict(action="tv_on"))),
            patch("native.approve", return_value=False),
            patch.object(sk, "rpc") as req,
        ):
            self.assertIn("没", app.run("ask", "打开电视")["answer"])
            req.assert_not_called()


class Link(Player):
    def __enter__(self):
        self.active = True
        return self

    def __exit__(self, *args):
        self.active = False

    def wait_ready(self):
        return "ready"


class AgentTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        self.heard = []
        self.played = []
        self.receipts = []
        self.link = Link([])
        self.link.active = False

        def execute(skill, **args):
            self.assertFalse(self.link.active)
            self.played.append((skill.action, args.get("confirmed"), args["dialog"]))
            playing = skill.action == "play_music"
            return sk.Outcome("模拟结果", playing, playing)

        self.c = Conversation(
            self.home,
            lambda _: None,
            frontend=Signal(),
            recognize=lambda _: self.heard.pop(0),
            acquire=lambda: True,
            execute=execute,
            receipt=lambda *args: self.receipts.append(args),
        )
        self.addCleanup(self.c.close)
        for p in (
            patch.dict(os.environ, LX06_PANEL="0"),
            patch.object(app.audio, "remote", side_effect=AssertionError("no network")),
            patch("duplex.SpeakerLink.connect", side_effect=lambda *a: self.link),
        ):
            p.start()
            self.addCleanup(p.stop)

    def start(self, q, responses, ready=True):
        with patch.object(app, "respond", side_effect=responses) as model:
            self.c.launch(q, "wake_12", "folder", lambda d: ready)
            self.assertFalse(list(self.home.iterdir()))
            return model.call_count

    def tape(self, *heard):
        events = []
        self.heard = list(heard)
        for n, _ in enumerate(heard, 1):
            events.extend([dict(kind="playing", n=n), dict(kind="done", n=n)])
            events.extend(audioEvents() + [dict(kind="tick")] * 15)
        self.link = Link(events)

    def test_first_music_no_tts(self):
        self.start("我想听音乐", [dict(operation={"action": "play_music"})])
        self.assertEqual(self.played, [("play_music", False, "wake_12")])
        self.assertEqual(self.link.sent, [])
        self.assertEqual(self.receipts, [])

    def test_no_lease_no_playback(self):
        self.c.acquire = lambda: False
        self.start("我想听音乐", [dict(operation={"action": "play_music"})])
        self.assertFalse(self.played)

    def test_native_already_took_over(self):
        self.start("我想听音乐", [dict(operation={"action": "play_music"})], False)
        self.assertFalse(self.played)

    def test_music_followup_after_asr(self):
        self.tape("放点音乐")
        self.start("我有点累", [dict(answer="我在，慢慢说。"), dict(operation={"action": "play_music"})])
        self.assertEqual(self.played, [("play_music", False, "wake_12")])
        self.assertEqual(len(self.link.sent), 1)

    def test_timer_needs_complete_question(self):
        self.heard = ["确定"]
        self.link = Link([dict(kind="playing", n=1)] + audioEvents() + [dict(kind="tick")] * 15)
        self.start(
            "设一个五分钟倒计时",
            [dict(operation={"action": "timer", "value": "五分钟"}), dict(answer="你想说什么？")],
        )
        self.assertFalse(self.played)

    def test_confirm_one(self):
        self.tape("确认")
        self.assertEqual(
            1,
            self.start("请设一个五分钟倒计时", [dict(operation={"action": "timer", "value": "五分钟"})]),
        )
        self.assertEqual(self.played, [("timer", True, "wake_12")])
        self.assertEqual(len(self.receipts), 1)

    def test_revoked(self):
        self.tape("算了", "确认")
        self.start("打开电视", [dict(operation={"action": "tv_on"}), dict(answer="想确认什么？")])
        self.assertFalse(self.played)

    def test_implicit_no(self):
        self.tape("嗯嗯")
        self.start("打开电视", [dict(operation={"action": "tv_on"})])
        self.assertFalse(self.played)

    def test_last_syllable_cannot_consent(self):
        self.heard = ["好"]
        events = audioEvents()
        self.link = Link(
            [dict(kind="playing", n=1)]
            + events[:14]
            + [dict(kind="done", n=1)]
            + events[14:]
            + [dict(kind="tick")] * 20
        )
        self.start("打开电视", [dict(operation={"action": "tv_on"}), dict(answer="嗯。")])
        self.assertFalse(self.played)

    def test_expired(self):
        self.c.confirmation = (sk.Skill("tv_on"), time.monotonic() - 0.5)
        self.assertTrue(self.c.accept(self.link, "好"))
        self.assertIsNone(self.c.action)

    def test_multiclause(self):
        self.c.listen()
        with patch.object(app, "respond", return_value={"answer": "听着挺累的。"}) as model:
            for line in ["你先听我说完好吗", "今天有件事", "开会的时候", "我被打断了三次"]:
                self.c.accept(self.link, line)
                model.assert_not_called()
                self.assertTrue(self.c.listening_long)
            self.c.accept(self.link, "我说完了")
            self.c.pending.result()
            self.assertEqual(model.call_count, 1)
            self.assertEqual(model.call_args.args[0], "今天有件事，开会的时候，我被打断了三次")

    def test_dont_publish_fragment(self):
        self.c.listen()
        with patch.object(app, "respond") as model:
            self.c.accept(self.link, "等我讲完再说")
            self.c.accept(self.link, "以前有一件事")
            self.c.accept(self.link, "这段别迹")
            self.assertFalse(self.c.fragment)
            self.assertFalse(self.c.listening_long)
            model.assert_not_called()

    def test_calendar_asks_for_missing_time(self):
        self.tape("明早七点半", "改成明天早上八点", "确认")
        self.assertEqual(1, self.start("帮我设个闹钟", [dict(answer="几点？")]))
        self.assertEqual(self.played, [("alarm", True, "wake_12")])
        self.assertEqual(self.link.sent[1][-1], "要我设一个明天早上七点半的闹钟吗？")
        self.assertIn("明天早上八点", self.link.sent[2][-1])

    def test_transitions_dont_trigger_old_intent(self):
        self.tape("五分钟", "算了不用了")
        self.assertEqual(self.start("帮我倒个计时", [dict(answer="请补充")]), 1)
        self.assertFalse(self.played)
        self.assertIn("五分钟", self.link.sent[1][-1])

    def test_living_room(self):
        self.tape("客厅的", "确认执行")
        self.start("帮我把灯打开", [dict(operation=dict(action="living_light_on"))])
        self.assertEqual(self.played, [("living_light_on", True, "wake_12")])

    def test_time_safety(self):
        for a, v in (
            ("alarm", "二十五点"),
            ("alarm", "八点六十三"),
            ("timer", "零分钟"),
            ("timer", "十分钟后关机"),
            ("timer", "十五分钟十分钟"),
            ("timer", "一小时七十分"),
        ):
            self.assertFalse(sk.valid_time(a, v))
        for a, v in (
            ("alarm", "明早七点半"),
            ("alarm", "明天10:15"),
            ("timer", "二十分钟"),
            ("timer", "半小时"),
            ("timer", "三秒"),
            ("timer", "一小时三十分"),
        ):
            self.assertTrue(sk.valid_time(a, v), v)

    def test_retry(self):
        self.tape("再试一次")
        self.start("说说上海", [dict(error="Timeout"), dict(answer="上海在长江口。")])
        self.assertEqual(
            [x[2] for x in self.link.sent], ["刚才没连上。你可以直接说再试一次。", "上海在长江口。"]
        )

    def test_long(self):
        self.tape("继续念")
        story = "很久以前。" * 18 + "后来。" * 30
        self.start("给我一段故事", [dict(answer=story)])
        self.assertEqual("".join(x[2] for x in self.link.sent), story)

    def test_thinking_barge(self):
        e = threading.Event()

        def think(q, *args, **kw):
            if q == "周六":
                e.wait(0.8)
                return dict(operation={"action": "play_music"})
            self.assertEqual(kw["state"]["Topics"][0]["Turns"][-1]["Q"], "周六")
            return dict(answer="周日见！")

        with patch.object(app, "respond", side_effect=think):
            first = self.c.new_turn("周六")
            self.c.accept(self.link, "改成周日")
            e.set()
            self.c.pending.result()
            self.assertTrue(self.c.poll(self.link))
            first.result()
            self.assertEqual(self.link.sent, [("speak", 1, "周日见！")])
            self.assertFalse(self.played)

    def test_wait_for_thought(self):
        self.c.listen()
        self.c.accept(self.link, "让我想想")
        self.assertGreater(self.c.deadline - time.monotonic(), 16)
        self.assertIsNone(self.c.pending)
        self.c.accept(self.link, "因为我觉得")
        self.assertEqual(self.c.fragment, "因为我觉得")
        self.assertIsNone(self.c.pending)


if __name__ == "__main__":
    unittest.main()
