"""Shared mail-import/0.2 type definitions for the API and extraction model."""
VERSION = "mail-import/0.2"
CONSENT = "mail-2026-12b"
IGNORED_TYPE_PREFIX = "category_ignored:"
# id -> (label, description, default, kind); a null kind is permanently blocked.
TYPES = {
    "course_work": ("课程作业、考试、选课", "作业、测验、考试、选课、退课", True, "task"),
    "course_change": ("课程和考试的变动", "改期、换教室、取消、截止时间调整", True, "notice"),
    "admin": ("学校行政事务", "缴费、注册、证件、宿舍、奖助学金申请等", True, "task"),
    "personal": ("有人单独联系你", "点名给你的合作、约见、面试、请你回复或加联系方式", True, "task"),
    "result": ("与你有关的结果", "成绩、审核结果、录取、名额确认", True, "notice"),
    "talk": ("讲座、论坛、学术报告", "群发的讲座与报告", True, "notice"),
    "activity": ("活动报名、比赛、志愿公益", "群发的可选活动", True, "notice"),
    "survey": ("问卷调查", "群发的问卷", False, "task"),
    "recruit": ("社团招新、实习招聘宣讲", "招募或招聘机会", False, "notice"),
    "digest": ("订阅、周报、摘要", "资讯汇总、订阅推送", False, "notice"),
    "receipt": ("系统自动回执", "提交成功、报名成功、订单确认、材料已发送", False, "notice"),
    "code_platform": ("代码平台、开发工具通知", "代码托管平台的自动通知", False, "notice"),
    "blocked": ("广告推广、验证码、登录与安全提醒", "始终过滤", False, None),
    "other": ("其他", "以上都不是", True, "task"),
}
DEFAULTS = {key: row[2] for key, row in TYPES.items() if key not in ("blocked", "other")}


def is_import(record):
    return record.get("platform") == "email" and str(record.get("input_id", "")).startswith("mail:")


def category(value):
    return value if isinstance(value, str) and value in TYPES else "other"
