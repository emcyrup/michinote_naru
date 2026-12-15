"""
実績記録票（2026-11 事業所「成」の要望）。
来所予定（ScheduledVisit）に、来た時刻・帰った時刻を持たせる。日ごとの一覧でまとめて入れ、子どもごとに 1 か月ぶんを見る。

- 時間は来所予定の actual_start / actual_end。入っていなければ、日誌の入室・退室時間を出す（二度入れなくてよいように）
- 時間を入れた日（きょうまで）は、状態が「予定」なら「来所」にする
- その日の日誌があれば、入室・退室時間も同じ値にそろえる（延長支援加算の計算に使うため）
"""
import calendar
import datetime

from .daylist import WEEK_JP, day_visits
from .models import ScheduledVisit


def parse_hm(value):
    """'16:00' を時刻に。空・読めないものは None"""
    value = (value or '').strip()
    if not value:
        return None
    try:
        return datetime.time.fromisoformat(value[:5])
    except ValueError:
        return None


def minutes_between(start, end):
    if not start or not end:
        return None
    m = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    return m if m > 0 else None


def fmt_minutes(m):
    """135 → '2:15'"""
    return '' if m is None else f'{m // 60}:{m % 60:02d}'


def _records(facility, child_ids, days):
    """日誌の入室・退室時間 {(利用者, 日): 日誌}"""
    from records.models import DailyRecord
    rows = DailyRecord.objects.filter(facility=facility, beneficiary_id__in=child_ids, date__in=days) \
        .only('id', 'beneficiary_id', 'date', 'entry_time', 'exit_time')
    return {(r.beneficiary_id, r.date): r for r in rows}


def _row(visit, record):
    start, end, from_journal = visit.actual_start, visit.actual_end, False
    if not start and not end and record is not None and (record.entry_time or record.exit_time):
        start, end, from_journal = record.entry_time, record.exit_time, True
    m = minutes_between(start, end)
    return {
        'visit': visit, 'beneficiary': visit.beneficiary, 'start': start, 'end': end,
        'from_journal': from_journal, 'minutes': m, 'length': fmt_minutes(m),
        'done': bool(start and end), 'partial': bool(start or end) and not (start and end),
        'absent': visit.status == ScheduledVisit.STATUS_ABSENT, 'warn': False,
    }


def _mark_absences(facility, rows):
    """
    欠席の行に、欠席時対応加算の選択（欠席時の対応の記録。family.AbsenceRecord）を付ける。
    'yes' → 実績記録票に【欠席】・'no' → 【−】・'' → まだ選んでいない
    """
    absent = [r for r in rows if r['absent']]
    if not absent:
        return
    from family.absence import addon_marks
    marks = addon_marks(facility, {r['visit'].beneficiary_id for r in absent}, {r['visit'].date for r in absent})
    for r in absent:
        r['addon'] = marks.get((r['visit'].beneficiary_id, r['visit'].date), '')


def day_rows(facility, day):
    """日ごとの一覧：（来る子, 欠席の子）。連絡帳を送ったのに時間が入っていない子には warn"""
    coming, absent = day_visits(facility, day)
    ids = [v.beneficiary_id for v in coming]
    recs = _records(facility, ids, [day])
    sent = set()
    if facility.use_family_page:
        from family.models import ContactBook
        sent = set(ContactBook.objects.filter(facility=facility, date=day, beneficiary_id__in=ids,
                                              status=ContactBook.STATUS_SENT).values_list('beneficiary_id', flat=True))
    rows = []
    for v in coming:
        r = _row(v, recs.get((v.beneficiary_id, day)))
        r['book_sent'] = v.beneficiary_id in sent
        r['warn'] = r['book_sent'] and not r['done']
        rows.append(r)
    absent_rows = [_row(v, None) for v in absent]
    _mark_absences(facility, absent_rows)
    # 利用日申請の「都合欠」の日は、実績記録票に載せない（欠席時対応加算を「該当」にした日は載せる）
    from .jisseki_rules import personal_off_days_all
    off = personal_off_days_all(facility, day)
    absent_rows = [r for r in absent_rows if not (r['visit'].beneficiary_id in off and r.get('addon') != 'yes')]
    # 記録変更の欄（提供形態・送迎・算定時間数・備考）
    from .jisseki_rules import day_details
    details = day_details(facility, day, [r['visit'] for r in rows], {r['visit'].pk: r['minutes'] for r in rows})
    for r in rows:
        r['x'] = details[r['visit'].pk]
        r['late'] = not r['done'] and day < datetime.date.today()          # 前の日までの入れ忘れは赤
    return rows, absent_rows


