"""Pairwise action identity. No storage, wall clock, model or user feedback."""
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import cached_property
from datetime import datetime, timedelta, timezone
import re
import unicodedata

BEIJING = timezone(timedelta(hours=8))
CHANGES = ('postpone', 'update', 'cancel')
# A conflict anywhere in a group precludes an automatic join through another member.
CONFLICTS = frozenset((
    'section', 'course', 'term', 'level', 'ordinal', 'action_role', 'deliverable', 'session',
    'date', 'recurrence', 'date_conflict', 'time_conflict', 'distinct_records', 'content_type',
    'unknown_course_alias', 'action_scope', 'dated_reminder',
))
ALIASES = (
    ('数据结构与算法', '数算', '数据结构和算法', 'data structures and algorithms', 'data structures & algorithms', 'dsa'),
    ('计算机系统导论', 'introduction to computer systems', 'ics'),
    ('操作系统', 'operating systems', 'operating system', 'os'),
    ('计算机网络', '计网', 'computer networks', 'computer networking'),
    ('线性代数', '线代', 'linear algebra'),
    ('高等数学', '高数', 'advanced mathematics'),
    ('离散数学', '离散', 'discrete mathematics'),
    ('编译原理', '编原', 'compilers', 'compiler principles'),
    ('人工智能引论', '人工智能导论', 'ai导论', 'introduction to artificial intelligence'),
    ('数据库', '数据库系统', '数据库系统概论', 'database systems', 'database', 'db'),
    ('算法设计与分析', '算法分析与设计', '算分', 'design and analysis of algorithms', 'algorithm design and analysis'),
    ('数学分析', '数分', 'mathematical analysis'),
    ('数字信号处理', 'digital signal processing', 'dsp'),
    ('机器学习', 'machine learning', 'ml'),
    ('概率论', 'probability theory'),
    ('软件工程', 'software engineering'),
    ('自然语言处理', 'natural language processing', 'nlp'),
    ('计算机图形学', 'computer graphics'),
)


def fold(value):
    return unicodedata.normalize('NFKC', value).casefold() if isinstance(value, str) else ''


def compact(value):
    return re.sub(r'[\W_]+', '', value)


COURSES = {compact(name): group[0] for group in ALIASES for name in group}
PREFIXES = sorted(COURSES, key=len, reverse=True)
COURSE_INITIALS = {
    (group[0], ''.join(word[0] for word in name.split()))
    for group in ALIASES for name in group if re.fullmatch('[a-z]+(?: [a-z]+)+', name)
}
SUFFIX_TAG = re.compile(r'[\[【(]([^\[\]【】()]{2,64})[\]】)]\s*[!。.!?？]*$')
HAN_NUMERALS = '零〇一二两三四五六七八九十百'
NUM = rf'[0-9{HAN_NUMERALS}]{{1,8}}'
DIGITS = '零一二三四五六七八九'
SECTION = re.compile(rf'(?:第?({NUM}|[a-z])班|(?:班号|section|class)\s*[:#]?\s*([0-9]+|[a-z])'
                     r'|\(\s*([0-9]{1,3}|[a-z])\s*\)$)')
TITLE_SECTION = re.compile(rf'第?({NUM}|(?<![a-z])[a-z])班(?!级)|\b(?:section|class)\s*[:#]?\s*([0-9]+|[a-z]\b)')
YEAR = re.compile(r'(?:19|20)[0-9]{2}(?:\s*[-~—/]\s*(?:19|20)[0-9]{2})?(?:学年|年)?')
SEMESTER = re.compile(r'(?:(?<=\d)[春夏秋冬](?:季)?(?:学期)?|[春夏秋冬](?:季(?:学期)?|学期|(?=\W|$))|第?[一二12]学期'
                      r'|\b(?:spring|fall|autumn|summer|winter)\b)')
LEVEL = re.compile('初级|中级|高级')


def number(value):
    if value.isascii():
        return value.lstrip('0') or '0'
    value = value.replace('两', '二').replace('〇', '零')
    if re.search('[0-9]', value):
        return value
    if not re.search('[十百]', value):
        return ''.join(str(DIGITS.index(ch)) for ch in value).lstrip('0') or '0'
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


@dataclass(frozen=True)
class Course:
    name: str
    section: str
    year: str
    semester: str
    level: str
    initials: str


def course_of(value):
    raw = fold(value).strip()
    section = SECTION.search(raw)
    section_id = number(next(g for g in section.groups() if g)) if section else ''
    year = YEAR.search(raw)
    term = SEMESTER.search(raw)
    level = LEVEL.search(raw)
    semester = re.sub('季|第|学期', '', term[0]) if term else ''
    semester = {'spring': '春', 'fall': '秋', 'autumn': '秋', 'summer': '夏', 'winter': '冬',
                '一': '1', '二': '2'}.get(semester, semester)
    subject = LEVEL.sub('', YEAR.sub('', SEMESTER.sub('', SECTION.sub('', raw))))
    literal = compact(subject)
    return Course(COURSES.get(literal, literal), section_id, year[0][:4] if year else '',
                  semester, level[0] if level else '', ''.join(w[0] for w in re.findall('[a-z]+', subject)))


