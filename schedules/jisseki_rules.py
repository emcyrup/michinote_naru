"""
実績記録票の決まり（2026-12 成の要望）。画面（日ごとの一覧・1 か月の表）と印刷（様式３・様式５）で同じものを使う。

- 載せる日：その月の来所予定の日（利用日申請どおり）。利用日申請で「都合欠」を選んだ日は載せない
- 様式：未就学の子は児童発達支援（様式３・提供形態の欄なし）、ほかは放課後等デイサービス（様式５）
- サービス提供の状況：欠席の日は、欠席時の対応の記録の「欠席時対応加算」で 該当＝「欠席」・該当しない＝「−」
- 提供形態（様式５だけ）：その日に決めた値。無ければ、土日祝・学校の長期休み（SchoolHoliday）は 2、ほかは 1
- 終わりの時間の目安：提供形態 1 の日は 18:00、2 の日は 16:00
- 算定時間数：個別支援計画の別表の提供時間（曜日ごとの開始〜終了。1 時間 40 分 → 1.67）。別表に時間の無い曜日は、
  手で入れた設定（CalcHours。いちばん新しい「この日から」のもの）
- 延長支援加算：入れた時間から自動。基本の時間（未就学は 5 時間。放デイは提供形態 1 が 3 時間・2 が 5 時間）を
  1 時間以上超えたら 2、2 時間以上で 3。1 と「なし」は、その日の「記録変更」で選ぶ
- 送迎：往 1・復 1。子どもの設定が「送迎なし」なら空。その日だけ変えたら（ride_manual）そのとおり
- 備考：欠席の日は欠席理由、来た日は参加費（予定の参加費・子どもの区分）、それとその日に書いた備考
- 入れ忘れ：時間が無い（その日まで）・欠席なのに欠席時対応加算を選んでいない
"""
import datetime

from config.jp_holidays import is_holiday

from .models import CalcHours, JissekiChildSetting, JissekiDayCheck, JissekiSign, SchoolHoliday, ScheduledVisit

DEFAULT_REMARKS = ['学校欠席', '代休']
END_WEEKDAY = datetime.time(18, 0)
END_HOLIDAY = datetime.time(16, 0)
PERSONAL_OFF_BODY = '利用日申請で「都合欠」を選びました'      # family.yotei.PERSONAL_OFF_BODY と同じ


# ---------------------------------------------------------------- 子どもの区分
def is_preschool(child, day):
    """未就学か（学年の欄が「未就学」なら未就学。学年が無ければ生年月日から、その日に小学校へ上がっているか）"""
    grade = getattr(child, 'grade', '') or ''
    if grade:
        return grade == 'pre'
    dob = getattr(child, 'date_of_birth', None)
    if not dob:
        return False
    # 4 月 1 日までに 6 歳になる子は、その年の 4 月に小学校へ上がる（4 月 1 日生まれは早生まれ）
    entry_year = dob.year + 6 if (dob.month, dob.day) <= (4, 1) else dob.year + 7
    return day < datetime.date(entry_year, 4, 1)


def child_setting(child):
    try:
        return child.jisseki_setting
    except JissekiChildSetting.DoesNotExist:
        return JissekiChildSetting(beneficiary=child)


# ---------------------------------------------------------------- 提供形態・終わりの時間
def holidays_between(facility, first, last, child=None):
    """学校の長期休みの日の集まり。全員の休みと、child を渡せばその子だけの休み（子どもごとの「休業日の設定」）"""
    from django.db.models import Q
    who = Q(beneficiary__isnull=True) | Q(beneficiary=child) if child is not None else Q(beneficiary__isnull=True)
    days = set()
    for h in SchoolHoliday.objects.filter(who, facility=facility, start__lte=last, end__gte=first):
        d = max(h.start, first)
        while d <= min(h.end, last):
            days.add(d)
            d += datetime.timedelta(days=1)
    return days


def holiday_kids(facility, day):
    """その日が長期休みの子：(全員が休みか, その日が休みの子の番号の集まり)"""
    rows = list(SchoolHoliday.objects.filter(facility=facility, start__lte=day, end__gte=day).values_list('beneficiary_id', flat=True))
    return (None in rows), {pk for pk in rows if pk is not None}


