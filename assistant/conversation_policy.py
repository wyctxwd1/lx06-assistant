"""Boundaries around the conversational model. Never infer household permissions here."""

import re

WAIT = 30.0
PATIENT = 45.0
JOIN_PAUSE = 8.0
STORY_PAUSE = 12.0
MAX_TURNS = 24
SESSION = 298.0
FACTORY = {"恢复原生小爱", "回到原生小爱", "切回原生小爱", "退出智能助手", "回到原版小爱"}
END = {
    "不想说了",
    "我不想说了",
    "先不说了",
    "不聊啦",
    "先这样吧",
    "先到这儿吧",
    "先到这里吧",
    "我睡了",
    "晚安啦",
    "婷",
    "停一下别说了",
    "退出对话",
    "停止回答",
    "停",
    "别说了",
    "不聊了",
    "不用了",
    "停止",
    "结束",
    "结束对话",
    "退出",
    "好了",
    "再见",
    "晚安",
    "没了",
    "不用再说了",
    "好了谢谢",
    "就这样吧",
    "就这样",
    "结束聊天",
    "可以了",
    "没事了",
    "谢谢再见",
    "别讲了",
    "不用回答",
    "再见了",
    "先这样",
    "挂了",
    "不需要了",
    "先不聊了",
    "闭嘴",
    "不说了",
    "结束收音",
    "停止收音",
    "先聊到这",
    "结束本次对话",
}
CANCEL = {
    "算了不用了",
    "算了吧",
    "先算了吧",
    "算了不用",
    "算了算了",
    "还是算了",
    "取消吧",
    "不用设了",
    "别设了",
    "还是不要了",
    "算了",
    "算啦",
    "先算了",
    "不用",
    "不用了",
    "别",
    "不",
    "否",
    "取消",
    "别了",
    "先别",
    "不要",
    "先不要",
    "别弄了",
    "不需要",
    "不好",
    "不是",
    "先不",
    "不对",
    "等等不要",
    "不必了",
    "不用啦",
}
CONFIRM = {
    "好",
    "好的",
    "是",
    "是的",
    "可以",
    "行",
    "对",
    "确认",
    "确定",
    "确认执行",
    "执行吧",
    "就这样定",
    "好啊",
    "好呀",
    "可以执行",
    "确认设置",
    "就这么办",
    "就这么定",
    "对的",
    "没错",
    "确定执行",
    "是的确认",
}
THANKS = {"谢谢", "谢谢你", "谢谢啊", "谢啦", "谢谢啦", "好谢谢", "多谢"}
FILLERS = {
    "or",
    "oh",
    "em",
    "en",
    "嗯",
    "啊",
    "噢",
    "哦",
    "唔",
    "嗯嗯",
    "嗯哼",
    "哦哦",
    "啊哈",
    "好",
    "好的",
    "哦好",
    "对",
    "是",
    "是的",
    "对对",
    "对对对",
    "行",
    "好吧",
    "我知道",
    "知道了",
    "好嘞",
    "明白",
    "明白了",
    "原来如此",
    "这样啊",
    "是这样",
    "好像是",
    "是啊",
    "可不是嘛",
}
FLOW = {
    "接着说",
    "继续说",
    "你继续",
    "嗯你继续",
    "你接着说",
    "没事继续",
    "你说吧",
    "接着讲",
    "接下去",
    "继续",
    "然后呢",
    "往下说",
    "往下念",
    "接着念",
    "继续念",
    "继续读",
    "接着读",
    "剩下的呢",
    "后面呢",
}
REPEAT = {
    "再说一次",
    "再说一遍",
    "你再说一次",
    "你再说一遍",
    "再讲一遍",
    "重复一遍",
    "把刚才的再说一遍",
    "没听清",
    "我没听清",
    "重新念一遍",
    "再读一遍",
}
WAIT_FOR_ME = {
    "等一下让我想想",
    "等一下我想想",
    "让我想一想",
    "我想一下啊",
    "稍等我一下",
    "等我想一下",
    "给我几秒",
    "给我一点时间",
    "等等嗯",
    "等一下嗯",
    "等一下",
    "等下",
    "稍等",
    "等会儿",
    "等会",
    "等等",
    "等一下啊",
    "等一等",
    "先等等",
    "停一下",
    "暂停一下",
    "先停一下",
    "停一下吧",
    "我想一下",
    "我想想",
    "让我想想",
    "我还没说完",
    "还没说完",
    "我话还没说完",
    "听我说完",
    "先听我说完",
    "先别回答",
    "先等一下",
    "让我说完",
    "等我一下",
    "等我想想",
    "等我一会儿",
    "让我想一下",
    "别打断我",
    "先听我说",
    "先别说话",
    "让我说完先",
    "我有点不知道怎么说",
}
CLEAR = {
    "这段别迹",
    "这段别计",
    "这段别寄",
    "这一段别记",
    "这段别记了",
    "清空对话",
    "清除所有话题",
    "清除记忆",
    "这段别记",
    "刚才的别记",
    "不要记住刚才的",
    "忘掉刚才说的",
    "忘了刚才的",
    "忘掉这段",
    "忘掉这段对话",
    "刚才说的都忘掉",
    "别记住这段对话",
    "这段不要记",
    "忘记刚才的事",
    "忘了刚才说的",
}
FRESH = {
    "新对话",
    "新话题",
    "重新开始",
    "我们换个话题",
    "咱们换个话题",
    "换个话题",
    "换个话题吧",
    "说点别的",
    "聊点别的吧",
    "我们聊点别的",
    "聊点别的",
    "我们说点别的",
    "开始新对话",
    "跳过这个话题",
    "换个话题聊聊",
}
# Delay a response to incomplete phrases, do not classify the query's subject.
HOLD_FLOOR = re.compile(
    r"^(?:那个|我想)?(?:麻烦你|你能不能|可不可以|请|请你|你能|能不能|你可以|你|麻烦|能)?(?:先)?(?:听我说完|听我讲完|别打断我|让我把话说完|等我讲完|等我说完|让我说完|我还没说完|我话还没说完|我还没讲完|我讲完你再说|我说完你再说)(?:好吗|吧|了|好不好|啊|可以吗|再说|再回答|再回答我|你再回答|你再说|再开口)?$"
)
# A short spoken request to keep the floor can precede or follow the
# content of the same breath. Only strip a direct turn-taking request at
# an edge, never an instruction in the middle of a narrated story.
PAUSE_WORDS = (
    r"(?:请|能不能|能不能请|麻烦)?(?:你)?(?:先)?"
    r"(?:听我(?:把话)?(?:说完|讲完|讲一讲|说说|讲讲)|让我(?:先)?(?:把话)?(?:说完|讲完)|"
    r"先?别打断我|等我(?:把话)?(?:说完|讲完)(?:了)?(?:你)?再(?:回答我|回答|说|讲|出声)|"
    r"(?:先)?(?:不要|不用|别)(?:急着)?(?:回答我|回答|出声|接话|插话))"
    r"(?:再回答我|再回答|再说|好不好|可以吗|好吗|啊|哈|吧)?"
)
PUNCT_EDGE = " \n\t，,。.!！?？;；：:、…"
_HEADER = re.compile(r"^(?P<control>" + PAUSE_WORDS + r")")
_TAIL = re.compile(r"^(.+?)[" + re.escape(PUNCT_EDGE) + r"]+(?:" + PAUSE_WORDS + r")$")
_REPORT = re.compile(
    r"(?:他|她|别人|人家|家人|同事|朋友|孩子|老师|领导|邻居|同学|同伴|助理|家长|他们|有人|"
    r"小孩|家里人|妈妈|爸爸|父母|我哥|我姐|我妈|我爸|对方|老板)(?:当时|总是|又|刚刚|刚才|也|就|曾经|跟我|对我|还|一直){0,3}"
    r"(?:问|说|叫|要求|喊|建议|提醒|告诉|让我|希望我)"
    r"|(?:跟|向|对|告诉|问)(?:同事|他|她|朋友|别人|老板|孩子|家里人|小孩|小爱)(?:说|讲|问|聊|提到)"
    r"|(?:我是|我在|我刚|我之前|我跟|我们在)(?:想|在想|说过|聊到|说的)"
)
_CANCEL_ACTION = re.compile(
    r"算了|作罢|打住|当我没说|当作没说|不弄了|不办了|先搁着|不用做了|不用弄了|撤回|不要执行|别执行|停手|"
    r"(?:先|还是|暂时)(?:别|不要|不用)(?:了|弄|做|操作)?(?:吧|哈|啊)?$"
)
_DELIBERATE = re.compile(
    r"会不会|该不该|要不要|有没有必要|应不应该|是不是该|你建议|你觉得|你认为|请教一下|"
    r"有必要.{0,14}吗|值不值|是否合适|合适吗|我该|我应该|我在考虑|我在犹豫|我考虑要|"
    r"我去(?:把|开|关)|我(?:准备|打算|想|会|可以)?自己(?:来|去|把|要|开|关|操作|弄)|我本来想|我正准备|我打算|我准备(?:去|把|开|关)"
)


