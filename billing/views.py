"""
請求管理のビュー
- BillingMatrixView : 請求マトリックス画面（利用者×日付グリッド）
- CellPopupView     : セルタップ時のポップアップ内容を返す（HTMX partial）
- CellUpdateView    : セルの状態・加算を保存する
- LoadFromScheduleView : 月の予定を一括読み込み
"""

import calendar
import csv
import urllib.parse
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.forms import inlineformset_factory
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from beneficiaries.models import Beneficiary
from facilities.models import SupportContentTag, AddonMaster, facility_addon_rows
from . import codes, readiness
from schedules.models import ScheduledVisit

from .forms import CopaymentManagementForm, CopaymentOfficeRecordForm
from .models import BillingMatrixAddon, BillingMatrixEntry, CopaymentManagement, CopaymentOfficeRecord, MonthlyReduction
from config.utils import date_or_404, month_or_404, to_int
from django.urls import reverse
from config.concurrency import check_conflict


class BillingEnabledMixin:
    """施設設定で請求機能を使わない場合はホームへ戻す"""

    def dispatch(self, request, *args, **kwargs):
        facility = getattr(request.user, 'facility', None)
        if request.user.is_authenticated and facility is not None and not facility.use_billing:
            messages.info(request, '請求機能はこの事業所では使わない設定です（施設設定 → 使う機能 で変更できます）。')
            return redirect('facilities:dashboard')
        return super().dispatch(request, *args, **kwargs)


class BillingMatrixView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    請求マトリックス画面（S-07）
    縦軸＝利用者、横軸＝日付で、月ごとの利用状況を一覧表示する。
    ScheduledVisit（確認済み来所）をベースに表示し、
    BillingMatrixEntry が保存済みのセルは確定済みとして扱う。
    """

    def get(self, request, year=None, month=None):
        today = date.today()
        if year is None:
            year = today.year
        if month is None:
            month = today.month

        # 前月・翌月の計算
        if month == 1:
            prev_year, prev_month = year - 1, 12
        else:
            prev_year, prev_month = year, month - 1
        if month == 12:
            next_year, next_month = year + 1, 1
        else:
            next_year, next_month = year, month + 1

        year, month = month_or_404(year, month)
        _, days_in_month = calendar.monthrange(year, month)
        days = list(range(1, days_in_month + 1))
        day_headers = [
            {'day': d, 'weekday': date(year, month, d).weekday()}
            for d in days
        ]

        facility = request.user.facility

        # 在籍中の利用者（50音順）
        beneficiaries = Beneficiary.objects.filter(
            facility=facility,
            status='active',
        ).order_by('last_name_kana', 'first_name_kana')

        # 該当月のScheduledVisitを取得
        # 「来所済み（attended）」と「欠席（absent）」のみ対象とする
        # ・scheduled（予定のみ）：実際に来所したか未確認 → 請求対象外
        # ・canceled（施設都合キャンセル）：請求対象外
        # ・transferred（振替）：BillingMatrixEntryで直接管理
        visits = ScheduledVisit.objects.filter(
            facility=facility,
            date__year=year,
            date__month=month,
            status__in=['attended', 'absent'],
        )

        # visit_map: {(beneficiary_id, day): visit_status}
        visit_map = {
            (v.beneficiary_id, v.date.day): v.status
            for v in visits
        }

        # BillingMatrixEntry の取得（加算数・確認済みフラグ用）
        entries = BillingMatrixEntry.objects.filter(
            facility=facility,
            date__year=year,
            date__month=month,
        ).prefetch_related('addons')

        # addon_count_map:  {(beneficiary_id, day): addon_count}
        # saved_entry_map:  {(beneficiary_id, day): entry_status}
        # confirmed_set:    ポップアップで手動確認済みのセル集合（is_finalized=True）
        addon_count_map = {}
        saved_entry_map = {}
        confirmed_set   = set()
        for entry in entries:
            key = (entry.beneficiary_id, entry.date.day)
            saved_entry_map[key] = entry.status
            if entry.is_finalized:
                confirmed_set.add(key)
            count = entry.addons.filter(is_applied=True).count()
            if count > 0:
                addon_count_map[key] = count

        # マトリックスデータを組み立て
        matrix = []
        for beneficiary in beneficiaries:
            cells = []
            attended_count = 0
            for day in days:
                key = (beneficiary.pk, day)
                visit_status  = visit_map.get(key)        # ScheduledVisit のステータス
                entry_status  = saved_entry_map.get(key)  # BillingMatrixEntry のステータス
                addon_count   = addon_count_map.get(key, 0)

                # 表示ステータス：BillingMatrixEntry 優先、なければ ScheduledVisit
                display_status = entry_status if entry_status is not None else visit_status
                # ポップアップで手動確認済み（is_finalized=True）のときのみ is_saved=True
                # 一括確定（LoadFromScheduleView）で作成されたエントリーは is_finalized=False → ◆表示
                is_saved       = key in confirmed_set
                is_clickable   = display_status is not None  # 予定または確定済みがある

                cells.append({
                    'day':            day,
                    'display_status': display_status,
                    'addon_count':    addon_count,
                    'is_saved':       is_saved,
                    'is_clickable':   is_clickable,
                })
                if display_status == 'attended':
                    attended_count += 1

            matrix.append({
                'beneficiary':   beneficiary,
                'cells':         cells,
                'attended_count': attended_count,
            })

        total_attended_days = sum(row['attended_count'] for row in matrix)

        # 未確認セル（ScheduledVisitはあるがBillingMatrixEntryがないセル）の件数
        unsaved_count = sum(
            1
            for row in matrix
            for cell in row['cells']
            if cell['display_status'] is not None and not cell['is_saved']
        )

        return render(request, 'billing/matrix.html', {
            'year':               year,
            'month':              month,
            'days':               days,
            'day_headers':        day_headers,
            'matrix':             matrix,
            'total_attended_days': total_attended_days,
            'prev_year':          prev_year,
            'prev_month':         prev_month,
            'next_year':          next_year,
            'next_month':         next_month,
            'today':              today,
            'unsaved_count':      unsaved_count,
            'ready_issues':       readiness.issues(facility, date(year, month, 1)),
            'diff_issues':        readiness.month_diff(facility, year, month),
        })


class CellPopupView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    セルタップ時のポップアップ内容を返す（HTMX partial）。
    利用者×日付の状態・加算を確認・編集するフォームを表示する。
    """

    def get(self, request, beneficiary_pk, year, month, day):
        facility    = request.user.facility
        beneficiary = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)
        target_date = date_or_404(year, month, day)

        # ScheduledVisit から現在の状態を取得（「予定」は除外）
        visit = ScheduledVisit.objects.filter(
            facility=facility,
            beneficiary=beneficiary,
            date=target_date,
        ).exclude(status='scheduled').first()

        # BillingMatrixEntry を取得（なければ visit の状態を初期値として使用）
        entry = BillingMatrixEntry.objects.filter(
            facility=facility,
            beneficiary=beneficiary,
            date=target_date,
        ).first()

        current_status = entry.status if entry else (visit.status if visit else 'attended')
        current_kubun = (entry.time_kubun if entry and entry.time_kubun else codes.default_kubun(facility, target_date))

        # 現在適用されている加算のIDセット
        applied_addon_ids = set()
        if entry:
            applied_addon_ids = set(
                BillingMatrixAddon.objects.filter(entry=entry, is_applied=True)
                .values_list('addon_id', flat=True)
            )

        # 個別加算の一覧：施設設定で「算定する」にしたもの（設定が無ければ全部）と、このセルにもう付いているもの
        # 利用者の区分（重心・医療的ケア）に当てはまらない加算（一般の延長支援・ほかの区分の上乗せなど）は出さない
        enabled = {r.pk for r in facility_addon_rows(facility, addon_type='individual', enabled_only=True)}
        shown = [r for r in facility_addon_rows(facility, addon_type='individual')
                 if r.pk in applied_addon_ids or (r.pk in enabled and codes.addon_applies(r.name, beneficiary))]
        individual_addons = [r.addon for r in shown]

        # 手動保存済みの加算がない場合のみ自動提案を実施
        is_auto_suggested = not bool(applied_addon_ids)
        if is_auto_suggested:
            applied_addon_ids = _suggest_addons(visit, facility, target_date, beneficiary, individual_addons)
            # 重心・医療的ケア児の送迎には上乗せも一緒に付ける
            applied_addon_ids |= codes.companion_addons(beneficiary, [r for r in shown if r.pk in applied_addon_ids], shown)

        addon_list = [{'addon': r.addon, 'is_applied': r.pk in applied_addon_ids, 'row': r} for r in shown]

        # 日次記録が存在するか確認（リンク用）
        from records.models import DailyRecord
        daily_record = DailyRecord.objects.filter(
            facility=facility,
            beneficiary=beneficiary,
            date=target_date,
        ).first()

        return render(request, 'billing/cell_popup.html', {
            'beneficiary':    beneficiary,
            'target_date':    target_date,
            'year':           year,
            'month':          month,
            'day':            day,
            'current_status': current_status,
            'addon_list':     addon_list,
            'is_auto_suggested': is_auto_suggested,
            'daily_record':   daily_record,
            'kubun_rows':     [(k, label, facility.base_units_for(beneficiary, k)) for k, label in codes.KUBUN_CHOICES],
            'current_kubun':  current_kubun,
        })


