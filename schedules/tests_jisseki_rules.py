"""実績記録票の決まり（2026-12 成の要望）：提供形態・算定時間数・送迎・備考・参加費・都合欠・入れ忘れ・記録変更・設定・保護者の確認"""
import datetime
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from accounts.models import StaffAccount
from beneficiaries.models import Beneficiary
from facilities.models import Facility
from family.models import AbsenceRecord, DayEvent, FamilyMessage

from . import jisseki_print
from . import jisseki_rules as rules
from .models import CalcHours, JissekiChildSetting, JissekiSign, ScheduledVisit, SchoolHoliday

D = datetime.date
T = datetime.time


class RulesTests(TestCase):
    def setUp(self):
        self.f = Facility.objects.create(name='見本の事業所', home_icons=True, use_family_page=True)
        self.staff = StaffAccount.objects.create_user('jr_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.staff)
        self.b = Beneficiary.objects.create(facility=self.f, last_name='架空', first_name='一郎', last_name_kana='かくう',
                                            first_name_kana='いちろう', date_of_birth=D(2016, 4, 1))
        self.small = Beneficiary.objects.create(facility=self.f, last_name='架空', first_name='花', last_name_kana='かくう',
                                                first_name_kana='はな', date_of_birth=D(2021, 6, 1))
        # 2026-08：3(月) 登校日・4(火) 夏休み・8(土)・11(火) 山の日・12(水) 都合欠・13(木) 欠席（加算 未選択）・14(金) 欠席（加算 該当）
        self.y, self.m = 2026, 8
        SchoolHoliday.objects.create(facility=self.f, name='夏休み', start=D(2026, 8, 4), end=D(2026, 8, 31))
        mk = lambda d, **kw: ScheduledVisit.objects.create(facility=self.f, beneficiary=self.b, date=d, **kw)   # noqa: E731
        self.v3 = mk(D(2026, 8, 3), status='attended', actual_start=T(14, 0), actual_end=T(18, 0))
        self.v4 = mk(D(2026, 8, 4))
        self.v8 = mk(D(2026, 8, 8), status='attended', actual_start=T(10, 0), actual_end=T(16, 0))
        self.v11 = mk(D(2026, 8, 11))
        mk(D(2026, 8, 12), status='absent')
        FamilyMessage.objects.create(facility=self.f, beneficiary=self.b, kind=FamilyMessage.KIND_ABSENCE, target_date=D(2026, 8, 12),
                                     reason=FamilyMessage.REASON_PERSONAL, body=rules.PERSONAL_OFF_BODY, sent_on=D(2026, 7, 25))
        mk(D(2026, 8, 13), status='absent')
        mk(D(2026, 8, 14), status='absent')
        AbsenceRecord.objects.create(facility=self.f, beneficiary=self.b, date=D(2026, 8, 14), addon='yes', reasons=['sick'])
        CalcHours.objects.create(beneficiary=self.b, valid_from=D(2026, 4, 1), mon=Decimal('2'), tue=Decimal('2'), sat=Decimal('5'))
        CalcHours.objects.create(beneficiary=self.b, valid_from=D(2026, 8, 10), tue=Decimal('3.5'))
        DayEvent.objects.create(facility=self.f, date=D(2026, 8, 4), title='プール', fee_school=300, fee_school_book=200, fee_pre=100)

    def rows(self, child=None):
        rows = rules.month_rows(self.f, child or self.b, D(2026, 8, 1), D(2026, 8, 31), today=D(2026, 8, 20))
        return {r['date'].day: r for r in rows}

    def test_month_rows(self):
        rows = self.rows()
        self.assertNotIn(12, rows)                                              # 都合欠は載せない
        self.assertEqual([rows[d]['form'] for d in (3, 4, 8, 11)], ['1', '2', '2', '2'])   # 登校日・夏休み・土曜・祝日
        self.assertEqual([rows[d]['hours'] for d in (3, 4, 8, 11)], ['2', '2', '5', '3.5'])  # 8/10 からの設定は火曜だけ
        self.assertEqual((rows[3]['pickup'], rows[3]['dropoff']), (True, True))  # 送迎は往復が既定
        self.assertEqual(rows[4]['remark'], '参加費300円')                        # 小学生・手帳なし
        self.assertEqual((rows[13]['state'], rows[13]['problems']), ('', ['欠席時対応加算が未選択']))
        self.assertEqual((rows[14]['state'], rows[14]['remark'], rows[14]['pickup']), ('欠席', '体調不良', False))
        self.assertEqual(rows[4]['problems'], ['時間が未入力'])
        self.assertEqual(rows[3]['problems'], [])
        self.assertEqual(rows[8]['default_end'], T(16, 0))
        self.assertEqual(rows[3]['default_end'], T(18, 0))

    def test_child_settings_change_rows(self):
        JissekiChildSetting.objects.create(beneficiary=self.b, no_transport=True, has_handbook=True)
        rows = self.rows()
        self.assertEqual((rows[3]['pickup'], rows[3]['dropoff']), (False, False))
        self.assertEqual(rows[4]['remark'], '参加費200円')
        # その日だけ変える（記録変更）
        self.v3.provide_form, self.v3.ride_manual, self.v3.has_pickup, self.v3.remark = '2', True, True, '代休'
        self.v3.save()
        r = self.rows()[3]
        self.assertEqual((r['form'], r['pickup'], r['dropoff'], r['remark']), ('2', True, False, '代休'))

    def test_preschool_and_print_kind(self):
        self.assertTrue(rules.is_preschool(self.small, D(2026, 8, 1)))
        self.assertFalse(rules.is_preschool(self.b, D(2026, 8, 1)))
        self.assertFalse(rules.is_preschool(Beneficiary(date_of_birth=D(2019, 4, 1)), D(2026, 4, 1)))  # 4/1 生まれは早生まれ
        self.assertTrue(rules.is_preschool(Beneficiary(date_of_birth=D(2019, 4, 2)), D(2026, 3, 31)))   # 4/2 生まれは次の年
        self.assertTrue(rules.is_preschool(Beneficiary(grade='pre', date_of_birth=D(2010, 1, 1)), D(2026, 4, 1)))
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.small, date=D(2026, 8, 4), status='attended',
                                      actual_start=T(10, 0), actual_end=T(14, 0))
        self.assertEqual(self.rows(self.small)[4]['remark'], '参加費100円')
        self.assertEqual(jisseki_print.sheet(self.f, self.small, 2026, 8)['kind'], 'jihatsu')
        html = self.client.get(reverse('schedules:jisseki_print', args=[self.small.pk, 2026, 8])).content.decode()
        self.assertIn('児童発達支援提供実績記録票', html)
        self.assertIn('（様式３）', html)
        self.assertIn('子育て<br>サポート<br>加算', html)
        self.assertNotIn('提供形態', html)

    def test_print_fills_hours_sign_and_remarks(self):
        rules.sign_month(self.f, self.b, 2026, 8, '架空 母')
        html = self.client.get(reverse('schedules:jisseki_print', args=[self.b.pk, 2026, 8])).content.decode()
        self.assertIn('（様式５）', html)
        self.assertIn('<td class="d">3.5</td>', html)
        self.assertIn('参加費300円', html)
        self.assertEqual(html.count('<td class="sign">架空 母</td>'), 5)          # 3・4・8・11・14（13 は加算を選ぶまで載せない）
        self.assertNotIn('<td class="d">12</td>', html)
        self.assertNotIn('<td class="d">13</td>', html)
        self.assertEqual(rules.unsign_month(self.b, 2026, 8), 1)
        with self.assertRaises(ValueError):
            rules.sign_month(self.f, self.b, 2026, 8, '  ')
        rules.sign_month(self.f, self.b, 2026, 8, 'A')
        rules.sign_month(self.f, self.b, 2026, 8, 'B')
        self.assertEqual(JissekiSign.objects.get().name, 'B')                   # 同じ月はもう一度で上書き

    def test_day_checks(self):
        from .models import JissekiDayCheck
        list_rows = rules.month_rows(self.f, self.b, D(2026, 8, 1), D(2026, 8, 31), today=D(2026, 8, 20))
        shown = [r for r in list_rows if r['date'].day in (3, 8, 14)]          # 保護者に見せた日だけ
        self.assertEqual(rules.check_days(self.f, self.b, shown, ' 架空 母 '), 3)
        with self.assertRaises(ValueError):
            rules.check_days(self.f, self.b, shown, '  ')
        self.assertEqual(rules.sign_of(self.b, 2026, 8).name, '架空 母')          # 月の確認も入る
        rows = {r['date'].day: r for r in rules.with_checks(self.b, list(self.rows().values()))}
        self.assertEqual({d for d, r in rows.items() if r['checked']}, {3, 8, 14})
        self.assertEqual(rows[3]['check'].name, '架空 母')
        self.assertIsNone(rows[4]['check'])
        # 職員があとで 8 日の時間を変えると、8 日だけ未確認に戻る（確認の記録は残る）
        self.v8.actual_end = T(17, 0)
        self.v8.save()
        rows = {r['date'].day: r for r in rules.with_checks(self.b, list(self.rows().values()))}
        self.assertEqual({d for d, r in rows.items() if r['checked']}, {3, 14})
        self.assertIsNotNone(rows[8]['check'])
        # 職員の月の画面・印刷
        html = self.client.get(reverse('schedules:jisseki_month', args=[self.b.pk, 2026, 8])).content.decode()
        self.assertIn('確認ずみ <b>2</b> 日', html)
        self.assertIn('保護者の確認のあとで変えた日 <b>1</b> 日', html)
        html = self.client.get(reverse('schedules:jisseki_print', args=[self.b.pk, 2026, 8])).content.decode()
        self.assertEqual(html.count('<td class="sign">架空 母</td>'), 2)          # 3・14 だけ（8 は変わった・4 と 11 は未確認）
        # もう一度確認すると戻る。同じ日は上書き
        rules.check_days(self.f, self.b, [r for r in rules.month_rows(self.f, self.b, D(2026, 8, 8), D(2026, 8, 8))], '架空 父')
        self.assertEqual(JissekiDayCheck.objects.get(date=D(2026, 8, 8)).name, '架空 父')
        self.assertEqual(JissekiDayCheck.objects.count(), 3)
        rows = {r['date'].day: r for r in rules.with_checks(self.b, list(self.rows().values()))}
        self.assertTrue(rows[8]['checked'])
        self.assertEqual(rules.uncheck_days(self.b, [D(2026, 8, 3)]), 1)
        self.assertEqual(rules.with_checks(self.b, []), [])

    def test_month_problems(self):
        probs = rules.month_problems(self.f, D(2026, 8, 1), D(2026, 8, 20))
        self.assertEqual([(p['date'].day, p['text']) for p in probs],
                         [(4, '時間が未入力'), (11, '時間が未入力'), (13, '欠席時対応加算が未選択')])

    def test_save_details_resets_to_auto(self):
        data = {'form': '2', 'pickup': '1', 'dropoff': '1', 'remark': ' 代休 '}
        self.assertTrue(rules.save_details(self.f, self.v3, data))
        self.v3.refresh_from_db()
        self.assertEqual((self.v3.provide_form, self.v3.ride_manual, self.v3.remark), ('2', False, '代休'))
        self.assertFalse(rules.save_details(self.f, self.v3, data))
        self.assertTrue(rules.save_details(self.f, self.v3, {'form': '1', 'pickup': '1'}))
        self.v3.refresh_from_db()
        self.assertEqual((self.v3.provide_form, self.v3.ride_manual, self.v3.has_pickup, self.v3.has_dropoff, self.v3.remark),
                         ('', True, True, False, ''))