def auto_form(day, school_holidays):
    """自動の提供形態：土日祝・学校の長期休みは '2'、ほかは '1'"""
    return '2' if day.weekday() >= 5 or is_holiday(day) or day in school_holidays else '1'


def provide_form(visit, school_holidays):
    return visit.provide_form or auto_form(visit.date, school_holidays)


def default_end(form):
    return END_HOLIDAY if form == '2' else END_WEEKDAY


# ---------------------------------------------------------------- 算定時間数
def hours_table(child, last):
    """その子の算定時間数の設定（新しい順。last より後に始まるものは除く）"""
    return list(CalcHours.objects.filter(beneficiary=child, valid_from__lte=last).order_by('-valid_from'))


def calc_hours(table, day, plans=None):
    """その日の算定時間数（文字）。別表の提供時間（plans＝plan_tables の結果）が先、無ければ手で入れた設定"""
    minutes = plan_minutes(plans or [], day)
    if minutes:
        return fmt_hours(round(minutes / 60, 2))
    for row in table:
        if row.valid_from <= day:
            value = row.for_day(day)
            return fmt_hours(value)
    return ''


def fmt_hours(value):
    """2 → '2'・1.5 → '1.5'・1.67 → '1.67'"""
    if value is None:
        return ''
    s = f'{value:.2f}'.rstrip('0').rstrip('.')
    return s or '0'


# ---------------------------------------------------------------- 別表の提供時間（個別支援計画）
WEEK_KEYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']


def parse_clock(text):
    """'16時20分'・'16:20'・'16時'・'１６：２０' を、0 時からの分に。読めなければ None"""
    import re
    import unicodedata
    t = unicodedata.normalize('NFKC', str(text or '')).strip()
    m = re.fullmatch(r'(\d{1,2})\s*(?:時|:)\s*(\d{1,2})?\s*分?', t)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    return h * 60 + mi if h < 24 and mi < 60 else None


def fmt_clock(minutes):
    return f'{minutes // 60}時{minutes % 60:02d}分'


def weekly_minutes(weekly):
    """別表の提供時間（{'mon': {'start': '16時20分', 'end': '18時00分'}, …}）→ {曜日の番号: 分}（読めた曜日だけ）"""
    out = {}
    for i, key in enumerate(WEEK_KEYS):
        row = (weekly or {}).get(key) or {}
        s, e = parse_clock(row.get('start')), parse_clock(row.get('end'))
        if s is not None and e is not None and e > s:
            out[i] = e - s
    return out


def plan_tables(child):
    """
    その子の個別支援計画のうち、別表の提供時間が入っているもの：[{plan, start, end, minutes{曜日の番号: 分}}]
    （計画期間のはじめが新しい順。期間の無いものは後ろ）
    """
    from support_plans.models import SupportPlan
    out = []
    for plan in SupportPlan.objects.filter(beneficiary=child).select_related('draft').order_by('-created_at'):
        minutes = weekly_minutes((plan.form_extra or {}).get('weekly'))
        if not minutes:
            continue
        draft = getattr(plan, 'draft', None)
        out.append({'plan': plan, 'start': draft.period_start if draft else None, 'end': draft.period_end if draft else None,
                    'minutes': minutes})
    out.sort(key=lambda t: (t['start'] is None, -(t['start'].toordinal() if t['start'] else 0)))
    return out


def plan_for_day(plans, day):
    """その日に使う計画：計画期間に入るもの → 無ければ、はじめがその日以前でいちばん新しいもの → 無ければ、期間の無いもの"""
    for t in plans:
        if t['start'] and t['start'] <= day and (t['end'] is None or day <= t['end']):
            return t
    for t in plans:
        if t['start'] and t['start'] <= day:
            return t
    for t in plans:
        if t['start'] is None:
            return t
    return None


def plan_minutes(plans, day):
    t = plan_for_day(plans, day)
    return t['minutes'].get(day.weekday()) if t else None


