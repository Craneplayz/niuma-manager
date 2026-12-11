"""Deterministic source-only drafts for the local UI. No transport or credentials."""
from datetime import date
import json
import re


SINGLE_ACTION = ('无需拆分', '不需拆分', '不拆分', '无需拆解', '不需要拆分', '单步', 'no_split')


def _decompose(data):
    passages = data['passages']
    text = '\n'.join(p['text'] for p in passages if p['label'] in ('任务', '说明'))
    answers = [turn['ref'] for turn in data['dialogue'] if turn['role'] == 'user']
    refs = [passages[0]['ref'], *answers[-1:]]
    result = dict(confidence=0.5, facts=refs, summary='本地合成示例，仅用于界面联调。')
    if '追问' in text and not answers:
        return dict(result, status='needs_clarification', questions=[dict(
            prompt='目前做到哪一步了？', why='只安排尚未完成的工作。', options=['尚未开始', '已有初稿'])])
    if any(word in text for word in SINGLE_ACTION):
        return dict(result, status='no_split', steps=[
            dict(title='核对并完成任务', outcome='已核对要求并完成操作', minutes=10, refs=refs)])
    steps = [('梳理要求', '列出交付清单', 10), ('完成初稿', '形成可检查的初稿', 30), ('逐项检查', '确认提交版本', 10)]
    if answers and '已有初稿' in passages[answers[-1]-1]['text']:
        steps = [('复核初稿', '记录需要修订的内容', 10), ('修订并检查', '确认提交版本', 20)]
    return dict(result, status='ready_to_plan', steps=[
        dict(title=title, outcome=outcome, minutes=minutes, refs=refs, after=[i] if i else [])
        for i, (title, outcome, minutes) in enumerate(steps)])


def _estimate(task):
    title = task['title']
    explicit = re.search(r'(?<![0-9])([1-9][0-9]{0,2})\s*分钟', title)
    if explicit:
        return int(explicit[1])
    if any(word in title for word in SINGLE_ACTION):
        return 10
    if any(word in title for word in ('论文', '报告', '项目')):
        return 90
    return 45


def _times(key, text, reference):
    match = re.search(r'(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}(?![0-9])', text)
    anchor = None
    if match:
        try:
            day = date.fromisoformat(match[0]).isoformat()
        except ValueError:
            return []
    else:
        days = reference.get('relative_days', {})
        anchor = next((word for word in ('大后天', '后天', '明天', '今天') if word in text and word in days), None)
        if not anchor:
            return []
        day = days[anchor]
    return [dict(span_id=key, kind='deadline', normalized=dict(
        value=day, precision='date', derivation='relative' if anchor else 'absolute',
        anchor=anchor, basis='按示例正文中的日期生成。'))]


def _text(data):
    # Select only evidence from the current record. The real compiler owns
    # quotations, IDs, time validation, course metadata and result contracts.
    reference = data.get('quick_reference') or {}
    spans = [(key, span['quote'].strip()) for key, span in data['evidence_catalog'].items()
             if span['input_id'] == data['input_id']]
    if not spans or '无任务' in spans[0][1]:
        return dict(tasks=[])
    drafts = []
    for key, text in spans[:5]:
        title = text.strip('。！？ ').strip()
        if not title:
            continue
        item = dict(title=title[:80], description='本地桩模型合成任务', prerequisites=[],
                    notice_type='create', target=None, course=None, evidence=[dict(span_id=key)],
                    times=_times(key, text, reference), review_reasons=[],
                    relevance=dict(state='current', reason='本地合成示例', evidence=[]))
        if reference.get('daily_windows'):
            item['repeat_window'] = next((word for word in reference['daily_windows'] if word in text), None)
        drafts.append(item)
    return dict(tasks=drafts)


class Client:
    options = dict(model='local-stub', endpoint='local-stub')

    def complete_json(self, instructions, payload, settings):
        data = json.loads(payload)
        result = (_decompose(data) if 'passages' in data else
                  dict(estimates={task['id']: _estimate(task) for task in data['tasks']}))
        return json.dumps(result, ensure_ascii=False)

    def generate(self, instructions, record_json, settings, attempt):
        return json.dumps(_text(json.loads(record_json)), ensure_ascii=False)
