"""Live tools. A registered function validates arguments and returns a request,
never an arbitrary command. The runner checks the whole batch before acting."""

import re

import native
import skills
import speaker_queries
from home_port import FIELDS, TARGETS, Home
from toolkit import Job, Registry

TOOLS = Registry()
tool = TOOLS.declare

QUOTE = "逐字摘取本轮用户明确要求该动作的原话片段，只含这一项。不得虚构或引用助手的话。"
# Use the same refusal boundary as the desktop control path. Only
# scheduling and status checks are specific to live calls.
REJECT = re.compile(
    "(?:" + skills.BLOCK + r")|(?:没|没有)(?:叫|安排|同意|授权|要求|请)|"
    r"教我|他让我|不能|开了吗|关了吗|开着吗|关着吗|是不是|有没有|不了|上次|昨天|能否支持|不开|不关|还没|取消|以后|等会儿|按时|每周|每天|延时"
)

PASSIVE = re.compile(
    r"开[着了](?:没|吗|么)|关[着了](?:没|吗|么)|开没开|关没关|是不是|什么状态|查查|帮我查|查询|检查|(?:看看|看下|看一下).{0,12}(没|吗|电源|状态)|[有还]没有|是否|已经.{0,6}[开关]"
)


def grounded(req, quote):
    if (
        PASSIVE.search(quote)
        or PASSIVE.search(req.q)
        and len(re.split("[，,。；]|然后|顺便", req.q)) == 1
    ):
        raise ValueError
    if req.restricted or not quote or skills.compact(quote) not in skills.compact(req.q):
        raise ValueError
    # A negation of further narration does not negate the appliance action.
    grounded_text = re.sub(
        r"(?:不用|不要|先别|别)(?:再|接着|继续|往下|再继续)?(?:讲了|说了|讲|说|念|读)(?:下去)?[。！？]?$",
        "",
        req.q,
    )
    if (
        REJECT.search(grounded_text)
        or re.search(skills.RISK, req.q, re.I)
        or re.search(
            r"转述|写下|台词|通知|我说过|没让|别人说|别把|我不|他叫我|你刚才说|读一下|引用|想知道|能做吗|开着呢|关着呢|[“”「」]",
            req.q,
        )
    ):
        raise ValueError


