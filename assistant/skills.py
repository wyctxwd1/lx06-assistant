"""Finite speaker skills. The model cannot pass raw commands, URLs or IPC calls."""

import json
import re
import subprocess
import time
from dataclasses import dataclass

import action_scope
import native
from native import audio

AUDIO = {"play_music", "pause", "resume", "previous", "next", "stop_music"}
MUSIC_STATE = {0: "空闲", 1: "播放", 2: "暂停", 3: "停止"}
STEP = {"previous": "prev", "next": "next", "resume": "play", "pause": "pause", "stop_music": "stop"}
OPTIONS = set(native.COMMANDS) | AUDIO | {"timer", "alarm", "quieter", "louder"}
PUNCT = r"[\s，。！？、,.!?：:~～《》“”‘’]+"
BLOCK = r"没(?:有)?(?:说|叫|让|要|打算|想|心情)|说让我|不(?:知道|确定)要不要|没叫|举个|别人让我|别替我|别人想|不是说|别帮|不应该|给我描述|解释下|我说过|你刚才说|不想|不要|不用|别给|先别|别放|别播|不需要|没打算|不打算|不准备|没心情|不喜欢|别动|别开|别关|不许|别再|不必|不可以|拒绝|禁止|不准|如何|为什么|怎么|例子|能做什么|是什么意思|歌词|转述|假如|如果|假设|比如|例如|写一|写个|造句|复述|翻译|举例|讨论|提示词|在想要不要|我说的|说了|他说|她说|别人说|刚才说|能不能播放音乐这个|介绍一下"
RISK = r"密码|验证码|密钥|登录|支付|付款|购买|付费|充值|下单|转账|开通|续费|发消息|打电话|拨打|门锁|开锁|开门|刷机|断电|关机|重启|恢复出厂|删除|清除|格式化|https?|://|[&|;\n\$\x00-\x1f]|[0-9]{7,}"
POSITIVE = {
    "play_music": r"想要听|想听|听音乐|放一下|放一些|放一点|来一些|来一点|帮我播|能放|能播|请播|想放|想播|想来点|播放|播一|播首|播点|播个|听一|听首|听点|听歌|听听|来首|来一首|来点|来个|放点|放个|放首|放一|放些|放歌|放音乐|帮我放|请放|给我放|就放|那就放|放第|放这首|放那首|放刚才|打开音乐|整点音乐|换成|切成|^放.{1,30}$",
    "pause": r"暂停|停一下|停一停|先停|音乐停|歌停",
    "stop_music": r"停(掉|下|止|一停)?(这首|这个|放|播|所有)?(音乐|歌|播放)|关掉音乐|关音乐|音乐停|别放歌了|别放音乐了|不听了|把音乐关",
    "resume": r"继续(播|放|歌|听|音乐)|恢复(播放|音乐)|接着(放|听|播)|再放一遍|重播",
    "next": r"下(一|1)?首|换(一|1)?首|切歌|换歌|下一曲|换个歌",
    "previous": r"上(一|1)?首|上一曲|前一首",
    "quieter": r"小点声|轻点声|声音小|小声(?:一)?点|小声一些|声音再小|音量小|调低|调小|降低音量|小一点声|音量降|声音轻|太响了帮我|轻一点声",
    "louder": r"大点声|声音大|大声(?:一)?点|声音再大|音量大|调高|调大|提高音量|大一点声|音量升",
}
DURATION = r"[零〇一二三四五六七八九十百两0-9]{1,3}(?:秒钟?|分钟?|小时)(?:[零〇一二三四五六七八九十百两0-9]{1,2}分(?:钟)?)?|半小时|一刻钟"
CLOCK = r"(?:今天|明天|后天|明早|明晚|今晚|今早)?(?:早上|清晨|上午|中午|下午|傍晚|晚上|凌晨)?(?:[零〇一二三四五六七八九十两0-9]{1,3}点(?:半|一刻|三刻|[零〇一二三四五六七八九十0-9]{1,3}分?)?|(?:[01]?\d|2[0-3])[:：][0-5]\d)"