def course_conflict(a, b):
    for key in ('section', 'year', 'semester', 'level'):
        x, y = getattr(a, key), getattr(b, key)
        if x and y and x != y:
            return 'term' if key in ('year', 'semester') else key
    if not a.name or not b.name or a.name == b.name:
        return None
    if a.name in COURSES and b.name in COURSES:
        return 'course'
    # Unregistered abbreviations and translations are hypotheses only. Keep
    # incompatible course codes (B1/B2) and distinct full names separate.
    short, long = sorted((a.name, b.name), key=lambda name: (len(name), name))
    if re.search('[0-9]', short+long):
        return 'course'
    letters = iter(long)
    if (short.isascii() != long.isascii() or short in long or
            any(not name.isascii() and re.search('[a-z]{2,}', name) for name in (short, long)) or
            (short.isascii() and len(short) <= 4) or
            (len(short) < len(long) and (len(short) <= 2 or all(c in letters for c in short)))):
        return 'unknown_course_alias'
    return 'course'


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


CHANGES_TEXT = re.compile(r'延期|延迟|推迟|延后|延长|调整|变更|更改|更新|改期|取消|撤销|postponed|cancelled|canceled|rescheduled|updated')
REMINDER = re.compile(
    r'(?<![a-z])(?:(?:fw|fwd|re|urgent)\s*:|(?:final |friendly |quick |gentle )?reminder\b)'
    r'|^\s*[\[【](?:re|fw|fwd)[\]】]|^\s*(?:heads\s+up|通知)\s*:|\blast\s+call\s*[!。！]*$'
    r'|转发|回复|催交|催缴|(?:最后(?:一次)?|再次|温馨|友情|特别|截止|提交|逾期)(?:提醒|提示)|提醒(?:一?下)?'
    rf'|(?:还剩|还有|仅剩|只剩|剩余|倒计时)\s*{NUM}\s*(?:天|小时|分钟|日)(?:就?到期)?'
    r'|\b(?:due\s+in\s+\d+\s+(?:days?|hours?)|(?:(?:due|by)\s+)?(?:tonight|tomorrow|today))\b'
    r'|(?:请)?(?:及时|尽快|按时|务必)|即将截止')
DEADLINE_CLOCK = re.compile(r'(?<![a-z])(?:ddl|due(?: by)?|截止(?:时间)?)\s*[:为]?\s*(\d{1,2}):(\d{2})(?![\d:])')
CALENDAR_DATE = re.compile(
    rf'(?<!\d)(?:(\d{{4}})\s*[年/.-]\s*)?({NUM})\s*[月/.-]\s*({NUM})(?!\d)\s*[日号]?'
    rf'(?:\s*(\d{{1,2}}):(\d\d)(?!\d)|\s*((?:上午|中午|下午|晚上|晚间|晚|早上|凌晨)?'
    rf'\s*{NUM}\s*(?:点半?|时)(?:{NUM}分)?))?')
BEFORE_DATE = re.compile(r'(?:的?(?:提交)?截止(?:时间|日期|日)?(?:为|是|在|于)?|ddl|due(?: by)?|请[于在]|须于)\s*[:：]?\s*$')
AFTER_DATE = re.compile(r'^\s*(?:之?前\s*(?:提交|上交|交|上传|截止)?|(?:提交)?截止)')


def dated_instruction(raw, day, clock):
    """Remove only a single deadline instruction corroborated by a structured date."""
    found = CALENDAR_DATE.search(raw)
    if not found or CALENDAR_DATE.search(raw, found.end()):
        return raw, ''
    start, end = found.span()
    prefix = BEFORE_DATE.search(raw[:start])
    suffix = AFTER_DATE.match(raw[end:])
    if not (prefix or suffix):
        return raw, ''
    if not day:
        return raw, 'pending'
    year, month, date, hour, minute, spoken = found.groups()
    if f'{year or day[:4]}-{number(month).zfill(2)}-{number(date).zfill(2)}' != day:
        return raw, 'conflict'
    # A verified day is enough to surface a review. An unverified clock
    # must neither hide that review nor become evidence of an exact time.
    status = 'day_only' if spoken or (hour and not clock) else 'verified'
    if hour and clock and f'{hour.zfill(2)}:{minute}' != clock:
        status = 'clock_conflict'
    before = raw[:prefix.start() if prefix else start]
    after = raw[end + (suffix.end() if suffix else 0):]
    return before + ' ' + after, status


# Remove relative wrappers only. The upstream timestamp is the sole time evidence.
TIME_WORDS = re.compile(
    r'(?:(?:的?(?:提交)?截止(?:时间|日期)?(?:是|为|在|于)?|请?在|请于)\s*)?(?:今天|今日|今早|今晚|明天|明日|明早|明晚|后天|本日)'
    rf'(?:上午|中午|下午|晚上|早上|凌晨)?\s*(?:{NUM}(?::\d\d|点半?|时))?\s*(?:之?前|截止)?')