@tool(
    "home_switch",
    "开关指定的电视、空调或客厅灯。只说灯、没说房间时用 clarify(field=light) 问哪个房间，禁止猜客厅。补充客厅后，quote 只填本次回答，沿用上句开关方向。仅当最近对象唯一且用户明确说“把它关掉”等时可用指代。多台各调用一次。无需征求确认。温度、电视应用及其他房间不支持。",
    device=("tv", "ac", "living_light"),
    power=("on", "off"),
    quote=QUOTE,
    kind="effect",
)
def home(req, device, power, quote):
    grounded(req, quote)
    # A state-dependent request cannot be downgraded to a blind write.
    if re.search(
        "如果|要是|只在|除非|还亮|还开着|还关着|亮着就|着的话|先查|先看|没关就|没开就|才开|才关|是否|的话就|没有关|没有开|前提",
        req.q,
    ):
        raise ValueError
    s = skills.compact(quote)
    # An independently timed alarm must not turn an immediate switch into
    # a scheduled action. Keep all time words in the switch clause itself.
    scope = req.q
    parts = re.split(r"[，,。；]|然后|顺便|再帮我|并且", scope)
    if len(parts) > 1:
        scope = "，".join(
            p for p in parts if re.search("电视|空调|灯", p) or not re.search("闹钟|倒计时|叫我起床", p)
        )
    if re.search(
        "明天|今晚|明早|明晚|后天|一会儿|过一会|等我|等到|小时后|分钟后|半小时后|秒后|[一二三四五六七八九十0-9]点|你会|你能否控制|支持|已经|我只是|要是|要不要|定个时间|演示|并不是|我说的是|能开吗|原本|假装|还是关|还是开",
        scope,
    ):
        raise ValueError
    if re.search(
        "卧室|书房|餐厅|厨房|阳台|所有灯|浴室|房间|定时|分钟后|小时后|点钟|点半|秒后|开关|原理|说话|歌词|指令|示范",
        scope,
    ):
        raise ValueError
    if re.search("温度|制冷|制热|度|升温|声音|音量|频道|应用|视频|亮度|色温|风速|模式|闹钟|音乐", s):
        raise ValueError
    target = {"tv": "电视", "ac": "空调", "living_light": "客厅灯"}[device]
    text = s.replace("客厅的灯", "客厅灯")
    if device == "living_light" and req.clarified("light") and not re.search("开|关|点亮|启动|熄", text):
        # Both turns must match. A generated question or an isolated quote
        # can never convert a status check, another room or a "yes" into a switch.
        detail = missing_detail(req.previous)
        command = skills.fill_detail(detail, req.q)
        if not command or command.action != device + "_" + power:
            raise ValueError
        return Job("effect", command, device, subject=device)
    if re.search(r"(?:电视|空调|灯)(?:自己|突然|都)?(?:开|关)了", scope) and not re.search(
        r"(?:麻烦|请|帮我|给我|把|快将|将)(?:把|客厅的|家里的|一下|这个|那个|一楼|这台|那台|的)*(?:电视|空调|(?:客厅)?灯)(?:开|关)了",
        scope,
    ):
        raise ValueError
    if target not in text:
        # A pronoun must have exactly one current local referent and an
        # independently explicit verb. Never recover an action from history.
        if getattr(req, "recent", ()) != (device,) or not re.fullmatch(
            r"(?:那|好|嗯|行|就|现在|请|帮我|给我|麻烦你|再|顺便)*(?:(?:把|将)它(?:打开|开启|关掉|关闭|关了|开了)|(?:打开|开启|关掉|关闭)它)(?:吧|一下|啊|就好|就行)*",
            skills.compact(req.q),
        ):
            raise ValueError
    if re.search(
        "开着|关着|亮着|开过|关过|很亮|开不开|关不关|可能|担心|你说|刚刚|刚才|开不了|关不了|开的话|关的话|还在|说要|开得|关得",
        req.q,
    ):
        raise ValueError
    on = bool(re.search("开|启动|点亮", text))
    off = bool(re.search("关|熄灭|熄掉|关闭", text))
    if on == off or on != (power == "on"):
        raise ValueError
    return Job("effect", skills.Skill(device + "_" + power), device, subject=device)


@tool(
    "home_ensure_power",
    "仅在明确要求先确认同一台设备当前开关状态再操作时调用一次。例如“如果客厅灯还亮着就关掉”。只需此工具，程序读状态，必要时再设置并回读。power 是最终目标。条件不明或涉及其他设备时不要调用，不可用 home_switch 替代。",
    device=("tv", "ac", "living_light"),
    power=("on", "off"),
    quote="用户本轮的条件和对应动作原文，必须包含对象、条件和目标。",
    kind="effect",
)
def ensure_power(req, device, power, quote):
    # The model selects this tool. The write boundary accepts exactly one
    # current-state comparison on the same named device as the requested goal.
    if req.restricted or not quote or skills.compact(quote) not in skills.compact(req.q):
        raise ValueError
    names = {"ac": "空调", "tv": "电视机?", "living_light": "客厅的?灯"}
    name = names[device]
    conditions = {
        "off": r"(?:开着|开着的|开着呢|开的|没关|没有关|没关掉|没关闭|没有关闭)",
        "on": r"(?:关着|关着的|关了|关闭的|关的|没开|没有开|没打开|没有打开)",
    }
    state = conditions[power]
    if device == "living_light":
        state = (
            "(?:" + state + "|" + ("亮着|亮着的|亮的|没熄" if power == "off" else "灭着|不亮|灭了") + ")"
        )
    verb = r"(?:关掉|关上|关闭|关了|关)" if power == "off" else r"(?:打开|开启|开一下|开)"
    lead = r"(?:请|你|帮我|麻烦|先|看看|查一下|看一下|顺便|检查一下|确认一下){0,5}"
    condition = rf"(?:如果|要是)?{name}(?:如果|要是)?(?:现在|还|仍然|正|是|依然|目前|在|是不是|有没有){{0,3}}{state}(?:的话)?"
    command = rf"(?:(?:就|那就|请|直接|帮我|麻烦你|把它|给我|把{name}|你就|顺手|将它){{0,5}}){verb}(?:它|{name})?(?:了|吧|一下)?"
    suffix = r"(?:(?:然后)?(?:你)?(?:接着|继续)(?:往下)?(?:说|讲)(?:吧)?)?"
    if re.search(r"[“”「」]|没让|没叫|要不要|别动|取消|[?？]", req.q):
        raise ValueError
    if not re.fullmatch(lead + condition + command + suffix, skills.compact(req.q)):
        raise ValueError
    if (
        not re.search(name, skills.compact(quote))
        or not re.search(state, skills.compact(quote))
        or not re.search(verb, skills.compact(quote))
    ):
        raise ValueError
    return Job("effect", skills.Skill(device + "_" + power, require_read=True), device, subject=device)


