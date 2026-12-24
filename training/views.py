"""
研修の画面（職員のホーム →「その他」→ 研修）。

- 一覧：年度ごと。研修の名前・月・やり方・リンク、受けた人数、自分が受けたか
- 1 件：リンクから動画や外部ページへ。自分の「受講しました」（日付・感想）。管理者と児発管は、職員みんなの受講をまとめて記録
- 登録・直す・消す：管理者と児発管だけ
- 印刷：1 件の記録（受けた人・まだの人）と、年度の一覧表（研修 × 職員）
"""
import datetime

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from accounts.models import StaffAccount
from config.utils import to_int

from .models import FISCAL_MONTHS, Training, TrainingAttendance, fiscal_year


def _date(value):
    try:
        return datetime.date.fromisoformat(str(value or '').strip())
    except ValueError:
        return None


def can_manage(user):
    """研修を登録・直す、ほかの職員の受講を記録できるか（管理者・児発管）"""
    return bool(getattr(user, 'can_manage_settings', False) or getattr(user, 'is_child_dev_manager', False))


def staff_of(facility):
    """受講を記録する職員（使える状態の人。名前の順）"""
    people = list(StaffAccount.objects.filter(facility=facility, is_active=True).exclude(is_developer=True))
    people.sort(key=lambda u: (str(u), u.pk))
    return people


