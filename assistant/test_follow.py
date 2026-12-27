"""Household integration checks. Do not use SSH, cloud services or playback."""

import time
import tempfile
import unittest
from unittest.mock import patch, Mock
from duplex import Conversation
from test_duplex import Signal, Player
import skills


class Follow(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.mark = Mock()
        self.link = Player([])
        self.c = Conversation(
            td.name, self.mark, frontend=Signal(), execute=Mock(), receipt=Mock(), acquire=lambda: True
        )
        self.addCleanup(self.c.close)
        for p in [
            patch("skills.audio.remote", side_effect=AssertionError("no SSH")),
            patch("duplex.app.respond", side_effect=AssertionError("no AI in local confirmation")),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def offer(self, phrase):
        self.c.book.update(Active="酒店", Topics=[dict(Name="酒店", Turns=[dict(Q="酒店", A="酒店A")])])
        self.c.new_turn(phrase).result()
        self.assertTrue(self.c.poll(self.link))
        self.assertFalse(self.c.book)
        self.assertTrue(self.c.turn.skill.confirm)
        self.c.mode = "playing"
        self.c.completed(time.monotonic())

    def test_matrix(self):
        for phrase, action, reply in [
            ("请打开电视", "tv_on", "好，打开吧"),
            ("把电视关掉", "tv_off", "关吧"),
            ("打开空调", "ac_on", "对，打开空调"),
            ("把空调关了", "ac_off", "嗯好"),
            ("请帮我打开客厅的灯", "living_light_on", "开吧"),
            ("关一下客厅灯", "living_light_off", "好的，关掉吧"),
        ]:
            with self.subTest(phrase=phrase):
                self.offer(phrase)
                self.assertFalse(self.c.accept(self.link, reply))
                self.assertEqual(self.c.action, (skills.Skill(action), True))
                self.c.action = None

    def test_early_confirmation(self):
        self.c.new_turn("打开电视").result()
        self.c.poll(self.link)
        self.c.mode = "playing"
        self.assertTrue(self.c.accept(self.link, "好，打开吧"))
        self.assertIsNone(self.c.action)
        self.assertIsNone(self.c.pending)
        self.assertIn("确认", self.c.turn.spoken)
        self.c.completed(time.monotonic())
        self.assertFalse(self.c.accept(self.link, "确认"))
        self.assertEqual(self.c.action, (skills.Skill("tv_on"), True))

    def test_misheard(self):
        self.offer("打开电视")
        self.c.accept(self.link, "大概吧")
        self.assertIsNone(self.c.pending)
        self.assertIsNone(self.c.action)
        self.assertIn("确认", self.c.turn.spoken)

    def test_revise(self):
        self.offer("打开电视")
        self.assertTrue(self.c.accept(self.link, "改成关空调"))
        self.assertIsNone(self.c.action)
        self.c.completed(time.monotonic())
        self.assertFalse(self.c.accept(self.link, "关吧"))
        self.assertEqual(self.c.action, (skills.Skill("ac_off"), True))

    def test_ambiguity(self):
        for q in [
            "电视打开了吗",
            "我说打开电视是什么意思",
            "不要开灯",
            "关掉电视再开空调",
            "为什么不能打开电视",
            "帮我打开卧室的灯",
            "如果我说开电视",
            "我不想开电视",
            "关掉电视的声音",
            "空调开了",
            "帮我开电视上的软件",
        ]:
            self.assertIsNone(skills.named_appliance(q), q)

    def test_expire(self):
        self.offer("帮我打开电视")
        self.assertFalse(self.c.wait_tick(self.c.deadline + 0.05, self.c.deadline + 20))
        self.assertFalse(self.c.confirmation)
        self.assertFalse(self.c.action)

    def test_wait_periods(self):
        self.c.listen()
        self.assertAlmostEqual(self.c.deadline - time.monotonic(), 30, delta=0.1)
        self.c.accept(self.link, "等一下")
        self.assertAlmostEqual(self.c.deadline - time.monotonic(), 45, delta=0.1)
        self.c.accept(self.link, "帮我查一下明年国庆期间去")
        self.assertAlmostEqual(self.c.deadline - time.monotonic(), 8, delta=0.1)
        now = self.c.deadline + 0.1
        with patch("duplex.time.monotonic", return_value=now):
            self.assertTrue(self.c.wait_tick(now, now + 120))
        self.assertIsNone(self.c.pending)
        self.assertFalse(self.c.wait_tick(now + 23, now + 120))

    def test_fragment(self):
        self.c.listen()
        self.c.accept(self.link, "我想查一下")
        with patch.object(self.c, "request", return_value=True) as run:
            self.assertTrue(self.c.accept(self.link, "明年国庆的安排"))
            run.assert_called_once_with("我想查一下，明年国庆的安排")

    def test_limits(self):
        for q in [
            "关掉厨房灯",
            "帮我打开洗衣机",
            "空调调到二十六度",
            "把电视声音调小",
            "打开卧室灯",
            "打开净水器",
            "打开冰箱",
        ]:
            self.assertIsNone(skills.named_appliance(q))
            self.assertTrue(skills.unsupported_home_request(q), q)
        for q in [
            "怎么打开洗衣机",
            "我没有说打开卧室灯",
            "为什么空调调到二十六度",
            "我想跟你聊聊",
            "如何打开净水器",
        ]:
            self.assertFalse(skills.unsupported_home_request(q), q)

    def test_negative_after_confirmation(self):
        for q in ["不用了", "不要打开", "先别开", "好，算了", "别开电视", "不用打开啦"]:
            self.offer("打开电视")
            self.c.accept(self.link, q)
            self.assertIsNone(self.c.action)
            self.assertIsNone(self.c.confirmation)
            self.assertIn("取消", self.c.turn.spoken)

    def test_same_action_stays_one(self):
        self.offer("开电视")
        self.assertFalse(self.c.accept(self.link, "把电视打开"))
        self.c.acquire = lambda: True
        self.c.execute.return_value = skills.Outcome("模拟受理")
        self.c.commit_action()
        self.c.commit_action()
        self.c.execute.assert_called_once()