def grants_no_effects(text):
    """An explicit revocation or discussion invalidates a proposed *write*.

    No matched phrase grants authority. The individual adapter must still
    validate the action, target and value against the current utterance.
    """
    compact = re.sub(r"[\s，。；：、,!.！?？]", "", text)
    return bool(_CANCEL_ACTION.search(compact) or _DELIBERATE.search(compact) or _REPORT.search(compact))


def held_content(raw):
    """Return None for ordinary speech, or the content that must be kept."""
    value = raw.strip(PUNCT_EDGE)
    if not value:
        return None
    if HOLD_FLOOR.fullmatch(value):
        return ""
    if re.search(r"[“”「」《》‘’\"]", value) and not _HEADER.match(value):
        return None
    remaining = value
    for _ in range(3):
        prefix = _HEADER.match(remaining)
        if prefix and not remaining[prefix.end() :].startswith(
            (
                "这句话",
                "的意思",
                "怎么",
                "是什么意思",
                "这个问题",
                "刚才的",
                "上一个",
                "昨天",
                "之前的",
                "那个问题",
            )
        ):
            remaining = remaining[prefix.end() :].strip(PUNCT_EDGE)
            continue
        tail = _TAIL.fullmatch(remaining)
        if tail and not _REPORT.search(tail[1]):
            remaining = tail[1].strip(PUNCT_EDGE)
            continue
        break
    return remaining if remaining != value else None