LEADING = re.compile(r'^(?:请|关于|完成|提交|上交|上传|发送|缴交|参加|出席|报名|交(?:一下)?(?!通|流|易|互|接|叉))+')
TRAILING = re.compile(r'(?:报名截止|提交截止|报名|截止时间|截止|的通知|通知|提交|上交|上传|交)$')
WORDS = {
    'homework|assignment|hw': '作业', r'problem\s*sets?|pset|exercises?': '练习',
    'labs?|experiment': '实验', 'quiz|quizzes': '测验', 'exam': '考试',
    'presentation|slides?|pptx?': '展示', r'(?:term|final)\s+paper': '期末论文',
    r'(?:first|initial)\s+draft': '初稿', r'final\s+draft': '终稿', r'peer\s+review': '互评',
    'project': '项目', 'report': '报告', 'paper': '论文', 'code': '代码',
    'final': '期末', 'midterm': '期中', 'online': '在线', 'reading': '阅读',
    r'chapter|ch\.?': '章', 'week': '周', 'problem|question': '题', 'group': '组', 'unit': '单元',
    'submit|complete|submission|upload|please': '',
}
TRANSLATE = re.compile('(?<![a-z])(?:' + '|'.join('('+p+')' for p in WORDS) + ')(?![a-z])')
TRANSLATIONS = tuple(WORDS.values())
ENGLISH_NUMBERS = {
    word: str(i) for words in (
        'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty',
        '- first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth',
        '- i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx',
    ) for i, word in enumerate(words.split()) if i
}
LABELS = '作业|实验|练习|测验|报告|周|章|题|组|讲|轮|期(?!末|中)|单元|部分|场|项目|册|任务'
# Preserve the break before a noun starting with a numeral, not spaces
# inside a number or before its unit (e.g. 第 十 一 章).
NUMBER_BREAK = re.compile(rf'(?<=[0-9{HAN_NUMERALS}])[\W_]+(?=[{HAN_NUMERALS}])'
                          rf'(?!{NUM}(?:[\W_]|$|次|份|个|{LABELS}))')
EN_ORDINAL = re.compile(rf'({LABELS})\s*#?\s*([a-z]+)(?![a-z])|(?<![a-z])([a-z]+)\s*({LABELS})')
NUMBERED = re.compile(
    rf'第?({NUM})(?:次|份|个)?({LABELS})|({LABELS})(?!第{NUM}(?:次)?(?:{LABELS}))第?({NUM}|[a-z](?![a-z]))(?:次)?')
EN_NUMBER_PREFIX = re.compile(rf'({LABELS})\s*(?:no\.?|number)\s*#?\s*(?=[0-9])')
EN_NUMBER_SUFFIX = re.compile(rf'(?<![a-z0-9])([0-9]{{1,8}})(?:st|nd|rd|th)\s*(?={LABELS})')
LATIN_ID = re.compile(r'[a-z]{2,}[0-9]+')
RECURRING = re.compile(r'每周|本周|每月|每[日天]|周报|周记|打卡|例会|组会|周会|weekly|daily')
SERIES = re.compile(r'系列|定期|每年|年度|每期|每学期|每两周|每季度|月度|例行|series|annual|monthly|recurring')
# A long instruction can still name no particular deliverable. Match only
# titles made entirely of generic words, never a substring of a named task.
GENERIC = re.compile(
    r'(?:作业|实验|练习|报告|周报|月报|打卡|测验|考试|讲座|活动|会议|签到|论文|项目|任务|问卷|申请|报名|材料|表格|课前|每周|每日|\d|'
    r'执行|完成|办理|处理|填写|提交|按照?|根据|通知|要求|相关|中|里|的|行动|事项|事宜|操作)+$')


def english_ordinal(match):
    label, value, before, after = match.groups()
    if (value or before) in ENGLISH_NUMBERS:
        return (label or after) + ENGLISH_NUMBERS[value or before]
    return match[0]


