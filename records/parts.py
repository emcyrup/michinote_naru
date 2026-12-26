"""
日誌を、自由時間と活動時間に分けて書く（2026-12-28 成の要望）。

日誌は 1 人 1 日 1 件。同じ日の 2 つ目（もう片方の時間）は、新しい日誌にせず、
はじめの日誌の文に【自由時間】【活動時間】の見出しを付けて足す（連絡帳と同じ書き方）。
"""
import re

PARTS = ('自由時間', '活動時間')
TEXT_FIELDS = ('activity_aim', 'activity_reflection', 'observation_memo', 'support_memo', 'reaction_memo',
               'observation_text', 'support_text', 'reaction_text', 'parent_message_draft')
DOMAIN_FIELDS = ('domain_health_life', 'domain_motor_sensory', 'domain_cognition_behavior', 'domain_language_comm', 'domain_social')


def clean(value):
    return value if value in PARTS else ''


def put(now, part, text):
    """いまの文 now に、【part】の見出しで text を入れる。同じ見出しがあれば、そこだけ置きかえる"""
    now, text = (now or '').rstrip(), (text or '').strip()
    if not text:
        return now
    head = f'【{part}】'
    at = now.find(head)
    if at < 0:
        return (now + '\n\n' if now else '') + head + '\n' + text
    rest = now[at + len(head):]
    m = re.search(r'\n\s*【[^】\n]+】', rest)
    return now[:at] + head + '\n' + text + ('\n\n' + rest[m.start():].lstrip() if m else '')


def merge(record, part, new):
    """もうある日誌 record に、new（フォームから作った値）を part の見出しで足した値を返す"""
    out = {k: put(getattr(record, k), part, new.get(k, '')) for k in TEXT_FIELDS}
    names = [n for n in (record.activity_name, new.get('activity_name', '')) if n]
    out['activity_name'] = '／'.join(dict.fromkeys(names))[:100]
    seen = {v.get('text') for v in record.activity_viewpoints or [] if isinstance(v, dict)}
    out['activity_viewpoints'] = list(record.activity_viewpoints or []) + [
        v for v in new.get('activity_viewpoints') or [] if not isinstance(v, dict) or v.get('text') not in seen]
    for k in DOMAIN_FIELDS:
        out[k] = bool(getattr(record, k) or new.get(k))
    if new.get('status'):
        out['status'] = new['status']
    return out