@dataclass(frozen=True)
class Skill:
    action: str
    value: str = ""
    require_read: bool = False

    @property
    def confirm(self):
        return self.action in native.COMMANDS or self.action in ("timer", "alarm")

    @property
    def label(self):
        return {
            **native.COMMANDS,
            "play_music": "播放" + (self.value or "音乐"),
            "timer": "设一个" + self.value + "的倒计时",
            "alarm": "设一个" + self.value + "的闹钟",
            "pause": "暂停播放",
            "stop_music": "停止播放",
            "previous": "上一首",
            "next": "下一首",
            "resume": "继续播放",
            "quieter": "调低音量",
            "louder": "调高音量",
            "volume_target": "把音量调到百分之" + self.value,
        }[self.action]

    @property
    def question(self):
        return "要我" + self.label + "吗？"


@dataclass(frozen=True)
class Outcome:
    message: str
    playing: bool = False
    verified: bool = False
    accepted: bool = False


def compact(q):
    return re.sub(PUNCT, "", q).lower()


def named_appliance(q):
    """Match a single unambiguous direct request, never a mention or status question."""
    s = compact(q)
    if len(s) > 48 or re.search(RISK, q, re.I):
        return None
    target = r"(?:电视机?|空调|客厅的?灯)"
    verb = r"(?:打开|开启|关掉|关闭|关上|开|关)"
    prefix = r"(?:那|先|请|麻烦|可以|能不能|你|帮我|帮忙|给我|现在|我想|我要|请你|能){0,5}"
    suffix = r"(?:一下|吧|啊|呀|好吗|可以吗|好不好|谢谢){0,2}"
    m = re.fullmatch(prefix + "(" + verb + r")(?:一下|下)?(" + target + ")" + suffix, s)
    if m:
        cmd, device = m.groups()
    else:
        m = re.fullmatch(
            prefix + r"(把|将)?(" + target + r")(?:给我|给|帮我|先)?(" + verb + r")(了)?" + suffix, s
        )
        if not m:
            return None
        marker, device, cmd, done = m.groups()
        if done and not marker:
            return None
    a = "tv" if device.startswith("电视") else ("ac" if device == "空调" else "living_light")
    return Skill(a + ("_on" if "开" in cmd else "_off"))


def unsupported_home_request(q):
    """Do not silently substitute another room, function or device."""
    s = compact(q)
    if len(s) > 55 or re.search(
        BLOCK + "|" + RISK + "|写|吗|之前|不想|别|不需要|举例|刚才|为什么|没有|能做什么|查询|原理",
        s,
        re.I,
    ):
        return ""
    if not re.search(
        r"打开|开启|关闭|关掉|调(?:高|小|低|大|亮|暗|到|成)|设置为|设到|把.+[开关]|^(?:请|帮我|麻烦|给我){0,3}[开关]",
        s,
    ):
        return ""
    if "空调" in s and re.search("度|制冷|制热|温度|风速|模式|除湿", s):
        return "我现在只能开关空调，还不能调温度或模式。空调没动。"
    if "电视" in s and re.search("音量|声音|频道|静音|应用|软件|遥控|切换", s):
        return "我现在只能开关电视。这次没改电视，也没调音箱音量。"
    if "灯" in s and re.search(
        "卧室|厨房|书房|阳台|餐厅|床头|卫生间|浴室|房间|其他|所有|全部|亮度|调亮|调暗|色温|颜色", s
    ):
        return "这边只接了客厅灯的开关，刚才没动灯。"
    if re.search("窗帘|洗衣机|净水器|热水器|风扇|扫地机|加湿器|洗碗机|净化器|冰箱|插座", s):
        return "这台设备还没接到助手的控制工具里，刚才没有操作。"
    return ""