DONE_FLOOR = re.compile(
    r"^(?:好了|行了|好)?(?:我讲完了|我说完了|说完了|好了你说|我说好了|就这些了|你说吧|现在你说|你说说看|你可以说了|你可以回答了|好了你说吧|该你了|到你了|该你说了|可以回答了)$"
)
ASK_NOW = re.compile(
    r"你怎么看|你觉得呢|你怎么想|你有什么建议|你说我怎么办|你会怎么说|你说呢|你能理解吗|你能懂吗|该怎么办|你来回答|该你说了|我说完了|我讲完了"
)
TRAIL = re.compile(
    r"(?:我想搜(?:一?下)?|我想查(?:一?下)?|我打算去|我想去|(?:国庆|假期|过年|明年|元旦|五一)(?:节|放假)?(?:的时候|期间)?(?:去|想去|要去|准备去|打算去)|我想让你帮我|我想问的是|就是(?:说)?|呃+|嗯+|那个|怎么说呢|话说|其实(?:我)?|我想说(?:的是)?|我想问(?:一下)?|我本来想|我想想|我觉得|我有点|这件事让我|我刚想说|本来|反正|你先听我说|主要是|因为(?:我)?|所以(?:我)?|虽然|而且(?:我)?|但是(?:我)?|然后(?:呢我|我)?|还有一个|不过(?:我)?|结果(?:我)?|如果|比如(?:说)?|就是说那个|要不然|我跟你说|我跟你讲|我想跟你说)$"
)
SPACE = re.compile(
    r"吐槽|心情|委屈|听我说|有点累|有点难过|我还没说完|等一下|让我想|慢一点|先别给|不需要建议|心烦|难受|很沮丧|不开心|聊聊天|慢慢说|想说说|陪我聊"
)
QUESTION_END = re.compile(
    r"(?:吗|呢|没有|行不行|是不是|对不对|好吗|要不要|可以不|想不想|好不好|愿意不)[。？?！! ]*$|[？?]$"
)


