"""
保護者ページ（公式 LINE から開く）。

入り方：LINE に届いたリンク /family/enter/<合い言葉>/ を開く → この端末に入場の印（セッション）を付けて /family/ へ移す。
以後のアドレスには合い言葉を出さない（履歴・画面の写真・リンク先への送り元から漏れにくくする）。
職員のログインとは別の印なので、同じ端末で職員としてログインしていても混ざらない。
"""
import datetime

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View

from beneficiaries.models import Guardian
from line_integration.sending import push_text

from config import concurrency

from . import services
from .models import (AbsenceRecord, ContactBook, DayEvent, FamilyAccess, FamilyMessage, Notice, NoticeGroup, ParentNote,
                     UseRequest)

# 入場の印の有効期間（これを過ぎたら、LINE のリンクから入り直す）
SESSION_DAYS = 30

# 保護者のホームのアイコン（3 列）。作っていく順に、準備中から本物の画面へ差し替える
FAMILY_ICONS = [
    {'key': 'from_facility', 'label': '連絡帳\n{facility}より', 'icon': 'bi-journal-arrow-down', 'url': 'family:book_from'},
    {'key': 'to_facility', 'label': '連絡帳\n保護者より', 'icon': 'bi-journal-arrow-up', 'url': 'family:book_to'},
    {'key': 'absence', 'label': '欠席連絡', 'icon': '', 'text': '欠', 'url': 'family:absence'},
    {'key': 'message', 'label': 'その他の連絡', 'icon': 'bi-telephone', 'url': 'family:message'},
    {'key': 'jisseki', 'label': '実績記録票', 'icon': 'bi-clipboard-check'},
    {'key': 'request', 'label': '利用日申請', 'icon': 'bi-calendar3', 'url': 'family:calendar'},
    {'key': 'oshirase', 'label': 'お知らせ', 'icon': 'bi-envelope', 'url': 'family:notice'},
    {'key': 'plan', 'label': '個別支援計画', 'icon': 'bi-file-earmark-text', 'url': 'family:plan'},
]


def _no_store(response):
    """
    保護者ページは端末・中継に残さない。ほかのサイトへは送り元（アドレス）を渡さない。
    no-referrer にすると、ブラウザが同じサイト内の送信（POST）にも Origin: null を付け、Django の CSRF の確認で
    403 になる（2026-11-20 実機で確認）。same-origin なら、同じサイト内だけに送り元を付け、外へは何も渡さない
    """
    response['Cache-Control'] = 'no-store'
    response['Referrer-Policy'] = 'same-origin'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response


class EnterView(View):
    """LINE のリンクから入る"""

    def get(self, request, token):
        access = FamilyAccess.objects.select_related('facility').filter(token=token).first()
        if (access is None or not access.facility.use_family_page or not access.facility.use_line
                or not services.guardians_of(access.facility, access.line_user_id).exists()):
            return _no_store(render(request, 'family/closed.html', {'reason': 'link'}, status=404))
        # 入る前からあった印（ほかの人が仕込んだもの）を引き継がないよう、セッションの番号を付け替える
        request.session.cycle_key()
        request.session[services.SESSION_KEY] = {'id': access.pk, 'token': access.token,
                                                 'at': timezone.now().isoformat()}
        request.session.pop('family_child', None)
        FamilyAccess.objects.filter(pk=access.pk).update(last_used_at=timezone.now())
        # LINE の知らせから来たとき：その子・その日の連絡帳を開く（決まった行き先だけ。外のアドレスへは送らない）
        if request.GET.get('to') == 'book':
            from django.urls import reverse
            try:
                child_pk = int(request.GET.get('c', ''))
            except ValueError:
                child_pk = None
            if child_pk in {g.beneficiary_id for g in services.guardians_of(access.facility, access.line_user_id)}:
                request.session['family_child'] = child_pk
            try:
                day = datetime.date.fromisoformat(request.GET.get('date', '')).isoformat()
            except ValueError:
                day = ''
            return _no_store(redirect(reverse('family:book_from') + (f'?date={day}' if day else '')))
        if request.GET.get('to') == 'notice':
            try:
                child_pk = int(request.GET.get('c', ''))
            except ValueError:
                child_pk = None
            if child_pk in {g.beneficiary_id for g in services.guardians_of(access.facility, access.line_user_id)}:
                request.session['family_child'] = child_pk
            return _no_store(redirect('family:notice'))
        return _no_store(redirect('family:home'))


class FamilyMixin:
    """入場の印を確かめて、保護者（access）・事業所・子ども（children／child）をそろえる"""

    def dispatch(self, request, *args, **kwargs):
        data = request.session.get(services.SESSION_KEY) or {}
        access = FamilyAccess.objects.select_related('facility').filter(pk=data.get('id')).first() if data.get('id') else None
        ok = access is not None and access.token == data.get('token') and access.facility.use_family_page and access.facility.use_line
        if ok:
            try:
                entered = datetime.datetime.fromisoformat(data.get('at', ''))
                ok = timezone.now() - entered < datetime.timedelta(days=SESSION_DAYS)
            except (TypeError, ValueError):
                ok = False
        guardians = list(services.guardians_of(access.facility, access.line_user_id)) if ok else []
        if not ok or not guardians:
            request.session.pop(services.SESSION_KEY, None)
            return _no_store(render(request, 'family/closed.html', {'reason': 'session'}, status=403))
        self.access = access
        self.facility = access.facility
        self.guardians = guardians
        self.children = [g.beneficiary for g in guardians]
        chosen = request.session.get('family_child')
        self.child = next((c for c in self.children if c.pk == chosen), self.children[0])
        return _no_store(super().dispatch(request, *args, **kwargs))

    def base_context(self):
        return {'facility': self.facility, 'children': self.children, 'child': self.child,
                'guardian': next(g for g in self.guardians if g.beneficiary_id == self.child.pk)}


def _icons(facility):
    from django.urls import reverse
    out = []
    for it in FAMILY_ICONS:
        url = it.get('url')
        out.append({**it, 'label': it['label'].format(facility=facility.name), 'soon': not url,
                    'href': reverse(url) if url else reverse('family:page', args=[it['key']])})
    return out


class HomeView(FamilyMixin, View):
    def get(self, request):
        icons = _icons(self.facility)
        unread = services.unread_books(self.facility, self.child).count()
        from . import notices
        news = notices.unread_count(self.facility, self.child)
        for it in icons:
            it['badge'] = unread if it['key'] == 'from_facility' else news if it['key'] == 'oshirase' else 0
        return render(request, 'family/home.html', {**self.base_context(), 'icons': icons})


class ChildSelectView(FamilyMixin, View):
    """きょうだいがいるとき：どの子の画面を見るかを切り替える"""

    def post(self, request):
        try:
            pk = int(request.POST.get('child', ''))
        except ValueError:
            pk = None
        if pk in {c.pk for c in self.children}:
            request.session['family_child'] = pk
        return redirect('family:home')