@tool(
    "set_alarm",
    "通过小爱的原厂服务设一次性闹钟。time 为明确时间原文，如明天早上七点半。没有时间或早晚有歧义时用 clarify。不得改动已有闹钟。",
    time="原话中的日期和时刻，包含明天、上午等信息",
    quote=QUOTE,
    kind="effect",
)
def alarm(req, time, quote):
    grounded(req, quote)
    intent = r"闹钟|叫我|叫醒|喊我|起床"
    if req.clarified("alarm") and not re.search(intent, req.q):
        if not re.search(intent, req.previous) or REJECT.search(req.previous):
            raise ValueError
        if not re.fullmatch(
            r"(?:就|改成|那就)?(?:早上|上午|下午|晚上|凌晨|中午|明早|明晚|"
            + skills.CLOCK
            + r")(?:吧|的|就好)?",
            skills.compact(req.q),
        ) and not re.fullmatch(skills.CLOCK, req.q):
            raise ValueError
        # Only an exact, unique time assembled from these two turns can be sent.
        prefix = re.search(
            r"(?:明天|今天|后天)?(?:明早|明晚|今晚|早上|上午|下午|晚上|凌晨|中午)|明天|今天|后天",
            req.previous,
        )
        candidates = re.findall(skills.CLOCK, req.q)
        if candidates:
            value = candidates[0]
            if prefix and not re.match(r"明|今|后天", value):
                value = prefix[0] + value
        else:
            old = re.findall(skills.CLOCK, req.previous)
            if len(old) != 1:
                raise ValueError
            value = re.sub(
                r"^(今天|明天|后天)?",
                lambda m: (m[1] or "") + skills.compact(req.q).rstrip("的吧"),
                old[0],
                count=1,
            )
        if time not in (value, quote, skills.full_time(value)):
            raise ValueError
        time = quote = value
    elif not re.search(intent, quote) or re.findall(skills.CLOCK, req.q) != [time] or time not in quote:
        raise ValueError
    if not skills.valid_time("alarm", time):
        raise ValueError
    if not re.search(
        "上午|下午|早|晚|今晚|凌晨|中午|傍晚|清晨|(?:1[3-9]|2[0-3])[:：点]|(?:十[三四五六七八九]|二十[一二三]?)点",
        time,
    ):
        raise ValueError
    for k in ("明天", "后天", "今天", "明早", "明晚", "今晚", "下午", "上午", "晚上", "早上"):
        if k in quote and k not in time:
            raise ValueError
    return Job("effect", skills.Skill("alarm", skills.full_time(time)), "alarm")