class ScreenTests(TestCase):
    def setUp(self):
        self.f = Facility.objects.create(name='見本の事業所', home_icons=True, use_family_page=True)
        self.other = Facility.objects.create(name='よそ', home_icons=True)
        self.staff = StaffAccount.objects.create_user('js_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.staff)
        self.b = Beneficiary.objects.create(facility=self.f, last_name='架空', first_name='一郎', last_name_kana='かくう',
                                            first_name_kana='いちろう', date_of_birth=D(2016, 4, 1))
        self.today = datetime.date.today()
        self.v = ScheduledVisit.objects.create(facility=self.f, beneficiary=self.b, date=self.today)
        self.url = reverse('schedules:jisseki') + f'?date={self.today.isoformat()}'

    def test_day_list_edit(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn('記録変更', html)
        self.assertIn('id="jz-e%d"' % self.v.pk, html)
        self.assertIn('学校欠席', html)                                          # 備考の選択肢
        self.assertIn('data-end="16:00"', html)
        res = self.client.post(reverse('schedules:jisseki'), {
            'date': self.today.isoformat(), 'action': 'edit', 'edit_visit': self.v.pk,
            'start': '14:00', 'end': '17:00', 'form': '2', 'pickup': '1', 'remark': '学校欠席'}, follow=True)
        self.assertContains(res, '架空 一郎 さんの記録を保存しました。')
        self.v.refresh_from_db()
        self.assertEqual((self.v.actual_start, self.v.actual_end, self.v.remark, self.v.ride_manual, self.v.has_dropoff),
                         (T(14, 0), T(17, 0), '学校欠席', True, False))
        res = self.client.post(reverse('schedules:jisseki'), {
            'date': self.today.isoformat(), 'action': 'edit', 'edit_visit': self.v.pk, 'start': '18:00', 'end': '17:00'}, follow=True)
        self.assertContains(res, '始まりより後に')
        yoso = Beneficiary.objects.create(facility=self.other, last_name='他所', first_name='三郎', date_of_birth=D(2016, 4, 1))
        v2 = ScheduledVisit.objects.create(facility=self.other, beneficiary=yoso, date=self.today)
        res = self.client.post(reverse('schedules:jisseki'), {'date': self.today.isoformat(), 'action': 'edit', 'edit_visit': v2.pk})
        self.assertEqual(res.status_code, 404)

    def test_past_missing_is_red_and_listed(self):
        if self.today.day == 1:
            return                                                              # 月の初めの日は、前の日が前の月
        y = self.today - datetime.timedelta(days=1)
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.b, date=y)
        html = self.client.get(self.url).content.decode()
        self.assertIn('月の入れ忘れが 1 件あります', html)
        html = self.client.get(reverse('schedules:jisseki') + f'?date={y.isoformat()}').content.decode()
        self.assertIn('jz-row is-late', html)

    def test_settings_pages(self):
        url = reverse('schedules:jisseki_settings')
        self.client.post(url, {'action': 'add_holiday', 'name': '冬休み', 'start': '2026-12-25', 'end': '2027-01-07'})
        self.assertTrue(SchoolHoliday.objects.filter(facility=self.f, name='冬休み').exists())
        self.client.post(url, {'action': 'add_holiday', 'start': '2026-12-25', 'end': '2026-12-01'})
        self.assertEqual(SchoolHoliday.objects.count(), 1)
        self.client.post(url, {'action': 'remarks', 'remarks': '学校欠席\n代休\n\n早退\n代休'})
        self.f.refresh_from_db()
        self.assertEqual(rules.remark_options(self.f), ['学校欠席', '代休', '早退'])
        html = self.client.get(url).content.decode()
        self.assertIn('冬休み', html)
        self.assertIn('算定時間数が未設定', html)
        curl = reverse('schedules:jisseki_child_settings', args=[self.b.pk])
        self.client.post(curl, {'action': 'setting', 'no_transport': '1'})
        self.assertTrue(rules.child_setting(Beneficiary.objects.get(pk=self.b.pk)).no_transport)
        self.client.post(curl, {'action': 'hours', 'valid_from': '2026-04-01', 'mon': '2', 'tue': '１．５', 'sat': ''})
        row = CalcHours.objects.get(beneficiary=self.b)
        self.assertEqual((row.mon, row.tue, row.sat), (Decimal('2'), Decimal('1.5'), None))
        res = self.client.post(curl, {'action': 'hours', 'valid_from': '2026-04-01', 'mon': 'あ'}, follow=True)
        self.assertContains(res, '月曜日の算定時間数が読めません')
        self.assertContains(self.client.get(curl), '1.5')
        c = self.client_class()
        c.force_login(StaffAccount.objects.create_user('js_other', password='pw12345678', facility=self.other))
        self.assertEqual(c.get(curl).status_code, 404)

    def test_calendar_fees(self):
        day = self.today.replace(day=1) + datetime.timedelta(days=40)
        day = day.replace(day=10)
        iso = day.isoformat()
        url = reverse('family:staff_calendar')
        self.client.post(url, {'ym': f'{day.year}-{day.month:02d}', 't_' + iso + '_0': 'プール', 'fee_school_' + iso + '_0': '５００円',
                               'fee_pre_' + iso + '_0': '1,000', 'action': 'save'})
        ev = DayEvent.objects.get(facility=self.f, date=day)
        self.assertEqual((ev.fee_school, ev.fee_pre, ev.fee_school_book), (500, 1000, None))
        html = self.client.get(url + f'?ym={day.year}-{day.month:02d}&edit=1').content.decode()
        self.assertIn(f'name="fee_school_{iso}_0" value="500"', html)
        v = ScheduledVisit.objects.create(facility=self.f, beneficiary=self.b, date=day)
        self.assertEqual(rules.month_rows(self.f, self.b, day, day)[0]['remark'], '参加費500円')
        self.assertTrue(v.pk)

    def test_merge_plan_sees_new_tables(self):
        from beneficiaries import merge
        other = Beneficiary.objects.create(facility=self.f, last_name='架空', first_name='一郎', date_of_birth=D(2016, 4, 1))
        CalcHours.objects.create(beneficiary=self.b, valid_from=D(2026, 4, 1))
        CalcHours.objects.create(beneficiary=other, valid_from=D(2026, 4, 1))
        JissekiSign.objects.create(facility=self.f, beneficiary=self.b, year=2026, month=8, name='A')
        JissekiSign.objects.create(facility=self.f, beneficiary=other, year=2026, month=8, name='B')
        conflicts = merge.plan(self.b, other)['conflicts']
        self.assertTrue(any('算定時間数' in c for c in conflicts))
        self.assertTrue(any('保護者の確認' in c for c in conflicts))


class PlanHoursAndExtendTests(TestCase):
    """算定時間数は個別支援計画の別表の提供時間から・延長支援加算は時間から自動（2026-12-07 成の要望）"""

    def setUp(self):
        from support_plans.models import PlanDraft, SupportPlan
        self.f = Facility.objects.create(name='見本の事業所', home_icons=True, use_family_page=True)
        self.staff = StaffAccount.objects.create_user('jx_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.staff)
        self.b = Beneficiary.objects.create(facility=self.f, last_name='架空', first_name='一郎', last_name_kana='かくう',
                                            first_name_kana='いちろう', date_of_birth=D(2016, 4, 1))
        self.small = Beneficiary.objects.create(facility=self.f, last_name='架空', first_name='花', last_name_kana='かくう',
                                                first_name_kana='はな', date_of_birth=D(2021, 6, 1))
        self.plan = SupportPlan.objects.create(facility=self.f, beneficiary=self.b, title='計画 1')
        PlanDraft.objects.create(plan=self.plan, period_start=D(2026, 4, 1), period_end=D(2026, 9, 30))

    def test_clock_and_hours(self):
        self.assertEqual([rules.parse_clock(t) for t in ('16時20分', '16:20', '１８時', 'あ', '25:00')], [980, 980, 1080, None, None])
        self.assertEqual([rules.fmt_hours(round(m / 60, 2)) for m in (100, 180, 80, 90, 300)], ['1.67', '3', '1.33', '1.5', '5'])

    def test_plan_table_feeds_calc_hours(self):
        url = reverse('schedules:jisseki_plan_hours', args=[self.plan.pk])
        self.assertContains(self.client.get(url), '別表の「提供時間」')
        res = self.client.post(url, {'s_mon': '16:20', 'e_mon': '18:00', 's_wed': '15:00', 'e_wed': '18:00', 's_sat': '11:00', 'e_sat': '16:00'})
        self.assertEqual(res.status_code, 302)
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.form_extra['weekly']['mon'], {'start': '16時20分', 'end': '18時00分', 'hours': '1時間40分'})
        CalcHours.objects.create(beneficiary=self.b, valid_from=D(2026, 4, 1), mon=Decimal('9'), tue=Decimal('2.5'))
        for d in (3, 4, 5, 8):                                                   # 月・火・水・土
            ScheduledVisit.objects.create(facility=self.f, beneficiary=self.b, date=D(2026, 8, d))
        rows = {r['date'].day: r for r in rules.month_rows(self.f, self.b, D(2026, 8, 1), D(2026, 8, 31))}
        # 別表のある曜日は別表、無い曜日（火）は手で入れた数
        self.assertEqual([rows[d]['hours'] for d in (3, 4, 5, 8)], ['1.67', '2.5', '3', '5'])
        html = self.client.get(reverse('schedules:jisseki_child_settings', args=[self.b.pk])).content.decode()
        self.assertIn('いま使っている', html) if D(2026, 4, 1) <= datetime.date.today() else None
        self.assertIn('1.67', html)
        # 空にすると消える・開始だけはエラー
        res = self.client.post(url, {'s_mon': '16:20', 'e_mon': ''}, follow=True)
        self.assertContains(res, '月曜日：開始と終了の時間を入れてください')
        self.client.post(url, {})
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.form_extra['weekly'], {})
        other = Facility.objects.create(name='よそ', home_icons=True)
        c = self.client_class()
        c.force_login(StaffAccount.objects.create_user('jx_other', password='pw12345678', facility=other))
        self.assertEqual(c.get(url).status_code, 404)

    def test_plan_by_period(self):
        from support_plans.models import PlanDraft, SupportPlan
        self.plan.form_extra = {'weekly': {'mon': {'start': '16時00分', 'end': '18時00分'}}}
        self.plan.save()
        p2 = SupportPlan.objects.create(facility=self.f, beneficiary=self.b, title='計画 2',
                                        form_extra={'weekly': {'mon': {'start': '15:00', 'end': '18:00'}}})
        PlanDraft.objects.create(plan=p2, period_start=D(2026, 10, 1), period_end=D(2027, 3, 31))
        plans = rules.plan_tables(self.b)
        self.assertEqual([rules.calc_hours([], d, plans) for d in (D(2026, 9, 28), D(2026, 10, 5), D(2027, 4, 5), D(2026, 3, 30))],
                         ['2', '3', '3', ''])                                    # 期間のあとは、いちばん新しい計画

    def test_auto_extend(self):
        ae = rules.auto_extend
        # 放デイ・登校日（3 時間）：＋1 時間で 2・＋2 時間で 3
        self.assertEqual([ae(m, '1', False) for m in (180, 239, 240, 299, 300)], ['', '', '2', '2', '3'])
        # 放デイ・土曜と学校休業日（5 時間）
        self.assertEqual([ae(m, '2', False) for m in (300, 359, 360, 419, 420)], ['', '', '2', '2', '3'])
        # 未就学は、提供形態に関わらず 5 時間（12:00〜18:00 → 2・11:00〜18:00 → 3）
        self.assertEqual([ae(m, '1', True) for m in (240, 360, 420)], ['', '2', '3'])
        self.assertEqual(ae(None, '1', False), '')

    def test_extend_on_day_list_print_and_billing(self):
        from billing.views import _suggest_addons
        from facilities.models import AddonMaster
        day = D(2026, 8, 3)                                                       # 月曜（登校日）
        v = ScheduledVisit.objects.create(facility=self.f, beneficiary=self.b, date=day, status='attended',
                                          actual_start=T(14, 0), actual_end=T(18, 0))
        r = rules.month_rows(self.f, self.b, day, day)[0]
        self.assertEqual((r['extend'], r['extend_changed']), ('2', False))
        html = self.client.get(reverse('schedules:jisseki') + '?date=2026-08-03').content.decode()
        self.assertIn('延長 2', html)
        self.assertIn('自動（いまは 2）', html)
        sheet = jisseki_print.sheet(self.f, self.b, 2026, 8)
        self.assertEqual((sheet['pages'][0]['rows'][0]['extend'], sheet['totals']['extend']), ('2', 1))
        addons = [AddonMaster.objects.filter(name=n).first() or AddonMaster.objects.create(name=n, addon_type='individual', code=c, unit_count=1)
                  for n, c in ((rules.EXTEND_ADDON_NAMES['2'], '636302'), (rules.EXTEND_ADDON_NAMES['1'], '636301'), ('送迎加算（往）', '636240'))]
        got = _suggest_addons(v, self.f, day, self.b, addons)
        self.assertIn(addons[0].pk, got)
        self.assertIn(addons[2].pk, got)                                          # 送迎は往復が既定
        # その日だけ 1 に・なしに
        self.client.post(reverse('schedules:jisseki'), {'date': '2026-08-03', 'action': 'edit', 'edit_visit': v.pk,
                                                        'start': '14:00', 'end': '18:00', 'pickup': '1', 'dropoff': '1', 'extend': '1'})
        v.refresh_from_db()
        self.assertEqual(v.extend_manual, '1')
        self.assertEqual(rules.month_rows(self.f, self.b, day, day)[0]['extend'], '1')
        self.assertIn(addons[1].pk, _suggest_addons(v, self.f, day, self.b, addons))
        v.extend_manual = '0'
        v.save()
        self.assertEqual(rules.month_rows(self.f, self.b, day, day)[0]['extend'], '')
        self.assertIn('延長 なし', self.client.get(reverse('schedules:jisseki') + '?date=2026-08-03').content.decode())