def decide(q, plan):
    """Validate an untrusted tool proposal against this utterance only."""
    if not isinstance(plan, dict) or set(plan) - {"action", "value"}:
        return None
    action = plan.get("action")
    value = plan.get("value", "")
    if not isinstance(action, str) or action not in OPTIONS or not isinstance(value, str):
        return None
    value = value.strip(" ，。！？《》")
    if len(value) > 42 or len(q) > 150 or re.search(RISK, q + value, re.I):
        return None
    s = compact(q)
    if not s or re.search(r"然后|顺便|接下来再|再把|同时|并且", s):
        return None
    if re.search(BLOCK, s) and not (
        action == "stop_music" and s in ("别放歌了", "别放音乐了", "不听了")
    ):
        return None
    if action in POSITIVE:
        if not re.search(POSITIVE[action], s):
            return None
        if (
            re.search(
                r"能做|功能|支持|教程|示范|推荐|歌单是什么|列表|历史|播放了什么|放过什么|播放的是|放的是什么|有没有|这句话|这几个字|之前|什么时候播放|为什么不行|含义|如何使用|我不|还不|别|不放|没说|不是要|是不是|我刚刚|刚刚|上次|想知道|不让|想不想|不听|不播",
                s,
            )
            and action != "stop_music"
        ):
            if not (action == "play_music" and re.search(r"就放|播放刚才推荐的|放你推荐的", s)):
                return None
        if action == "play_music":
            if re.search(
                r"(?:^|[他她你人谁师曾就还])说(?:了|的|要|想|让|请|放|播|听)|想听歌[的时]候|有人想|他说|她说|他说过|如果说|从来|觉得我想|听音乐[的时]候|听音乐会|关于音乐|教你|教我|有人叫|让我放首歌|放首歌[的这]句话|你[会能]放什么|[想让]你[说讲]|想知道|唱歌给我听",
                s,
            ):
                return None
            if re.search(
                r"听你说|听我说|听我讲|听听你|听你讲|听你聊|听你介绍|听听看法|听听意见|想听故事|听听建议|想听个故事|先听|想听你|想听个笑话|想听笑话|想听一听你",
                s,
            ):
                return None
            if value and not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 '·\-]{1,42}", value):
                return None
            if value and re.search(
                r"解锁|关灯|开电视|关电视|开空调|关空调|打给|呼叫|蓝牙|米家|重置|手机|拨号|清空|暂停|指令|下一首|上一首|音量|打开|关掉|关闭|定时|闹钟|并且|再来|天气|提醒|模式|小爱同学|帮我|然后|播放",
                value,
            ):
                return None
            if (
                value
                and compact(value) not in s
                and not re.search(
                    r"这首|那首|刚才|刚刚|这支|那支|第[一二三四五六七八九1-9](?:首|个|曲)|最后一首|就它|就这个|推荐的|就放这个",
                    s,
                )
            ):
                return None
            if not value and not re.search(
                r"音乐|听歌|首歌|听点歌|放歌|首曲|来点歌|播歌|听一首|随便放", s
            ):
                return None
        elif value:
            return None
        if action in {"quieter", "louder"} and re.search(
            r"\d|百分|空调|温度|亮度|灯光|电视|耳机|手机", s
        ):
            return None
    elif action in ("timer", "alarm"):
        pattern = DURATION if action == "timer" else CLOCK
        if not value or compact(value) not in s or not re.fullmatch(pattern, value):
            return None
        if re.search(
            "取消|删除|关掉|已经|每天|换成|修改|改成|不要|星期|周末|工作日|每周|周一|周二|周三|周四|周五|周六|周日|改到|周天",
            s,
        ):
            return None
        if action == "timer" and not re.search("倒计时|计时|计个时|定时", s):
            return None
        if action == "alarm" and not re.search("闹钟|叫醒|叫我起床|叫我起来|喊我起床", s):
            return None
        if not valid_time(action, value):
            return None
        value = full_time(value)
    else:
        if value:
            return None
        if named_appliance(q) != Skill(action):
            return None
    return Skill(action, value)