def action_title(raw, course):
    raw = REMINDER.sub('', raw).strip()
    # Keep evidence of a delimited course tag. A bare suffix may instead
    # be part of the deliverable, and is never stripped as a course.
    suffix = SUFFIX_TAG.search(raw)
    tag = compact(suffix[1]) if suffix and suffix.start() else ''
    if tag in COURSES and (not course.name or course.name == COURSES[tag]):
        course = replace(course, name=COURSES[tag])
        raw, tag = raw[:suffix.start()], ''
    raw = re.sub(r'[【】\[\]（）()]', ' ', raw).strip()
    section = TITLE_SECTION.search(raw)
    if section:
        label = number(section[1] or section[2])
        if not course.section or course.section == label:
            course = replace(course, section=label)
            raw = raw[:section.start()] + ' ' + raw[section.end():]
    raw = TIME_WORDS.sub('', raw)
    raw = TRANSLATE.sub(lambda m: TRANSLATIONS[m.lastindex-1], raw)
    # Preserve the unit. A naked number elsewhere may be a version or a date.
    raw = EN_NUMBER_PREFIX.sub(r'\1', raw)
    raw = EN_NUMBER_SUFFIX.sub(r'第\1', raw)
    raw = EN_ORDINAL.sub(english_ordinal, raw)
    text = LEADING.sub('', ' '.join(compact(part) for part in NUMBER_BREAK.split(raw)))
    for prefix in ([course.name] if course.name else []) + PREFIXES:
        if not text.startswith(prefix) or (course.name and COURSES.get(prefix, prefix) != course.name):
            continue
        rest = text[len(prefix):]
        # Do not read "os" inside a longer Latin word or remove the entire subject.
        if rest and not (prefix.isascii() and re.match('[a-z]', rest)):
            course = replace(course, name=COURSES.get(prefix, prefix))
            text = rest
            break
    text = TRAILING.sub('', LEADING.sub('', text))
    text = re.sub('习题|练习题', '练习', text)
    text = re.sub('(?:随堂|课堂)?(?:小测验?|测验)', '测验', text)
    text = re.sub('幻灯片|演示文稿|汇报|演示', '展示', text)
    text = re.sub('课堂展示|展示展示', '展示', text)
    text = re.sub('结课论文', '期末论文', text)
    text = text.replace('定稿', '终稿')
    text = re.sub('课程项目|大作业', '项目', text)
    text = re.sub('期末小?组展示', '小组期末展示', text)
    text = re.sub('读书笔记|阅读心得', '阅读笔记', text)
    text = re.sub('(?<=[章周次])的|的(?=报告|代码|文档)', '', text)
    # Store both the unit and its value. A shared 3 does not make chapter 3 homework 3.
    slots = []

    def ordinal(match):
        a, label, other, b = match.groups()
        slot = (label or other, number(a or b))
        slots.append(slot)
        return ''.join(slot)

    text = NUMBERED.sub(ordinal, text).replace(' ', '')
    text = re.sub(r'(章[0-9]+)课后练习', r'\1练习', text)
    return text, course, tuple(sorted(slots)), tag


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
    course: Course
    role: str
    day: str
    clock: str
    numbers: tuple
    change: bool
    reminder: bool
    course_tag: str
    clock_label: str
    date_label: str

    # A summary compares an action to many peers. Derived fields live only for
    # this immutable action and are recomputed when a course hint changes it.
    @cached_property
    def digits(self):
        return re.findall('[0-9]+', self.text)

    @cached_property
    def bigrams(self):
        return set(zip(self.text, self.text[1:]))

    @cached_property
    def deliverables(self):
        return tuple(set(p.findall(self.text)) for p in (PHASE, *DISTINCTIONS))

    @cached_property
    def project(self):
        found = re.fullmatch('([a-z]+)项目', core(self.text))
        return found[1] if found else ''


def features(event, *, verified_clock='', verified_day=''):
    change = event.get('notice_type') in CHANGES + ('uncertain',)
    raw = fold((event.get('target_reference') if change else None) or event.get('title'))
    day, clock = when(event.get('due'))
    date_label = ''
    if not change:
        raw, date_label = dated_instruction(raw, day or verified_day, clock or verified_clock)
    reminder = bool(date_label or REMINDER.search(raw) or TIME_WORDS.search(raw))
    label = None if change else DEADLINE_CLOCK.search(raw)
    clock_label = f'{label[1].zfill(2)}:{label[2]}' if label else ''
    if change:
        raw = CHANGES_TEXT.sub('', raw)
    elif label and clock_label == (clock or verified_clock):
        raw = raw[:label.start()] + ' ' + raw[label.end():]
        reminder = True
    text, course, slots, tag = action_title(raw, course_of(event.get('course')))
    return Action(text, course, role_of(dict(event, title=raw)), day, clock, slots, change, reminder, tag,
                  clock_label, date_label)


def similarity(a, b):
    left, right = (set(zip(t, t[1:])) for t in (a, b))
    return 2 * len(left & right) / max(1, len(left) + len(right))


def compare(left, right, *, diagnostics=None, signals=None):
    return compare_actions(features(left), features(right), left, right, diagnostics=diagnostics, signals=signals)


# A shared handout can describe multiple phases and required artifacts.
PHASE = re.compile('初稿|修改稿|终稿|定稿|预习|答辩|开题|中期|补交|互评|申请表|补充材料')
DISTINCTIONS = (
    re.compile('作业|练习|测验|考试|实验|讲座|论文'),
    re.compile('代码|报告|设计文档|展示|互评表|问卷|视频|海报|附件|数据集|日志|总结|申请|答辩'),
    re.compile('期中|期末'), re.compile('poj|mooc|oj'), re.compile('个人|小组|团队'),
)


def deliverables_differ(left, right):
    for index, (x, y) in enumerate(zip(left.deliverables, right.deliverables)):
        # A phase on just one side matters. Other categories must both be known.
        if (index == 0 or x and y) and x != y:
            return True
    return bool(left.project and right.project and left.project != right.project)


