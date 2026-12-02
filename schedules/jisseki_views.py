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
        latest = {}
        for row in CalcHours.objects.filter(beneficiary__in=children, valid_from__lte=today).order_by('beneficiary_id', '-valid_from'):
            latest.setdefault(row.beneficiary_id, row)
        for c in children:
            c.setting = rules.child_setting(c)
            row = latest.get(c.pk)
            c.hours = [(label, rules.fmt_hours(getattr(row, key)) if row else '') for key, label in CalcHours.WEEKDAYS]
            c.has_hours = row is not None
        return render(request, 'schedules/jisseki_settings.html', {
            'holidays': SchoolHoliday.objects.filter(facility=facility, end__gte=today - datetime.timedelta(days=365)),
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
            n = SchoolHoliday.objects.filter(facility=facility, pk=int(pk) if pk.isdigit() else 0).delete()[0]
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
    if n < 0 or n >= 24 or n != n.quantize(Decimal('0.1')):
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
        return render(request, 'schedules/jisseki_child_settings.html', {
            'child': child, 'setting': rules.child_setting(child), 'rows': rows, 'weekdays': CalcHours.WEEKDAYS,
            'new_cells': [(k, label, rules.fmt_hours(getattr(base, k)) if base else '') for k, label in CalcHours.WEEKDAYS],
            'new_from': today.replace(day=1).isoformat() if not rows else '', 'preschool': rules.is_preschool(child, today),
            'back': _back(request),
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
                    messages.error(request, f'{label}曜日の算定時間数が読めません（0.5 きざみなどの数で入れてください）。')
                    return redirect(url)
            CalcHours.objects.update_or_create(beneficiary=child, valid_from=start, defaults=values)
            messages.success(request, f'{start:%Y年%-m月%-d日}からの算定時間数を保存しました。')
        elif action == 'del_hours':
            pk = request.POST.get('pk', '')
            if CalcHours.objects.filter(beneficiary=child, pk=int(pk) if pk.isdigit() else 0).delete()[0]:
                messages.success(request, '算定時間数の設定を消しました。')
        return redirect(url)