def full_time(value):
    for k, v in {"明早": "明天早上", "明晚": "明天晚上", "今晚": "今天晚上", "今早": "今天早上"}.items():
        if value.startswith(k):
            return v + value[len(k) :].lstrip("上")
    return value


def number(s):
    if not s:
        return 0
    s = s.translate(str.maketrans("零〇一二两三四五六七八九", "001223456789"))
    if s.isdigit():
        return int(s)
    m = re.fullmatch(r"(\d?)十(\d?)", s)
    if m:
        return int(m[1] or "1") * 10 + int(m[2] or "0")
    return -1


def valid_time(a, v):
    if a == "timer":
        if not re.fullmatch(DURATION, v):
            return False
        if v in ("半小时", "一刻钟"):
            return True
        m = re.fullmatch(r"(.+?)(秒钟?|分钟?|小时)(?:(.+?)分(?:钟)?)?", v)
        if not m or (m[3] and m[2] != "小时"):
            return False
        n, k = number(m[1]), number(m[3])
        return 1 <= n <= (23 if m[2] == "小时" else 999) and 0 <= k <= 59
    if a != "alarm" or not re.fullmatch(CLOCK, v):
        return False
    m = re.search(r"([零〇一二三四五六七八九十两0-9]+)(?:点|[:：])(.*)$", v)
    if not m:
        return False
    h = number(m[1])
    minute = m[2].rstrip("分")
    return 0 <= h <= 23 and (minute in ("半", "一刻", "三刻") or 0 <= number(minute) <= 59)


@dataclass(frozen=True)
class Missing:
    # Only one slot, tied to the very next reply. A filled slot is not approval.
    action: str
    prompt: str


def needs_detail(q, plan=None):
    s = compact(q)
    if (
        len(s) > 40
        or re.search(BLOCK + "|" + RISK, q, re.I)
        or re.search(
            "然后|同时|再把|顺便|每天|已经|别|取消|删除|重设|修改|卧室|厨房|卫生间|房间|餐厅|阳台|床头|书房|所有|不开|没开|没关|不关|没想|不让",
            s,
        )
    ):
        return None
    if re.fullmatch(
        r"(?:可以|麻烦|能不能|能|能帮忙|请|你|帮我|帮忙|给我|我想|请你|我想要|我需要){0,5}(?:定|设|设置|开|加|建|弄|来|新建)(?:一?个)?闹钟(?:吧|好吗|吗|可以吗)?",
        s,
    ):
        return Missing("alarm", "闹钟定在几点？")
    if re.fullmatch(
        r"(?:你|能|麻烦|给我|我想|能不能|请|帮我|帮忙){0,4}(?:设|设置|来|开始|定)?(?:一?个)?(?:倒计时|倒个计时|计时|计个时)(?:吧|好吗|吗)?",
        s,
    ):
        return Missing("timer", "要计时多久？")
    if re.fullmatch(
        r"(?:你|能|麻烦|给我|我想|能不能|请|帮我|帮忙){0,4}(?:(?:把)?灯(?:打开|关了|关掉|关闭)|(?:打开|关上|关掉|开|关|关闭)(?:一下)?灯)(?:吧|好吗|吗)?",
        s,
    ):
        return Missing("living_light_on" if "开" in s else "living_light_off", "你指的是哪个房间的灯？")
    return None


def fill_detail(missing, q):
    if not missing:
        return None
    s = re.sub(r"[\s，。！,!？?]", "", q)
    if re.search(RISK, s, re.I):
        return None
    if missing.action in ("timer", "alarm"):
        value = re.sub(
            "^(?:那就|改成|换成|我要|我想要|设为|设成|就定在|定在|改为|就|定个|设个|等|大概)", "", s
        )
        value = re.sub("(?:就好了|就好|吧|的|好了|就行|啊|呀)$", "", value)
        if valid_time(missing.action, value):
            return Skill(missing.action, full_time(value))
    if missing.action in ("living_light_on", "living_light_off") and s in (
        "客厅",
        "客厅的",
        "客厅那个",
        "客厅的灯",
        "客厅灯",
        "客厅的吧",
    ):
        return Skill(missing.action)
    return None