def _suggest_addons(visit, facility, target_date, beneficiary, individual_addons):
    """
    日次記録・予定データをもとに加算の候補IDセットを返す（自動チェック用）。
    手動保存済みのケースでは呼ばれない。
    """
    import datetime
    from records.models import DailyRecord

    suggested_ids = set()

    addon_map = {a.name: a.pk for a in individual_addons}

    def find_addon_id(keyword):
        for name, pk in addon_map.items():
            if keyword in name:
                return pk
        return None

    # 欠席時対応加算：欠席ステータスから判定。欠席時の対応の記録で「該当しない」を選んだ日は付けない
    from family.absence import addon_of
    if visit and visit.status == 'absent' and addon_of(facility, beneficiary, target_date) != 'no':
        pk = find_addon_id('欠席時対応加算')
        if pk:
            suggested_ids.add(pk)

    # 送迎加算：ScheduledVisit の has_pickup / has_dropoff チェックボックスで判定
    # （日誌の支援タグより優先。予定で明示的にチェックされた情報を使う）
    if visit:
        if visit.has_pickup:
            pk = find_addon_id('送迎加算（往')
            if pk:
                suggested_ids.add(pk)
        if visit.has_dropoff:
            pk = find_addon_id('送迎加算（復')
            if pk:
                suggested_ids.add(pk)

    # アイコンのホームの事業所（成）：送迎と延長支援加算は、実績記録票と同じ決まりで（schedules/jisseki_rules.py）
    if visit and facility.home_icons and visit.status != 'absent':
        from schedules import jisseki_rules as rules
        pickup, dropoff = rules.ride(visit, rules.child_setting(beneficiary))
        for on, keyword in ((pickup, '送迎加算（往'), (dropoff, '送迎加算（復')):
            pk = find_addon_id(keyword) if on else None
            if pk:
                suggested_ids.add(pk)
        level = rules.extend_of_visit(facility, visit)
        pk = find_addon_id(rules.EXTEND_ADDON_NAMES[level]) if level else None
        if pk:
            suggested_ids.add(pk)

    # 日次記録データが必要な加算（DailyRecord を取得）
    try:
        record = DailyRecord.objects.get(
            facility=facility,
            beneficiary=beneficiary,
            date=target_date,
        )

        # 延長支援加算：退室時間と施設の通常終了時刻を比較
        # （アイコンのホームの事業所＝成は、実績記録票と同じ決まりで下の関数の外で決める）
        if record.exit_time and facility.standard_close_time and not facility.home_icons:
            close_dt  = datetime.datetime.combine(target_date, facility.standard_close_time)
            depart_dt = datetime.datetime.combine(target_date, record.exit_time)
            diff_minutes = (depart_dt - close_dt).total_seconds() / 60

            if 30 <= diff_minutes < 60:
                pk = find_addon_id('延長支援加算（30分以上1時間未満）')
                if pk:
                    suggested_ids.add(pk)
            elif 60 <= diff_minutes < 120:
                pk = find_addon_id('延長支援加算（1時間以上2時間未満）')
                if pk:
                    suggested_ids.add(pk)
            elif diff_minutes >= 120:
                pk = find_addon_id('延長支援加算（2時間以上）')
                if pk:
                    suggested_ids.add(pk)

        # 送迎加算（補完）：日誌の支援タグ「迎え支援」「送り支援」でも判定する
        # 予定チェックと日誌タグのどちらかに入っていれば加算を提案する
        if record.support_tags.filter(name__icontains='迎え').exists():
            pk = find_addon_id('送迎加算（往')
            if pk:
                suggested_ids.add(pk)
        if record.support_tags.filter(name__icontains='送り').exists():
            pk = find_addon_id('送迎加算（復')
            if pk:
                suggested_ids.add(pk)

        # 入浴支援加算：支援内容タグ名に「入浴」が含まれるか確認
        if record.support_tags.filter(name__icontains='入浴').exists():
            pk = find_addon_id('入浴支援加算')
            if pk:
                suggested_ids.add(pk)

    except DailyRecord.DoesNotExist:
        pass

    return suggested_ids