# ---------------------------------------------------------------- 延長支援加算
EXTEND_BASE_SHORT = 180          # 放デイの登校日（提供形態 1）：3 時間
EXTEND_BASE_LONG = 300           # 未就学・放デイの土曜と学校休業日（提供形態 2）：5 時間
EXTEND_ADDON_NAMES = {'1': '延長支援加算（30分以上1時間未満）', '2': '延長支援加算（1時間以上2時間未満）', '3': '延長支援加算（2時間以上）'}


def auto_extend(minutes, form, preschool):
    """時間から決まる延長支援加算：基本の時間を 1 時間以上超えたら '2'、2 時間以上で '3'。ほかは ''（'1' は自動では付けない）"""
    if not minutes:
        return ''
    over = minutes - (EXTEND_BASE_LONG if preschool or form == '2' else EXTEND_BASE_SHORT)
    return '3' if over >= 120 else '2' if over >= 60 else ''


def extend(visit, minutes, form, preschool):
    """その日の延長支援加算（''・'1'・'2'・'3'）。その日だけ変えていれば（extend_manual）そのとおり"""
    if visit.status == ScheduledVisit.STATUS_ABSENT:
        return ''
    if visit.extend_manual:
        return '' if visit.extend_manual == '0' else visit.extend_manual
    return auto_extend(minutes, form, preschool)


def extend_of_visit(facility, visit):
    """来所予定 1 件の延長支援加算（請求の画面の候補に使う）。時間は実績、無ければ日誌の入室・退室"""
    from . import jisseki
    journal = jisseki._records(facility, [visit.beneficiary_id], [visit.date]).get((visit.beneficiary_id, visit.date))
    base = jisseki._row(visit, journal)
    holidays = holidays_between(facility, visit.date, visit.date, visit.beneficiary)
    return extend(visit, base['minutes'], provide_form(visit, holidays), is_preschool(visit.beneficiary, visit.date))


# ---------------------------------------------------------------- 送迎
def ride(visit, setting):
    """(往, 復)。欠席の日は空"""
    if visit.status == ScheduledVisit.STATUS_ABSENT:
        return False, False
    if visit.ride_manual:
        return visit.has_pickup, visit.has_dropoff
    if setting.no_transport:
        return False, False
    return True, True


def default_ride(setting):
    return (False, False) if setting.no_transport else (True, True)


# ---------------------------------------------------------------- 参加費・備考
def fees_between(facility, child, first, last):
    """{日: 参加費（円）}：その子に見せる予定の参加費（子どもの区分で選ぶ。0 や空は入れない）"""
    from family.models import DayEvent
    from family.yotei import child_group_ids
    gids = child_group_ids(child)
    book = child_setting(child).has_handbook
    out = {}
    for e in DayEvent.objects.filter(facility=facility, date__range=(first, last)).prefetch_related('groups').order_by('date', 'order'):
        if not (e.for_everyone or gids & {g.pk for g in e.group_list}):
            continue
        pre = is_preschool(child, e.date)
        field = ('fee_pre' if pre else 'fee_school') + ('_book' if book else '')
        fee = getattr(e, field)
        if fee and e.date not in out:
            out[e.date] = fee
    return out


def remark_options(facility):
    lines = [ln.strip() for ln in (getattr(facility, 'jisseki_remark_options', '') or '').splitlines() if ln.strip()]
    return lines or list(DEFAULT_REMARKS)


def absence_reasons(record):
    if record is None:
        return ''
    from family.absence import REASONS
    labels = dict(REASONS)
    return '・'.join(labels[k] for k in (record.reasons or []) if k in labels)


# ---------------------------------------------------------------- 1 か月ぶん
def personal_off_days(facility, child, first, last):
    """利用日申請で「都合欠」を選んだ日"""
    from family.models import FamilyMessage
    return set(FamilyMessage.objects.filter(facility=facility, beneficiary=child, kind=FamilyMessage.KIND_ABSENCE,
                                            target_date__range=(first, last), body=PERSONAL_OFF_BODY)
               .values_list('target_date', flat=True))