def is_backchannel(key, playing, last):
    if playing and key in FLOW:
        return True
    # A short "yes" can answer a real question. It is never implicit consent
    # for an operation unless a local, explicit request has just finished.
    return key in FILLERS and (playing or not QUESTION_END.search(last or ""))


def split_spoken(text, limit=135):
    """One comfortable breath group at a time. Keep the remainder available."""
    text = text.replace("小爱同学", "唤醒词")
    text = re.sub(r"(?:^|\n)\s*(?:[-*•·]|\d+[.、])\s+", "\n", text)
    text = re.sub(r"[。！？；]?\s*\n+", "。", text.strip())
    text = re.sub(r"[\r\t]+", " ", text.strip())
    text = re.sub(r"[。]{2,}", "。", text)
    if not 80 <= limit <= 320:
        raise ValueError("朗读长度超出音箱限制。")
    if len(text) <= limit:
        return text, ""
    part = text[: limit - 5]
    last = max(part.rfind(x) for x in "。！？")
    if last >= 45:
        return text[: last + 1], text[last + 1 :].lstrip()
    k = max(part.rfind(x) for x in "，、；")
    if k >= 48:
        return part[:k] + "。", text[k + 1 :].lstrip()
    return text[: limit - 10] + "。", text[limit - 10 :].lstrip()


# One active proposal owns the next reply. Acknowledgments have no effect
# on another action or outside the confirmation window.
def confirmation_reply(key, skill):
    if (
        key in END
        or key in CANCEL
        or re.match(
            r"^(?:嗯|啊|好的?)?(?:不必|不要|不用|算了|先别|别开|别关|先不|取消|等一下|等等|我没说)", key
        )
    ):
        return "no"
    if key in CONFIRM or key in {
        "要",
        "要的",
        "嗯好",
        "嗯好的",
        "嗯对",
        "嗯是的",
        "好可以",
        "好吧确认",
        "是的确定",
        "可以的",
        "好呀确认",
        "好执行吧",
        "好确认",
        "好确认执行",
        "确认吧",
        "可以啊",
        "是啊",
    }:
        return "yes"
    if skill.action.endswith(("_on", "_off")):
        verb = "(?:开|打开|开启)" if skill.action.endswith("_on") else "(?:关|关掉|关闭)"
        device = re.escape(skill.label[2:])
        if re.fullmatch(
            r"(?:嗯|好啊|好|好的|对|是的|是|要|行|可以|确认|就)?(?:你|你帮我|帮我|请|给我|现在|赶紧)?(?:"
            + verb
            + "(?:"
            + device
            + r")?|把"
            + device
            + verb
            + r")(?:吧|啊|呀|一下|一下吧|就行)?",
            key,
        ):
            return "yes"
    if len(key) <= 5 or re.search("确认|执行|打开|关闭|电视|客厅灯|空调", key):
        return "unclear"
    return "change"