class PageView(FamilyMixin, View):
    """アイコンの先の画面。まだ作っていないものは「準備中」"""

    def get(self, request, key):
        item = next((it for it in _icons(self.facility) if it['key'] == key), None)
        if item is None:
            raise Http404
        if not item['soon']:
            return redirect(item['href'])
        return render(request, 'family/soon.html', {**self.base_context(), 'item': item})


class ContactFormView(FamilyMixin, View):
    """欠席連絡・その他の連絡：日にちを選ぶ（きょう／カレンダーから複数）→ 内容 → 送信。下に、これまでに送った連絡と確認の状態"""
    kind = FamilyMessage.KIND_OTHER
    template_name = 'family/contact_form.html'

    def context(self, **extra):
        first, last = services.date_range()
        sent = (FamilyMessage.objects.filter(facility=self.facility, beneficiary=self.child, kind=self.kind,
                                             line_user_id=self.access.line_user_id, via=FamilyMessage.VIA_PAGE,
                                             target_date__gte=first - datetime.timedelta(days=14))
                .order_by('-target_date', '-created_at')[:30])
        return {**self.base_context(), 'kind': self.kind, 'is_absence': self.kind == FamilyMessage.KIND_ABSENCE,
                'today': first, 'last_day': last, 'dates_max': services.DATES_MAX, 'body_max': FamilyMessage.BODY_MAX,
                'reasons': FamilyMessage.REASON_CHOICES, 'sent': sent, **extra}

    def get(self, request):
        flash = request.session.pop('family_flash', None) if request.GET.get('done') == '1' else None
        if flash:
            flash = {k: [datetime.date.fromisoformat(v) for v in vs] for k, vs in flash.items()}
        return render(request, self.template_name, self.context(flash=flash))

    def post(self, request):
        p = request.POST
        values = p.getlist('dates')
        if p.get('use_today') == '1':
            values.append(timezone.localdate().isoformat())
        dates = services.clean_dates(values)
        reason = p.get('reason', '')
        body = (p.get('body') or '').strip()
        errors = []
        if not dates:
            errors.append('日にちを選んでください。')
        if self.kind == FamilyMessage.KIND_ABSENCE and reason not in dict(FamilyMessage.REASON_CHOICES):
            errors.append('欠席の理由（病欠・都合欠）を選んでください。')
        if self.kind == FamilyMessage.KIND_OTHER and not body:
            errors.append('連絡の内容を書いてください。')
        if errors:
            return render(request, self.template_name, self.context(
                errors=errors, form={'dates': [d.isoformat() for d in dates], 'reason': reason, 'body': body}), status=400)
        guardian = next(g for g in self.guardians if g.beneficiary_id == self.child.pk)
        made, skipped = services.create_messages(self.facility, self.child, guardian, self.kind, dates, reason=reason, body=body)
        request.session['family_flash'] = {'made': [d.isoformat() for d in (m.target_date for m in made)],
                                           'skipped': [d.isoformat() for d in skipped]}
        return redirect(request.path + '?done=1')


class AbsenceView(ContactFormView):
    kind = FamilyMessage.KIND_ABSENCE


class MessageView(ContactFormView):
    kind = FamilyMessage.KIND_OTHER


class BookFromView(FamilyMixin, View):
    """連絡帳（事業所より）：日ごとに読む。←→ で前の日・次の日。開くと、職員の画面に「確認済み」と出る"""

    def get(self, request):
        from schedules.daylist import day_nav, parse_day
        day = parse_day(request.GET.get('date'))
        book = ContactBook.objects.filter(facility=self.facility, beneficiary=self.child, date=day,
                                          status=ContactBook.STATUS_SENT).first()
        recent = list(ContactBook.objects.filter(facility=self.facility, beneficiary=self.child, status=ContactBook.STATUS_SENT)
                      .order_by('-date')[:14])
        return render(request, 'family/book_from.html', {**self.base_context(), **day_nav(day), 'book': book, 'recent': recent})

    def post(self, request):
        """開いたことの記録（画面が出たあとに画面のスクリプトが送る。リンクの下見（プレビュー）では付かない）"""
        from django.http import JsonResponse
        try:
            pk = int(request.POST.get('book', ''))
        except ValueError:
            pk = None
        book = ContactBook.objects.filter(pk=pk, facility=self.facility, beneficiary=self.child,
                                          status=ContactBook.STATUS_SENT).first()
        if book is None:
            return JsonResponse({'ok': False}, status=404)
        guardian = next(g for g in self.guardians if g.beneficiary_id == self.child.pk)
        services.mark_book_read(book, guardian)
        book.refresh_from_db()
        if request.headers.get('X-Requested-With') == 'fetch':
            return JsonResponse({'ok': True, 'read_at': timezone.localtime(book.read_at).strftime('%-m/%-d %H:%M')})
        from django.urls import reverse
        return redirect(f'{reverse("family:book_from")}?date={book.date.isoformat()}')


class BookToView(FamilyMixin, View):
    """連絡帳（保護者より）：その日の子どもの様子・伝えたいことを書いて送る。←→ で前の日・次の日"""

    def context(self, day, **extra):
        from schedules.daylist import day_nav
        notes = ParentNote.objects.filter(facility=self.facility, beneficiary=self.child, date=day)
        return {**self.base_context(), **day_nav(day), 'notes': notes, 'writable': services.note_writable(day),
                'body_max': ParentNote.BODY_MAX, **extra}

    def get(self, request):
        from schedules.daylist import parse_day
        day = parse_day(request.GET.get('date'))
        return render(request, 'family/book_to.html', self.context(day, sent=request.GET.get('sent') == '1'))

    def post(self, request):
        from django.urls import reverse
        from schedules.daylist import parse_day
        day = parse_day(request.POST.get('date'))
        body = (request.POST.get('body') or '').strip()
        if not services.note_writable(day):
            return render(request, 'family/book_to.html', self.context(day, error='この日の連絡帳は、もう書けません。'), status=400)
        if not body:
            return render(request, 'family/book_to.html', self.context(day, error='内容を書いてください。'), status=400)
        guardian = next(g for g in self.guardians if g.beneficiary_id == self.child.pk)
        services.add_parent_note(self.facility, self.child, guardian, day, body)
        return redirect(f'{reverse("family:book_to")}?date={day.isoformat()}&sent=1')


class LeaveView(View):
    """この端末の入場の印を消す（共用の端末で開いたとき）"""

    def post(self, request):
        request.session.pop(services.SESSION_KEY, None)
        request.session.pop('family_child', None)
        return _no_store(render(request, 'family/closed.html', {'reason': 'left'}))


# ---------------------------------------------------------------- 職員の画面から
class StaffGuardianMixin(LoginRequiredMixin):
    def guardian(self, request, guardian_pk):
        g = get_object_or_404(Guardian.objects.select_related('beneficiary'), pk=guardian_pk,
                              beneficiary__facility=request.user.facility)
        return g

    def back(self, g):
        return redirect('beneficiaries:detail', pk=g.beneficiary_id)


