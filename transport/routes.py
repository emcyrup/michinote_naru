"""
便ごとの配車（来所予定で動く事業所）。

曜日ごとの送迎パターン（RoutePattern：便 = 車両 × 運転手 × 乗る子と時刻）→「この月に適応」で、その曜日の日すべてに
その日の便（DayRoute）として写す → 日ごとに直す。
日ごとの一覧では、便に乗っているのに来所予定の無い子・欠席の子、いつもと時刻の違う子、送迎があるのに便に乗っていない子に印を付ける。
"""
import calendar
import datetime

from beneficiaries.models import Beneficiary
from schedules.models import ScheduledVisit

from .models import (DIRECTION_DROPOFF, DIRECTION_LABELS, DIRECTION_PICKUP, DIRECTIONS, DayRoute, DayRouteStop, Driver,
                     RoutePattern, RoutePatternStop, TransportProfile, Vehicle)

WEEK_JP = ['月', '火', '水', '木', '金', '土', '日']
WEEKDAY_FIELDS = ['weekday_mon', 'weekday_tue', 'weekday_wed', 'weekday_thu', 'weekday_fri', 'weekday_sat']


def parse_hm(value):
    value = (value or '').strip()
    if not value:
        return None
    try:
        return datetime.time.fromisoformat(value[:5])
    except ValueError:
        return None


def to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def children(facility):
    return Beneficiary.objects.filter(facility=facility, status=Beneficiary.STATUS_ACTIVE) \
        .order_by('last_name_kana', 'first_name_kana', 'pk')


def masters(facility):
    return {'vehicles': list(Vehicle.objects.filter(facility=facility, is_active=True)),
            'drivers': list(Driver.objects.filter(facility=facility, is_active=True))}


def default_stop(child, direction, weekday=None, profile=None):
    """
    便に足すときに最初に入れる時刻と場所（2026-12 成：学校の下校時刻・住所とつなぐ）。
      時刻：その子の送迎の設定の時刻。無ければ、迎えは学校の下校時刻（その曜日の設定 → 既定）
      場所：その子の送迎の設定の場所。無ければ、迎えは学校の名前、送りは「自宅」（住所があるとき）
    """
    t = profile.time(direction) if profile else None
    place = profile.place(direction) if profile else ''
    school = child.school if child.school_id else None
    if direction == DIRECTION_PICKUP and school:
        if t is None:
            t = (getattr(school, school.WEEKDAY_FIELDS[weekday]) if weekday is not None and weekday < 5 else None) or school.dismissal_time
        place = place or school.name
    elif direction == DIRECTION_DROPOFF and not place and child.address:
        place = '自宅'
    return t, (place or '')[:100]


def rider_rows(facility, direction, stops=None, weekday=None, day=None):
    """
    便に乗る子を選ぶ表の行。在籍中の子の全員（その曜日が契約曜日の子・その日に来る子を上に）。
    stops：いま乗っている子 {利用者 ID: 便に乗る子の行}
    """
    stops = stops or {}
    profiles = {p.beneficiary_id: p for p in TransportProfile.objects.filter(beneficiary__facility=facility)}
    visits = {}
    if day is not None:
        visits = {v.beneficiary_id: v for v in ScheduledVisit.objects.filter(facility=facility, date=day)}
    rows = []
    wd = day.weekday() if day is not None else weekday
    for b in children(facility).select_related('school'):
        s, p, v = stops.get(b.pk), profiles.get(b.pk), visits.get(b.pk)
        d_time, d_place = default_stop(b, direction, wd, p)
        regular = bool(weekday is not None and weekday < 6 and getattr(b, WEEKDAY_FIELDS[weekday], False))
        coming = bool(v and v.status != ScheduledVisit.STATUS_ABSENT)
        rows.append({
            'beneficiary': b, 'on': s is not None, 'time': s.time if s else None, 'place': s.place if s else '',
            'no': (s.order + 1) if s else '',
            'default_time': d_time, 'default_place': d_place,
            'regular': regular, 'coming': coming, 'absent': bool(v and not coming), 'has_visit': v is not None,
        })
    rows.sort(key=lambda r: (not r['on'], r['no'] or 0, not (r['coming'] or r['regular'])))
    return rows