# Only the small subset of player state used for validation leaves the speaker.
SAFE = r"""
set -eu
test "$(micocfg_model)" = LX06
grep -q "ROM '1.94.41'" /usr/share/mico/version
test ! -f /tmp/mipns/mute
test "$(voip_helper -e query)" = idle
context=$(ubus -t 2 call mediaplayer player_get_context|jsonfilter -e '@.info')
test "$(printf '%s\n' "$context" | jsonfilter -e '@.is_alarm')" = 0
test "$(printf '%s\n' "$context" | jsonfilter -e '@.mdplay_status')" = 0
"""
STATE = (
    SAFE
    + r"""
printf '%s\n' "$context"|jsonfilter -e '@.status' -e '@.volume'
"""
)


def state():
    s, v = audio.remote(STATE).decode().strip().split()
    if int(s) not in MUSIC_STATE or not 0 <= int(v) <= 100:
        raise ValueError("未知的播放器状态")
    return int(s), int(v)


def rpc(method, data, dialog="", *, scope=None):
    # Method and JSON schema are fixed by this module. No model-controlled
    # values are expanded by the shell, and the speech text is never a URL.
    cmd = SAFE
    if scope is not None:
        if scope.dialog != dialog or not dialog:
            raise ValueError("invalid scope")
        cmd += action_scope.GUARD
    elif dialog:
        if not re.fullmatch("[A-Za-z0-9_-]{1,128}", dialog):
            raise ValueError("invalid request")
        cmd += r"""
IFS= read -r expected
latest=$(grep 'RecognizeResult' /tmp/mico_aivs_lab/instruction.log | tail -n 1 | jsonfilter -e '@.header.dialog_id' 2>/dev/null || :)
test -n "$expected" && test "$expected" = "$latest"
"""
    target = {
        "music": "mibrain ai_service",
        "control": "mediaplayer player_play_operation",
        "volume": "mediaplayer player_set_volume",
    }[method]
    cmd += "\nIFS= read -r payload\nres=$(ubus -t 5 call " + target + ' "$payload")\n'
    if scope is not None:
        cmd += action_scope.RECEIPT
    else:
        cmd += r"""printf '%s\n' "$res" | jsonfilter -e '@.code' 2>/dev/null || :
"""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    request = (dialog + "\n" if dialog else "") + raw + "\n"
    if scope is not None:
        return scope.accept(audio.remote(cmd, (scope.prefix() + raw + "\n").encode()).strip())
    code = audio.remote(cmd, request.encode()).strip()
    if code and code != b"0":
        raise RuntimeError("音箱未接受")
    return code == b"0"


def speak_receipt(message, dialog):
    """Only a short result on the same idle, unmuted speaker and wake."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", dialog):
        return
    job, data = audio.speech_job(message[:90], interruptible=True)
    before = (
        SAFE
        + r"""
