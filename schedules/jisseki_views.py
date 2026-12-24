"""実績記録票の設定（2026-12 成の要望）：事業所（学校の長期休み・備考の選択肢）と、子どもごと（送迎なし・手帳・算定時間数）"""
import datetime
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from beneficiaries.models import Beneficiary

from . import jisseki_rules as rules
from .daylist import parse_day
from .models import CalcHours, JissekiChildSetting, SchoolHoliday
from .views import JissekiMixin


def _date(value):
    try:
        return datetime.date.fromisoformat((value or '').strip())
    except ValueError:
        return None


def _back(request):
    raw = request.POST.get('back') or request.GET.get('back')
    return parse_day(raw).isoformat() if raw else ''


class JissekiSettingsView(JissekiMixin, View):
    """事業所の設定：学校の長期休み（提供形態 2 の期間）・備考の選択肢。子どもの一覧から、子どもごとの設定へ"""

    def get(self, request):
        facility = request.user.facility
        today = datetime.date.today()
        children = list(Beneficiary.objects.filter(facility=facility, status=Beneficiary.STATUS_ACTIVE)
                        .select_related('jisseki_setting').order_by('last_name_kana', 'first_name_kana', 'pk'))
        monday = today - datetime.timedelta(days=today.weekday())
        for c in children:
            c.setting = rules.child_setting(c)
            table, plans = rules.hours_table(c, today), rules.plan_tables(c)
            # 今週の曜日ごとの算定時間数（別表が先、無ければ手で入れた設定）
            c.hours = [(label, rules.calc_hours(table, monday + datetime.timedelta(days=i), plans))
                       for i, (_key, label) in enumerate(CalcHours.WEEKDAYS)]
            c.has_hours = any(v for _, v in c.hours)
            c.from_plan = bool(rules.plan_for_day(plans, today))
        return render(request, 'schedules/jisseki_settings.html', {
            'holidays': SchoolHoliday.objects.filter(facility=facility, beneficiary__isnull=True,
                                                     end__gte=today - datetime.timedelta(days=365)),
            'remark_text': facility.jisseki_remark_options, 'remark_default': '\n'.join(rules.DEFAULT_REMARKS),
            'children': children, 'back': _back(request),
        })

    def post(self, request):
        facility = request.user.facility
        back = _back(request)
        url = reverse('schedules:jisseki_settings') + (f'?back={back}' if back else '')
        action = request.POST.get('action')
        if action == 'add_holiday':
            start, end = _date(request.POST.get('start')), _date(request.POST.get('end'))
            if not start or not end or end < start:
                messages.error(request, 'はじめとおわりの日を入れてください（おわりは、はじめと同じ日か後）。')
                return redirect(url)
            SchoolHoliday.objects.create(facility=facility, name=(request.POST.get('name') or '').strip()[:40], start=start, end=end)
            messages.success(request, f'学校の長期休み（{start:%-m/%-d}〜{end:%-m/%-d}）を足しました。')
        elif action == 'del_holiday':
            pk = request.POST.get('pk', '')
            n = SchoolHoliday.objects.filter(facility=facility, beneficiary__isnull=True, pk=int(pk) if pk.isdigit() else 0).delete()[0]
            if n:
                messages.success(request, '学校の長期休みを消しました。')
        elif action == 'remarks':
            lines = [ln.strip()[:40] for ln in (request.POST.get('remarks') or '').splitlines() if ln.strip()]
            facility.jisseki_remark_options = '\n'.join(dict.fromkeys(lines))[:2000]
            facility.save(update_fields=['jisseki_remark_options'])
            messages.success(request, '備考の選択肢を保存しました。')
        return redirect(url)


def parse_hours(value):
    """'2'・'1.5'・'２．５' を数に。空は None。読めない・範囲外は ValueError"""
    import unicodedata
    text = unicodedata.normalize('NFKC', str(value or '')).strip()
    if not text:
        return None
    try:
        n = Decimal(text)
    except InvalidOperation:
        raise ValueError(text)
    if n < 0 or n >= 24 or n != n.quantize(Decimal('0.01')):
        raise ValueError(text)
    return n