class CellUpdateView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    セルの状態・加算を保存する。
    BillingMatrixEntry と ScheduledVisit を両方更新して整合性を保つ。
    """

    def post(self, request, beneficiary_pk, year, month, day):
        facility    = request.user.facility
        beneficiary = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)
        target_date = date_or_404(year, month, day)

        new_status = request.POST.get('status')
        if new_status not in ('attended', 'absent', 'transferred'):
            new_status = 'attended'

        # BillingMatrixEntry を更新または作成
        # is_finalized=True = ポップアップで手動確認済み（◆を消す）
        kubun = to_int(request.POST.get('time_kubun'))
        if kubun not in (1, 2, 3):
            kubun = codes.default_kubun(facility, target_date)
        entry, _ = BillingMatrixEntry.objects.update_or_create(
            facility    = facility,
            beneficiary = beneficiary,
            date        = target_date,
            defaults    = {'status': new_status, 'is_finalized': True, 'time_kubun': kubun},
        )
        snapshot_entry(entry, facility, beneficiary)

        # ScheduledVisit の状態も同期更新（整合性のため）
        ScheduledVisit.objects.filter(
            facility    = facility,
            beneficiary = beneficiary,
            date        = target_date,
        ).exclude(status='scheduled').update(status=new_status)

        # 加算を更新（いったん全削除して選択されたものを再登録）
        BillingMatrixAddon.objects.filter(entry=entry).delete()
        selected_addon_ids = request.POST.getlist('addon_ids')
        # 重心・医療的ケア児：送迎を付けたら上乗せも付ける（画面で外されていても、片道ごとの上乗せは算定もれになりやすい）
        rows = {str(r.pk): r for r in facility_addon_rows(facility, addon_type='individual')}
        chosen = [rows[i] for i in selected_addon_ids if i in rows]
        for pk in codes.companion_addons(beneficiary, chosen, [r for r in rows.values() if r.is_enabled]):
            if str(pk) not in selected_addon_ids:
                selected_addon_ids.append(str(pk))
        for addon_id in selected_addon_ids:
            try:
                addon = AddonMaster.objects.get(pk=addon_id, is_active=True, addon_type='individual')
                BillingMatrixAddon.objects.create(entry=entry, addon=addon, is_applied=True)
            except AddonMaster.DoesNotExist:
                pass

        addon_count = len(selected_addon_ids)
        messages.success(
            request,
            f'{beneficiary.full_name}（{month}月{day}日）を保存しました。'
            + (f'　加算 {addon_count}件' if addon_count else ''),
        )
        return redirect('billing:matrix_month', year=year, month=month)


class LoadFromScheduleView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    指定年月の ScheduledVisit を一括読み込みして BillingMatrixEntry を作成する。
    すでにエントリーが存在するセルは上書きしない。
    """

    STATUS_MAP = {
        'attended': 'attended',
        'absent':   'absent',
        # scheduled / canceled はスキップ
    }

    def post(self, request, year, month):
        facility = request.user.facility
        year, month = month_or_404(year, month)

        visits = ScheduledVisit.objects.filter(
            beneficiary__facility=facility,
            date__year=year,
            date__month=month,
        ).filter(status__in=['attended', 'absent']).select_related('beneficiary')

        created = 0
        skipped = 0
        for visit in visits:
            billing_status = self.STATUS_MAP.get(visit.status)
            if not billing_status:
                continue
            entry, is_new = BillingMatrixEntry.objects.get_or_create(
                facility    = facility,
                beneficiary = visit.beneficiary,
                date        = visit.date,
                defaults    = {'status': billing_status, 'time_kubun': codes.default_kubun(facility, visit.date)},
            )
            if is_new:
                snapshot_entry(entry, facility, visit.beneficiary)
                created += 1
            else:
                skipped += 1

        if created:
            msg = f'{year}年{month}月の予定を {created} 件一括確定しました。'
            if skipped:
                msg += f'（{skipped} 件は既入力のためスキップ）'
            messages.success(request, msg)
        else:
            messages.info(request, f'新たに読み込める予定はありませんでした。（既入力 {skipped} 件）')

        return redirect('billing:matrix_month', year=year, month=month)