def personal_off_days_all(facility, day):
    """その日に利用日申請で「都合欠」を選んだ子の番号"""
    from family.models import FamilyMessage
    return set(FamilyMessage.objects.filter(facility=facility, kind=FamilyMessage.KIND_ABSENCE, target_date=day,
                                            body=PERSONAL_OFF_BODY).values_list('beneficiary_id', flat=True))


def month_rows(facility, child, first, last, today=None):
    """
    実績記録票の行（日付の順）：[{visit, date, absent, state, form, start, end, from_journal, hours, pickup, dropoff,
    remark, addon, record, problems[]}]
    """
    from family.models import AbsenceRecord

    from . import jisseki
    today = today or datetime.date.today()
    visits = list(ScheduledVisit.objects.filter(facility=facility, beneficiary=child, date__range=(first, last))
                  .select_related('beneficiary').order_by('date'))
    records = {r.date: r for r in AbsenceRecord.objects.filter(facility=facility, beneficiary=child, date__range=(first, last))}
    off = personal_off_days(facility, child, first, last)
    holidays = holidays_between(facility, first, last, child)
    table = hours_table(child, last)
    plans = plan_tables(child)
    preschool = is_preschool(child, first)
    setting = child_setting(child)
    fees = fees_between(facility, child, first, last)
    journals = jisseki._records(facility, [child.pk], [v.date for v in visits])
    rows = []
    for v in visits:
        rec = records.get(v.date)
        absent = v.status == ScheduledVisit.STATUS_ABSENT
        if absent and v.date in off and not (rec and rec.addon == AbsenceRecord.ADDON_YES):
            continue                                            # 利用日申請の「都合欠」は載せない
        base = jisseki._row(v, journals.get((child.pk, v.date)))
        addon = rec.addon if rec else ''
        pickup, dropoff = ride(v, setting)
        form = provide_form(v, holidays)
        remarks = []
        if absent:
            reasons = absence_reasons(rec)
            if reasons:
                remarks.append(reasons)
        elif fees.get(v.date):
            remarks.append(f'参加費{fees[v.date]:,}円')
        if v.remark:
            remarks.append(v.remark)
        problems = []
        if absent and not addon:
            problems.append('欠席時対応加算が未選択')
        elif not absent and v.date <= today and not base['done']:
            problems.append('終わりの時間が未入力' if base['partial'] else '時間が未入力')
        rows.append({
            'visit': v, 'date': v.date, 'absent': absent, 'record': rec, 'addon': addon,
            'state': ('欠席' if addon == AbsenceRecord.ADDON_YES else '−' if addon == AbsenceRecord.ADDON_NO else '') if absent else '',
            'form': '' if absent else form, 'auto_form': auto_form(v.date, holidays), 'form_changed': bool(v.provide_form),
            'start': None if absent else base['start'], 'end': None if absent else base['end'],
            'from_journal': base['from_journal'], 'minutes': base['minutes'], 'length': base['length'],
            'hours': '' if absent else calc_hours(table, v.date, plans),
            'extend': extend(v, base['minutes'], form, preschool),
            'auto_extend': '' if absent else auto_extend(base['minutes'], form, preschool), 'extend_changed': bool(v.extend_manual),
            'pickup': pickup, 'dropoff': dropoff, 'ride_changed': v.ride_manual,
            'remark': '／'.join(remarks), 'own_remark': v.remark, 'problems': problems,
            'default_end': default_end(form),
        })
    return rows


# ---------------------------------------------------------------- 保護者の確認（月ごと。保護者アプリから）
def sign_of(child, year, month):
    return JissekiSign.objects.filter(beneficiary=child, year=year, month=month).first()


def sign_month(facility, child, year, month, name, account=None):
    """その月の実績記録票を保護者が確認した（名前を入れる）。同じ月にもう一度なら上書き"""
    name = (name or '').strip()[:40]
    if not name:
        raise ValueError('名前が空です。')
    sign, _ = JissekiSign.objects.update_or_create(
        beneficiary=child, year=year, month=month,
        defaults={'facility': facility, 'name': name, 'account': account})
    return sign