class StaffSendLinkView(StaffGuardianMixin, View):
    """保護者ページのリンクを、その保護者の LINE へ送る"""

    def post(self, request, guardian_pk):
        g = self.guardian(request, guardian_pk)
        facility = request.user.facility
        text = services.menu_reply(facility, g.line_user_id, request.build_absolute_uri('/')) if g.line_linked else None
        if text is None:
            messages.error(request, '保護者ページのリンクを送れません（施設設定の「保護者ページ」がオフか、この保護者が公式 LINE につながっていません）。')
            return self.back(g)
        ok, why = push_text(facility, g.line_user_id, text)
        if ok:
            messages.success(request, f'{g.full_name} さんの LINE に、保護者ページのリンクを送りました。')
        else:
            messages.error(request, f'LINE で送れませんでした：{why}')
        return self.back(g)


class StaffRotateLinkView(StaffGuardianMixin, View):
    """保護者ページのリンクを作り直す（前のリンクは開けなくなる。機種変更・リンクを人に送ってしまったとき）"""

    def post(self, request, guardian_pk):
        g = self.guardian(request, guardian_pk)
        access = services.access_for(request.user.facility, g.line_user_id) if g.line_linked else None
        if access is None:
            messages.error(request, '作り直すリンクがありません（保護者ページがオフか、公式 LINE につながっていません）。')
            return self.back(g)
        access.rotate()
        messages.success(request, f'{g.full_name} さんの保護者ページのリンクを作り直しました。前のリンクは開けません。「リンクを LINE で送る」で新しいリンクを届けてください。')
        return self.back(g)


class StaffAccountView(StaffGuardianMixin, View):
    """
    保護者アプリ（メールアドレスとパスワードで入る別アプリ）のアカウントを、利用者の画面の保護者の欄から扱う。
    action：create（作る）／link（パスワードを決めるリンクを出す）／mail（そのリンクをメールで送る）／stop・resume（止める・戻す）／unlink（外す）
    """

    def post(self, request, guardian_pk):
        from . import accounts
        g = self.guardian(request, guardian_pk)
        if not request.user.facility.use_family_page:
            messages.error(request, '施設設定の「保護者ページを使う」がオフです。')
            return self.back(g)
        action = request.POST.get('action')
        link = getattr(g, 'family_link', None)
        account = link.account if link is not None else None
        from accounts import security
        from accounts.models import StaffAccount

        def log(text):
            # だれが・どの保護者のアカウントに何をしたかを、職員・運用管理の記録に残す（メールアドレスは書かない）
            security.admin_action(request, f'保護者「{g.full_name}」（{g.beneficiary.full_name} さん）の保護者アプリのアカウント：{text}')

        senior = request.user.is_superuser or request.user.role in (StaffAccount.ROLE_ADMIN, StaffAccount.ROLE_CHILD_DEV_MANAGER)
        try:
            if action == 'create':
                # 同じメールアドレスのアカウントがもうあるときは、1 回目は知らせるだけ。同じ保護者でもう一度押すと結びつける
                key = 'family_account_confirm'
                confirm = request.session.pop(key, None) == g.pk
                try:
                    account, created = accounts.link_guardian(g, request.user, confirm=confirm)
                except accounts.NeedsConfirm as e:
                    request.session[key] = g.pk
                    messages.warning(request, str(e))
                    return self.back(g)
                if not created:
                    log('同じメールアドレスのアカウントに結びつけました')
                if created:
                    messages.success(request, f'{g.full_name} さんの保護者アプリのアカウントを作りました（{account.email}）。'
                                              '「パスワード設定のリンク」を出して、保護者へ渡してください。')
                else:
                    messages.success(request, f'{g.full_name} さんを、同じメールアドレスのアカウント（{account.email}）に結びつけました。'
                                              'きょうだいを 1 つのアカウントで見られます。')
            elif account is None:
                messages.error(request, 'この保護者には、まだ保護者アプリのアカウントがありません。')
            elif action in ('link', 'mail') and account.has_password and not senior:
                # パスワードが決まっているアカウントのリンクは、パスワードの決め直しになる（開いた人が、その保護者として入れる）
                messages.error(request, 'この保護者はパスワードを設定ずみです。パスワードを決め直すリンクを出せるのは、管理者と児発管だけです。')
            elif action == 'link':
                url = accounts.setup_url(account) if account.is_active else ''
                if url:
                    if account.has_password:
                        log('パスワードを決め直すリンクを出しました')
                    messages.success(request, f'{g.full_name} さんのパスワード設定のリンクです（{accounts.SETUP_DAYS} 日以内・1 回かぎり。前に出したリンクは使えなくなりました）。'
                                              f'保護者へ渡してください： {url}')
                elif not account.is_active:
                    messages.error(request, 'このアカウントは停止中です。先に「また使えるようにする」を押してください。')
                else:
                    messages.error(request, '保護者アプリのアドレスが、この環境に設定されていません（.env の FAMILY_APP_URL）。')
            elif action == 'mail':
                ok, why = accounts.send_setup_mail(account) if account.is_active else (False, 'このアカウントは停止中です')
                if ok:
                    if account.has_password:
                        log('パスワードを決め直すリンクをメールで送りました')
                    messages.success(request, f'{account.email} へ、パスワード設定のリンクを送りました。')
                else:
                    messages.error(request, f'{why}。「パスワード設定のリンク」を出して、保護者へ渡してください。')
            elif action in ('stop', 'resume'):
                accounts.set_active(account, action == 'resume')
                log('また使えるようにしました' if action == 'resume' else '止めました')
                messages.success(request, f'{g.full_name} さんの保護者アプリのアカウントを'
                                          + ('また使えるようにしました。' if action == 'resume' else '止めました（入れなくなります。記録は残ります）。'))
            elif action == 'unlink':
                accounts.unlink_guardian(g)
                log('外しました')
                messages.success(request, f'{g.full_name} さんを保護者アプリのアカウントから外しました。')
            else:
                messages.error(request, '操作が分かりませんでした。')
        except accounts.AccountError as e:
            messages.error(request, str(e))
        return self.back(g)


class StaffInboxView(LoginRequiredMixin, View):
    """保護者からの連絡（日ごと）。この日が対象の連絡は赤い字、この日に届いた先の日付の連絡は黒い字で、確認すると対象日へ移る"""

    def get(self, request):
        from schedules.daylist import day_nav, parse_day
        facility = request.user.facility
        if facility is None or not facility.use_family_page:
            raise Http404
        day = parse_day(request.GET.get('date'))
        today_rows, future_rows = services.inbox_for_day(facility, day)
        # ほかの日の未確認（見落とさないよう、日付ごとの件数を上に出す）
        from django.db.models import Count
        pending = list(FamilyMessage.objects.filter(facility=facility, confirmed_at__isnull=True)
                       .values('sent_on').annotate(n=Count('pk')).order_by('sent_on'))
        shown = {m.pk for m in today_rows if not m.is_confirmed} | {m.pk for m in future_rows}
        other_days = [{'day': r['sent_on'], 'n': r['n']} for r in pending if r['sent_on'] != day]
        names = {}
        for m in today_rows + future_rows:
            if m.beneficiary_id is None and m.line_user_id not in names:
                names[m.line_user_id] = '・'.join(g.beneficiary.full_name for g in services.guardians_of(facility, m.line_user_id))
            m.children_label = names.get(m.line_user_id, '') if m.beneficiary_id is None else ''
        from schedules.daylist import cal_span, isos
        start, end = cal_span(day)
        in_span = FamilyMessage.objects.filter(facility=facility, target_date__range=(start, end))
        cal = {'cal_marks': isos(in_span.values_list('target_date', flat=True)), 'cal_mark_label': '連絡のある日',
               'cal_alerts': isos(r['sent_on'] for r in pending), 'cal_alert_label': '未確認の連絡が届いた日'}
        return render(request, 'family/staff_inbox.html', {
            **day_nav(day), **cal, 'today_rows': today_rows, 'future_rows': future_rows, 'other_days': other_days,
            'pending_here': len(shown), 'day_nav_note': f'未確認 {len(shown)} 件' if shown else '',
        })