IFS= read -r expected
same_turn() {
    latest=$(grep 'RecognizeResult' /tmp/mico_aivs_lab/instruction.log | tail -n 1 | jsonfilter -e '@.header.dialog_id' 2>/dev/null || :)
    test -n "$expected" && test "$latest" = "$expected" && test ! -f /tmp/mipns/mute
}
same_turn || exit 48
test "$(printf '%s\n' "$context"|jsonfilter -e '@.volume')" -le 60
"""
    )
    job = job.replace(audio.GUARDED_PLAYER, SAFE + "\nsame_turn || exit 48\n" + audio.GUARDED_PLAYER)
    audio.remote(before + job, (dialog + "\n").encode() + data)


def packet(skill, vol):
    if skill.require_read:
        raise ValueError("条件操作不能交给原厂红外。")
    a = skill.action
    if a in STEP:
        return "control", dict(action=STEP[a], media="common")
    if a == "volume_target":
        if not re.fullmatch(r"[0-9]{1,2}", skill.value):
            return None
        target = int(skill.value)
        if not 4 <= target <= 50 or target > vol + 10:
            return None
        return "volume", dict(volume=target, beep=0, tts_silence=True)
    if a in ("louder", "quieter"):
        target = max(4, vol - 3) if a == "quieter" else min(50, vol + 3)
        if a == "louder" and target <= vol or a == "quieter" and target >= vol:
            return None
        return "volume", dict(volume=target, beep=0, tts_silence=True)
    if a in native.COMMANDS or a in ("timer", "alarm", "play_music"):
        return "music", dict(nlp=1, nlp_text=skill.label, nlp_execute=1, tts=0, tts_play=0)
    raise ValueError("unknown action")


def perform(skill, *, confirmed=False, dialog="", cancel=None, read=state, send=rpc, pause=time.sleep):
    # No retries of mutations. Acknowledgement and resulting state are different.
    if not isinstance(skill, Skill) or skill.require_read or (skill.confirm and not confirmed):
        return Outcome("没有确认，我没动。")
    if cancel and cancel.is_set():
        return Outcome("已取消。")
    initiated = False
    try:
        old, vol = read()
        if skill.action == "play_music" and old == 1:
            return Outcome("音乐已经在播放，没重复点播。", True, True)
        if skill.action == "resume" and old == 1:
            return Outcome("已经在播放了。", True, True)
        if skill.action in ("pause", "stop_music") and old != 1:
            return Outcome("音乐已经停了。", False, True)
        if skill.action in ("play_music", "resume", "previous", "next") and vol > 60:
            return Outcome("现在音量偏高，我先不放，免得突然太响。")
        spec = packet(skill, vol)
        if spec is None:
            return Outcome("已到本次音量调节的边界。")
        if skill.action == "volume_target" and spec[1]["volume"] == vol:
            return Outcome("音量已经是百分之%d了。" % vol, verified=True)
        if cancel and cancel.is_set():
            return Outcome("已取消。")
        initiated = True
        accepted = send(*spec, dialog)
        if skill.confirm:
            return Outcome(
                (
                    (
                        "已经发出" + skill.label + "的指令，没收到设备状态。"
                        if skill.action in native.COMMANDS
                        else skill.label + "的请求已经提交，还没有实际生效的回报。"
                    )
                    if accepted
                    else "没收到音箱的确认，我没有重复执行。"
                ),
                accepted=accepted,
            )
        if skill.action in ("louder", "quieter", "volume_target"):
            _, now = read()
            return Outcome(
                "音量调到百分之%d了。" % now if now == spec[1]["volume"] else "没能确认音量变化。",
                verified=now == spec[1]["volume"],
            )
        expected = {2, 3, 0} if skill.action in ("pause", "stop_music") else {1}
        n = 0
        for i in range(8):
            if cancel and cancel.is_set():
                return Outcome("已停止检查。")
            pause(0.24 if i < 4 else 0.48)
            after, _ = read()
            n = n + 1 if after in expected else 0
            if n >= 2:
                if after == 1:
                    if skill.action in ("next", "previous"):
                        return Outcome("播放器正在播放，还不能确认曲目是否切换。", True)
                    return Outcome("音箱正在播放。", True, True)
                return Outcome(
                    "音乐已暂停。" if skill.action == "pause" else "音乐已停止。", False, True
                )
        return Outcome("还没检测到播放状态变化，我没重复操作。")
    except action_scope.ScopeExpired:
        return Outcome("这轮设备连接已经失效，指令没发出去。")
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError):
        return Outcome(
            "暂时没法核实结果，没重复操作。" if initiated else "现在无法使用音箱，请检查连接或是否静音。"
        )
