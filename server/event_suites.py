"""Deterministic synthetic fixtures. No matcher imports, predictions or sample files."""
import argparse
from datetime import date, timedelta
import json

# Separate renderers and vocabularies for the two evaluations. Identities
# are assigned by construction, never inferred from the resulting text.
PAIR_TOPICS = (
    'Wavelet Reconstruction', 'Spectral Leakage', '相位展开', '滤波器结构',
    '音高与节奏', 'Amplitude Modulation', '高频噪声', 'Envelope Tracking',
    '深水回声', 'Spatial Sampling', '声道建模', 'Echo Cancellation',
)
WORK_TOPICS = (
    '冰川地貌', '林冠郁闭度', '草甸群落', '季风环流',
    '河口盐度', '红树林演替', '海岸侵蚀', '珊瑚礁生态',
    'Rainfall Gradients', 'Wind Erosion', 'Tidal Dynamics', 'Volcanic Soils',
)


def pairs():
    rows = []
    for i, topic in enumerate(PAIR_TOPICS):
        n = i + 1
        zh = tuple('一二三四五六七八九十') + ('十一', '十二')
        day = date(2036, 2, 25) + timedelta(days=i)
        stamp = str(day - timedelta(days=1)) + 'T16:50:00Z'
        due = str(day) if i % 2 else dict(date=str(day), precision='date')
        left = dict(course='数字信号处理', due=due, source='teaching_web', native_id=f'unit-{n}')
        right = dict(course='DSP', due=stamp, source='email', thread_id=f'mail-{n}')
        bare = f'实验{zh[i]}'
        full = f'LAB #{n:02} — {topic}'

        def add(group, x, y, *, same, a=left, b=right):
            rows.append(dict(id=f'{group}.{n}', left=dict(a, title=x), right=dict(b, title=y),
                             expected='same' if same else 'different'))

        add('topic', bare, full, same=True)
        add('mixed', f'{topic}（第{zh[i]}次测验）', f'Quiz{n}', same=True)
        add('wrapped', f'【温馨提示】{bare} 今天中午前交！', f'Re: Fw: {full}（还剩两天）', same=True)
        add('reverse', f'第{zh[i]}次作业 / {topic}', f'再次提醒：Assignment {n} 明晚截止', same=True)
        noun = f'{topic}选题意向'
        prefix = f'{day.month}月{day.day}日'
        add('no-course', noun, f'请于{prefix}前提交《{noun}》', same=True,
            a=dict(left, course=None), b=dict(right, course=''))
        add('partial', bare, full, same=True, b=dict(right, course=None))
        add('number', bare, f'Lab{n + 1} — {topic}', same=False)
        add('unit', bare, f'Problem Set {n}: {topic}', same=False)
        add('course', bare, full, same=False, b=dict(right, course='高级英语'))
        add('term', bare, full, same=False, a=dict(left, course='2035秋 数字信号处理'),
            b=dict(right, course='2036春 DSP'))
        add('section', bare, full, same=False, a=dict(left, course='数字信号处理 3班'),
            b=dict(right, course='DSP 5班'))
        add('phase', full+' 初稿', full+' 终稿', same=False)
        add('deliverable', bare, full + (' 设计文档' if i % 2 else ' (poster)'), same=False)
        add('attempt', bare, f'{full} 第二次提交', same=False)
        add('other-topic', full, f'Lab {n} — {PAIR_TOPICS[i - 1]}', same=False)
        add('role', f'{topic}公开课报名', f'参加{topic}公开课', same=False)
        add('session', f'{topic}讲坛', f'{topic}讲坛', same=False,
            a=dict(left, due=f'{day}T13:20:00+08:00'))
        add('notice', bare, full, same=False, b=dict(right, content_type='notice'))
    return dict(contract_version='same-event/0.1', cases=rows)


def workspaces():
    rows = []
    for i, topic in enumerate(WORK_TOPICS):
        n = i + 14
        day = date(2037, 12, n)
        base = dict(course='自然地理调查', due=str(day), source='manual')
        mail = dict(base, due=f'{day}T23:59:00+08:00', source='email')
        bare = f'第 {n} 次实验'
        subject = f'转发：Lab No. {n} / {topic}，请按时提交'
        other = f'实验{n}：{WORK_TOPICS[i-1]}'

        def event(key, title, action=base, **fields):
            return dict(identity=key, action=dict(action, title=title, **fields))

        def add(group, *events, mode='query'):
            rows.append(dict(id=f'{group}.{n}', mode=mode, events=events))

        a, b = event('one', bare), event('one', subject, mail)
        c = event('two', f'第{n + 1}次实验')
        d = event('three', other)
        e = event('four', bare, course='环境伦理')
        form = f'{topic}调查许可'
        f = event('permit', form, course='')
        g = event('permit', f'{form}（截止日期为{day}）', mail, course=None)
        add('simple', a, b)
        add('reverse', b, a)
        add('no-course', f, g)
        add('competition', c, e, a, b)
        add('tie', d, b, a)
        add('absent', c, e, b)
        add('separate', a, event('attachment', f'{bare} 附件', mail))
        add('other-topic', b, d)
        add('mixed', a, b, e, mode='arrival')
        add('repeat', a, b, event('one', f'催交：实验{n}', source='wechat'), c, mode='arrival')
        add('phrase', f, c, g, mode='arrival')
        add('conflict', b, d, e, mode='arrival')
    return dict(contract_version='same-event-workspace/0.1', scenarios=rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', action='store_true')
    print(json.dumps(workspaces() if parser.parse_args().workspace else pairs(), ensure_ascii=False))