def with_course_hint(action, other):
    """An explicit course on one side can also label the other title."""
    key = other.course.name
    if (not action.course.name and action.course_tag == key and len(key) >= 2
            and action.text.endswith(key) and len(action.text) > len(key)):
        return replace(action, course=replace(action.course, name=key), text=action.text[:-len(key)])
    if not action.course.name and len(key) >= 2 and action.text.startswith(key):
        rest = action.text[len(key):]
        if rest and not (key.isascii() and re.match('[a-z]', rest)):
            return replace(action, course=replace(action.course, name=key), text=LEADING.sub('', rest))
    return action


def core(text):
    # Preserve all object words and units, allow "Project: X" and "X 大作业".
    if text.startswith(('项目', '阅读')) and len(text) > 2:
        return text[2:] + text[:2]
    return text


def reminder_object(text):
    """Strip addressee and request framing without dropping a phase or artifact."""
    text = re.sub('^(?:各位同学|同学们|大家|各组|各小组|团队|小组)', '', text)
    text = re.sub('(?:请|按要求|不要忘记|别忘了|记得|尚未提交的同学)', '', text)
    return core(TRAILING.sub('', LEADING.sub('', text)))


INSTRUCTIONS = re.compile(r'(?:的?(?:提交|上交|上传)?说明|instructions?)$')
FORWARDED = re.compile(r'^(?:(?:fw|fwd|re)\s*:|[\[【](?:fw|fwd|re)[\]】]|转发[：:\s]*)\s*')


def forwarded_subject(action, event):
    """Interpret instructions about an identified action only in a forwarded subject."""
    if not action.reminder or not INSTRUCTIONS.search(action.text):
        return ''
    raw = fold(event.get('title')).strip()
    forward = FORWARDED.match(raw)
    # A request to *write* or submit an explanation can be a new deliverable.
    if not forward or re.match(r'(?:请|提交|交|撰写|写|上传|submit|write)', raw[forward.end():]):
        return ''
    subject = INSTRUCTIONS.sub('', action.text)
    if LATIN_ID.fullmatch(subject):
        return subject
    if len(action.numbers) == 1:
        # Keep the entire topic and compare it with the other side. Bare
        # 说明 after a substantive word can name a separate explanation.
        marker = ''.join(action.numbers[0])
        suffix = action.text[len(subject):]
        if suffix != '说明' or subject.endswith(marker) or subject in (marker + '练习', marker + '作业'):
            return core(subject)
    return ''


def ordinal_conflict(a, b):
    if a.numbers or b.numbers:
        if len(a.numbers) == len(b.numbers) == 1:
            return a.numbers != b.numbers
        if not a.numbers or not b.numbers or a.numbers == b.numbers:
            return False
        x, y = set(a.numbers), set(b.numbers)
        return bool(x-y and y-x)
    # Untyped numbers can be dates or named variants. They must not disappear.
    return bool(a.digits and b.digits and a.digits != b.digits)


# New evidence is local to this pair. No corpus statistics, global learned aliases
# or domain-specific synonyms. The score is a rank, not a probability.
MIN_OVERLAP = 76
MAX_OVERLAP_LENGTH = 96


def abbreviation(a, b):
    """Evidence of shortening, not just two unknown course names."""
    if not a.name or not b.name:
        return False
    short, long = sorted((a, b), key=lambda c: (len(c.name), c.name))
    name = short.name
    if name.isascii():
        return len(name) >= 2 and (name == long.initials or (long.name, name) in COURSE_INITIALS)
    if not (2 <= len(name) < len(long.name) and long.name.startswith(name[0])):
        return False
    # A contiguous prefix can denote a separate subfield (or a follow-up course).
    letters = iter(long.name)
    return name not in long.name and all(c in letters for c in name)


# Consume *all* unmatched characters as speech tokens. In particular, a
# request followed by an extra noun and a polite ending is not harmless.
ADDRESS = re.compile(r'各位|所有人|大家|同学们?|群转|转发?|请|麻烦|把|别忘了?|记得|做完|都来|再|'
                     r'[\u4e00-\u9fff]一下|看下|提交|上传|交|传|发|收')
REQUEST = re.compile(r'[啊哈啦哦呀吧呢了]+|一下|请|麻烦|辛苦|各位|大家|别忘|记得|抓紧|快|就要|'
                     r'还(?:没|有(?:人)?)|没|漏|过|的|忽略|截止前?|提交|上传|交|收|传|发|做|补上|'
                     r'给?我(?:邮箱)?|就好|别(?:鸽|落下)(?=了)|搞定|ddl|due')


def framing(before, after):
    for fragment, tokens in ((before, ADDRESS), (after, REQUEST)):
        if len(fragment) > 16:
            return False
        offset = 0
        while offset < len(fragment):
            match = tokens.match(fragment, offset)
            if not match:
                return False
            offset = match.end()
    return True