class StaffConfirmView(LoginRequiredMixin, View):
    """確認する／確認を取り消す"""

    def post(self, request, pk):
        from schedules.daylist import parse_day
        facility = request.user.facility
        message = get_object_or_404(FamilyMessage, pk=pk, facility=facility)
        back = parse_day(request.POST.get('date'))
        if request.POST.get('undo') == '1':
            restored = services.unconfirm_message(message)
            messages.info(request, '確認を取り消しました。' + ('来所予定を元の状態に戻しました。' if restored else ''))
        else:
            was_future = message.target_date > back
            changed = services.confirm_message(message, request.user)
            text = '確認しました。保護者ページに「確認済み」と出ます。'
            if changed:
                text += f'{message.target_date.month}月{message.target_date.day}日の来所予定を「欠席」にしました。'
            elif message.is_absence and message.beneficiary_id:
                text += 'この日の来所予定は無い（または欠席になっている）ので、予定は変えていません。'
            if was_future:
                text += f'この連絡は {message.target_date.month}月{message.target_date.day}日 のページに移りました。'
            messages.success(request, text)
        from django.urls import reverse
        child = request.POST.get('child') or ''
        if child.isdigit():          # 連絡帳の欠席の子の画面から確認したときは、その画面へ戻る
            return redirect(f'{reverse("family:staff_absence", args=[int(child)])}?date={back.isoformat()}')
        return redirect(f'{reverse("family:staff_inbox")}?date={back.isoformat()}')


def book_cal(facility, day, child=None):
    """連絡帳のカレンダーの印：送った日（緑）と、来所したのにまだ送っていない日（赤。きょうまで）"""
    from schedules.daylist import cal_span, isos, visit_days
    start, end = cal_span(day)
    books = ContactBook.objects.filter(facility=facility, date__range=(start, end), status=ContactBook.STATUS_SENT)
    if child is not None:
        books = books.filter(beneficiary=child)
    today = timezone.localdate()
    sent_pairs = set(books.values_list('beneficiary_id', 'date'))
    from schedules.models import ScheduledVisit
    visits = ScheduledVisit.objects.filter(facility=facility, date__range=(start, min(end, today))).exclude(
        status=ScheduledVisit.STATUS_ABSENT)
    if child is not None:
        visits = visits.filter(beneficiary=child)
    unsent = {d for b, d in visits.values_list('beneficiary_id', 'date') if (b, d) not in sent_pairs}
    return {'cal_marks': isos(d for _, d in sent_pairs), 'cal_mark_label': '連絡帳を送った日',
            'cal_alerts': isos(unsent), 'cal_alert_label': 'まだ送っていない連絡帳がある日' if child is None else 'まだ送っていない日'}


class StaffBookListView(LoginRequiredMixin, View):
    """連絡帳（日ごと）：その日に来る子だけ。送信済み・保護者の確認・保護者からの文の有無が一目で分かる"""

    def get(self, request):
        from schedules.daylist import day_nav, parse_day
        facility = request.user.facility
        if facility is None or not facility.use_family_page:
            raise Http404
        day = parse_day(request.GET.get('date'))
        rows, absent_rows, extra_rows = services.book_rows(facility, day)
        sent = sum(1 for r in rows if r['book'] and r['book'].is_sent)
        return render(request, 'family/staff_book_list.html', {
            **day_nav(day), **book_cal(facility, day), 'rows': rows, 'absent_rows': absent_rows, 'extra_rows': extra_rows,
            'day_nav_note': f'送信済み {sent} / {len(rows)} 人',
        })


