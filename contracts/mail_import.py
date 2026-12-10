"""Shared mail-import/0.1 category definitions for the API and extraction model."""
VERSION = "mail-import/0.1"
CONSENT = "mail-2026-12"
CATEGORIES = {
    "course_admin": ("课程与教务", "作业、考试、选课、成绩等", "recognize"),
    "activity": ("活动、讲座、招募", "校园活动、讲座与招募", "recognize"),
    "school_admin": ("学校行政通知", "学校行政事务与通知", "recognize"),
    "code_platform": ("代码平台提醒", "代码托管平台的自动提醒", "ignore"),
    "security": ("账号安全提醒", "账号登录及安全提醒", "ignore"),
    "promotion": ("订阅、资讯、推广", "订阅邮件、资讯及推广", "ignore"),
    "other": ("其他", "其他可能需要处理的邮件", "recognize"),
}
DEFAULTS = {key: row[2] for key, row in CATEGORIES.items() if key != "other"}


def is_import(record):
    return record.get("platform") == "email" and str(record.get("input_id", "")).startswith("mail:")


def category(value):
    return value if isinstance(value, str) and value in CATEGORIES else "other"