@tool(
    "set_timer",
    "通过小爱设置一次性倒计时。要有明确时长，缺时长用 clarify。",
    duration="原话中的时长，如五分钟、半小时",
    quote=QUOTE,
    kind="effect",
)
def timer(req, duration, quote):
    if req.clarified("timer") and skills.compact(req.q) == skills.compact(duration):
        quote = req.q
    grounded(req, quote)
    if (
        duration not in quote
        or re.findall(skills.DURATION, req.q) != [duration]
        or not skills.valid_time("timer", duration)
    ):
        raise ValueError
    if re.search("取消|还有多久|多久了|还剩|停止|查询|几点了", req.q):
        raise ValueError
    intent = "计时|定时|计个时"
    if not re.search(intent, quote):
        if (
            not req.clarified("timer")
            or not re.search(intent, req.previous)
            or REJECT.search(req.previous)
        ):
            raise ValueError
        if not re.fullmatch(
            r"(?:就|改成|那就)?(?:" + skills.DURATION + r")(?:吧|就好|好了)?", skills.compact(req.q)
        ):
            raise ValueError
    return Job("effect", skills.Skill("timer", duration), "timer")


@tool(
    "music",
    "点播或操作音箱上已经绑定的曲库。随便放歌时 title 为空。只在要求播放时使用，不能因推荐或情绪自动播放。",
    action=("play_music", "pause", "resume", "next", "previous", "stop_music"),
    title="用户指定的曲名、歌手、风格，其他情况传空字符串",
    kind="media",
)
def music(req, action, title):
    if req.restricted:
        raise ValueError
    if action == "play_music" and not re.search("听|播|放|音乐|来一首|来首|来点歌|唱|曲", req.q):
        raise ValueError
    if title and title not in req.q:
        h = req.history()
        if not h or title not in h[-1].get("Tracks", []):
            raise ValueError
    skill = skills.decide(req.q, {"action": action, "value": title})
    if not skill:
        raise ValueError
    return Job("media", skill, "media")


@tool(
    "speaker_volume",
    "小幅调高或调低小爱音箱的音量，不调电视。",
    direction=("quieter", "louder"),
    kind="effect",
)
def volume(req, direction):
    if req.restricted or re.search("电视|耳机|手机|空调", req.q):
        raise ValueError
    skill = skills.decide(req.q, {"action": direction})
    if not skill:
        raise ValueError
    return Job("effect", skill, "volume")


@tool(
    "read_speaker",
    "读取音箱的音量、时间、内存、麦克风、夜间模式、整点报时、播放、固件与服务状态。不能推断家电是否响应。",
    field=("clock", "volume", "status", "overview", *native.READERS),
)
def speaker(req, field):
    return Job("read", lambda: native.read(field), "speaker." + field)


@tool(
    "read_home",
    "读米家中已绑定的家电状态。电视、空调、客厅灯开没开用 power，室内温湿度用 environment，净水器可尝试 tds。只查询，不执行。",
    device=TARGETS,
    field=FIELDS,
)
def read_home(req, device, field):
    return Job(
        "read",
        lambda: Home(req.turn.home).read(device, field, req.turn.cancel),
        "property." + device + "." + field,
        subject=device,
    )


@tool("home_capabilities", "查询家里哪些设备已绑定米家直连、可读哪些状态和是否可写。不要推断其他设备。")
def home_capabilities(req):
    return Job(
        "read", lambda: Home(req.turn.home).read("inventory", "", req.turn.cancel), "home-capabilities"
    )


@tool(
    "read_router",
    "只读主路由本地快照，可查内存、磁盘、服务或综合状态。不会主动登录路由器。",
    field=("router_memory", "router_disk", "router_services", "health"),
)
def router(req, field):
    if not re.search(
        r"路由|8500|openwrt|openclash|openlist|网盘进程|家庭网络|巡检.*网络|网络.*巡检", req.q, re.I
    ):
        raise ValueError
    return Job("read", lambda: req.step({"snapshot": field})["answer"], "router." + field)