class StaffBookEditView(LoginRequiredMixin, View):
    """連絡帳を書く（1 人・1 日）：上に、保護者がその日に書いた文。下書き保存／送信"""

    def setup_objects(self, request, beneficiary_pk):
        from beneficiaries.models import Beneficiary
        from schedules.daylist import parse_day
        facility = request.user.facility
        if facility is None or not facility.use_family_page:
            raise Http404
        self.facility = facility
        self.child = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)
        self.day = parse_day(request.POST.get('date') or request.GET.get('date'))

    def context(self, **extra):
        from schedules.daylist import day_nav
        from schedules.models import ScheduledVisit
        book = ContactBook.objects.filter(facility=self.facility, beneficiary=self.child, date=self.day).first()
        journal_text = ''
        try:
            from records.models import DailyRecord
            rec = DailyRecord.objects.filter(facility=self.facility, beneficiary=self.child, date=self.day).first()
            journal_text = (rec.parent_message_draft or '').strip() if rec else ''
        except Exception:  # noqa: BLE001
            journal_text = ''
        notes, older_notes = services.notes_for_book(self.facility, self.child, self.day)
        from django.conf import settings
        return {**day_nav(self.day), **book_cal(self.facility, self.day, self.child), 'b': self.child, 'book': book,
                'notes': notes, 'older_notes': older_notes, 'ai_ok': bool(settings.ANTHROPIC_API_KEY),
                'visit': ScheduledVisit.objects.filter(facility=self.facility, beneficiary=self.child, date=self.day).first(),
                'line_linked': self.child.guardians.filter(line_linked=True).exists(),
                'line_on': services.line_ready(self.facility),
                'photos': services.book_photos(book), 'photo_max': services.BOOK_PHOTO_MAX,
                'point_max': 10,
                'edit_kind': concurrency.book_kind(self.day),
                'version': concurrency.version_token(book),
                'journal_text': journal_text, 'body_max': ContactBook.BODY_MAX,
                'day_nav_query': '', **extra}

    def get(self, request, beneficiary_pk):
        self.setup_objects(request, beneficiary_pk)
        return render(request, 'family/staff_book_edit.html', self.context())

    def post(self, request, beneficiary_pk):
        from django.urls import reverse
        self.setup_objects(request, beneficiary_pk)
        body = (request.POST.get('body') or '').strip()
        send = request.POST.get('action') == 'send'
        if send and not body:
            return render(request, 'family/staff_book_edit.html', self.context(error='内容を書いてから送信してください。', draft=body), status=400)
        photos = {'new_photos': request.FILES.getlist('photos'), 'delete_photos': request.POST.getlist('photo_delete')}
        # 開いたあとに、ほかの職員がこの連絡帳を保存していたら止める（画面の確認で「上書きする」を選んだときは force_save=1）
        sent_version = request.POST.get(concurrency.VERSION_FIELD)
        if sent_version is not None and request.POST.get(concurrency.FORCE_FIELD) != '1':
            now = concurrency.version_token(ContactBook.objects.filter(facility=self.facility, beneficiary=self.child, date=self.day).first())
            if sent_version != now:
                return render(request, 'family/staff_book_edit.html', self.context(
                    error='この画面を開いたあとに、ほかの職員がこの連絡帳を保存しました。保存を止めました。'
                          '下の文は、あなたが書いた文です。最新の内容は「開き直す」で確かめてください（写真は選び直してください）。',
                    draft=body, conflict=True, version=sent_version), status=409)
        try:
            if not send:
                # 送信済みの連絡帳は、保存だけでは書き換えない（保護者に見えている文が、知らせなしに変わらないように）
                if ContactBook.objects.filter(facility=self.facility, beneficiary=self.child, date=self.day,
                                              status=ContactBook.STATUS_SENT).exists():
                    messages.info(request, '送信済みの連絡帳は「更新する」で差し替えてください（下書きとしては保存していません）。')
                else:
                    services.save_book(self.facility, self.child, self.day, body, request.user, send=False, **photos)
                    messages.success(request, '下書きを保存しました（保護者にはまだ見えません）。')
                return redirect(f'{reverse("family:staff_book_edit", args=[self.child.pk])}?date={self.day.isoformat()}')
            book, delivered = services.save_book(self.facility, self.child, self.day, body, request.user, send=True, **photos)
        except services.PhotoError as e:
            return render(request, 'family/staff_book_edit.html',
                          self.context(error=f'{e}（保存していません。写真を選び直してください）', draft=body), status=400)
        if delivered:
            text = f'{self.child.full_name} さんの連絡帳を送信しました。'
            if services.line_ready(self.facility):
                n, errors = services.notify_book(book, request.build_absolute_uri('/'))
                if n:
                    text += f'保護者の LINE に知らせました（{n} 人）。'
                elif errors:
                    text += f'LINE での知らせは送れませんでした（{errors[0]}）。保護者ページには出ています。'
                else:
                    text += '公式 LINE につながっている保護者がいないので、LINE での知らせは送っていません。'
            messages.success(request, text)
        elif book.was_changed:
            messages.success(request, f'{self.child.full_name} さんの連絡帳を更新しました（保護者の画面の文も変わります。送信した日時と保護者の確認は、そのままです）。')
        else:
            messages.info(request, '内容は変わっていません。')
        return redirect(f'{reverse("family:staff_book")}?date={self.day.isoformat()}')


class StaffBookAiView(StaffBookEditView):
    """
    連絡帳の文を AI で作る（JSON）。action：
      viewpoints … {activity} → {viewpoints:[{text, answer}]}（評価して文章作成の観点）
      write      … {memo, activity, viewpoints} → {result}（メモ書きから・評価して）
    お試しの回数は 1 回分ずつ
    """

    def get(self, request, beneficiary_pk):
        raise Http404

    def post(self, request, beneficiary_pk):
        import json

        from django.conf import settings
        from django.http import JsonResponse

        from ai_assist import trial

        from . import book_ai
        self.setup_objects(request, beneficiary_pk)
        if not settings.ANTHROPIC_API_KEY:
            return JsonResponse({'error': 'AIを使う設定（ANTHROPIC_API_KEY）がサーバーにありません。'}, status=500)
        over = trial.check(self.facility)
        if over:
            return JsonResponse({'error': over}, status=403)
        try:
            data = json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            data = {}
        data = data if isinstance(data, dict) else {}
        action = data.get('action')
        memo = str(data.get('memo', '')).strip()[:book_ai.MEMO_MAX]
        activity = str(data.get('activity', '')).strip()[:book_ai.ACTIVITY_MAX]
        if action == 'viewpoints':
            if not activity:
                return JsonResponse({'error': '活動（例：公園で散歩）を入れてから押してください。'}, status=400)
            points, error = book_ai.viewpoints(activity)
            if error is not None:
                return error
            if not points:
                return JsonResponse({'error': '観点を作れませんでした。もう一度お試しください。'}, status=502)
            trial.use(self.facility)
            return JsonResponse({'viewpoints': points})
        if action != 'write':
            return JsonResponse({'error': '操作が分かりませんでした。'}, status=400)
        points = book_ai.clean_viewpoints(data.get('viewpoints'))
        if not memo and not any(p['answer'] for p in points):
            return JsonResponse({'error': 'メモを書くか、観点に「はい／いいえ」を付けてから押してください。'}, status=400)
        text, error = book_ai.write(self.child, memo=memo, activity=activity, points=points)
        if error is not None:
            return error
        if not text:
            return JsonResponse({'error': 'AI が文を返しませんでした。もう一度お試しください。'}, status=502)
        trial.use(self.facility)
        return JsonResponse({'result': text[:ContactBook.BODY_MAX]})


class StaffAbsenceView(LoginRequiredMixin, View):
    """
    欠席の子（1 人・1 日）：上に保護者からの欠席連絡（「保護者からの連絡」と同じ文）、下に欠席時の対応の記録を書く欄。
    印刷は、成の紙の様式の並び（StaffAbsencePrintView）。欠席時対応加算の選択は実績記録票の表示に使う
    """

    def setup_objects(self, request, beneficiary_pk):
        from beneficiaries.models import Beneficiary
        from schedules.daylist import parse_day
        facility = request.user.facility
        if facility is None or not facility.use_family_page:
            raise Http404
        self.facility = facility
        self.child = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)
        self.day = parse_day(request.POST.get('date') or request.GET.get('date'))

    def context(self, rec=None, saved=None, **extra):
        from schedules.daylist import day_nav
        from schedules.models import ScheduledVisit
        from . import absence
        msgs = absence.absence_messages(self.facility, self.child, self.day)
        if rec is None:
            rec, saved = absence.record_for(self.facility, self.child, self.day, msgs)
        return {**day_nav(self.day), 'b': self.child, 'msgs': msgs, 'rec': rec, 'saved': saved,
                'visit': ScheduledVisit.objects.filter(facility=self.facility, beneficiary=self.child, date=self.day).first(),
                'supports': absence.SUPPORTS, 'methods': absence.METHODS, 'reasons': absence.REASONS,
                'note_max': AbsenceRecord.NOTE_MAX, 'staff_default': self.facility.absence_staff_default,
                'day_nav_query': '', **extra}

    def get(self, request, beneficiary_pk):
        self.setup_objects(request, beneficiary_pk)
        return render(request, 'family/staff_absence.html', self.context())

    def post(self, request, beneficiary_pk):
        from django.urls import reverse
        from . import absence
        self.setup_objects(request, beneficiary_pk)
        rec, problem = absence.save(self.facility, self.child, self.day, request.POST, request.user)
        if problem:
            messages.error(request, problem)
            return redirect(f'{reverse("family:staff_absence", args=[self.child.pk])}?date={self.day.isoformat()}')
        text = f'{self.child.full_name} さんの欠席時の対応を保存しました。'
        if rec.addon == AbsenceRecord.ADDON_YES:
            text += '実績記録票に【欠席】と出ます。'
        elif rec.addon == AbsenceRecord.ADDON_NO:
            text += '実績記録票に【−】と出ます。'
        messages.success(request, text)
        if request.POST.get('then') == 'print':
            return redirect(f'{reverse("family:staff_absence_print", args=[self.child.pk])}?date={self.day.isoformat()}')
        return redirect(f'{reverse("family:staff_absence", args=[self.child.pk])}?date={self.day.isoformat()}')