class JissekiChildSettingsView(JissekiMixin, View):
    """子どもごとの設定：送迎なし・手帳あり（参加費の区分）・算定時間数（曜日ごと。「この日から」で変える）"""

    def child(self, request, pk):
        return get_object_or_404(Beneficiary, pk=pk, facility=request.user.facility)

    def get(self, request, beneficiary_pk):
        child = self.child(request, beneficiary_pk)
        rows = list(CalcHours.objects.filter(beneficiary=child).order_by('-valid_from'))
        today = datetime.date.today()
        current = next((r for r in rows if r.valid_from <= today), None)
        base = current or (rows[-1] if rows else None)
        for r in rows:
            r.cells = [rules.fmt_hours(getattr(r, k)) for k, _ in CalcHours.WEEKDAYS]
            r.is_current = r is current
        # 個別支援計画の別表の提供時間（算定時間数は、ここから自動。無い曜日だけ下の手入力を使う）
        from support_plans.models import SupportPlan
        tables = rules.plan_tables(child)
        using = rules.plan_for_day(tables, today)
        for t in tables:
            t['cells'] = [rules.fmt_hours(round(t['minutes'][i] / 60, 2)) if i in t['minutes'] else '' for i in range(7)]
            t['is_current'] = t is using
        with_table = {t['plan'].pk for t in tables}
        other_plans = [p for p in SupportPlan.objects.filter(beneficiary=child).exclude(status=SupportPlan.STATUS_CLOSED)
                       .order_by('-created_at') if p.pk not in with_table]
        return render(request, 'schedules/jisseki_child_settings.html', {
            'child': child, 'setting': rules.child_setting(child), 'rows': rows, 'weekdays': CalcHours.WEEKDAYS,
            'plan_tables': tables, 'other_plans': other_plans,
            'new_cells': [(k, label, rules.fmt_hours(getattr(base, k)) if base else '') for k, label in CalcHours.WEEKDAYS],
            'new_from': today.replace(day=1).isoformat() if not rows else '', 'preschool': rules.is_preschool(child, today),
            'back': _back(request),
            # 休業日の設定（この子の長期休み。期間中の提供形態が 2 になる）と、全員に効いている休み
            'holiday_kinds': SchoolHoliday.KINDS,
            'holidays': SchoolHoliday.objects.filter(facility=child.facility, beneficiary=child,
                                                     end__gte=today - datetime.timedelta(days=365)),
            'common_holidays': SchoolHoliday.objects.filter(facility=child.facility, beneficiary__isnull=True, end__gte=today),
        })

    def post(self, request, beneficiary_pk):
        child = self.child(request, beneficiary_pk)
        back = _back(request)
        url = reverse('schedules:jisseki_child_settings', args=[child.pk]) + (f'?back={back}' if back else '')
        action = request.POST.get('action')
        if action == 'setting':
            setting, _ = JissekiChildSetting.objects.get_or_create(beneficiary=child)
            setting.no_transport = bool(request.POST.get('no_transport'))
            setting.has_handbook = bool(request.POST.get('has_handbook'))
            setting.save()
            messages.success(request, '送迎・手帳の設定を保存しました。')
        elif action == 'hours':
            start = _date(request.POST.get('valid_from'))
            if not start:
                messages.error(request, '「この日から」の日付を入れてください。')
                return redirect(url)
            values = {}
            for key, label in CalcHours.WEEKDAYS:
                try:
                    values[key] = parse_hours(request.POST.get(key))
                except ValueError:
                    messages.error(request, f'{label}曜日の算定時間数が読めません（1.5・1.67 のような数で入れてください）。')
                    return redirect(url)
            CalcHours.objects.update_or_create(beneficiary=child, valid_from=start, defaults=values)
            messages.success(request, f'{start:%Y年%-m月%-d日}からの算定時間数を保存しました。')
        elif action == 'add_holiday':
            kind = request.POST.get('kind') or ''
            start, end = _date(request.POST.get('start')), _date(request.POST.get('end'))
            if kind not in SchoolHoliday.KINDS:
                messages.error(request, '長期休暇の種別（春休み・夏休み・冬休み）を選んでください。')
            elif not start or not end or end < start:
                messages.error(request, '開始日と終了日を入れてください（終了日は、開始日と同じ日か後）。')
            else:
                SchoolHoliday.objects.create(facility=child.facility, beneficiary=child, name=kind, start=start, end=end)
                messages.success(request, f'{kind}（{start:%-m/%-d}〜{end:%-m/%-d}）を足しました。この期間の提供形態は 2 になります。')
        elif action == 'del_holiday':
            pk = request.POST.get('pk', '')
            if SchoolHoliday.objects.filter(beneficiary=child, pk=int(pk) if pk.isdigit() else 0).delete()[0]:
                messages.success(request, '休業日の設定を消しました。')
        elif action == 'del_hours':
            pk = request.POST.get('pk', '')
            if CalcHours.objects.filter(beneficiary=child, pk=int(pk) if pk.isdigit() else 0).delete()[0]:
                messages.success(request, '算定時間数の設定を消しました。')
        return redirect(url)