def _read_route(facility, post):
    """便の画面から届いた値を整える → (値, 乗る子の並び, 問題の文)"""
    name = (post.get('name') or '').strip()[:RoutePattern.NAME_MAX]
    vehicle = Vehicle.objects.filter(facility=facility, pk=to_int(post.get('vehicle'), -1)).first()
    driver = Driver.objects.filter(facility=facility, pk=to_int(post.get('driver'), -1)).first()
    ids = {b.pk for b in children(facility)}
    riders = []
    for raw in post.getlist('riders'):
        pk = to_int(raw)
        if pk in ids:
            riders.append({'pk': pk, 'time': parse_hm(post.get(f't_{pk}')), 'place': (post.get(f'p_{pk}') or '').strip()[:100],
                           'no': to_int(post.get(f'o_{pk}'))})
    # 並び：順番の数を入れてあればその順（2026-12 成：選んだ順に行程へ並べる）。無い子は、時刻の早い順でそのあと
    riders.sort(key=lambda r: (r['no'] is None or r['no'] < 1, r['no'] or 0, r['time'] is None, r['time'] or datetime.time(0, 0)))
    problem = '' if name else '便の名前を入れてください（例：1便）。'
    return {'name': name, 'vehicle': vehicle, 'driver': driver, 'depart_time': parse_hm(post.get('depart_time')),
            'attendant': (post.get('attendant') or '').strip()[:50]}, riders, problem


def save_pattern(facility, post, pattern=None, weekday=0, direction=DIRECTION_PICKUP):
    values, riders, problem = _read_route(facility, post)
    if problem:
        return None, problem
    if pattern is None:
        pattern = RoutePattern(facility=facility, weekday=weekday, direction=direction,
                               order=RoutePattern.objects.filter(facility=facility, weekday=weekday, direction=direction).count())
    for k, v in values.items():
        setattr(pattern, k, v)
    pattern.save()
    pattern.stops.all().delete()
    RoutePatternStop.objects.bulk_create([RoutePatternStop(pattern=pattern, beneficiary_id=r['pk'], time=r['time'], place=r['place'], order=i)
                                          for i, r in enumerate(riders)])
    return pattern, ''


def save_day_route(facility, post, route=None, day=None, direction=DIRECTION_PICKUP):
    values, riders, problem = _read_route(facility, post)
    if problem:
        return None, problem
    usual, actual = {}, {}
    if route is None:
        route = DayRoute(facility=facility, date=day, direction=direction,
                         order=DayRoute.objects.filter(facility=facility, date=day, direction=direction).count())
    else:
        usual = {s.beneficiary_id: s.usual_time for s in route.stops.all()}
        actual = {s.beneficiary_id: s.actual_time for s in route.stops.all()}
    for k, v in values.items():
        setattr(route, k, v)
    route.note = (post.get('note') or '').strip()[:100]
    route.save()
    # その日だけ足した子の「いつもの時刻」は、利用者の送迎の設定の目安の時刻
    profiles = {p.beneficiary_id: p.time(route.direction) for p in TransportProfile.objects.filter(beneficiary_id__in=[r['pk'] for r in riders])}
    route.stops.all().delete()
    DayRouteStop.objects.bulk_create([DayRouteStop(route=route, beneficiary_id=r['pk'], time=r['time'], place=r['place'], order=i,
                                                   usual_time=usual.get(r['pk']) or profiles.get(r['pk']), actual_time=actual.get(r['pk']))
                                      for i, r in enumerate(riders)])
    return route, ''