class StaffAbsencePrintView(StaffAbsenceView):
    """欠席時の対応の記録を、紙の様式の並びで印刷する（保存ずみのものだけ）"""

    PER_PAGE = 3       # 成の様式：A4 縦に 3 件

    def get(self, request, beneficiary_pk):
        """その子の、その月の記録をまとめて（1 枚に 3 件・日付の順）。その日の記録が無ければ出さない"""
        import calendar as _cal

        from schedules.daylist import WEEK_JP

        from . import absence
        self.setup_objects(request, beneficiary_pk)
        if not AbsenceRecord.objects.filter(facility=self.facility, beneficiary=self.child, date=self.day).exists():
            raise Http404
        first = self.day.replace(day=1)
        last = self.day.replace(day=_cal.monthrange(self.day.year, self.day.month)[1])
        recs = list(AbsenceRecord.objects.filter(facility=self.facility, beneficiary=self.child, date__range=(first, last))
                    .order_by('date', 'pk'))
        for r in recs:
            r.weekday = WEEK_JP[r.date.weekday()]
            r.next_weekday = WEEK_JP[r.next_date.weekday()] if r.next_date else ''
        pages = [recs[i:i + self.PER_PAGE] for i in range(0, len(recs), self.PER_PAGE)]
        pages = [{'recs': pg, 'blank': range(self.PER_PAGE - len(pg))} for pg in pages]
        return render(request, 'family/staff_absence_print.html', {
            'b': self.child, 'day': self.day, 'pages': pages,
            'supports': absence.SUPPORTS, 'methods': absence.METHODS, 'reasons': absence.REASONS})

    def post(self, request, beneficiary_pk):
        raise Http404


# =============================================
# 予定のカレンダーと利用日申請（family/yotei.py）
# =============================================
def _day_or_404(value):
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        raise Http404


class CalendarView(FamilyMixin, View):
    """保護者ページ「利用日申請」：職員の『予定』と同じカレンダー（見るだけ）。「利用日を申請する」で日にちを選んで送る"""

    def get(self, request):
        from django.urls import reverse
        from . import yotei
        year, month = yotei.parse_ym(request.GET.get('ym'))
        applying = request.GET.get('apply') == '1'
        window = yotei.parent_window()
        view = yotei.month_view(self.facility, year, month, child=self.child, window=window if applying else None)
        flash = request.session.pop('family_flash_request', None) if request.GET.get('done') == '1' else None
        if flash:
            flash = {k: [datetime.date.fromisoformat(v) for v in vs] for k, vs in flash.items()}
        return render(request, 'family/calendar.html', {
            **self.base_context(), **view, 'cal_apply': applying, 'cal_day_base': reverse('family:calendar') + 'day/',
            'cal_query': '&apply=1' if applying else '', 'window': window, 'flash': flash,
            'error': '日にちを選んでから送信してください。' if request.GET.get('err') == '1' else '',
            'can_pick_any': any(c.get('can_pick') for w in view['weeks'] for c in w),
        })

    def post(self, request):
        from django.urls import reverse
        from . import yotei
        year, month = yotei.parse_ym(request.POST.get('ym'))
        ym = f'{year}-{month:02d}'
        days = yotei.clean_days(request.POST.getlist('dates'), yotei.parent_window())
        if not days:
            return redirect(f'{reverse("family:calendar")}?ym={ym}&apply=1&err=1')
        guardian = next(g for g in self.guardians if g.beneficiary_id == self.child.pk)
        made, skipped = yotei.apply_days(self.facility, self.child, days, via='parent',
                                         line_user_id=self.access.line_user_id, sender_name=services.sender_label(guardian))
        request.session['family_flash_request'] = {'made': [d.isoformat() for d in made], 'skipped': [d.isoformat() for d in skipped]}
        return redirect(f'{reverse("family:calendar")}?ym={ym}&done=1')


class CalendarDayView(FamilyMixin, View):
    """保護者ページ：日付を押したときの画面（その日の予定・持ち物や参加費などの詳しい内容）"""

    def get(self, request, day):
        from . import yotei
        day = _day_or_404(day)
        return render(request, 'family/calendar_day.html', {**self.base_context(), **yotei.day_info(self.facility, day, self.child),
                                                            'ym': f'{day.year}-{day.month:02d}'})


class StaffCalendarMixin(LoginRequiredMixin):
    """職員の『予定』（カレンダー）：アイコンのホームか保護者ページを使う事業所だけ"""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            facility = getattr(request.user, 'facility', None)
            if facility is None or not (facility.home_icons or facility.use_family_page):
                raise Http404
            self.facility = facility
        return super().dispatch(request, *args, **kwargs)


class StaffCalendarView(StaffCalendarMixin, View):
    """予定：日曜始まりのカレンダー。「編集」で、日付ごとに休業日・活動の予定・お出かけ先を入れる。保護者ページにも同じものが出る"""

    def get(self, request):
        from django.urls import reverse
        from . import yotei
        year, month = yotei.parse_ym(request.GET.get('ym'))
        editing = request.GET.get('edit') == '1'
        view = yotei.month_view(self.facility, year, month)
        days = [c for w in view['weeks'] for c in w if c['in_month']]
        if editing:
            # 編集の画面：日ごとに、予定（1 件以上）と、その見せる相手・詳しい内容
            for c in days:
                rows = [{'title': e.title, 'detail': e.detail, 'gids': {g.pk for g in e.group_list},
                         'fees': [(f, label, getattr(e, f)) for f, label in DayEvent.FEE_CHOICES], 'has_fee': e.has_fee}
                        for e in c['events'] if e.title or e.detail.strip() or e.has_fee] or \
                    [{'title': '', 'detail': '', 'gids': set(), 'fees': [(f, label, None) for f, label in DayEvent.FEE_CHOICES]}]
                for i, r in enumerate(rows):
                    r['i'] = i
                c['rows'] = rows
        return render(request, 'family/staff_calendar.html', {
            **view, 'editing': editing, 'cal_day_base': reverse('family:staff_calendar') + 'day/', 'cal_query': '&edit=1' if editing else '',
            'days': days, 'title_max': DayEvent.TITLE_MAX, 'detail_max': DayEvent.DETAIL_MAX, 'max_per_day': DayEvent.MAX_PER_DAY,
            'notice_groups': yotei.facility_groups(self.facility) if editing else [], 'fee_choices': DayEvent.FEE_CHOICES,
        })

    def post(self, request):
        from django.urls import reverse
        from . import yotei
        year, month = yotei.parse_ym(request.POST.get('ym'))
        back = f'{reverse("family:staff_calendar")}?ym={year}-{month:02d}'
        if request.POST.get('action') == 'seen':
            n = yotei.mark_seen(self.facility, request.user)
            if n:
                messages.success(request, '利用日申請を確認済みにしました。')
            return redirect(back)
        first, last = yotei.month_span(year, month)
        changed, d = 0, first
        while d <= last:
            iso = d.isoformat()
            # 予定は 1 日に複数（t_日付_番号・m_日付_番号＝詳しい内容・g_日付_番号＝見せる相手。'all' か、グループの番号）
            if f't_{iso}_0' in request.POST:
                entries = []
                for i in range(DayEvent.MAX_PER_DAY):
                    if f't_{iso}_{i}' not in request.POST:
                        continue
                    picked = request.POST.getlist(f'g_{iso}_{i}')
                    entries.append({'title': request.POST.get(f't_{iso}_{i}', ''), 'detail': request.POST.get(f'm_{iso}_{i}', ''),
                                    'group_ids': [] if 'all' in picked else picked,
                                    'fees': {f: request.POST.get(f'{f}_{iso}_{i}', '') for f in DayEvent.FEE_FIELDS}})
                changed += yotei.save_day(self.facility, d, f'c_{iso}' in request.POST, entries, request.user)
            d += datetime.timedelta(days=1)
        messages.success(request, f'{changed} 日ぶんの予定を保存しました。' if changed else '変わったところはありません。')
        return redirect(back)