def unsign_month(child, year, month):
    return JissekiSign.objects.filter(beneficiary=child, year=year, month=month).delete()[0]


# ---------------------------------------------------------------- 保護者の確認（日ごと）
# 行の中身のうち、保護者が見て確かめるもの。どれかが変わると、その日は「未確認」に戻る
DIGEST_FIELDS = ('date', 'absent', 'state', 'form', 'start', 'end', 'hours', 'extend', 'pickup', 'dropoff', 'remark')


def row_digest(row):
    """month_rows の 1 行の中身の要約（64 文字）。確認したあとで中身が変わったかを見るのに使う"""
    import hashlib
    values = []
    for key in DIGEST_FIELDS:
        v = row.get(key)
        values.append(v.isoformat() if hasattr(v, 'isoformat') else str(v if v is not None else ''))
    return hashlib.sha256('\x1f'.join(values).encode()).hexdigest()


def day_checks(child, first, last):
    """{日付: JissekiDayCheck}（その期間に保護者が確認した日）"""
    return {c.date: c for c in JissekiDayCheck.objects.filter(beneficiary=child, date__range=(first, last))}


def with_checks(child, rows):
    """
    month_rows の行に、保護者の確認を付ける（行をそのまま書き換えて返す）。
      row['check']   … その日の JissekiDayCheck（無ければ None）
      row['checked'] … 確認したあと中身が変わっていなければ True（変わったら False＝もう一度確かめてもらう）
    """
    if not rows:
        return rows
    dates = [r['date'] for r in rows]
    checks = day_checks(child, min(dates), max(dates))
    for r in rows:
        c = checks.get(r['date'])
        r['check'] = c
        r['checked'] = bool(c and c.digest == row_digest(r))
    return rows


def check_days(facility, child, rows, name, account=None):
    """
    保護者が、見えている行（month_rows の行。見せた行だけを渡す）を確認した。日ごとに名前と中身の要約を残す。
    同じ日にもう一度なら上書き。月の確認（JissekiSign）も、その月の分を同じ名前で入れておく（職員の画面の「保護者の確認」）。
    戻り値は確認した日の数。名前が空なら ValueError
    """
    from django.db import transaction
    name = (name or '').strip()[:40]
    if not name:
        raise ValueError('名前が空です。')
    with transaction.atomic():
        for r in rows:
            JissekiDayCheck.objects.update_or_create(
                beneficiary=child, date=r['date'],
                defaults={'facility': facility, 'name': name, 'digest': row_digest(r), 'account': account})
        for year, month in sorted({(r['date'].year, r['date'].month) for r in rows}):
            sign_month(facility, child, year, month, name, account)
    return len(rows)


def uncheck_days(child, dates):
    """日ごとの確認を消す（職員が取り消すときなど）。戻り値は消した数"""
    return JissekiDayCheck.objects.filter(beneficiary=child, date__in=list(dates)).delete()[0]


# ---------------------------------------------------------------- 日ごとの一覧（記録変更）
def day_details(facility, day, visits, minutes=None):
    """
    {来所予定の番号: {form, auto_form, form_changed, preschool, pickup, dropoff, ride_changed, hours, own_remark, fee,
    extend, auto_extend, extend_manual}}。minutes＝{来所予定の番号: 入れた時間の分}（延長支援加算に使う）
    """
    everyone_off, kids_off = holiday_kids(facility, day)
    minutes = minutes or {}
    out = {}
    for v in visits:
        child = v.beneficiary
        holidays = {day} if everyone_off or child.pk in kids_off else set()
        setting = child_setting(child)
        pickup, dropoff = ride(v, setting)
        fee = fees_between(facility, child, day, day).get(day)
        form, preschool = provide_form(v, holidays), is_preschool(child, day)
        out[v.pk] = {
            'form': form, 'auto_form': auto_form(day, holidays), 'form_changed': bool(v.provide_form),
            'preschool': preschool, 'pickup': pickup, 'dropoff': dropoff, 'ride_changed': v.ride_manual,
            'no_transport': setting.no_transport, 'hours': calc_hours(hours_table(child, day), day, plan_tables(child)),
            'own_remark': v.remark, 'fee': fee,
            'extend': extend(v, minutes.get(v.pk), form, preschool), 'auto_extend': auto_extend(minutes.get(v.pk), form, preschool),
            'extend_manual': v.extend_manual,
        }
    return out


