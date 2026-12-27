"""Legacy confirmation flow for local callers. Never used by the live Agent."""

import time

import skills
from conversation_policy import CANCEL, confirmation_reply
from duplex_audio import looks_like_echo
from voice_turn import Turn


def propose(session, link, skill):
    session.turn = Turn("", session.home, session.book)
    session.turn.skill = skill
    session.turn.local(skill.question, "待确认")
    return session.say(link)


def clarify_confirmation(session, link, skill):
    if session.reminded:
        return session.local(link, "这次没有确认，我没执行。")
    session.reminded = True
    session.turn = Turn("", session.home, session.book)
    session.turn.skill = skill
    session.turn.local("刚才没听清。" + skill.question + "请说确认或取消。", "待确认")
    return session.say(link)


def resolve(session, link, q, key, overlap):
    if session.confirmation and session.mode == "waiting":
        if time.monotonic() > session.confirmation[1]:
            session.confirmation = None
            return session.local(link, "确认已过期，没执行。")
        # A different explicit appliance request supersedes the old one,
        # but always requires its own full prompt and fresh confirmation.
        prior, _ = session.confirmation
        requested = skills.named_appliance(key.removeprefix("改成").removeprefix("换成"))
        if requested and (requested != prior or key.startswith(("改成", "换成"))):
            session.confirmation = None
            session.reminded = False
            return propose(session, link, requested)
    if session.missing:
        detail, expiry = session.missing
        session.missing = None
        if key in CANCEL:
            return session.local(link, "好，取消了。")
        proposed = skills.fill_detail(detail, q)
        if proposed and time.monotonic() <= expiry:
            return propose(session, link, proposed)
    asking = session.turn and session.turn.skill and session.turn.skill.confirm
    if asking and not session.confirmation and session.mode in ("playing", "loading", "waiting"):
        # An early reply cannot authorize execution. No previous topic
        # should ever interpret it, even if "done" raced with the ASR.
        proposed = session.turn.skill
        if overlap and looks_like_echo(q, session.last_response) and key not in CANCEL:
            return session.resume(link)
        reply = confirmation_reply(key, proposed)
        if reply != "change":
            session.interrupt(link)
            if reply == "no":
                return session.local(link, "好，取消了。")
            return clarify_confirmation(session, link, proposed)
    if session.confirmation and session.mode == "waiting":
        skill, expiry = session.confirmation
        session.confirmation = None
        reply = confirmation_reply(key, skill)
        if reply == "no":
            return session.local(link, "好，取消了。")
        if time.monotonic() > expiry:
            return session.local(link, "已经过了确认时间，我没执行。")
        if reply == "yes" or skills.named_appliance(key) == skill:
            if overlap:
                return clarify_confirmation(session, link, skill)
            session.action = (skill, True)
            return False
        if skill.action in ("timer", "alarm"):
            revised = skills.fill_detail(skills.Missing(skill.action, ""), q)
            if revised:
                return propose(session, link, revised)
        if reply == "unclear":
            return clarify_confirmation(session, link, skill)
    return None