class CopaymentListView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    利用者負担上限額管理 一覧（月次）。
    在籍中の利用者ごとに、当月の上限額管理レコードの有無を表示する。
    """

    def get(self, request, year=None, month=None):
        today = date.today()
        if year is None:
            year = today.year
        if month is None:
            month = today.month
        year, month = month_or_404(year, month)

        if month == 1:
            prev_year, prev_month = year - 1, 12
        else:
            prev_year, prev_month = year, month - 1
        if month == 12:
            next_year, next_month = year + 1, 1
        else:
            next_year, next_month = year, month + 1

        facility = request.user.facility
        year_month = f'{year}-{month:02d}'

        beneficiaries = Beneficiary.objects.filter(
            facility=facility,
            status='active',
        ).order_by('last_name_kana', 'first_name_kana')

        mgmt_map = {
            m.beneficiary_id: m
            for m in CopaymentManagement.objects.filter(
                facility=facility,
                year_month=year_month,
            )
        }

        from . import copayment as cp
        rows = []
        for b in beneficiaries:
            m = mgmt_map.get(b.pk)
            rows.append({
                'beneficiary': b,
                'management':  m,
                'can_print_sheet': bool(m and m.is_upper_limit_manager),
                'is_manager_here': b.is_copayment_manager_here,
                'judge': cp.judge(facility, b, year, month, m),
            })
        targets = [r for r in rows if r['judge']['target']]
        return render(request, 'billing/copayment_list.html', {
            'year':       year,
            'month':      month,
            'prev_year':  prev_year,
            'prev_month': prev_month,
            'next_year':  next_year,
            'next_month': next_month,
            'rows':       rows,
            'today':      today,
            'targets':    targets,
            'waiting':    sum(1 for r in targets if r['judge']['state'] == 'other' and 'FAX の結果待ち' in r['judge']['text']),
            'fax_choices': cp.FAX_CHOICES,
            'has_prev':   CopaymentManagement.objects.filter(facility=facility, year_month=f'{prev_year}-{prev_month:02d}').exists(),
        })

    def post(self, request, year, month):
        """一覧からの操作：fax（FAX の結果をまとめて反映。ids と choice・amount）・copy_prev（先月の設定を写す）"""
        from . import copayment as cp
        year, month = month_or_404(year, month)
        facility = request.user.facility
        back = redirect('billing:copayment_list_month', year=year, month=month)
        action = request.POST.get('action')
        if action == 'copy_prev':
            n = cp.copy_from_prev_month(facility, year, month)
            messages.success(request, f'先月の上限管理（管理する／しない・事業所の並び）を {n} 人に写しました。当施設の額は今月の請求から入れています。'
                             if n else '写せる人がいません（先月の記録が無いか、今月すでに入力ずみ）。')
            return back
        if action == 'fax':
            ids = [to_int(x, -1) for x in request.POST.getlist('ids')]
            choice = request.POST.get('choice')
            amount = to_int(request.POST.get('amount'))
            if choice not in dict(cp.FAX_CHOICES) or (choice == 'amount' and amount is None):
                messages.error(request, '反映する結果（0 円・全額・金額）を選んでください。')
                return back
            people = [b for b in Beneficiary.objects.filter(facility=facility, pk__in=ids)
                      if cp.judge(facility, b, year, month, CopaymentManagement.objects.filter(facility=facility, beneficiary=b, year_month=f'{year}-{month:02d}').first())['state'] == 'other']
            if not people:
                messages.error(request, '反映する利用者（ほかの事業所が管理する人）に印を付けてください。')
                return back
            for b in people:
                cp.apply_fax_result(facility, b, year, month, choice, amount)
            label = dict(cp.FAX_CHOICES)[choice] if choice != 'amount' else f'{amount:,} 円'
            messages.success(request, f'{len(people)} 人に FAX の結果「{label}」を反映しました（ほかの事業所が管理）：'
                             + '、'.join(b.full_name for b in people[:10]) + (f' ほか {len(people) - 10} 人' if len(people) > 10 else '') + '。')
            return back
        messages.error(request, '操作を選んでください。')
        return back


class CopaymentEditView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    利用者負担上限額管理 編集画面。
    CopaymentManagement 本体＋事業所別実績（formset）を同時に保存する。
    """

    def _get_formset_class(self, extra=3):
        return inlineformset_factory(
            CopaymentManagement,
            CopaymentOfficeRecord,
            form=CopaymentOfficeRecordForm,
            extra=extra,
            can_delete=True,
        )

    @staticmethod
    def _office_initials(facility, beneficiary):
        """利用者に登録した利用事業所から、実績行の初期値を作る（当施設を先頭に）"""
        offices = list(beneficiary.offices.all())
        rows = []
        if not any(o.is_this_office for o in offices):
            rows.append({'is_this_office': True, 'office_name': facility.name, 'office_number': facility.office_number})
        for o in offices:
            rows.append({'is_this_office': o.is_this_office,
                         'office_name': facility.name if o.is_this_office else o.name,
                         'office_number': (facility.office_number or o.office_number) if o.is_this_office else o.office_number})
        return rows

    def get(self, request, beneficiary_pk, year, month):
        facility    = request.user.facility
        beneficiary = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)
        year_month  = f'{year}-{month:02d}'

        management = CopaymentManagement.objects.filter(
            facility=facility,
            beneficiary=beneficiary,
            year_month=year_month,
        ).first()

        from . import copayment as cp
        cap = cp.cap_for(beneficiary, year, month)
        total_cost, burden = cp.this_office_amounts(facility, beneficiary, year, month)
        if management:
            form = CopaymentManagementForm(instance=management)
            formset = self._get_formset_class()(instance=management)
        else:
            # 利用者に登録した利用事業所を初期値にする（上限管理事業所のフラグも）。当施設の額は請求と同じ計算で入れる
            initials = self._office_initials(facility, beneficiary)
            for init in initials:
                if init.get('is_this_office'):
                    init.update({'total_cost': total_cost or 0, 'original_copayment': burden or 0, 'adjusted_copayment': burden or 0})
            form = CopaymentManagementForm(instance=CopaymentManagement(
                is_upper_limit_manager=beneficiary.is_copayment_manager_here or not beneficiary.offices.exists(),
            ))
            formset = self._get_formset_class(extra=max(3, len(initials) + 1))(instance=CopaymentManagement())
            for f, init in zip(formset.forms, initials):
                f.initial = init

        return render(request, 'billing/copayment_edit.html', {
            'beneficiary': beneficiary,
            'year':        year,
            'month':       month,
            'year_month':  year_month,
            'form':        form,
            'formset':     formset,
            'conflict':    None,
            'management':  management,
            'can_print_sheet': bool(management and management.is_upper_limit_manager),
            'cap': cap, 'this_total_cost': total_cost, 'this_burden': burden,
        })

    def post(self, request, beneficiary_pk, year, month):
        facility    = request.user.facility
        beneficiary = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)
        year_month  = f'{year}-{month:02d}'

        management, _ = CopaymentManagement.objects.get_or_create(
            facility    = facility,
            beneficiary = beneficiary,
            year_month  = year_month,
            defaults    = {'is_upper_limit_manager': True, 'management_result': '2'},
        )

        conflict = check_conflict(request, management)
        form    = CopaymentManagementForm(request.POST, instance=management)
        FormSet = self._get_formset_class()
        formset = FormSet(request.POST, instance=management)

        if conflict:
            messages.error(request, conflict)
        elif form.is_valid() and formset.is_valid():
            form.save()
            records = formset.save()
            # 「当施設」の行を1つだけ立てる（事業所番号か名前が当施設と一致する行、なければ先頭行）
            self._mark_this_office(management, facility)
            if request.POST.get('action') == 'allocate':
                # 配分：当施設を先に上限まで充て、残りをほかの事業所に順に。管理結果も決める
                from . import copayment as cp
                cap = cp.cap_for(beneficiary, year, month)
                if not cap:
                    messages.error(request, '受給者証の負担上限月額が登録されていないため配分できません。利用者情報の受給者証を確かめてください。')
                    return redirect('billing:copayment_edit', beneficiary_pk=beneficiary_pk, year=year, month=month)
                rows = list(management.office_records.all())
                adjusted, result = cp.allocate(cap, [{'is_this_office': r.is_this_office, 'original_copayment': r.original_copayment} for r in rows])
                for r, a in zip(rows, adjusted):
                    if r.adjusted_copayment != a:
                        r.adjusted_copayment = a
                        r.save(update_fields=['adjusted_copayment'])
                management.management_result = result
                management.save(update_fields=['management_result', 'updated_at'])
                messages.success(request, f'上限 {cap:,} 円で配分しました：' + '、'.join(f'{r.office_name} {a:,} 円' for r, a in zip(rows, adjusted))
                                 + f'。管理結果は「{management.get_management_result_display()}」。')
                return redirect('billing:copayment_edit', beneficiary_pk=beneficiary_pk, year=year, month=month)
            messages.success(
                request,
                f'{beneficiary.full_name}（{month}月）の上限額管理を保存しました。',
            )
            return redirect('billing:copayment_list_month', year=year, month=month)

        return render(request, 'billing/copayment_edit.html', {
            'beneficiary': beneficiary,
            'year':        year,
            'month':       month,
            'year_month':  year_month,
            'form':        form,
            'formset':     formset,
            'conflict':    conflict,
            'management':  management,
        })


    @staticmethod
    def _mark_this_office(management, facility):
        rows = list(management.office_records.all())
        if not rows:
            return
        mine = next((r for r in rows if facility.office_number and r.office_number == facility.office_number), None) \
            or next((r for r in rows if r.office_name == facility.name), None) \
            or next((r for r in rows if r.is_this_office), None) \
            or rows[0]
        for r in rows:
            flag = r.pk == mine.pk
            if r.is_this_office != flag:
                r.is_this_office = flag
                r.save(update_fields=['is_this_office'])