def weekday_board(facility, weekday):
    """曜日のパターンの一覧：[(迎え／送り, 見出し, [便…])]"""
    patterns = list(RoutePattern.objects.filter(facility=facility, weekday=weekday).select_related('vehicle', 'driver')
                    .prefetch_related('stops__beneficiary'))
    out = []
    for direction, label in DIRECTIONS:
        rows = []
        for p in patterns:
            if p.direction != direction:
                continue
            stops = list(p.stops.all())
            p.stop_list = stops
            p.over = bool(p.vehicle and p.vehicle.capacity and len(stops) > p.vehicle.capacity)
            rows.append(p)
        out.append({'direction': direction, 'label': label, 'routes': rows})
    return out


def pattern_counts(facility):
    """曜日ごとの便の数（タブに出す）"""
    counts = [0] * 7
    for wd in RoutePattern.objects.filter(facility=facility).values_list('weekday', flat=True):
        counts[wd] += 1
    return counts


def closed_days(facility, first, last):
    try:
        from family.models import DayEvent
        return set(DayEvent.objects.filter(facility=facility, date__range=(first, last), is_closed=True).values_list('date', flat=True))
    except Exception:  # noqa: BLE001
        return set()


def apply_month(facility, year, month, overwrite=False, start=None):
    """
    曜日のパターンを、その月の日に写す。もう便のある日（迎え／送りごと）はそのまま（overwrite なら作り直す）。
    休業日には写さない。start を渡すと、その日からあとだけ（過ぎた日の配車を変えないため）。(写した日数, 作った便の数) を返す
    """
    first = datetime.date(year, month, 1)
    last = datetime.date(year, month, calendar.monthrange(year, month)[1])
    patterns = {}
    for p in RoutePattern.objects.filter(facility=facility).prefetch_related('stops'):
        patterns.setdefault((p.weekday, p.direction), []).append(p)
    if not patterns:
        return 0, 0
    closed = closed_days(facility, first, last)
    have = set(DayRoute.objects.filter(facility=facility, date__range=(first, last)).values_list('date', 'direction'))
    days, made = set(), 0
    day = max(first, start) if start else first
    while day <= last:
        for direction, _ in DIRECTIONS:
            todo = patterns.get((day.weekday(), direction))
            if not todo or day in closed:
                continue
            if (day, direction) in have:
                if not overwrite:
                    continue
                DayRoute.objects.filter(facility=facility, date=day, direction=direction).delete()
            for i, p in enumerate(todo):
                r = DayRoute.objects.create(facility=facility, date=day, direction=direction, name=p.name, vehicle=p.vehicle,
                                            driver=p.driver, depart_time=p.depart_time, attendant=p.attendant, order=i, pattern=p)
                DayRouteStop.objects.bulk_create([DayRouteStop(route=r, beneficiary_id=s.beneficiary_id, time=s.time, place=s.place,
                                                               usual_time=s.time, order=s.order) for s in p.stops.all()])
                made += 1
            days.add(day)
        day += datetime.timedelta(days=1)
    return len(days), made