class JissekiPlanHoursView(JissekiMixin, View):
    """
    個別支援計画の別表の提供時間（曜日ごとの開始〜終了）。実績記録票の算定時間数は、ここから自動で出る（1 時間 40 分 → 1.67）。
    計画の form_extra['weekly'] に、オウル様式の別表と同じ形（'16時20分'・'1時間40分'）で持つ
    """

    def plan(self, request, pk):
        from support_plans.models import SupportPlan
        return get_object_or_404(SupportPlan.objects.select_related('beneficiary'), pk=pk, facility=request.user.facility)

    def get(self, request, plan_pk):
        plan = self.plan(request, plan_pk)
        weekly = (plan.form_extra or {}).get('weekly') or {}
        cells = []
        for key, label in CalcHours.WEEKDAYS:
            row = weekly.get(key) or {}
            s, e = rules.parse_clock(row.get('start')), rules.parse_clock(row.get('end'))
            cells.append({'key': key, 'label': label, 'start': f'{s // 60:02d}:{s % 60:02d}' if s is not None else '',
                          'end': f'{e // 60:02d}:{e % 60:02d}' if e is not None else ''})
        draft = getattr(plan, 'draft', None)
        return render(request, 'schedules/jisseki_plan_hours.html', {
            'plan': plan, 'child': plan.beneficiary, 'cells': cells, 'back': _back(request),
            'period_start': draft.period_start if draft else None, 'period_end': draft.period_end if draft else None,
        })

    def post(self, request, plan_pk):
        from .jisseki import parse_hm
        plan = self.plan(request, plan_pk)
        back = _back(request)
        url = reverse('schedules:jisseki_plan_hours', args=[plan.pk]) + (f'?back={back}' if back else '')
        x = dict(plan.form_extra or {})
        weekly = dict(x.get('weekly') or {})
        for key, label in CalcHours.WEEKDAYS:
            raw_s, raw_e = request.POST.get(f's_{key}', ''), request.POST.get(f'e_{key}', '')
            start, end = parse_hm(raw_s), parse_hm(raw_e)
            if not raw_s.strip() and not raw_e.strip():
                weekly.pop(key, None)
                continue
            if not start or not end or end <= start:
                messages.error(request, f'{label}曜日：開始と終了の時間を入れてください（終了は、開始より後）。')
                return redirect(url)
            s, e = start.hour * 60 + start.minute, end.hour * 60 + end.minute
            weekly[key] = {'start': rules.fmt_clock(s), 'end': rules.fmt_clock(e),
                           'hours': f'{(e - s) // 60}時間{(e - s) % 60:02d}分'}
        x['weekly'] = weekly
        plan.form_extra = x
        plan.save(update_fields=['form_extra', 'updated_at'])
        messages.success(request, '別表の提供時間を保存しました。実績記録票の算定時間数に入ります。')
        return redirect(reverse('schedules:jisseki_child_settings', args=[plan.beneficiary_id]) + (f'?back={back}' if back else ''))