class StaffCalendarDayView(StaffCalendarMixin, View):
    """
    予定の 1 日ぶん（見るだけ）：その日の予定・見せる相手・詳しい内容と、その日に来る子。
    書くのは、カレンダーの「編集」から（2026-11-22 成の要望。以前はここで書いていた）
    """

    def get(self, request, day):
        from schedules.daylist import day_visits
        from . import yotei
        day = _day_or_404(day)
        coming, absent = day_visits(self.facility, day)
        requested = set(UseRequest.objects.filter(facility=self.facility, date=day).values_list('beneficiary_id', flat=True))
        for v in coming + absent:
            v.requested = v.beneficiary_id in requested
        return render(request, 'family/staff_calendar_day.html', {
            **yotei.day_info(self.facility, day), 'coming': coming, 'absent': absent, 'ym': f'{day.year}-{day.month:02d}'})


class StaffApplyView(StaffCalendarMixin, View):
    """職員が代わりに利用日を申請する（保護者から口頭・紙で受けたとき）。保護者ページと同じように、カレンダーで日にちを選ぶ"""

    def children(self):
        from beneficiaries.models import Beneficiary
        return Beneficiary.objects.filter(facility=self.facility, status='active') \
            .order_by('last_name_kana', 'first_name_kana', 'pk')

    def child_of(self, value):
        try:
            return self.children().filter(pk=int(value)).first()
        except (TypeError, ValueError):
            return None

    def get(self, request):
        from . import yotei
        year, month = yotei.parse_ym(request.GET.get('ym'))
        child = self.child_of(request.GET.get('child'))
        view = yotei.month_view(self.facility, year, month, child=child, window=yotei.staff_window()) if child else \
            yotei.month_view(self.facility, year, month)
        return render(request, 'family/staff_calendar_apply.html', {
            **view, 'children': self.children(), 'child': child, 'cal_apply': bool(child),
            'cal_query': f'&child={child.pk}' if child else '',
        })

    def post(self, request):
        from django.urls import reverse
        from . import yotei
        year, month = yotei.parse_ym(request.POST.get('ym'))
        child = self.child_of(request.POST.get('child'))
        if child is None:
            raise Http404
        back = f'{reverse("family:staff_apply")}?ym={year}-{month:02d}&child={child.pk}'
        days = yotei.clean_days(request.POST.getlist('dates'), yotei.staff_window())
        if not days:
            messages.error(request, '日にちを選んでから送信してください。')
            return redirect(back)
        made, skipped = yotei.apply_days(self.facility, child, days, via='staff', staff=request.user)
        label = '・'.join(f'{d.month}/{d.day}' for d in made)
        if made:
            messages.success(request, f'{child.full_name} さんの利用日を {len(made)} 日ぶん入れました（{label}）。')
        if skipped:
            messages.warning(request, f'{len(skipped)} 日ぶんは入れていません（休業日か、すでに予定のある日）。')
        return redirect(back)


# =============================================
# お知らせ（family/notices.py）
# =============================================
class NoticeListView(FamilyMixin, View):
    """保護者ページ「お知らせ」：新しいものが上、古いものが下にたまっていく。画面が出たら「読んだ」と記録する"""
    PAGE = 30

    def get(self, request):
        from . import notices
        rows = notices.feed(self.facility, self.child)
        show_all = request.GET.get('all') == '1'
        total = rows.count()
        items = list(rows if show_all else rows[:self.PAGE])
        return render(request, 'family/notice_list.html', {
            **self.base_context(), 'items': items, 'unread': sum(1 for r in items if r.read_at is None),
            'more': total - len(items),
        })

    def post(self, request):
        from django.http import JsonResponse
        from . import notices
        guardian = next(g for g in self.guardians if g.beneficiary_id == self.child.pk)
        n = notices.mark_read(self.facility, self.child, guardian)
        if request.headers.get('X-Requested-With') == 'fetch':
            return JsonResponse({'ok': True, 'read': n})
        return redirect('family:notice')


class PlanView(FamilyMixin, View):
    """保護者ページ「個別支援計画」：本案（担当者会議を終えた計画）を読む"""

    def get(self, request):
        from support_plans import sheet
        from support_plans.models import SupportPlan
        plans = (SupportPlan.objects.filter(facility=self.facility, beneficiary=self.child,
                                            current_step__gte=SupportPlan.STEP_CONSENT)
                 .exclude(status=SupportPlan.STATUS_CLOSED).select_related('manager').order_by('-created_at')[:2])
        cards = []
        for plan in plans:
            draft = plan.get_step(SupportPlan.STEP_DRAFT)
            values = sheet.plan_values(plan, draft)
            labels = [(k, label) for k, label, _w, _h in sheet.plan_cells(self.facility)] + \
                     [(k, sheet.label_of(k, self.facility)) for k in sheet.extra_in_sheet(self.facility)]
            cells = [{'label': label, 'value': (values.get(k) or '').strip()} for k, label in labels]
            goal_cells = sheet.goal_cells(self.facility)
            goals = []
            for row in sheet.goal_rows(plan):
                g = row['goal']
                if g is None:
                    continue
                parts = [{'key': k, 'label': label.replace('（文章）', ''), 'value': (row['values'].get(k) or '').strip()}
                         for k, label, _w, _h in goal_cells if k != 'content']
                parts = [p for p in parts if p['value']]
                # 達成時期は、文で書いてあればそれを、無ければ日付を出す（両方は出さない）
                goals.append({'goal': g, 'kind': g.get_goal_type_display(), 'parts': parts,
                              'show_date': bool(g.target_date) and not any(p['key'] == 'timing' for p in parts)})
            cards.append({'plan': plan, 'draft': draft, 'cells': [c for c in cells if c['value']], 'goals': goals,
                          'agreed': plan.current_step > SupportPlan.STEP_CONSENT})
        return render(request, 'family/plan.html', {**self.base_context(), 'cards': cards})