def object_text(action):
    """One ordinal can move. With multiple units keep each next to its subject."""
    if len(action.numbers) != 1:
        return core(action.text)
    marker = ''.join(action.numbers[0])
    return core(action.text.replace(marker, '', 1).lstrip('的'))


def framed_number(action):
    before, marker, after = action.text.partition(''.join(action.numbers[0]))
    return bool(marker) and framing(before, after)


# A chapter, week or group identifies context, not an individual submission.
ACTION_UNITS = frozenset(('作业', '实验', '练习', '测验', '项目', '任务', '报告'))
# Reject evidence of another artifact, audience, occurrence or instruction.
# Topic names themselves are open vocabulary, in either language.
QUALIFIER = re.compile(
    rf'[0-9]|第|[{HAN_NUMERALS}]+(?:次|份|题|组|轮|期|班|场)|场次|班|分组|组别|个人|小组|团队'
    r'|稿|课前|课后|复习|复核|更正|补充|重交|另|提交|上交|上传|截止|到期|要求|说明|反馈|互评'
    r'|附件|文件|材料|文档|清单|记录|图样|答题卡|作品|演讲|演示|答案|成绩|评分|结果|翻译|部分|版|签到'
    r'|源(?:程序|码)|程序包|可执行|测试用例|截图|签字|签名|扫描|证明|附录|样例|样本|模板|组队|加分|选做'
    r'|[件表图稿书单包卷篇册集上下场组]$|(?:签字|封面|确认|附加)页|^(?:上半|下半|上午|下午|晚上|线上|线下)')
SCOPE_WORD = re.compile(
    r'(?<![a-z])(?:part|section|version|attempt|session|group|individual|team|phase|stage|draft|feedback|review'
    r'|solution|answer|sheet|document|appendix|attachment|poster|video|deliverable|summary|deadline|source'
    r'|readme|script|archive|proof|slide|chart|diagram|screenshot|rubric|presentation|resubmit|revision'
    r'|supplement|outline|result|bonus|optional|extra|variant|copy|first|second|third|repeat|ddl|due'
    r'|pdf|zip|docx|xlsx|png|jpg)s?(?![a-z])')


def numbered_subject(action, event):
    """Classify the material around one typed number, without translating the topic."""
    text = forwarded_subject(action, event) or action.text
    before, marker, after = text.partition(''.join(action.numbers[0]))
    if not marker:
        return 'unknown'
    if framing(before, after):
        return 'bare'
    # Only one side of the marker can introduce a topic. The other has
    # to be empty or entirely explained by address / reminder framing.
    if framing(before, ''):
        topic = after.removeprefix('的')
    elif framing('', after):
        topic = before
    else:
        return 'unknown'
    if (not 2 <= len(topic) <= MAX_OVERLAP_LENGTH or not topic.isalpha()
            or (topic.isascii() and len(topic) < 3)
            or SCOPE_WORD.search(fold(event.get('title'))) or topic.endswith(('file', 'files', 'instructions'))
            or QUALIFIER.search(topic) or PHASE.search(topic) or CHANGES_TEXT.search(topic)
            or RECURRING.search(topic) or SERIES.search(topic) or GENERIC.fullmatch(topic)
            or any(pattern.search(topic) for pattern in DISTINCTIONS)):
        return 'unknown'
    return 'topic'


def overlap_evidence(a, b):
    """Symmetric, bounded comparison after hard gates. Returns an auditable score."""
    if (max(len(a.text), len(b.text)) > MAX_OVERLAP_LENGTH or a.numbers != b.numbers
            or not a.day or a.day != b.day or (a.clock and b.clock and a.clock != b.clock)
            or a.change or b.change):
        return None
    same_course = bool(a.course.name and a.course.name == b.course.name)
    alias = not same_course and abbreviation(a.course, b.course)
    same_minute = bool(a.clock and a.clock == b.clock)
    numbered = bool(a.numbers and a.numbers == b.numbers)
    # A bounded longest common span matches phrases even with decoration at
    # both ends. Sorting also makes equal-length tie breaking symmetric.
    x, y = sorted((object_text(a), object_text(b)), key=lambda t: (len(t), t))
    # Collapse one accidental repeated glyph only if the other spelling
    # actually supports it. Never erase variant numbers or Latin identifiers.
    if len(x) >= 6:
        simple = re.sub(r'([\u4e00-\u9fff])\1', r'\1', y, count=1)
        if x in simple:
            y = simple
    i, j, size = SequenceMatcher(None, x, y, autojunk=False).find_longest_match()
    common = x[i:i+size]
    covered = framing(x[:i], x[i+size:]) and framing(y[:j], y[j+size:])
    # With only an ordinal, both residuals must be speech, not two short
    # conflicting subjects. Do not credit accidental shared particles.
    if numbered and not x:
        # Do not allow removing the ordinal to fuse a prefix and a subject
        # into what looks like an innocent suffix.
        covered = framed_number(a) and framed_number(b)
    concrete = size >= (3 if same_course and same_minute else 4) and not GENERIC.fullmatch(common)
    if numbered and x and size < 2:
        covered = False
    anchored = concrete or numbered
    wrapped = a.reminder or b.reminder or (covered and x != y)
    if not x and numbered:
        lexical = 1.0 if covered else 0.0
    else:
        lexical = .4 * size / max(1, len(x)) + .3 * size / max(1, len(y)) + .3 * similarity(x, y)
    points = ((22 if same_course else 14 if alias else 0) + (22 if same_minute else 16)
              + 9 * int(numbered) + 7 * int(wrapped) + 10 * int(anchored) + round(30 * lexical))
    supported = (anchored and covered and (same_course or alias and concrete)
                 and (not alias or same_minute or numbered))
    return dict(score=points, supported=bool(supported), common_chars=size, lexical_points=round(30 * lexical),
                same_minute=same_minute, same_course=same_course, abbreviation=alias,
                numbered=numbered, framing=bool(wrapped), covered=covered)


