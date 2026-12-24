"""研修（職員の研修の登録・受講の記録・印刷）。データはすべて架空"""
import datetime

from django.test import TestCase
from django.urls import reverse

from accounts.models import StaffAccount
from facilities.models import Facility

from .models import Training, TrainingAttendance, fiscal_year


class TrainingTests(TestCase):
    def setUp(self):
        self.f = Facility.objects.create(name='見本の事業所', home_icons=True)
        self.other = Facility.objects.create(name='よその事業所')
        self.admin = StaffAccount.objects.create_user('tr_admin', password='pw12345678', facility=self.f,
                                                      role=StaffAccount.ROLE_ADMIN, display_name='見本 管理')
        self.staff = StaffAccount.objects.create_user('tr_staff', password='pw12345678', facility=self.f,
                                                      role=StaffAccount.ROLE_STAFF, display_name='見本 職員')
        self.gone = StaffAccount.objects.create_user('tr_gone', password='pw12345678', facility=self.f,
                                                     role=StaffAccount.ROLE_STAFF, display_name='見本 退職', is_active=False)
        self.yoso = StaffAccount.objects.create_user('tr_yoso', password='pw12345678', facility=self.other, role=StaffAccount.ROLE_ADMIN)
        self.a = self.client_class()
        self.a.force_login(self.admin)
        self.s = self.client_class()
        self.s.force_login(self.staff)
        self.year = fiscal_year()

    def make(self, **kw):
        data = {'title': '虐待防止研修', 'year': self.year, 'month': 6, 'method': 'video',
                'url': 'https://example.test/video', 'note': '指針を確かめる', **kw}
        return self.a.post(reverse('training:new'), data)

    def test_fiscal_year(self):
        self.assertEqual(fiscal_year(datetime.date(2027, 1, 10)), 2026)
        self.assertEqual(fiscal_year(datetime.date(2027, 4, 1)), 2027)

    def test_home_other_icon_opens_training(self):
        html = self.s.get(reverse('facilities:home_other')).content.decode()
        self.assertIn(f'href="{reverse("training:list")}"', html)
        self.assertContains(self.s.get(reverse('training:list')), '研修は、まだ登録されていません')

    def test_admin_registers_and_staff_takes(self):
        res = self.make()
        t = Training.objects.get()
        self.assertRedirects(res, reverse('training:detail', args=[t.pk]))
        self.assertEqual((t.facility, t.year, t.month, t.method, t.url), (self.f, self.year, 6, 'video', 'https://example.test/video'))
        self.make(title='感染症の研修', month=4, method='talk', url='')
        self.make(title='月の決まっていない研修', month='', url='')
        # 一覧：月の順（4 月が先、月なしは最後）。自分は、まだ
        html = self.s.get(reverse('training:list')).content.decode()
        self.assertLess(html.index('感染症の研修'), html.index('虐待防止研修'))
        self.assertLess(html.index('虐待防止研修'), html.index('月の決まっていない研修'))
        self.assertIn('まだ受けていない研修が <b>3</b> 件', html)
        self.assertNotIn('研修を登録する', html)                       # 職員には登録のボタンを出さない
        self.assertIn('研修を登録する', self.a.get(reverse('training:list')).content.decode())
        # 1 件：リンクのボタン・受講しました
        url = reverse('training:detail', args=[t.pk])
        html = self.s.get(url).content.decode()
        self.assertIn('href="https://example.test/video" target="_blank" rel="noopener noreferrer"', html)
        self.assertIn('動画を見る', html)
        self.assertIn('受講しました', html)
        self.assertNotIn('name="action" value="all"', html)             # まとめての記録は管理者・児発管だけ
        res = self.s.post(url, {'action': 'mine', 'attended_on': '2026-06-10', 'note': ' まず様子を見る '}, follow=True)
        self.assertContains(res, '受講済みにしました')
        att = TrainingAttendance.objects.get()
        self.assertEqual((att.staff, att.attended_on, att.note), (self.staff, datetime.date(2026, 6, 10), 'まず様子を見る'))
        html = self.s.get(reverse('training:list')).content.decode()
        self.assertIn('受講 1 / 2 人', html)                            # 使っていない職員は数えない
        self.assertIn('まだ受けていない研修が <b>2</b> 件', html)
        # もう一度送ると上書き。取り消し
        self.s.post(url, {'action': 'mine', 'attended_on': '2026-06-11', 'note': ''})
        self.assertEqual(TrainingAttendance.objects.get().attended_on, datetime.date(2026, 6, 11))
        self.s.post(url, {'action': 'mine_undo'})
        self.assertFalse(TrainingAttendance.objects.exists())

    def test_manager_records_everyone(self):
        self.make()
        t = Training.objects.get()
        url = reverse('training:detail', args=[t.pk])
        html = self.a.get(url).content.decode()
        self.assertIn('まだの人：', html)
        self.assertIn('見本 職員', html)
        self.assertNotIn('見本 退職', html)
        res = self.a.post(url, {'action': 'all', 'day': '2026-06-20', f'on_{self.admin.pk}': '1',
                                f'on_{self.staff.pk}': '1', f'day_{self.staff.pk}': '2026-06-22'}, follow=True)
        self.assertContains(res, '2 人を受講済みに')
        self.assertContains(res, '全員が受講済みです')
        got = {a.staff_id: a.attended_on for a in TrainingAttendance.objects.all()}
        self.assertEqual(got, {self.admin.pk: datetime.date(2026, 6, 20), self.staff.pk: datetime.date(2026, 6, 22)})
        # 印を外すと取り消し。職員はまとめての記録を送れない
        self.a.post(url, {'action': 'all', f'on_{self.admin.pk}': '1'})
        self.assertEqual(list(TrainingAttendance.objects.values_list('staff_id', flat=True)), [self.admin.pk])
        self.assertEqual(self.s.post(url, {'action': 'all', f'on_{self.staff.pk}': '1'}).status_code, 404)

    def test_edit_delete_and_permissions(self):
        self.assertEqual(self.s.get(reverse('training:new')).status_code, 404)
        self.assertEqual(self.s.post(reverse('training:new'), {'title': 'x'}).status_code, 404)
        self.assertContains(self.make(title=' '), '研修の名前を入れてください', status_code=400)
        self.assertContains(self.make(url='javascript:alert(1)'), 'https:// から始まる', status_code=400)
        self.assertFalse(Training.objects.exists())
        self.make()
        t = Training.objects.get()
        self.a.post(reverse('training:edit', args=[t.pk]), {'title': '虐待防止研修（後期）', 'year': self.year, 'month': 11, 'method': 'external',
                                                             'url': '', 'note': '', 'held_on': '2026-11-05'})
        t.refresh_from_db()
        self.assertEqual((t.title, t.month, t.method, t.held_on), ('虐待防止研修（後期）', 11, 'external', datetime.date(2026, 11, 5)))
        # よその事業所からは見えない
        y = self.client_class()
        y.force_login(self.yoso)
        for name in ('detail', 'edit', 'print'):
            self.assertEqual(y.get(reverse(f'training:{name}', args=[t.pk])).status_code, 404)
        self.assertNotContains(y.get(reverse('training:list')), '虐待防止研修')
        self.assertEqual(self.s.post(reverse('training:edit', args=[t.pk]), {'action': 'delete'}).status_code, 404)
        self.a.post(reverse('training:edit', args=[t.pk]), {'action': 'delete'})
        self.assertFalse(Training.objects.exists())

    def test_prints(self):
        self.make()
        t = Training.objects.get()
        TrainingAttendance.objects.create(training=t, staff=self.staff, attended_on=datetime.date(2026, 6, 10), note='学んだこと')
        html = self.a.get(reverse('training:print', args=[t.pk])).content.decode()
        for part in ('研修記録', '虐待防止研修', '見本 職員', '2026/6/10', '学んだこと', 'まだ受けていない職員（1 人）', '見本 管理'):
            self.assertIn(part, html)
        html = self.a.get(reverse('training:print_year') + f'?year={self.year}').content.decode()
        for part in ('研修の受講一覧', '虐待防止研修', '見本 職員', '6/10', '>未<'):
            self.assertIn(part, html)
        self.assertNotIn('見本 退職', html)

    def test_year_switch(self):
        self.make(year=self.year - 1, title='去年の研修')
        self.assertNotContains(self.s.get(reverse('training:list')), '去年の研修')
        self.assertContains(self.s.get(reverse('training:list') + f'?year={self.year - 1}'), '去年の研修')