class StaffNoticeMixin(LoginRequiredMixin):
    """職員の「お知らせ」：保護者ページを使う事業所だけ"""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            facility = getattr(request.user, 'facility', None)
            if facility is None or not facility.use_family_page:
                raise Http404
            self.facility = facility
        return super().dispatch(request, *args, **kwargs)


class StaffNoticeListView(StaffNoticeMixin, View):
    """お知らせ：これまでのお知らせの一覧（下書きは上）。「新規作成」から書く"""

    def get(self, request):
        from . import notices
        drafts, sent = notices.staff_list(self.facility)
        return render(request, 'family/staff_notice_list.html', {'drafts': drafts, 'sent': sent})


class StaffNoticeEditView(StaffNoticeMixin, View):
    """お知らせを書く：タイトル・配信先（全員／グループ／児童個別）・本文 → 下書き保存／送信。送信済みは読むだけ"""

    def notice_of(self, pk):
        return get_object_or_404(Notice, pk=pk, facility=self.facility) if pk else None

    def form_context(self, notice, values=None, problems=None):
        from . import notices
        if values is None:
            values = {'title': notice.title, 'body': notice.body, 'target_kind': notice.target_kind, 'group': notice.group,
                      'children': list(notice.children.all())} if notice else \
                     {'title': '', 'body': '', 'target_kind': Notice.TARGET_ALL, 'group': None, 'children': []}
        children = list(notices.active_children(self.facility))
        return {'notice': notice, 'v': values, 'picked': {c.pk for c in values['children']}, 'problems': problems or [],
                'children': children, 'groups': NoticeGroup.objects.filter(facility=self.facility).prefetch_related('members'),
                'title_max': Notice.TITLE_MAX, 'body_max': Notice.BODY_MAX, 'all_count': len(children),
                'line_on': services.line_ready(self.facility)}

    def get(self, request, pk=None):
        notice = self.notice_of(pk)
        if notice and notice.is_sent:
            rows = list(notice.recipients.select_related('beneficiary')
                        .order_by('beneficiary__last_name_kana', 'beneficiary__first_name_kana'))
            return render(request, 'family/staff_notice_sent.html', {
                'notice': notice, 'rows': rows, 'n_read': sum(1 for r in rows if r.read_at)})
        return render(request, 'family/staff_notice_edit.html', self.form_context(notice))

    def post(self, request, pk=None):
        from . import notices
        notice = self.notice_of(pk)
        action = request.POST.get('action')
        if action == 'delete':
            if notice:
                was_sent = notice.is_sent
                notice.delete()
                messages.success(request, 'お知らせを取り下げました（保護者ページからも消えます）。' if was_sent else '下書きを消しました。')
            return redirect('family:staff_notice')
        if notice and notice.is_sent:
            messages.info(request, '送信済みのお知らせは書き換えられません。直すときは、取り下げてから書き直してください。')
            return redirect('family:staff_notice_edit', pk=notice.pk)
        values, problems = notices.clean(self.facility, request.POST)
        if action != 'send':
            if not (values['title'] or values['body']):
                return render(request, 'family/staff_notice_edit.html',
                              self.form_context(notice, values, ['タイトルか本文を書いてから保存してください。']), status=400)
            notices.save_draft(self.facility, request.user, values, notice)
            messages.success(request, '下書きを保存しました（保護者にはまだ見えません）。')
            return redirect('family:staff_notice')
        if problems:
            return render(request, 'family/staff_notice_edit.html', self.form_context(notice, values, problems), status=400)
        notice = notices.save_draft(self.facility, request.user, values, notice)
        n = notices.send(notice, request.user)
        if not n:
            return render(request, 'family/staff_notice_edit.html',
                          self.form_context(notice, values, ['配信先に、在籍中の子がいません。配信先を確かめてください。']), status=400)
        text = f'お知らせ「{notice.title}」を {n} 人ぶん送信しました。'
        if request.POST.get('notify_line') == '1' and services.line_ready(self.facility):
            sent, errors = notices.notify(notice, request.build_absolute_uri('/'))
            if sent:
                text += f'保護者の LINE に知らせました（{sent} 人）。'
            elif errors:
                text += f'LINE での知らせは送れませんでした（{errors[0]}）。保護者ページには出ています。'
            else:
                text += '公式 LINE につながっている保護者がいないので、LINE での知らせは送っていません。'
        messages.success(request, text)
        return redirect('family:staff_notice')


class StaffNoticeGroupView(StaffNoticeMixin, View):
    """お知らせの配信先のグループ：作る・直す・消す"""

    def context(self, group=None, problem='', name=None, picked=None):
        from . import notices
        return {'groups': NoticeGroup.objects.filter(facility=self.facility).prefetch_related('members'), 'group': group,
                'children': notices.active_children(self.facility), 'problem': problem, 'name_max': NoticeGroup.NAME_MAX,
                'name': name if name is not None else (group.name if group else ''),
                'picked': picked if picked is not None else ({b.pk for b in group.members.all()} if group else set())}

    def group_of(self, pk):
        return get_object_or_404(NoticeGroup, pk=pk, facility=self.facility) if pk else None

    def get(self, request, pk=None):
        return render(request, 'family/staff_notice_groups.html', self.context(self.group_of(pk)))

    def post(self, request, pk=None):
        from . import notices
        group = self.group_of(pk)
        if request.POST.get('action') == 'delete':
            if group:
                name = group.name
                group.delete()
                messages.success(request, f'グループ「{name}」を消しました（送信済みのお知らせはそのままです）。')
            return redirect('family:staff_notice_groups')
        name = (request.POST.get('name') or '').strip()[:NoticeGroup.NAME_MAX]
        ids = [int(v) for v in request.POST.getlist('members') if str(v).isdigit()]
        members = list(notices.active_children(self.facility).filter(pk__in=ids))
        problem = ''
        if not name:
            problem = 'グループの名前を書いてください。'
        elif NoticeGroup.objects.filter(facility=self.facility, name=name).exclude(pk=group.pk if group else None).exists():
            problem = '同じ名前のグループがあります。'
        elif not members:
            problem = 'グループに入れる子を選んでください。'
        if problem:
            return render(request, 'family/staff_notice_groups.html',
                          self.context(group, problem, name, {b.pk for b in members}), status=400)
        if group is None:
            group = NoticeGroup.objects.create(facility=self.facility, name=name)
        else:
            group.name = name
            group.save(update_fields=['name'])
        group.members.set(members)
        messages.success(request, f'グループ「{name}」を保存しました（{len(members)} 人）。')
        return redirect('family:staff_notice_groups')
