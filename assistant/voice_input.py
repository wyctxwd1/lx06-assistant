"""Filter local speech-control phrases and sensitive text before cloud planning."""

import re

END = {
    "",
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
    "谢谢",
    "谢谢你",
    "好了",
    "再见",
    "晚安",
    "没了",
}


def normalize(text):
    q = re.sub(r"[\s，。？！、,.!?：:]+", "", text)
    if (
        q in END
        or "小爱同学" in q
        or (
            len(q) < 2
            and q
            not in {
                "好",
                "是",
                "嗯",
                "行",
                "要",
                "不",
                "想",
                "没",
                "有",
                "对",
                "会",
                "难",
                "错",
                "冷",
                "累",
                "烦",
                "怕",
                "疼",
            }
        )
    ):
        return ""
    if re.search(
        r"验证码|密钥|秘钥|密码|口令|转账|支付|身份证|银行卡|手机号|电话号码|通讯录|住址|token|cookie|sk-|[0-9]{7,}",
        q,
        re.I,
    ):
        return ""
    return text.strip()