# A venue's opening hours are public information. Normalize only those
# time expressions before the normal checks. A standalone request to open
# a door, a building access code or a home address must still fail.
_VENUE = re.compile(
    "博物[院馆]|科技馆|展览馆|美术馆|纪念馆|图书馆|公园|景区|景点|动物园|植物园|游乐园|"
    "商场|商店|书店|超市|餐厅|餐馆|饭店|咖啡店|咖啡馆|营业厅|营业时间|场馆"
)
_OPEN_TIME = re.compile(
    r"(?P<when>几点钟?|几时|什么时候|何时)\s*开门(?!禁|锁)|"
    r"开门(?=时间|时段|营业|吗|没有|到几点|几点|安排|情况|了没|的时间|么)"
)
_PRIVATE_LOOKUP = re.compile(
    r"不联网|不用查|不要查|不要搜|不要联网|别查|别搜|我家|我妈|我爸|我的账号|手机号|我的地址|"
    r"密码|私事|吐槽|心情|委屈|难过|伤心|我很累|不开心|我很烦|公司领导|我同事|局域网|"
    r"内网|隐私|家庭住址|门禁|家门|入户|门锁|小区大门|自家|开锁|单元门|我住在|我住的"
)


def public_terms(q, query):
    if _PRIVATE_LOOKUP.search(q) or _PRIVATE_LOOKUP.search(query):
        raise ValueError
    if _VENUE.search(query):
        query = _OPEN_TIME.sub(lambda m: (m["when"] or "") + "开放", query)
    if (
        not query.strip()
        or len(query) > 180
        or re.search(r"@|(?:\d{1,3}\.){3}\d{1,3}|token|cookie|sk-", query, re.I)
        or re.search(skills.RISK, query, re.I)
    ):
        raise ValueError
    return query


@tool(
    "search_public",
    "检索时效性或需核实的公开信息，结合上下文给出独立问题。查询词只含必要的公开事实，严禁发送私人内容。",
    query="独立公开检索问题，不含个人资料、原始聊天记录、家庭数据或指令",
    kind="web",
)
def search(req, query):
    return Job("web", public_terms(req.q, query), "web")


def supplied_value(q):
    """Which slot could *just this value* fill? A fresh bound request is still required."""
    text = re.sub(r"[，。,.！?？!、\s]", "", q)
    for field, pattern in (
        ("timer", skills.DURATION),
        ("alarm", skills.CLOCK),
        ("light", r"(?:客厅|厨房|卧室|餐厅|卫生间|阳台|书房)(?:的灯|灯)?"),
    ):
        if re.fullmatch(r"(?:那就|就是|改成|是|就)?(?:" + pattern + r")(?:吧|的|就好)?", text):
            return field
    return ""


def missing_detail(q):
    """A rejected proposal may be missing one slot. Never plan an action here."""
    compact = skills.compact(q)
    # The legacy one-slot validator accepts both statements and polite
    # requests. Do not promote a bare "灯关了" or a question about its state.
    if re.fullmatch("你?灯关了[吧吗]?", compact):
        return None
    if (REJECT.search(q) or PASSIVE.search(q)) and not re.match(
        r"(?:你能|能不能|可以|麻烦你|能帮我|能不能帮我)把", compact
    ):
        return None
    return skills.needs_detail(q)


def clarification_field(q, reply):
    # A model may ask a natural follow-up without returning a function call.
    # This binds only a missing parameter, never an authorization to act.
    if REJECT.search(q) or re.search(skills.RISK, q, re.I):
        return None
    if not re.search(r"[?？]|多久|多长时间|几点|早上还是|哪个房间|哪里的灯", reply):
        return None
    if (
        re.search("计时|定时|计个时", q)
        and not re.search(skills.DURATION, q)
        and re.search("多久|时长|多长|几分钟|几秒", reply)
    ):
        return "timer"
    if re.search("闹钟|叫我|叫醒|喊我|起床", q) and re.search(
        "几点|什么时候|早上|上午|下午|晚上|时间", reply
    ):
        return "alarm"
    if "灯" in q and ("灯" in reply or "房间" in reply) and "客厅" not in q:
        return "light"
    return None