def set_times(facility, visits, start, end):
    """まとめて時間を入れる（start・end とも None なら消す）。入れた件数を返す"""
    from records.models import DailyRecord
    today = datetime.date.today()
    n = 0
    for v in visits:
        if v.facility_id != facility.pk or v.status == ScheduledVisit.STATUS_ABSENT:
            continue
        v.actual_start, v.actual_end = start, end
        fields = ['actual_start', 'actual_end', 'updated_at']
        if (start or end) and v.status == ScheduledVisit.STATUS_SCHEDULED and v.date <= today:
            v.status = ScheduledVisit.STATUS_ATTENDED
            fields.append('status')
        v.save(update_fields=fields)
        DailyRecord.objects.filter(facility=facility, beneficiary_id=v.beneficiary_id, date=v.date) \
            .update(entry_time=start, exit_time=end)
        n += 1
    return n


def check_times(start, end, raw_start='', raw_end=''):
    """入力の確かめ。問題があれば理由の文、無ければ ''"""
    if (raw_start or '').strip() and start is None:
        return '始まりの時間が読めません。'
    if (raw_end or '').strip() and end is None:
        return '終わりの時間が読めません。'
    if end and not start:
        return '始まりの時間を入れてください。'
    if start and end and end <= start:
        return '終わりの時間は、始まりより後にしてください。'
    return ''


def month_sheet(facility, child, year, month):
    """子ども 1 人の 1 か月ぶん：実績記録票に載る日（jisseki_rules.month_rows。利用日申請の「都合欠」は載せない）"""
    from . import jisseki_rules as rules
    first = datetime.date(year, month, 1)
    last = datetime.date(year, month, calendar.monthrange(year, month)[1])
    rows = rules.with_checks(child, rules.month_rows(facility, child, first, last))
    for r in rows:
        r['weekday'] = WEEK_JP[r['date'].weekday()]
        r['done'] = bool(r['start'] and r['end'])
        r['partial'] = bool(r['start'] or r['end']) and not r['done']
        r['missing'] = not r['absent'] and bool(r['problems'])
    used = [r for r in rows if not r['absent'] and (r['done'] or r['partial'])]
    total = sum(r['minutes'] or 0 for r in rows if not r['absent'])
    prev_m = first - datetime.timedelta(days=1)
    next_m = last + datetime.timedelta(days=1)
    return {
        'rows': rows, 'first': first, 'last': last, 'preschool': rules.is_preschool(child, first),
        'days_used': len(used), 'days_absent': sum(1 for r in rows if r['absent']),
        'days_absent_addon': sum(1 for r in rows if r['absent'] and r.get('addon') == 'yes'),
        'days_absent_unset': sum(1 for r in rows if r['absent'] and not r.get('addon')),
        'days_missing': sum(1 for r in rows if r['missing']), 'total': fmt_minutes(total) if total else '',
        'prev_month': prev_m, 'next_month': next_m, 'sign': rules.sign_of(child, year, month),
        # 日ごとの確認（保護者アプリ）：確認した日・確認のあとで中身が変わった日
        'days_checked': sum(1 for r in rows if r['checked']),
        'days_changed': sum(1 for r in rows if r['check'] and not r['checked']),
        'by_day': any(r['check'] for r in rows),
        'no_hours': not rules.hours_table(child, last) and not rules.plan_tables(child),
    }