def day_board(facility, day):
    """
    その日の配車の一覧。便ごとに乗る子を並べ、次の印を付ける：
      no_visit＝便に乗っているのに来所予定が無い／absent＝欠席／changed＝いつもと時刻が違う
    unassigned＝その日に来て送迎があるのに、どの便にも乗っていない子
    """
    visits = {v.beneficiary_id: v for v in ScheduledVisit.objects.filter(facility=facility, date=day).select_related('beneficiary')}
    routes = list(DayRoute.objects.filter(facility=facility, date=day).select_related('vehicle', 'driver')
                  .prefetch_related('stops__beneficiary'))
    profiles = {p.beneficiary_id: p for p in TransportProfile.objects.filter(beneficiary_id__in=list(visits))}
    notes = parent_notes(facility, day)
    sections, alerts = [], 0
    for direction, label in DIRECTIONS:
        rows, riding = [], set()
        for r in routes:
            if r.direction != direction:
                continue
            stops = []
            for s in r.stops.all():
                v = visits.get(s.beneficiary_id)
                s.no_visit = v is None
                s.absent = bool(v and v.status == ScheduledVisit.STATUS_ABSENT)
                s.changed = s.time_changed
                s.parent_notes = notes.get(s.beneficiary_id, []) if direction == DIRECTION_PICKUP else []
                if s.no_visit or s.absent:
                    alerts += 1
                riding.add(s.beneficiary_id)
                stops.append(s)
            r.stop_list = stops
            r.riders = sum(1 for s in stops if not (s.no_visit or s.absent))
            r.over = bool(r.vehicle and r.vehicle.capacity and r.riders > r.vehicle.capacity)
            rows.append(r)
        unassigned = []
        for b_id, v in visits.items():
            if v.status == ScheduledVisit.STATUS_ABSENT or b_id in riding:
                continue
            p = profiles.get(b_id)
            wants = (v.has_pickup if direction == DIRECTION_PICKUP else v.has_dropoff) or bool(p and p.has(direction))
            if wants:
                unassigned.append(v.beneficiary)
        unassigned.sort(key=lambda b: (b.last_name_kana, b.first_name_kana, b.pk))
        # 同じ子が迎え・送りの両方に出るので、写しに付ける（保護者の時間変更の連絡は、迎えの側にだけ出す）
        import copy
        unassigned = [copy.copy(b) for b in unassigned]
        for b in unassigned:
            b.pickup_notes = notes.get(b.pk, []) if direction == DIRECTION_PICKUP else []
        sections.append({'direction': direction, 'label': label, 'routes': rows, 'unassigned': unassigned})
    # 便に乗っていない子の連絡も見落とさないよう、その日の時間変更の連絡をまとめて出す
    names = {b_id: v.beneficiary.full_name for b_id, v in visits.items()}
    note_list = [{'name': names.get(b_id) or '', 'pk': b_id, 'texts': texts} for b_id, texts in notes.items()]
    return {'notes': note_list, 'sections': sections, 'alerts': alerts, 'coming': sum(1 for v in visits.values() if v.status != ScheduledVisit.STATUS_ABSENT),
            'has_routes': bool(routes), 'changed': sum(1 for r in routes for s in r.stop_list if s.changed)}


def direction_label(direction):
    return DIRECTION_LABELS.get(direction, '')


def clean_direction(value):
    return value if value in (DIRECTION_PICKUP, DIRECTION_DROPOFF) else DIRECTION_PICKUP


# ---------------------------------------------------------------- 当日の変更・時刻の計算・送迎記録（2026-12 成の要望）
# 保護者アプリの「お迎え時間・授業終了時間の変更」で届く連絡の見出し（familyapp.views.CalendarDayView.PICKUP_HEAD と同じ文）
PICKUP_HEAD = '【お迎え時間・授業終了時間の変更】'
ROUND_MINUTES = 15


def parent_notes(facility, day):
    """その日について保護者から届いた「お迎え時間・授業終了時間の変更」：{利用者の番号: [文…]}"""
    try:
        from family.models import FamilyMessage
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for m in FamilyMessage.objects.filter(facility=facility, kind=FamilyMessage.KIND_OTHER, target_date=day,
                                          beneficiary__isnull=False, body__startswith=PICKUP_HEAD).order_by('created_at'):
        out.setdefault(m.beneficiary_id, []).append(m.body[len(PICKUP_HEAD):].strip())
    return out