class TrainingMixin(LoginRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and getattr(request.user, 'facility', None) is None:
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def facility(self):
        return self.request.user.facility

    def get_training(self, pk):
        return get_object_or_404(Training, pk=pk, facility=self.facility())

    def year_of(self, value):
        y = to_int(value, 0)
        return y if 2000 <= y <= 2100 else fiscal_year()


def year_rows(facility, year, me=None):
    """その年度の研修（月の順）。受けた人数と、me が受けた記録を付ける"""
    staff = staff_of(facility)
    ids = {u.pk for u in staff}
    rows = sorted(Training.objects.filter(facility=facility, year=year).prefetch_related('attendances'),
                  key=lambda t: (t.month_order, t.pk))
    for t in rows:
        got = {a.staff_id: a for a in t.attendances.all()}
        t.got = got
        t.done_count = sum(1 for pk in got if pk in ids)
        t.staff_count = len(staff)
        t.mine = got.get(me.pk) if me is not None else None
    return rows, staff


class TrainingListView(TrainingMixin, View):
    def get(self, request):
        year = self.year_of(request.GET.get('year'))
        rows, staff = year_rows(self.facility(), year, request.user)
        return render(request, 'training/list.html', {
            'rows': rows, 'year': year, 'this_year': fiscal_year(), 'prev_year': year - 1, 'next_year': year + 1,
            'can_manage': can_manage(request.user), 'staff_count': len(staff),
            'todo': [t for t in rows if not t.mine],
        })


class TrainingDetailView(TrainingMixin, View):
    def context(self, t):
        staff = staff_of(self.facility())
        got = {a.staff_id: a for a in t.attendances.select_related('staff')}
        people = [{'staff': u, 'att': got.get(u.pk)} for u in staff]
        # いまは使っていない職員の記録も残す（辞めた人の受講の記録を消さない）
        listed = {u.pk for u in staff}
        people += [{'staff': a.staff, 'att': a, 'gone': True} for pk, a in got.items() if pk not in listed]
        return {'t': t, 'people': people, 'mine': got.get(self.request.user.pk), 'can_manage': can_manage(self.request.user),
                'done': [p for p in people if p['att']], 'todo': [p for p in people if not p['att'] and not p.get('gone')],
                'today': datetime.date.today(), 'note_max': TrainingAttendance.NOTE_MAX}

    def get(self, request, pk):
        return render(request, 'training/detail.html', self.context(self.get_training(pk)))

    def post(self, request, pk):
        t = self.get_training(pk)
        p = request.POST
        action = p.get('action')
        back = redirect('training:detail', pk=t.pk)
        if action == 'mine':
            day = _date(p.get('attended_on')) or datetime.date.today()
            TrainingAttendance.objects.update_or_create(
                training=t, staff=request.user,
                defaults={'attended_on': day, 'note': (p.get('note') or '').strip()[:TrainingAttendance.NOTE_MAX], 'recorded_by': request.user})
            messages.success(request, f'「{t.title}」を受講済みにしました。')
        elif action == 'mine_undo':
            if TrainingAttendance.objects.filter(training=t, staff=request.user).delete()[0]:
                messages.success(request, '受講の記録を取り消しました。')
        elif action == 'all':
            if not can_manage(request.user):
                raise Http404
            day = _date(p.get('day')) or datetime.date.today()
            made = removed = 0
            for u in staff_of(self.facility()):
                att = TrainingAttendance.objects.filter(training=t, staff=u).first()
                if p.get(f'on_{u.pk}'):
                    when = _date(p.get(f'day_{u.pk}')) or (att.attended_on if att else day)
                    if att is None:
                        TrainingAttendance.objects.create(training=t, staff=u, attended_on=when, recorded_by=request.user)
                        made += 1
                    elif att.attended_on != when:
                        att.attended_on = when
                        att.save(update_fields=['attended_on', 'updated_at'])
                elif att is not None:
                    att.delete()
                    removed += 1
            messages.success(request, '受講の記録を保存しました。' + (f'（{made} 人を受講済みに' if made else '') +
                             (('・' if made else '（') + f'{removed} 人を取り消し' if removed else '') + ('）' if made or removed else ''))
        return back


class TrainingEditView(TrainingMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not can_manage(request.user):
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def page(self, request, t, values, errors=(), status=200):
        return render(request, 'training/edit.html', {
            't': t, 'v': values, 'errors': errors, 'methods': Training.METHOD_CHOICES, 'months': FISCAL_MONTHS,
            'title_max': Training.TITLE_MAX, 'note_max': Training.NOTE_MAX}, status=status)

    def get(self, request, pk=None):
        t = self.get_training(pk) if pk else None
        values = {'year': t.year, 'month': t.month, 'title': t.title, 'method': t.method, 'url': t.url, 'note': t.note,
                  'held_on': t.held_on} if t else \
                 {'year': self.year_of(request.GET.get('year')), 'month': None, 'title': '', 'method': Training.METHOD_VIDEO,
                  'url': '', 'note': '', 'held_on': None}
        return self.page(request, t, values)

    def post(self, request, pk=None):
        t = self.get_training(pk) if pk else None
        p = request.POST
        if t and p.get('action') == 'delete':
            year = t.year
            t.delete()
            messages.success(request, f'「{t.title}」を消しました。')
            return redirect(f"{reverse('training:list')}?year={year}")
        month = to_int(p.get('month'), 0)
        url = (p.get('url') or '').strip()[:500]
        values = {'year': self.year_of(p.get('year')), 'month': month if month in FISCAL_MONTHS else None,
                  'title': (p.get('title') or '').strip()[:Training.TITLE_MAX],
                  'method': p.get('method') if p.get('method') in dict(Training.METHOD_CHOICES) else Training.METHOD_OTHER,
                  'url': url, 'note': (p.get('note') or '').strip()[:Training.NOTE_MAX], 'held_on': _date(p.get('held_on'))}
        errors = []
        if not values['title']:
            errors.append('研修の名前を入れてください。')
        if url and not url.lower().startswith(('http://', 'https://')):
            errors.append('リンクは、https:// から始まるアドレスを入れてください。')
        if errors:
            return self.page(request, t, values, errors, status=400)
        if t is None:
            t = Training(facility=self.facility(), created_by=request.user)
        for k, v in values.items():
            setattr(t, k, v)
        t.save()
        messages.success(request, f'「{t.title}」を保存しました。')
        return redirect('training:detail', pk=t.pk)


class TrainingPrintView(TrainingMixin, View):
    """1 件の研修の記録（受けた人・日付・感想と、まだの人）"""

    def get(self, request, pk):
        t = self.get_training(pk)
        ctx = TrainingDetailView.context(self, t)
        return render(request, 'training/print.html', {**ctx, 'facility': self.facility()})


class TrainingYearPrintView(TrainingMixin, View):
    """年度の一覧表（研修 × 職員。受けた日を入れる）"""

    def get(self, request):
        year = self.year_of(request.GET.get('year'))
        rows, staff = year_rows(self.facility(), year)
        for t in rows:
            t.cells = [t.got.get(u.pk) for u in staff]
        return render(request, 'training/print_year.html', {'rows': rows, 'staff': staff, 'year': year, 'facility': self.facility()})
