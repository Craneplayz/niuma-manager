"""Pairwise action identity. No storage, wall clock, model or user feedback."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
import unicodedata

BEIJING = timezone(timedelta(hours=8))
CHANGES = ('postpone', 'update', 'cancel')
# Only use explicit, unambiguous course families. Unknown aliases may earn review.
ALIASES = (
    ('数据结构与算法', '数算', '数据结构和算法', 'data structures and algorithms', 'data structures & algorithms', 'dsa'),
    ('计算机系统导论', 'introduction to computer systems', 'ics'),
    ('操作系统', 'operating systems', 'operating system', 'os'),
    ('计算机网络', '计网', 'computer networks'),
    ('线性代数', '线代', 'linear algebra'),
    ('高等数学', '高数', 'advanced mathematics'),
    ('离散数学', '离散', 'discrete mathematics'),
    ('编译原理', 'compilers', 'compiler principles'),
    ('人工智能引论', 'introduction to artificial intelligence'),
)
NUM = r'[0-9零〇一二两三四五六七八九十百]{1,8}'
DIGITS = '零一二三四五六七八九'
NUMBERED = re.compile(
    rf'第?({NUM})(?:次|份|个)?(作业|实验|练习|测验|报告|周|章|题|组|讲|轮|期|单元|部分|场|项目|册)'
    rf'|(作业|实验|练习|测验|项目|报告)(?:第)?({NUM})(?:次)?')
SECTION = re.compile(rf'(?:第?({NUM})班|(?:班号|section|class)\s*[:#]?\s*([0-9]+)|\(\s*([0-9]{{2,3}})\s*\)$)')
CHANGES_TEXT = re.compile(r'延期|推迟|延后|延长|调整|变更|更改|更新|改期|取消|撤销|postponed|cancelled|canceled|rescheduled|updated')
REMINDER = re.compile(
    r'^(?:(?:fw|fwd|re|reminder|urgent)\s*[:：]|转发|回复|催交|催缴|温馨提醒|最后提醒|再次提醒|提醒|请及时|请尽快|请|关于)+'
    r'|(?:还剩|还有|仅剩|剩余|倒计时)\s*[0-9一二三四五六七八九十]+\s*(?:天|小时|分钟|日)'
    r'|\b(?:due\s+(?:in\s+\d+\s+(?:days?|hours?)|tomorrow|today)|reminder)\b'
    r'|(?:最后|再次|温馨|截止|提交|逾期)?提醒|催交|即将截止|明天截止|今日截止|今天截止')
RECURRING = re.compile(r'每周|每月|每[日天]|周报|周记|打卡|例会|周会|weekly|daily')
GENERIC = re.compile(r'(?:作业|实验|练习|报告|周报|月报|打卡|测验|考试|讲座|活动|会议|签到|论文|项目|任务|问卷|申请|报名|材料|表格|课前|每周|每日|\d)+$')


def fold(value):
    return unicodedata.normalize('NFKC', value).casefold() if isinstance(value, str) else ''


def compact(value):
    return re.sub(r'[\W_]+', '', value)


COURSES = {compact(name): group[0] for group in ALIASES for name in group}
PREFIXES = sorted((name for name in COURSES if len(name) >= 2), key=len, reverse=True)


def number(value):
    if value.isascii():
        return value.lstrip('0') or '0'
    value = value.replace('两', '二').replace('〇', '零')
    if value.isdigit() or re.search('[0-9]', value):
        return value
    if not re.search('[十百]', value):
        return ''.join(str(DIGITS.index(ch)) for ch in value)
    # Unusual sequences stay literal rather than being coerced to a valid ordinal.
    if not re.fullmatch('[一二三四五六七八九]?百?零?[一二三四五六七八九]?十?[一二三四五六七八九]?', value):
        return value
    total = digit = 0
    for ch in value:
        if ch in '百十':
            total += (digit or 1) * (100 if ch == '百' else 10)
            digit = 0
        else:
            digit = DIGITS.index(ch)
    return str(total + digit)


def ordinal(match):
    a, label, other, b = match.groups()
    return (label or other) + number(a or b)


def when(due):
    if isinstance(due, dict):
        day, clock = due.get('date'), due.get('time')
        return (day if isinstance(day, str) else '', clock if isinstance(clock, str) else '')
    if isinstance(due, str):
        try:
            stamp = datetime.fromisoformat(due.replace('Z', '+00:00'))
            if stamp.tzinfo:
                stamp = stamp.astimezone(BEIJING)
            return stamp.date().isoformat(), stamp.strftime('%H:%M') if 'T' in due else ''
        except (ValueError, OverflowError):
            pass
    return '', ''


def action_title(raw, course):
    raw = re.sub(r'[【】\[\]（）()]', ' ', fold(raw)).strip()
    raw = REMINDER.sub('', raw).strip()
    raw = re.sub(r'(?<![a-z])(?:homework|assignment|hw|problem\s*set|pset)(?![a-z])', '作业', raw)
    raw = re.sub(r'(?<![a-z])(?:lab|experiment)(?![a-z])', '实验', raw)
    # A Roman numeral is unambiguous only next to an assignment label.
    roman = ('i','ii','iii','iv','v','vi','vii','viii','ix','x')
    raw = re.sub(r'(作业|实验)\s*([ivx]+)\b', lambda m: m[1] + str(roman.index(m[2])+1)
                 if m[2] in roman else m[0], raw)
    raw = re.sub(r'(?<![a-z])(?:submit|complete)(?![a-z])', '提交', raw)
    raw = re.sub(r'(?<![a-z])week\s*(\d+)', r'第\1周', raw)
    raw = re.sub(r'^(?:re|fw|fwd|reminder)\s*:', '', raw.strip())
    raw = re.sub(r'^[\W_]+', '', raw)
    raw = re.sub(r'^(?:请|完成|提交|上交|交纳|缴交|上传|参加|出席|报名)+', '', raw)
    text = compact(raw)
    group = fold(course)
    section = SECTION.search(group)
    section_id = number(next(g for g in section.groups() if g)) if section else ''
    literal = compact(SECTION.sub('', group))
    key = COURSES.get(literal, literal)
    for prefix in ([literal] if literal else []) + PREFIXES:
        if text.startswith(prefix) and (not key or COURSES.get(prefix, prefix) == key):
            # A short acronym inside a longer Latin word is not a course label.
            rest = text[len(prefix):]
            if rest and not (prefix.isascii() and re.match('[a-z]', rest)):
                key = key or COURSES[prefix]
                text = rest
                break
    text = re.sub('^(?:完成|提交|上交|上传|参加|出席|报名)+', '', text)
    text = re.sub(r'(?:报名截止|报名|提交截止|截止时间|截止|的通知|通知|提交)$', '', text)
    text = NUMBERED.sub(ordinal, text)
    return text, key, section_id


def role_of(event):
    title = fold(event.get('title'))
    if event.get('role') in ('registration', 'event_start'):
        return event['role']
    if re.search(r'报名|注册|购票|预约|register|registration|sign\s*up', title):
        return 'registration'
    if re.search(r'参加|出席|讲座|讲坛|开幕|开场|attend|event start', title):
        return 'event_start'
    return 'deadline'


@dataclass(frozen=True)
class Action:
    text: str
    course: str
    section: str
    role: str
    day: str
    clock: str
    numbers: tuple
    change: bool


def features(event):
    change = event.get('notice_type') in CHANGES + ('uncertain',)
    raw = event.get('target_reference') if change else None
    raw = raw or event.get('title')
    if change:
        raw = CHANGES_TEXT.sub('', fold(raw))
    text, course, section = action_title(raw, event.get('course'))
    day, clock = when(event.get('due'))
    return Action(text, course, section, role_of(dict(event, title=raw)), day, clock,
                  tuple(re.findall('[0-9]+', text)), change)


def similarity(a, b):
    left, right = (set(zip(t, t[1:])) for t in (a, b))
    return 2 * len(left & right) / max(1, len(left) + len(right))


def compare(left, right):
    return compare_actions(features(left), features(right), left, right)


def compare_actions(a, b, left, right):
    """Return (same|review|different, stable reason code). Conflict gates come first."""
    scoped = bool(left.get('source')) and left.get('source') == right.get('source')
    ids = scoped and left.get('native_id') and right.get('native_id')
    native = ids and left['native_id'] == right['native_id']
    thread = scoped and left.get('thread_id') and left.get('thread_id') == right.get('thread_id')
    attachment = left.get('attachment_sha256') and left.get('attachment_sha256') == right.get('attachment_sha256')
    change = a.change or b.change
    same_day = a.day and a.day == b.day
    course = a.course and a.course == b.course
    exact = bool(a.text) and a.text == b.text
    if a.role != b.role and ('registration' in (a.role, b.role) or not change):
        return 'different', 'action_role'
    if a.section and b.section and a.section != b.section:
        return 'different', 'section'
    if a.numbers and b.numbers and a.numbers != b.numbers:
        return 'different', 'ordinal'
    if a.course and b.course and not course:
        short, long = sorted((a.course, b.course), key=len)
        if exact and same_day and (len(short) <= 2 or short in long) and not re.search(r'\d', long+short):
            return 'review', 'unknown_course_alias'
        return 'different', 'course'
    if not a.text or not b.text:
        return ('review', 'weak_reference') if native or thread or attachment else ('different', 'empty')
    if a.day and b.day and not same_day and not change:
        if RECURRING.search(a.text+b.text):
            return 'different', 'recurrence'
        if exact and (native or thread or attachment or (course and a.numbers)):
            return 'review', 'date_conflict'
        return 'different', 'date'
    if not exact:
        # Stronger evidence is required even with one native ID: a document can
        # contain several deliverables with the same ordinal and deadline.
        for pattern in ('作业|测验|考试|实验|讲座|论文', '初稿|终稿|预习|答辩|代码|报告|演示|汇报|问卷|视频|附件|数据集',
                        '期中|期末', 'poj|mooc|oj'):
            x, y = (set(re.findall(pattern, t)) for t in (a.text, b.text))
            if x and y and x.isdisjoint(y):
                return 'different', 'deliverable'
        score = similarity(a.text, b.text)
        if (native or attachment or thread) and (score >= .3 or change):
            return 'review', 'shared_source'
        if (same_day or change or course) and (score >= .60 or (course and score >= .35)):
            return 'review', 'similar_title'
        if course and (same_day or change) and a.numbers and a.numbers == b.numbers:
            return 'review', 'course_number'
        return 'different', 'title'
    if a.clock and b.clock and a.clock != b.clock and same_day and not change:
        return ('different', 'session') if a.role == 'event_start' else ('review', 'time_conflict')
    if ids and not native and left['source'] in ('teaching_web', 'public'):
        return 'review', 'distinct_records'
    if not change and left.get('content_type', 'task') != right.get('content_type', 'task'):
        return 'review', 'content_type'
    if not change and not same_day and RECURRING.search(a.text):
        return 'review', 'recurrence_without_date'
    if native or attachment:
        return 'same', 'native_action' if native else 'attachment_action'
    specific = not GENERIC.fullmatch(a.text) and len(a.text) >= 4
    if change:
        if (course and (a.numbers or specific)) or (specific and len(a.text) >= 5) or thread:
            return 'same', 'change_target'
        return 'review', 'weak_reference'
    if same_day and ((course and (a.numbers or specific)) or (specific and len(a.text) >= 5)
                     or (thread and (a.numbers or specific))):
        return 'same', 'action_date'
    return 'review', 'insufficient_context'