def save_details(facility, visit, data):
    """
    記録変更の欄（提供形態・送迎・備考）を保存する。自動の値と同じなら「変えていない」にもどす。変わったら True。
    data：request.POST（form＝''／'1'／'2'・pickup・dropoff＝'1' か無し・remark・extend＝''（自動）／'0'（なし）／'1'〜'3'）
    """
    holidays = holidays_between(facility, visit.date, visit.date, visit.beneficiary)
    form = data.get('form', '')
    form = form if form in ('1', '2') else ''
    if form == auto_form(visit.date, holidays):
        form = ''
    pickup, dropoff = bool(data.get('pickup')), bool(data.get('dropoff'))
    manual = (pickup, dropoff) != default_ride(child_setting(visit.beneficiary))
    remark = (data.get('remark') or '').strip()[:ScheduledVisit._meta.get_field('remark').max_length]
    ext = data.get('extend', '')
    ext = ext if ext in ('0', '1', '2', '3') else ''
    before = (visit.provide_form, visit.ride_manual, visit.has_pickup if visit.ride_manual else None,
              visit.has_dropoff if visit.ride_manual else None, visit.remark, visit.extend_manual)
    after = (form, manual, pickup if manual else None, dropoff if manual else None, remark, ext)
    if before == after:
        return False
    visit.provide_form, visit.ride_manual, visit.remark, visit.extend_manual = form, manual, remark, ext
    if manual:
        visit.has_pickup, visit.has_dropoff = pickup, dropoff
    visit.save(update_fields=['provide_form', 'ride_manual', 'has_pickup', 'has_dropoff', 'remark', 'extend_manual', 'updated_at'])
    return True


# ---------------------------------------------------------------- 入れ忘れ（事業所の 1 か月ぶん）
def month_problems(facility, first, until):
    """
    first から until（ふつうは前の日）までの入れ忘れ：[{child, date, text}]（日付の順）。
    時間が無い（日誌にも無い）来所予定・欠席時対応加算を選んでいない欠席（「都合欠」で記録の無い日は除く）
    """
    from family.models import AbsenceRecord
    from records.models import DailyRecord
    if until < first:
        return []
    visits = list(ScheduledVisit.objects.filter(facility=facility, date__range=(first, until))
                  .filter(beneficiary__status='active')
                  .select_related('beneficiary').order_by('date', 'beneficiary__last_name_kana', 'beneficiary__first_name_kana'))
    journal = {(r.beneficiary_id, r.date) for r in DailyRecord.objects.filter(
        facility=facility, date__range=(first, until), entry_time__isnull=False, exit_time__isnull=False).only('beneficiary_id', 'date')}
    addons = {(b, d): a for b, d, a in AbsenceRecord.objects.filter(facility=facility, date__range=(first, until))
              .values_list('beneficiary_id', 'date', 'addon')}
    from family.models import FamilyMessage
    off = set(FamilyMessage.objects.filter(facility=facility, kind=FamilyMessage.KIND_ABSENCE, target_date__range=(first, until),
                                           body=PERSONAL_OFF_BODY).values_list('beneficiary_id', 'target_date'))
    out = []
    for v in visits:
        key = (v.beneficiary_id, v.date)
        if v.status == ScheduledVisit.STATUS_ABSENT:
            if key in off and addons.get(key) != AbsenceRecord.ADDON_YES:
                continue                                        # 利用日申請の「都合欠」は実績記録票に載せない
            if not addons.get(key):
                out.append({'child': v.beneficiary, 'date': v.date, 'text': '欠席時対応加算が未選択', 'absent': True})
        elif not (v.actual_start and v.actual_end) and key not in journal:
            out.append({'child': v.beneficiary, 'date': v.date,
                        'text': '終わりの時間が未入力' if v.actual_start else '時間が未入力', 'absent': False})
    return out