def named_event(a, b):
    """Only after exact subject and role agreement. One event date may be absent."""
    if a.role not in ('registration', 'event_start') or bool(a.day) == bool(b.day):
        return False
    subject = core(a.text)
    return (len(subject) >= (12 if subject.isascii() else 6)
            and not GENERIC.fullmatch(subject) and not SERIES.search(subject))


def presence(x, y):
    if not x and not y:
        return 'both_missing'
    if not x or not y:
        return 'one_missing'
    return 'equal' if x == y else 'unequal'


def compare_actions(a, b, left, right, *, diagnostics=None, signals=None, course_check=course_conflict):
    """Return (same|review|different, stable reason code). Conflict gates come first."""
    # The other side may verify a labelled time on a date-only title. Keep
    # the original precision and never mutate a cached Action for another pair.
    if not (a.change or b.change) and (not a.day or not b.day or a.day == b.day):
        if a.date_label in ('pending', 'day_only') and b.day:
            a = features(left, verified_day=b.day, verified_clock=b.clock)
        if b.date_label in ('pending', 'day_only') and a.day:
            b = features(right, verified_day=a.day, verified_clock=a.clock)
    if a.day and a.day == b.day and not (a.change or b.change):
        if not a.clock and b.clock and a.clock_label == b.clock:
            a = features(left, verified_clock=b.clock)
        elif not b.clock and a.clock and b.clock_label == a.clock:
            b = features(right, verified_clock=a.clock)
    a, b = with_course_hint(a, b), with_course_hint(b, a)
    scoped = bool(left.get('source')) and left.get('source') == right.get('source')
    ids = scoped and left.get('native_id') and right.get('native_id')
    native = ids and left['native_id'] == right['native_id']
    thread = scoped and left.get('thread_id') and left.get('thread_id') == right.get('thread_id')
    sha = left.get('attachment_sha256')
    attachment = sha and sha == right.get('attachment_sha256') and re.fullmatch('[0-9a-f]{64}', sha)
    change = a.change or b.change
    same_day = a.day and a.day == b.day
    course = a.course.name and a.course.name == b.course.name
    exact = bool(a.text) and core(a.text) == core(b.text)
    conflict = course_check(a.course, b.course)
    if signals is not None:
        # Aggregate explanations are safe to share without revealing either title,
        # the deadline, the course, the number or any source identifiers.
        signals.update(course=conflict or presence(a.course.name, b.course.name),
                       day=presence(a.day, b.day), minute=presence(a.clock, b.clock),
                       numbers=presence(a.numbers, b.numbers), exact_title=exact,
                       same_role=a.role == b.role, reminder=a.reminder or b.reminder,
                       same_source=scoped, same_record=bool(native), same_thread=bool(thread))
    if a.role != b.role and ('registration' in (a.role, b.role) or not change):
        return 'different', 'action_role'
    if conflict and conflict != 'unknown_course_alias':
        return 'different', conflict
    if ordinal_conflict(a, b):
        return 'different', 'ordinal'
    if not exact and deliverables_differ(a, b):
        return 'different', 'deliverable'
    if not change and left.get('content_type', 'task') != right.get('content_type', 'task'):
        return 'different', 'content_type'
    if not a.text or not b.text:
        return ('review', 'weak_reference') if native or thread or attachment else ('different', 'empty')
    recurring = RECURRING.search(a.text) or RECURRING.search(b.text)
    if a.day and b.day and not same_day and not change:
        if recurring:
            return 'different', 'recurrence'
        if a.day[:4] != b.day[:4]:
            return 'different', 'term'
        if attachment or (exact and (native or thread or (course and a.numbers))):
            return 'review', 'date_conflict'
        return 'different', 'date'
    same_number = a.numbers and a.numbers == b.numbers
    similar = 2 * len(a.bigrams & b.bigrams) / max(1, len(a.bigrams) + len(b.bigrams))
    if a.clock and b.clock and a.clock != b.clock and same_day and not change:
        if a.role == 'event_start':
            return 'different', 'session'
        if exact or attachment or native or similar >= .6:
            return 'review', 'time_conflict'
        return 'different', 'date'
    distinct = ids and not native and left['source'] in ('teaching_web', 'public')
    if not change and (a.date_label or b.date_label):
        labels = {a.date_label, b.date_label}
        if 'conflict' in labels and (exact or same_number or attachment or native):
            return 'review', 'date_conflict'
        subject = reminder_object(a.text)
        identical = bool(subject) and subject == reminder_object(b.text)
        if 'clock_conflict' in labels and (identical or same_number or attachment or native):
            return 'review', 'time_conflict'
        if (labels & {'verified', 'day_only'} and identical
                and not fold(left.get('course')).strip() and not fold(right.get('course')).strip()):
            return 'review', 'dated_reminder'
        if labels & {'day_only', 'clock_conflict'}:
            if identical or same_number or attachment or native or thread or similar >= .35:
                return 'review', 'time_conflict'
            return 'different', 'title'
    if (same_day and not change and same_number and a.course.section != b.course.section
            and any(TITLE_SECTION.search(fold(e.get('title'))) for e in (left, right))):
        return 'review', 'section'
    if (not exact and course and same_day and not distinct and not change and a.numbers == b.numbers
            and (forwarded_subject(a, left) == core(b.text) or forwarded_subject(b, right) == core(a.text))):
        return 'same', 'forwarded_action'
    numbered_action = (not exact and same_day and not change and same_number and len(a.numbers) == 1
                       and a.numbers[0][0] in ACTION_UNITS and a.numbers[0][1].isdigit())
    if numbered_action:
        shape = {numbered_subject(a, left), numbered_subject(b, right)}
        if 'bare' in shape and 'topic' in shape:
            if distinct:
                return 'review', 'distinct_records'
            if (course and not recurring and a.role == 'deadline'
                    and left.get('content_type', 'task') == 'task'):
                return 'same', 'numbered_topic'
            return 'review', conflict or 'course_number'
        if 'bare' in shape and 'unknown' in shape:
            return 'review', 'action_scope'
    if not exact and course and same_day and a.clock and a.clock == b.clock and (a.reminder or b.reminder):
        obj = reminder_object(a.text)
        if (len(obj) >= 4 and not GENERIC.fullmatch(obj) and obj == reminder_object(b.text)
                and a.numbers == b.numbers and not change):
            if distinct:
                return 'review', 'distinct_records'
            return 'same', 'reminder_object'
    evidence = None
    if (same_day and not change and not distinct and (not exact or conflict)
            and (similar >= .25 or same_number or exact)):
        evidence = overlap_evidence(a, b)
        if evidence and diagnostics is not None:
            diagnostics.update(evidence)
        if evidence and evidence['supported'] and evidence['score'] >= MIN_OVERLAP:
            return 'same', 'action_overlap'
    if conflict:
        if exact or attachment or native or thread or (same_number and (same_day or change)) or similar >= .6:
            return 'review', conflict
        return 'different', 'title'
    if not exact:
        if attachment:
            # A single handout may list variants with a shared name. Avoid
            # overriding an unmatched qualifier on a near-identical subject.
            if numbered_action or (evidence and not evidence['covered'] and similar >= .60):
                return 'review', 'shared_source'
            if (course and same_day and a.numbers == b.numbers and not recurring
                    and not (ids and not native) and not change):
                return 'same', 'attachment_action'
            return 'review', 'shared_source'
        if (native or thread) and (similar >= .3 or change):
            return 'review', 'shared_source'
        if (same_day or change or course) and (similar >= .60 or (course and similar >= .35)):
            return 'review', 'similar_title'
        if (same_day or (course and change)) and same_number:
            return 'review', 'course_number'
        return 'different', 'title'
    if distinct:
        return 'review', 'distinct_records'
    if not change and not same_day and recurring:
        return 'review', 'recurrence_without_date'
    if native or attachment:
        return 'same', 'native_action' if native else 'attachment_action'
    specific = not GENERIC.fullmatch(a.text) and len(a.text) >= 4
    if change:
        if (course and (same_number or specific)) or (specific and len(a.text) >= 5) or thread:
            return 'same', 'change_target'
        return 'review', 'weak_reference'
    if named_event(a, b):
        return 'same', 'named_event'
    # An absent course and a common ordinal alone cannot identify a task.
    # Require corroboration from a second channel and the same exact minute.
    if (same_day and a.clock and a.clock == b.clock and same_number and (a.reminder or b.reminder)
            and bool(a.course.name) != bool(b.course.name) and not recurring
            and left.get('source') and right.get('source') and not scoped):
        return 'same', 'numbered_reminder'
    if same_day and ((course and (same_number or specific or LATIN_ID.fullmatch(a.text))) or (specific and len(a.text) >= 5)
                     or (thread and (same_number or specific))):
        return 'same', 'action_date'
    if (course and same_day and a.clock and a.clock == b.clock and not GENERIC.fullmatch(a.text)
            and (len(a.text) >= 3 or any(pattern.fullmatch(a.text) for pattern in DISTINCTIONS))):
        return 'same', 'action_time'
    return 'review', 'insufficient_context'