class CopaymentSheetView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    利用者負担上限額管理結果票（他事業所への送付用）を PDF で出す。
    当施設が上限管理事業所のときだけ。送付状（他事業所ごと）を先頭に付ける。
    ?fmt=html で画面表示、?office=<pk> で送付先を1事業所に絞る。
    """

    def get(self, request, beneficiary_pk, year, month):
        from config.pdf import pdf_or_html
        facility    = request.user.facility
        beneficiary = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)
        year, month = month_or_404(year, month)
        management  = get_object_or_404(CopaymentManagement, facility=facility, beneficiary=beneficiary,
                                        year_month=f'{year}-{month:02d}')
        if not management.is_upper_limit_manager:
            messages.error(request, '当施設が上限額管理事業所のときだけ管理結果票を出せます。')
            return redirect('billing:copayment_edit', beneficiary_pk=beneficiary_pk, year=year, month=month)

        records = list(management.office_records.all())
        others  = [r for r in records if not r.is_this_office]
        office_pk = to_int(request.GET.get('office'))
        if office_pk is not None:
            others = [r for r in others if r.pk == office_pk]
        # 送付先の連絡先（利用者の利用事業所に登録があれば）
        offices = {o.office_number: o for o in beneficiary.offices.filter(is_this_office=False) if o.office_number}
        offices_by_name = {o.name: o for o in beneficiary.offices.filter(is_this_office=False)}
        letters = []
        for r in others:
            o = offices.get(r.office_number) or offices_by_name.get(r.office_name)
            letters.append({'record': r, 'office': o})

        from .copayment import cert_for_month
        cert = cert_for_month(beneficiary, year, month) or beneficiary.recipient_certificates.order_by('-valid_until').first()
        ctx = {
            'facility':    facility,
            'beneficiary': beneficiary,
            'management':  management,
            'records':     records,
            'letters':     letters,
            'year':        year,
            'month':       month,
            'cert':        cert,
            'total_cost':  sum(r.total_cost for r in records),
            'total_original': sum(r.original_copayment for r in records),
            'total_adjusted': sum(r.adjusted_copayment for r in records),
            'issued_date': date.today(),
            'back_url':    reverse('billing:copayment_edit', args=[beneficiary_pk, year, month]),
        }
        return pdf_or_html(request, 'billing/pdf/copayment_sheet.html', ctx,
                           f'上限額管理結果票_{beneficiary.full_name}_{year}{month:02d}')


class CopaymentOfficeListView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    利用者負担額一覧表（送付先の事業所ごと）。当施設が上限額管理事業所として管理した月の結果を、
    相手の事業所ごとに 1 枚にまとめて PDF で出す（結果票を 1 人ずつ送る代わりに、まとめて FAX するため）。
    ?ids=<利用者pk>&ids=… で利用者を絞れる。?fmt=html で画面表示
    """

    def get(self, request, year, month):
        from config.pdf import pdf_or_html
        from . import copayment as cp
        facility = request.user.facility
        year, month = month_or_404(year, month)
        mgmts = (CopaymentManagement.objects.filter(facility=facility, year_month=f'{year}-{month:02d}', is_upper_limit_manager=True)
                 .select_related('beneficiary').prefetch_related('office_records', 'beneficiary__offices'))
        ids = [to_int(x, -1) for x in request.GET.getlist('ids')]
        if ids:
            mgmts = mgmts.filter(beneficiary_id__in=ids)
        labels = dict(CopaymentManagement.MANAGEMENT_RESULT_CHOICES)
        groups = {}
        for m in mgmts:
            records = list(m.office_records.all())
            mine = next((r for r in records if r.is_this_office), None)
            cert = cp.cert_for_month(m.beneficiary, year, month)
            for r in records:
                if r.is_this_office:
                    continue
                key = (r.office_number or '', r.office_name)
                g = groups.setdefault(key, {'office_number': r.office_number, 'office_name': r.office_name, 'contact': None, 'rows': []})
                # 送付先の連絡先：利用者の「利用事業所」の登録から。FAX や担当者が入っている登録を優先
                cand = next((o for o in m.beneficiary.offices.all() if not o.is_this_office
                             and ((r.office_number and o.office_number == r.office_number) or o.name == r.office_name)), None)
                cur = g['contact']
                if cand is not None and (cur is None or (not cur.fax and cand.fax) or (not cur.fax and not cur.contact_name and cand.contact_name)):
                    g['contact'] = cand
                g['rows'].append({
                    'beneficiary': m.beneficiary, 'cert': cert, 'cap': cp.cap_for(m.beneficiary, year, month),
                    'result': m.management_result, 'result_label': labels.get(m.management_result, ''),
                    'total_cost': r.total_cost, 'original': r.original_copayment, 'adjusted': r.adjusted_copayment,
                    'mine_adjusted': mine.adjusted_copayment if mine else 0,
                })
        offices = sorted(groups.values(), key=lambda g: (g['office_name'], g['office_number']))
        for g in offices:
            g['rows'].sort(key=lambda x: (x['beneficiary'].last_name_kana, x['beneficiary'].first_name_kana))
            g['sum_total_cost'] = sum(x['total_cost'] for x in g['rows'])
            g['sum_original'] = sum(x['original'] for x in g['rows'])
            g['sum_adjusted'] = sum(x['adjusted'] for x in g['rows'])
        if not offices:
            messages.warning(request, f'{year}年{month}月は、当施設が管理して保存した上限額管理（ほかの事業所の行があるもの）がありません。'
                                      '「入力」でほかの事業所の額を入れて保存してから出してください。')
            return redirect('billing:copayment_list_month', year=year, month=month)
        ctx = {'facility': facility, 'year': year, 'month': month, 'offices': offices, 'issued_date': date.today(),
               'people': sum(len(g['rows']) for g in offices),
               'back_url': reverse('billing:copayment_list_month', args=[year, month])}
        return pdf_or_html(request, 'billing/pdf/copayment_office_list.html', ctx, f'負担額一覧表_{year}{month:02d}')


