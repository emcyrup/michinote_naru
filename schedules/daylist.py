"""
日ごとの一覧の共通部品（2026-11 事業所「成」の要望）。
連絡帳・日誌・実績記録票などの画面で「その日に来る予定の子だけを並べ、←→ で前の日・次の日へ送る」ために使う。
欠席になった子は一覧から消さず、下に分けて出す（背景をグレーに）。
"""
import datetime

from config.jp_holidays import holiday_name, holidays

from .models import ScheduledVisit

WEEK_JP = ['月', '火', '水', '木', '金', '土', '日']


def parse_day(value, default=None):
    """?date=2026-12-01 を日付に。読めなければきょう"""
    try:
        return datetime.date.fromisoformat(str(value or ''))
    except ValueError:
        return default or datetime.date.today()


def day_nav(day):
    """←→ と日付の見出しに使う値"""
    today = datetime.date.today()
    return {
        'day': day, 'today': today, 'is_today': day == today,
        'prev_day': day - datetime.timedelta(days=1), 'next_day': day + datetime.timedelta(days=1),
        'weekday': WEEK_JP[day.weekday()], 'holiday': holiday_name(day) or '',
        # カレンダー（includes/day_nav.html）の祝日の色：前の年から次の年まで
        'cal_holidays': sorted(d.isoformat() for y in (day.year - 1, day.year, day.year + 1) for d in holidays(y)),
    }


def cal_span(day):
    """カレンダーの印を出す期間（前は 4 か月ほど、先は 3 か月ほど）"""
    today = datetime.date.today()
    return min(day, today) - datetime.timedelta(days=124), max(day, today) + datetime.timedelta(days=92)


def isos(days):
    return sorted({d.isoformat() for d in days})


def visit_days(facility, start, end, child=None):
    """来所予定（欠席を除く）のある日"""
    qs = ScheduledVisit.objects.filter(facility=facility, date__range=(start, end)).exclude(status=ScheduledVisit.STATUS_ABSENT)
    if child is not None:
        qs = qs.filter(beneficiary=child)
    return set(qs.values_list('date', flat=True))


def day_visits(facility, day):
    """その日の来所予定を（来る子, 欠席の子）に分けて返す。どちらも名前（かな）順"""
    visits = list(ScheduledVisit.objects.filter(facility=facility, date=day)
                  .select_related('beneficiary')
                  .order_by('beneficiary__last_name_kana', 'beneficiary__first_name_kana', 'beneficiary_id'))
    coming = [v for v in visits if v.status != ScheduledVisit.STATUS_ABSENT]
    absent = [v for v in visits if v.status == ScheduledVisit.STATUS_ABSENT]
    return coming, absent