def round_up(minutes, unit=ROUND_MINUTES):
    """所要時間を 15 分単位で切り上げる（16 分 → 30 分・32 分 → 45 分・15 分 → 15 分）"""
    minutes = int(minutes or 0)
    return ((minutes + unit - 1) // unit) * unit if minutes > 0 else 0


def _shift(t, minutes):
    """時刻に分を足す（引く）。日をまたぐときは None"""
    total = t.hour * 60 + t.minute + minutes
    return datetime.time(total // 60, total % 60) if 0 <= total < 24 * 60 else None


def stop_address(stop, direction):
    """その子の行き先の住所：迎えは学校（無ければ自宅）、送りは自宅"""
    b = stop.beneficiary
    if direction == DIRECTION_PICKUP and b.school_id and b.school.address:
        return b.school.address
    return b.address or ''


def calc_times(facility, route):
    """
    所要時間（15 分単位で切り上げ）から時刻を出して保存する。
      迎え：最初の子の時刻（学校の下校の時刻など）に着くように、事業所を出る時刻を逆算する
      送り：出発の時刻から、事業所 → 各家庭の到着の予定を、時刻の空いている子に入れる
    戻り値：(変えた数, 分からなかった理由の並び)
    """
    from . import routing
    base = routing.normalize_address(facility.address)
    if not base:
        return 0, ['事業所の住所が入っていません（施設設定）。']
    stops = list(route.stops.select_related('beneficiary__school'))
    if not stops:
        return 0, ['乗る子が、まだいません。']
    changed, problems = 0, []
    if route.direction == DIRECTION_PICKUP:
        first = stops[0]
        if not first.time:
            return 0, [f'{first.beneficiary.full_name} さんの迎えの時刻が入っていません。']
        addr = stop_address(first, route.direction)
        est = routing.estimate(base, addr) if addr else None
        if est is None:
            return 0, [f'{first.beneficiary.full_name} さんの迎えの場所（学校か自宅）の住所から、所要時間を出せませんでした。']
        depart = _shift(first.time, -round_up(est.minutes))
        if depart and depart != route.depart_time:
            route.depart_time = depart
            route.save(update_fields=['depart_time', 'updated_at'])
            changed = 1
        return changed, problems
    if not route.depart_time:
        return 0, ['送りの便の出発の時刻が入っていません。']
    for s in stops:
        if s.time:
            continue
        addr = stop_address(s, route.direction)
        est = routing.estimate(base, addr) if addr else None
        when = _shift(route.depart_time, round_up(est.minutes)) if est else None
        if when is None:
            problems.append(f'{s.beneficiary.full_name} さんの自宅の住所から、所要時間を出せませんでした。')
            continue
        s.time = when
        s.save(update_fields=['time'])
        changed += 1
    return changed, problems


def add_to_route(facility, route, child, position=None):
    """その日の便に、子を足す（position＝何番目に入れるか。1 が先頭。空なら最後）。もう乗っていれば False"""
    if route.stops.filter(beneficiary=child).exists():
        return False
    stops = list(route.stops.all())
    profile = TransportProfile.objects.filter(beneficiary=child).first()
    t, place = default_stop(child, route.direction, route.date.weekday(), profile)
    new = DayRouteStop(route=route, beneficiary=child, time=t, place=place, usual_time=t)
    at = len(stops) if not position or position < 1 else min(position - 1, len(stops))
    stops.insert(at, new)
    for i, s in enumerate(stops):
        s.order = i
        s.save() if s.pk is None else s.save(update_fields=['order'])
    return True


def drop_missing(facility, day):
    """その日の便から、欠席の子・来所予定の無い子を外す。外した人数を返す"""
    coming = set(ScheduledVisit.objects.filter(facility=facility, date=day).exclude(status=ScheduledVisit.STATUS_ABSENT)
                 .values_list('beneficiary_id', flat=True))
    qs = DayRouteStop.objects.filter(route__facility=facility, route__date=day).exclude(beneficiary_id__in=coming)
    n = qs.count()
    qs.delete()
    return n


def save_record(route, post, staff):
    """送迎記録：実際に出た時刻・戻った時刻・子どもごとの実際の時刻・車内と忘れ物の確認"""
    from django.utils import timezone
    route.actual_depart = parse_hm(post.get('actual_depart'))
    route.actual_return = parse_hm(post.get('actual_return'))
    if post.get('checked'):
        if route.checked_at is None:
            route.checked_at, route.checked_by = timezone.now(), staff
    else:
        route.checked_at, route.checked_by = None, None
    route.save(update_fields=['actual_depart', 'actual_return', 'checked_at', 'checked_by', 'updated_at'])
    for s in route.stops.all():
        t = parse_hm(post.get(f'a_{s.pk}'))
        if t != s.actual_time:
            s.actual_time = t
            s.save(update_fields=['actual_time'])
    return route


def record_month(facility, year, month):
    """
    送迎実績管理表（その月）：送迎記録に入れた時刻を、日・便ごとに並べる。
    戻り値：{'days': [{'date', 'routes': [便…]}], 'trips': 便の数, 'riders': 乗った人数（のべ）, 'unchecked': 車内の確認が無い便の数}
    """
    first = datetime.date(year, month, 1)
    last = datetime.date(year, month, calendar.monthrange(year, month)[1])
    routes_ = DayRoute.objects.filter(facility=facility, date__range=(first, last)).select_related('vehicle', 'driver', 'checked_by') \
        .prefetch_related('stops__beneficiary').order_by('date', 'direction', 'order', 'pk')
    absent = set(ScheduledVisit.objects.filter(facility=facility, date__range=(first, last), status=ScheduledVisit.STATUS_ABSENT)
                 .values_list('date', 'beneficiary_id'))
    days, trips, riders, unchecked = {}, 0, 0, 0
    for r in routes_:
        stops = [s for s in r.stops.all() if (r.date, s.beneficiary_id) not in absent]
        if not stops:
            continue
        r.stop_list = stops
        r.direction_label = direction_label(r.direction)
        r.recorded = bool(r.actual_depart or r.actual_return or any(s.actual_time for s in stops))
        r.minutes = None
        if r.actual_depart and r.actual_return and r.actual_return >= r.actual_depart:
            r.minutes = (r.actual_return.hour * 60 + r.actual_return.minute) - (r.actual_depart.hour * 60 + r.actual_depart.minute)
        days.setdefault(r.date, []).append(r)
        trips += 1
        riders += len(stops)
        unchecked += 0 if r.checked_at else 1
    # 迎え → 送りの順（DIRECTIONS の順）
    rank = {d: i for i, (d, _) in enumerate(DIRECTIONS)}
    for rs in days.values():
        rs.sort(key=lambda r: (rank.get(r.direction, 9), r.order, r.pk))
    return {'days': [{'date': d, 'weekday': WEEK_JP[d.weekday()], 'routes': rs} for d, rs in sorted(days.items())],
            'trips': trips, 'riders': riders, 'unchecked': unchecked, 'first': first, 'last': last}


def record_rows(facility, year, month):
    """
    送迎記録実績表（成の行政用の様式）：その月を、日・子どもごとの 1 行に並べる。
      お迎え：場所／出発＝その子が乗った時刻／到着＝事業所に戻った時刻／運転手／添乗者
      お送り：場所／出発＝事業所を出た時刻／到着＝その子を送り届けた時刻／運転手／添乗者
      確認欄：その子の乗った便すべてで、車内と忘れ物の確認が済んでいれば「済」
    欠席の子は載せない
    """
    data = record_month(facility, year, month)
    rows = []
    for d in data['days']:
        per = {}
        for r in d['routes']:
            for s in r.stop_list:
                row = per.setdefault(s.beneficiary_id, {'date': d['date'], 'weekday': d['weekday'], 'child': s.beneficiary,
                                                        'pickup': None, 'dropoff': None, 'notes': [], 'checks': []})
                if row[r.direction] is None:
                    pick = r.direction == DIRECTION_PICKUP
                    row[r.direction] = {'place': s.place, 'depart': s.actual_time if pick else r.actual_depart,
                                        'arrive': r.actual_return if pick else s.actual_time,
                                        'driver': r.driver.name if r.driver else '', 'attendant': r.attendant}
                    row['checks'].append(bool(r.checked_at))
                    if r.note and r.note not in row['notes']:
                        row['notes'].append(r.note)
        for row in per.values():
            row['checked'] = bool(row['checks']) and all(row['checks'])
            row['note'] = '・'.join(row['notes'])
        rows.extend(sorted(per.values(), key=lambda x: (x['child'].last_name_kana, x['child'].first_name_kana, x['child'].pk)))
    return {**data, 'rows': rows}