class BillingCsvView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    月次請求集計 CSV ダウンロード（国保連請求作成・請求ソフト入力の参照資料）。
    利用者ごとの利用日数・欠席日数・加算件数などをまとめて出力する。
    Excel で開けるよう UTF-8 BOM 付き（utf-8-sig）で出力する。
    """

    def get(self, request, year, month):
        import urllib.parse
        from beneficiaries.models import RecipientCertificate

        today = date.today()
        facility = request.user.facility
        year, month = month_or_404(year, month)
        month_start = date(year, month, 1)

        # 個別加算（事業所の単位数の上書きを含む）。列は「算定する」にしたものと、この月に付いているもの
        addon_rows_all = facility_addon_rows(facility, addon_type='individual')
        individual_rows = {r.pk: r for r in addon_rows_all}        # 送迎の上乗せを片道の数で数える（addon_counts）

        # 当月の BillingMatrixEntry から利用状態別カウントを集計
        # {beneficiary_id: {'attended': N, 'absent': N, 'transferred': N}}
        entries = BillingMatrixEntry.objects.filter(
            facility=facility,
            date__year=year,
            date__month=month,
        ).prefetch_related('addons__addon')

        status_count = {}
        addon_count  = {}
        for entry in entries:
            bid = entry.beneficiary_id
            if bid not in status_count:
                status_count[bid] = {'attended': 0, 'absent': 0, 'transferred': 0}
            if entry.status in status_count[bid]:
                status_count[bid][entry.status] += 1

            if bid not in addon_count:
                addon_count[bid] = {}
            applied = [ba.addon_id for ba in entry.addons.all() if ba.is_applied]
            for aid, n in count_addon_uses(individual_rows, [(entry.pk, a) for a in applied]).items():
                addon_count[bid][aid] = addon_count[bid].get(aid, 0) + n

        enabled = {r.pk for r in facility_addon_rows(facility, addon_type='individual', enabled_only=True)}
        used = {aid for ac in addon_count.values() for aid in ac}
        individual_addons = sorted((r for r in addon_rows_all if r.pk in enabled or r.pk in used), key=lambda r: r.pk)

        # 当月の請求に使う受給者証を利用者IDごとに：月に 1 日でも有効なもののうち、あとから有効になったほう（billing/copayment.cert_for_month と同じ）
        from .copayment import month_range
        month_end = month_range(year, month)[1]
        certs = RecipientCertificate.objects.filter(
            beneficiary__facility=facility,
            valid_from__lte=month_end,
            valid_until__gte=month_start,
        ).order_by('beneficiary_id', '-valid_from', '-valid_until')
        cert_map = {}
        for c in certs:
            if c.beneficiary_id not in cert_map:
                cert_map[c.beneficiary_id] = c

        # 在籍中の利用者一覧（50音順）
        beneficiaries = Beneficiary.objects.filter(
            facility=facility,
            status='active',
        ).order_by('last_name_kana', 'first_name_kana')

        # CSV 出力（BOM付きUTF-8）
        import io
        buf = io.StringIO()
        writer = csv.writer(buf)

        # 1行目：施設名・対象月・出力日
        writer.writerow([
            f'施設名：{facility.name}',
            f'対象月：{year}年{month}月',
            f'出力日：{today}',
        ])

        # 2行目：列ヘッダー
        headers = [
            '利用者名', 'ふりがな', '受給者証番号', '上限月額（円）',
            '利用日数', '欠席日数', '振替日数',
        ]
        # 基本報酬：時間区分ごとの日数と、サービスコード・単位数（billing/codes.py。施設設定の定員区分とコード）
        base_header = [f'{codes.KUBUN_SHORT[k]} 日数' for k in (1, 2, 3)] + ['基本報酬単位数（参考・減算後）']
        headers += base_header
        headers += [f'{a.name}（件）' for a in individual_addons]
        headers += ['加算合計単位数（参考）', '体制加算単位数（参考）', '処遇改善加算単位数（参考）', '合計単位数（参考）']
        writer.writerow([f'基本報酬のサービスコード（医療的ケア区分なし）：' + '／'.join(f'{codes.KUBUN_SHORT[k]} {facility.base_code(k) or "未入力"}' for k in (1, 2, 3))
                         + f'　地域区分の単価 {facility.unit_price} 円　※医療的ケア児は利用者ごとのコード（請求書の計算の根拠に出ます）'])
        writer.writerow(headers)
        kubun_entries = {}
        for entry in entries:
            if entry.status == 'attended':
                kubun_entries.setdefault(entry.beneficiary_id, []).append(entry)

        # データ行（利用者ごとに1行）
        for b in beneficiaries:
            cert = cert_map.get(b.pk)
            sc   = status_count.get(b.pk, {})
            ac   = addon_count.get(b.pk, {})

            addon_counts = [ac.get(a.pk, 0) for a in individual_addons]
            total_units  = sum(
                a.unit_count * ac.get(a.pk, 0)
                for a in individual_addons
                if a.unit_count and ac.get(a.pk, 0)
            )

            base_rows, base_total = base_rows_for(facility, b, kubun_entries.get(b.pk, []))
            reductions = reductions_for(facility, b, year, month)
            if reductions:
                base_total = apply_reductions(base_rows, reductions)
            base_days = {r['kubun']: r['days'] for r in base_rows}
            # 体制加算・処遇改善加算は請求書と同じ計算（billing/views.addon_rows_for）
            month_rows, month_total, treatment = addon_rows_for(facility, b, year, month, sc.get('attended', 0), base_total)
            facility_units = month_total - total_units
            treatment_units = treatment['units'] if treatment else 0
            writer.writerow([
                b.full_name,
                b.full_name_kana,
                cert.certificate_number if cert else '',
                cert.monthly_cap if cert else '',
                sc.get('attended', 0),
                sc.get('absent', 0),
                sc.get('transferred', 0),
            ] + [base_days.get(k, 0) for k in (1, 2, 3)] + [base_total or ''] + addon_counts
                + [total_units or '', facility_units or '', treatment_units or '', (base_total + month_total + treatment_units) or ''])

        # BOM は先頭に1つだけ（行ごとに付かないよう、まとめて encode する）
        response = HttpResponse(buf.getvalue().encode('utf-8-sig'), content_type='text/csv; charset=utf-8')
        ascii_filename = f'billing_{year}{month:02d}.csv'
        utf8_filename  = urllib.parse.quote(f'請求集計_{year}年{month:02d}月.csv')
        response['Content-Disposition'] = (
            f'attachment; filename="{ascii_filename}"; '
            f"filename*=UTF-8''{utf8_filename}"
        )
        return response


def base_rows_for(facility, beneficiary, entries):
    """
    利用日を時間区分ごとにまとめる：[{'kubun', 'label', 'days', 'units'（1 日。無ければ None）, 'code', 'total'}]、単位数の合計。
    令和8年6月以降の新規指定事業所は 1 日の単位数を 982/1000 にする
    """
    severe = facility.severe_units_apply(beneficiary)      # 重心の利用者：時間区分ではなく「授業終了後／学校休業日」で数える
    counts = {}
    for e in entries:
        k = e.time_kubun if e.time_kubun in (1, 2, 3) else codes.default_kubun(facility, e.date)
        if severe:
            k = codes.severe_kind(k)
        counts[k] = counts.get(k, 0) + 1
    rows, total = [], 0
    for k in sorted(counts):
        units = facility.base_units_for(beneficiary, k)
        if units is not None and facility.is_new_facility_r8:
            units = int((Decimal(units) * Decimal('982') / Decimal('1000')).to_integral_value())
        rows.append({'kubun': k, 'label': codes.SEVERE_LABELS[k] if severe else codes.KUBUN_SHORT[k], 'days': counts[k], 'units': units,
                     'code': facility.base_code(k, beneficiary), 'total': (units or 0) * counts[k]})
        total += (units or 0) * counts[k]
    return rows, total


def reductions_for(facility, beneficiary, year, month):
    """その月に当てはまる減算 [(キー, 名前, 割合%, 学校休業日だけか)]。billing/codes.py の REDUCTIONS"""
    out = []
    if facility.reduce_self_eval:
        out.append(('self_eval', codes.REDUCTIONS['self_eval'], '85', False))
    if facility.reduce_program:
        out.append(('program', codes.REDUCTIONS['program'], '85', False))
    if facility.reduce_hours in ('85', '70'):
        out.append(('hours', codes.REDUCTIONS['hours'], facility.reduce_hours, True))
    m = MonthlyReduction.objects.filter(facility=facility, beneficiary=beneficiary, year_month=f'{year:04d}-{month:02d}').first()
    if m and m.no_plan in ('70', '50'):
        out.append(('no_plan', codes.REDUCTIONS['no_plan'], m.no_plan, False))
    return out


def apply_reductions(base_rows, reductions):
    """
    基本報酬の行（base_rows_for）に減算を掛け、各行に 'full_units'（減算前の 1 日）を残して 'units'・'total' を減算後にする。
    開所時間減算は学校休業日の行（時間区分 3。重心型の学校休業日も 3）だけ。戻り値は減算後の単位数の合計
    """
    total = 0
    for r in base_rows:
        r['full_units'] = r['units']
        rates = [rate for _, _, rate, holiday_only in reductions if not holiday_only or r['kubun'] == 3]
        if r['units'] is not None and rates:
            r['units'] = codes.reduced_units(r['units'], rates)
            r['reduced'] = True
        r['total'] = (r['units'] or 0) * r['days']
        total += r['total']
    return total


def addon_rows_for(facility, beneficiary, year, month, attended_days, base_units):
    """
    その月の加算の単位数（請求書の総費用に入れる）。戻り値 (行の一覧, 加算の単位数の合計, 処遇改善加算の行 or None)。
    - 個別加算：請求セルで付けた加算の回数 × 単位数（事業所の上書きがあればその単位数）
    - 体制加算：施設設定で「算定する」にした加算 × 利用日数（1 日につき）
    - 利用者負担上限額管理加算：当施設が上限額管理事業所で、他の事業所の利用もある月に 1 回
    - 処遇改善加算：「算定する」にした区分の率 × （基本報酬＋加算の単位数）。1 単位未満は四捨五入
    行は {'name', 'code', 'units'（1 回）, 'count', 'total'}
    """
    rows, total = [], 0
    individual = {r.pk: r for r in facility_addon_rows(facility, addon_type='individual')}
    counts = count_addon_uses(individual, BillingMatrixAddon.objects.filter(
        entry__facility=facility, entry__beneficiary=beneficiary,
        entry__date__year=year, entry__date__month=month, is_applied=True).values_list('entry_id', 'addon_id'))
    for aid, n in counts.items():
        r = individual.get(aid)
        if r is None or not r.unit_count:
            continue
        rows.append({'name': r.name, 'code': r.code, 'units': r.unit_count, 'count': n, 'total': r.unit_count * n})
    treatment = None
    for r in facility_addon_rows(facility, addon_type='facility'):
        if not r.is_enabled:
            continue
        if r.is_rate:
            treatment = treatment or r
            continue
        if not r.unit_count:
            continue
        if r.name in codes.MONTHLY_ADDONS:
            m = CopaymentManagement.objects.filter(facility=facility, beneficiary=beneficiary,
                                                   year_month=f'{year:04d}-{month:02d}', is_upper_limit_manager=True).first()
            n = 1 if m and m.office_records.filter(is_this_office=False).exists() else 0
        else:
            n = attended_days
        if n:
            rows.append({'name': r.name, 'code': r.code, 'units': r.unit_count, 'count': n, 'total': r.unit_count * n})
    total = sum(x['total'] for x in rows)
    if treatment is not None:
        rate = treatment.rate_on(date(year, month, 1))
        treatment = ({'name': treatment.name, 'code': treatment.code, 'rate': rate,
                      'units': codes.treatment_units(base_units + total, rate)} if rate else None)
    return rows, total, treatment


def count_addon_uses(individual, entry_addon_pairs):
    """
    加算 ID → その月の回数。送迎の上乗せ（重心・医療的ケア児）は 1 日 1 回ではなく、その日の送迎の片道の数（往・復で 2）。
    individual は加算 ID → AddonRow、entry_addon_pairs は (セル ID, 加算 ID) の並び
    """
    per_entry = {}
    for eid, aid in entry_addon_pairs:
        per_entry.setdefault(eid, set()).add(aid)
    counts = {}
    for aids in per_entry.values():
        legs = sum(1 for a in aids if a in individual and codes.is_leg_addon(individual[a].name))
        for a in aids:
            n = legs if (a in individual and codes.is_per_leg_addon(individual[a].name)) else 1
            if n:
                counts[a] = counts.get(a, 0) + n
    return counts


def base_for_entry(facility, beneficiary, entry):
    """そのセルの基本報酬 (サービスコード, 1 日の単位数)。重心の利用者は授業終了後／学校休業日"""
    k = entry.time_kubun if entry.time_kubun in (1, 2, 3) else codes.default_kubun(facility, entry.date)
    if facility.severe_units_apply(beneficiary):
        k = codes.severe_kind(k)
    return facility.base_code(k, beneficiary), facility.base_units_for(beneficiary, k)


def snapshot_entry(entry, facility=None, beneficiary=None):
    """保存したときの基本報酬を控えておく（請求前の差分チェックで先月と比べる）"""
    facility = facility or entry.facility
    beneficiary = beneficiary or entry.beneficiary
    code, units = base_for_entry(facility, beneficiary, entry)
    if (entry.base_code, entry.base_units) != (code, units):
        entry.base_code, entry.base_units = code, units
        entry.save(update_fields=['base_code', 'base_units'])
    return entry


def _build_invoice_context(facility, beneficiary, year, month):
    """
    請求書・領収書に共通して必要なデータを収集してdictで返す。
    利用日数は BillingMatrixEntry（確定済み来所）から集計する。
    実費負担は ActivityTag の price フィールドを持つタグを DailyRecord から集計する。
    """
    from records.models import ActivityTag, DailyRecord


    # 利用日（BillingMatrixEntry で status='attended' のもの）。基本報酬は日ごとの時間区分で数える（billing/codes.py）
    attended = list(BillingMatrixEntry.objects.filter(
        facility=facility,
        beneficiary=beneficiary,
        date__year=year,
        date__month=month,
        status='attended',
    ).order_by('date'))
    attended_days = len(attended)
    base_rows, base_units_total = base_rows_for(facility, beneficiary, attended)
    # 減算（自己評価結果等未公表・支援プログラム未公表・開所時間・個別支援計画未作成）は基本報酬に掛ける
    reductions = reductions_for(facility, beneficiary, year, month)
    if reductions:
        base_units_total = apply_reductions(base_rows, reductions)

    # 当月の請求に使う受給者証（月の途中から有効なものも。billing/copayment.py）
    from .copayment import cert_for_month
    cert = cert_for_month(beneficiary, year, month)
    monthly_cap  = cert.monthly_cap if cert else None
    cert_number  = cert.certificate_number if cert else ''

    # 公費自己負担額の計算（日ごとの基本報酬の単位数の合計 × 単価。重身の利用者は重身用の単位数）
    unit_count_available = all(r['units'] is not None for r in base_rows) if base_rows else facility.base_units_for(beneficiary) is not None
    unit_price = facility.unit_price
    # 加算（個別・体制）と処遇改善加算も総費用に入れる
    addon_rows, addon_units_total, treatment = addon_rows_for(facility, beneficiary, year, month, attended_days, base_units_total)
    units_total = base_units_total + addon_units_total + (treatment['units'] if treatment else 0)
    if unit_count_available and monthly_cap is not None:
        total_cost = int(Decimal(units_total) * unit_price)       # 単位数の合計 × 単価（円未満切り捨て）
        # 利用者負担額 = min(総費用×10%、上限月額)
        user_burden = min(int(Decimal(str(total_cost)) * Decimal('0.1')), monthly_cap)
    elif monthly_cap is not None:
        total_cost  = None
        user_burden = monthly_cap  # 単位数未設定のため上限月額を概算として使用
    else:
        total_cost  = None
        user_burden = None

    # 実費負担の集計（price > 0 の ActivityTag を DailyRecord から集計）
    expense_tags = ActivityTag.objects.filter(
        facility=facility,
        is_active=True,
        price__gt=0,
    ).order_by('display_order', 'name')

    # 支援内容タグにも単価を設定できる（教材費など）
    expense_support_tags = SupportContentTag.objects.filter(
        facility=facility,
        is_active=True,
        price__gt=0,
    ).order_by('order', 'name')

    expense_items = []
    expense_total = 0
    for tag, field in [(t, 'activity_tags') for t in expense_tags] + [(t, 'support_tags') for t in expense_support_tags]:
        count = DailyRecord.objects.filter(
            facility=facility,
            beneficiary=beneficiary,
            date__year=year,
            date__month=month,
            **{field: tag},
        ).count()
        if count > 0:
            subtotal = tag.price * count
            expense_items.append({
                'name':     tag.name,
                'price':    tag.price,
                'count':    count,
                'subtotal': subtotal,
            })
            expense_total += subtotal

    grand_total = (user_burden or 0) + expense_total

    return {
        'facility':           facility,
        'beneficiary':        beneficiary,
        'year':               year,
        'month':              month,
        'cert_number':        cert_number,
        'monthly_cap':        monthly_cap,
        'attended_days':      attended_days,
        'base_rows':          base_rows,
        'base_units_total':   base_units_total,
        'reductions':         reductions,
        'addon_rows':         addon_rows,
        'addon_units_total':  addon_units_total,
        'treatment':          treatment,
        'units_total':        units_total,
        'unit_price':         unit_price,
        'unit_count_available': unit_count_available,
        'total_cost':         total_cost,
        'user_burden':        user_burden,
        'expense_items':      expense_items,
        'expense_total':      expense_total,
        'grand_total':        grand_total,
        'issued_date':        date.today(),
    }


class ReductionUpdateView(LoginRequiredMixin, BillingEnabledMixin, View):
    """利用者ごと・月ごとの個別支援計画未作成減算を保存する（請求書・領収書の一覧から）"""

    def post(self, request, beneficiary_pk, year, month):
        facility = request.user.facility
        beneficiary = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)
        year, month = month_or_404(year, month)
        value = request.POST.get('no_plan', '')
        if value not in dict(MonthlyReduction.NO_PLAN_CHOICES):
            value = ''
        MonthlyReduction.objects.update_or_create(facility=facility, beneficiary=beneficiary, year_month=f'{year:04d}-{month:02d}',
                                                  defaults={'no_plan': value})
        label = dict(MonthlyReduction.NO_PLAN_CHOICES)[value]
        messages.success(request, f'{beneficiary.full_name}（{year}年{month}月）の個別支援計画未作成減算：{label}')
        return redirect('billing:invoice_list_month', year=year, month=month)


class ForecastView(LoginRequiredMixin, BillingEnabledMixin, View):
    """月次の見込み：延べ利用人数・総費用（売上の概算）・給付費・利用者負担・処遇改善加算の額（実績と、予定を足した見込み）。billing/forecast.py"""

    def get(self, request, year=None, month=None):
        from . import forecast
        today = date.today()
        year, month = month_or_404(year or today.year, month or today.month)
        facility = request.user.facility
        prev_year, prev_month = (year - 1, 12) if month == 1 else (year, month - 1)
        next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
        summary = forecast.month_summary(facility, year, month, today)
        prev = forecast.month_summary(facility, prev_year, prev_month, today)['actual']
        return render(request, 'billing/forecast.html', {
            'year': year, 'month': month, 'prev_year': prev_year, 'prev_month': prev_month,
            'next_year': next_year, 'next_month': next_month, 'summary': summary, 'prev': prev,
            'is_current': (year, month) == (today.year, today.month), 'today': today,
        })


class InvoiceListView(LoginRequiredMixin, BillingEnabledMixin, View):
    """
    請求書・領収書 一覧（月次）。
    在籍中の利用者ごとに請求書・領収書PDFのダウンロードリンクを表示する。
    """

    def get(self, request, year=None, month=None):
        today = date.today()
        if year is None:
            year = today.year
        if month is None:
            month = today.month
        year, month = month_or_404(year, month)

        if month == 1:
            prev_year, prev_month = year - 1, 12
        else:
            prev_year, prev_month = year, month - 1
        if month == 12:
            next_year, next_month = year + 1, 1
        else:
            next_year, next_month = year, month + 1

        facility = request.user.facility

        beneficiaries = Beneficiary.objects.filter(
            facility=facility,
            status='active',
        ).order_by('last_name_kana', 'first_name_kana')

        # 利用日数を一括取得
        from django.db.models import Count as DjCount
        attended_map = {}
        entries = (
            BillingMatrixEntry.objects
            .filter(facility=facility, date__year=year, date__month=month, status='attended')
            .values('beneficiary_id')
            .annotate(count=DjCount('pk'))
        )
        for e in entries:
            attended_map[e['beneficiary_id']] = e['count']

        no_plan = dict(MonthlyReduction.objects.filter(facility=facility, year_month=f'{year:04d}-{month:02d}')
                       .values_list('beneficiary_id', 'no_plan'))
        rows = []
        for b in beneficiaries:
            rows.append({
                'beneficiary':   b,
                'attended_days': attended_map.get(b.pk, 0),
                'no_plan':       no_plan.get(b.pk, ''),
            })

        return render(request, 'billing/invoice_list.html', {
            'year':       year,
            'month':      month,
            'prev_year':  prev_year,
            'prev_month': prev_month,
            'next_year':  next_year,
            'next_month': next_month,
            'rows':       rows,
            'no_plan_choices': MonthlyReduction.NO_PLAN_CHOICES,
            'today':      today,
        })


class InvoicePdfView(LoginRequiredMixin, BillingEnabledMixin, View):
    """請求書 PDF ダウンロード（WeasyPrint）。"""

    def get(self, request, beneficiary_pk, year, month):
        try:
            from weasyprint import HTML  # noqa: F401  （使えるかの確認）
            from config.pdf import render_pdf
        except ImportError:
            return HttpResponse('WeasyPrintがインストールされていません。', status=500)

        facility    = request.user.facility
        beneficiary = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)

        ctx = _build_invoice_context(facility, beneficiary, year, month)
        ctx['doc_type'] = 'invoice'

        html_string = render(request, 'billing/invoice_pdf.html', ctx).content.decode('utf-8')
        pdf_bytes   = render_pdf(html_string)

        ascii_filename = f'invoice_{beneficiary_pk}_{year}{month:02d}.pdf'
        utf8_filename  = urllib.parse.quote(
            f'請求書_{beneficiary.full_name}_{year}年{month:02d}月.pdf'
        )
        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = (
            f'attachment; filename="{ascii_filename}"; '
            f"filename*=UTF-8''{utf8_filename}"
        )
        return response


class ReceiptPdfView(LoginRequiredMixin, BillingEnabledMixin, View):
    """領収書 PDF ダウンロード（WeasyPrint）。"""

    def get(self, request, beneficiary_pk, year, month):
        try:
            from weasyprint import HTML  # noqa: F401  （使えるかの確認）
            from config.pdf import render_pdf
        except ImportError:
            return HttpResponse('WeasyPrintがインストールされていません。', status=500)

        facility    = request.user.facility
        beneficiary = get_object_or_404(Beneficiary, pk=beneficiary_pk, facility=facility)

        ctx = _build_invoice_context(facility, beneficiary, year, month)
        ctx['doc_type'] = 'receipt'

        html_string = render(request, 'billing/invoice_pdf.html', ctx).content.decode('utf-8')
        pdf_bytes   = render_pdf(html_string)

        ascii_filename = f'receipt_{beneficiary_pk}_{year}{month:02d}.pdf'
        utf8_filename  = urllib.parse.quote(
            f'領収書_{beneficiary.full_name}_{year}年{month:02d}月.pdf'
        )
        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = (
            f'attachment; filename="{ascii_filename}"; '
            f"filename*=UTF-8''{utf8_filename}"
        )
        return response