class ChildHolidayAndDailyTests(TestCase):
    """子どもごとの休業日の設定（期間中の提供形態が 2）と、成の出欠の画面（来所予定・欠席・提供形態を②にする）。データは架空"""

    def setUp(self):
        self.f = Facility.objects.create(name='見本の事業所', home_icons=True, use_family_page=True)
        self.staff = StaffAccount.objects.create_user('ch_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.staff)
        kw = dict(facility=self.f, date_of_birth=D(2016, 4, 1))
        self.a = Beneficiary.objects.create(last_name='架空', first_name='一郎', last_name_kana='かくう', first_name_kana='いちろう', **kw)
        self.b = Beneficiary.objects.create(last_name='見本', first_name='花', last_name_kana='みほん', first_name_kana='はな', **kw)
        self.url = reverse('schedules:jisseki_child_settings', args=[self.a.pk])
        self.day = D(2027, 1, 6)                       # 水曜（祝日でない）

    def test_child_holiday_makes_form_2_only_for_that_child(self):
        html = self.client.get(self.url).content.decode()
        for part in ('休業日の設定', '長期休暇種別', '春休み', '夏休み', '冬休み', 'name="start"', 'name="end"'):
            self.assertIn(part, html)
        self.assertLess(html.index('送迎・手帳'), html.index('休業日の設定'))
        self.assertLess(html.index('休業日の設定'), html.index('算定時間数：個別支援計画'))
        self.assertContains(self.client.post(self.url, {'action': 'add_holiday', 'kind': '', 'start': '2026-12-25', 'end': '2027-01-07'}, follow=True), '種別')
        self.assertContains(self.client.post(self.url, {'action': 'add_holiday', 'kind': '冬休み', 'start': '2027-01-07', 'end': '2026-12-25'}, follow=True), '開始日と終了日')
        res = self.client.post(self.url, {'action': 'add_holiday', 'kind': '冬休み', 'start': '2026-12-25', 'end': '2027-01-07'}, follow=True)
        self.assertContains(res, '冬休み（12/25〜1/7）を足しました')
        h = SchoolHoliday.objects.get()
        self.assertEqual((h.beneficiary, h.name), (self.a, '冬休み'))
        # 開始日・終了日を含む。その子だけ
        for day, a_form, b_form in [(D(2026, 12, 24), '1', '1'), (D(2026, 12, 25), '2', '1'), (D(2027, 1, 7), '2', '1'), (D(2027, 1, 8), '1', '1')]:
            self.assertEqual(rules.auto_form(day, rules.holidays_between(self.f, day, day, self.a)), a_form, day)
            self.assertEqual(rules.auto_form(day, rules.holidays_between(self.f, day, day, self.b)), b_form, day)
        va = ScheduledVisit.objects.create(facility=self.f, beneficiary=self.a, date=self.day)
        vb = ScheduledVisit.objects.create(facility=self.f, beneficiary=self.b, date=self.day)
        details = rules.day_details(self.f, self.day, [va, vb])
        self.assertEqual((details[va.pk]['form'], details[vb.pk]['form']), ('2', '1'))
        self.assertEqual(rules.month_rows(self.f, self.a, D(2027, 1, 1), D(2027, 1, 31))[0]['form'], '2')
        # 全体の設定（事業所の全員）には出ない・消せない
        self.assertNotContains(self.client.get(reverse('schedules:jisseki_settings')), '冬休み（')
        self.client.post(reverse('schedules:jisseki_settings'), {'action': 'del_holiday', 'pk': h.pk})
        self.assertTrue(SchoolHoliday.objects.filter(pk=h.pk).exists())
        # よその子の画面からは消せない。本人の画面から消す
        self.client.post(reverse('schedules:jisseki_child_settings', args=[self.b.pk]), {'action': 'del_holiday', 'pk': h.pk})
        self.assertTrue(SchoolHoliday.objects.filter(pk=h.pk).exists())
        self.client.post(self.url, {'action': 'del_holiday', 'pk': h.pk})
        self.assertFalse(SchoolHoliday.objects.exists())

    def test_daily_page_is_simple(self):
        v = ScheduledVisit.objects.create(facility=self.f, beneficiary=self.a, date=self.day, status='attended',
                                          has_pickup=True, has_dropoff=True)
        url = reverse('schedules:daily', args=[self.day.year, self.day.month, self.day.day])
        html = self.client.get(url).content.decode()
        self.assertIn('来所予定</label>', html)
        self.assertIn('欠席</label>', html)
        for gone in ('>振替</label>', '>来所</label>', '_has_pickup', '_has_dropoff'):
            self.assertNotIn(gone, html)
        self.assertIn(f'name="b_{self.a.pk}_form2"', html)
        self.assertIn('提供形態を②にする', html)
        self.assertIn('備考', html)
        self.assertIn(reverse('family:staff_calendar') + '?ym=2027-01', html)          # 戻る先は、ホームの「予定」
        self.assertNotIn('href="' + reverse('schedules:calendar_month', args=[2027, 1]) + '"', html)
        self.assertIn(f'value="attended"\n                 checked', html.replace('\r', ''))       # 来所ずみは、そのまま
        save = reverse('schedules:daily_save', args=[self.day.year, self.day.month, self.day.day])
        # 提供形態を②に・備考。送迎は変えない。来所ずみの状態も残る
        self.client.post(save, {f'b_{self.a.pk}_status': 'attended', f'b_{self.a.pk}_form2': 'on', f'b_{self.a.pk}_notes': '短縮授業',
                                f'b_{self.b.pk}_status': 'scheduled'})
        v.refresh_from_db()
        self.assertEqual((v.status, v.provide_form, v.notes, v.has_pickup, v.has_dropoff), ('attended', '2', '短縮授業', True, True))
        self.assertEqual(ScheduledVisit.objects.get(beneficiary=self.b, date=self.day).provide_form, '')
        # 印を外すと自動（平日は 1）にもどる。欠席にする・予定を消す
        self.client.post(save, {f'b_{self.a.pk}_status': 'absent', f'b_{self.b.pk}_status': ''})
        v.refresh_from_db()
        self.assertEqual((v.status, v.provide_form), ('absent', ''))
        self.assertFalse(ScheduledVisit.objects.filter(beneficiary=self.b).exists())
        # 長期休みの日は、はじめから②。印を外したら 1 と決める
        SchoolHoliday.objects.create(facility=self.f, beneficiary=self.a, name='冬休み', start=self.day, end=self.day)
        self.assertIn(f'name="b_{self.a.pk}_form2" checked', self.client.get(url).content.decode())
        self.client.post(save, {f'b_{self.a.pk}_status': 'scheduled'})
        v.refresh_from_db()
        self.assertEqual(v.provide_form, '1')

    def test_calendar_day_links_names_to_daily(self):
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.a, date=self.day)
        html = self.client.get(reverse('family:staff_calendar_day', args=[self.day.isoformat()])).content.decode()
        self.assertNotIn('この日の出欠・来所予定を直す', html)
        self.assertIn(reverse('schedules:daily', args=[2027, 1, 6]) + f'#b-{self.a.pk}', html)