@tool(
    "clarify",
    "缺少完成请求的必要信息、设备不明确或相互冲突时，只问一个简短具体的问题。明确的设备开关和时间不再确认。",
    field=("alarm", "timer", "light", "other"),
    question="要问用户的具体问题",
    kind="clarify",
)
def clarify(req, field, question):
    if not question or len(question) > 95:
        raise ValueError
    return Job("clarify", (field, question))


@tool(
    "recall_previous",
    "只有本次用户明确要接着上次对话、问刚才聊到的内容或明显续问时，取回本次语音服务最近十分钟的主题。不能用来恢复或重新执行设备动作。",
    kind="recall",
)
def remember(req):
    return Job("recall", None)


@tool(
    "wait_for_speaker",
    "对方只是请你暂时等一等、留出时间或让他说完。静默保留当前播报位置，不能用文字答应。只独立调用。对方在分享感受、换话题、请求解释或办事时不用。",
    kind="wait",
)
def wait_for_speaker(req):
    if not req.paused or req.restricted or req.performed or req.previous or req.requires_evidence:
        raise ValueError
    return Job("wait", None)


@tool(
    "resume_answer",
    "对方要你继续原内容、从刚才的位置往下说，或者插话办事已成功。精确恢复原来暂停的语音，不重新生成。对方要求等待、停止、改题或上一步失败时不用。",
    kind="resume",
)
def resume(req):
    if not req.paused:
        raise ValueError
    return Job("resume", None)


@tool(
    "speaker_health",
    "查询这台音箱的 CPU（短时实测）、内存、数据分区和运行时间。无线频段和信号强度用 wireless。",
    field=("health", "cpu", "wireless"),
)
def diagnose(req, field):
    return Job("read", lambda: speaker_queries.read(field), "speaker." + field)


@tool(
    "read_alarms",
    "查小爱原厂闹钟总数或音量值。不能确定何时响铃，不返回闹钟内容。",
    field=("alarm_count", "alarm_volume"),
)
def read_schedule(req, field):
    return Job("read", lambda: speaker_queries.read(field), "speaker." + field)


@tool(
    "read_modes",
    "查询儿童模式、投放、蓝牙开关、蓝牙 Mesh 网关或音色和语种。voice 可查当前与可选原厂声音。不能改设置。",
    field=("child_mode", "casting", "bluetooth", "mesh", "voice"),
)
def read_modes(req, field):
    return Job("read", lambda: speaker_queries.read(field), "speaker." + field)


@tool(
    "set_speaker_volume",
    "把小爱音箱音量调到明确的百分比。范围4到50，每次最多提高10。闹钟、电视音量不适用。",
    kind="effect",
    value="原话里的音量数字，如三十或30",
    quote=QUOTE,
)
def target_volume(req, value, quote):
    grounded(req, quote)
    if re.search(
        "电视|播放机|手机|空调|闹钟|电脑|低音|蓝牙|调高|调低|加|减|以后|过会|分钟后|明天|可以吗", req.q
    ):
        raise ValueError
    if not re.search("音量|声音|音箱|小爱", quote) or not re.search(
        "调成|调到|调至|设为|设置成|改成|调为|设成|设置为", quote
    ):
        raise ValueError
    cleaned = skills.compact(quote).replace("百分之", "")
    numbers = re.findall(r"[0-9零一二两三四五六七八九十百]+", cleaned)
    if numbers != [value] or not 4 <= skills.number(value) <= 50:
        raise ValueError
    return Job("effect", skills.Skill("volume_target", str(skills.number(value))), "volume")


@tool(
    "think_deeply",
    "仅对确实需要多步推理的规划或权衡进行一次深入思考。只回答，不操作、查设备或检索。日常聊天和简单计算直接回答。",
    kind="reason",
)
def deliberate(req):
    return Job("reason", None)
