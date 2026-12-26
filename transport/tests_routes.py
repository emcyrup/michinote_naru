import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffAccount
from beneficiaries.models import Beneficiary
from facilities.models import Facility
from schedules.models import ScheduledVisit

from . import routes
from .models import DayRoute, DayRouteStop, Driver, RoutePattern, RoutePatternStop, TransportProfile, Vehicle

T = datetime.time
D = datetime.date


class RouteTests(TestCase):
    """便ごとの配車：曜日のパターン → 月へ適応 → 日ごとに直す。来所予定なし・欠席・いつもと違う時刻・便に乗っていない子の印"""

    def setUp(self):
        self.f = Facility.objects.create(name='見本の事業所', use_transport=True)
        self.other = Facility.objects.create(name='よその事業所', use_transport=True)
        self.staff = StaffAccount.objects.create_user('rt_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        kw = dict(date_of_birth=D(2016, 4, 1))
        self.taro = Beneficiary.objects.create(facility=self.f, last_name='見本', first_name='太郎', last_name_kana='みほん', first_name_kana='たろう', weekday_tue=True, **kw)
        self.hana = Beneficiary.objects.create(facility=self.f, last_name='見本', first_name='花子', last_name_kana='みほん', first_name_kana='はなこ', **kw)
        self.jiro = Beneficiary.objects.create(facility=self.f, last_name='架空', first_name='次郎', last_name_kana='かくう', first_name_kana='じろう', **kw)
        self.yoso = Beneficiary.objects.create(facility=self.other, last_name='他所', first_name='三郎', last_name_kana='よそ', first_name_kana='さぶろう', **kw)
        self.car = Vehicle.objects.create(facility=self.f, name='ワゴン', capacity=2)
        self.driver = Driver.objects.create(facility=self.f, name='運転 六助')
        self.client.force_login(self.staff)
        self.tue = 1                                         # 2026-12-01 は火曜
        self.day = D(2026, 12, 1)

    def pattern(self, direction='pickup', weekday=None, riders=(), name='1便'):
        p = RoutePattern.objects.create(facility=self.f, weekday=self.tue if weekday is None else weekday, direction=direction,
                                        name=name, vehicle=self.car, driver=self.driver, depart_time=T(14, 30))
        for i, (b, t) in enumerate(riders):
            RoutePatternStop.objects.create(pattern=p, beneficiary=b, time=t, place='見本小', order=i)
        return p

    def test_non_reservation_facility_goes_to_route_board(self):
        self.assertRedirects(self.client.get(reverse('transport:day')), reverse('transport:routes'))
        self.f.use_transport = False
        self.f.save()
        self.assertRedirects(self.client.get(reverse('transport:routes')), reverse('facilities:dashboard'), fetch_redirect_response=False)

    def test_pattern_create_edit_delete(self):
        url = reverse('transport:route_pattern_new')
        html = self.client.get(f'{url}?wd={self.tue}&direction=pickup').content.decode()
        self.assertIn('火曜の迎えの便', html)
        self.assertIn('契約曜日', html)                        # 太郎は火曜が契約曜日
        self.assertNotIn('他所 三郎', html)
        res = self.client.post(url, {'wd': self.tue, 'direction': 'pickup', 'name': '', 'riders': [self.taro.pk]})
        self.assertEqual(res.status_code, 400)
        res = self.client.post(url, {'wd': self.tue, 'direction': 'pickup', 'name': '1便', 'vehicle': self.car.pk, 'driver': self.driver.pk,
                                     'depart_time': '14:30', 'riders': [self.hana.pk, self.taro.pk, self.yoso.pk],
                                     f't_{self.hana.pk}': '15:10', f't_{self.taro.pk}': '14:50', f'p_{self.taro.pk}': '見本小',
                                     f't_{self.yoso.pk}': '15:00'}, follow=True)
        self.assertContains(res, '火曜・迎え「1便」を保存しました（2 人）')
        p = RoutePattern.objects.get()
        self.assertEqual([(s.beneficiary, s.time) for s in p.stops.all()], [(self.taro, T(14, 50)), (self.hana, T(15, 10))])   # 時刻の早い順。よその子は入らない
        self.assertContains(self.client.get(reverse('transport:route_patterns') + f'?wd={self.tue}'), '14:50')
        edit = reverse('transport:route_pattern_edit', args=[p.pk])
        self.client.post(edit, {'name': '学校コース', 'riders': [self.taro.pk], f't_{self.taro.pk}': '15:00'})
        p.refresh_from_db()
        self.assertEqual((p.name, p.vehicle, p.stops.count()), ('学校コース', None, 1))
        self.client.post(edit, {'action': 'delete'})
        self.assertFalse(RoutePattern.objects.exists())
        other = RoutePattern.objects.create(facility=self.other, weekday=0, direction='pickup', name='よその便')
        self.assertEqual(self.client.get(reverse('transport:route_pattern_edit', args=[other.pk])).status_code, 404)

    def test_apply_month(self):
        self.pattern('pickup', riders=[(self.taro, T(14, 50)), (self.hana, T(15, 10))])
        self.pattern('dropoff', riders=[(self.taro, T(17, 30))], name='帰り 1便')
        self.pattern('pickup', weekday=3, riders=[(self.jiro, T(15, 0))])           # 木曜
        # 2026 年 12 月：火曜 5 日・木曜 5 日
        days, made = routes.apply_month(self.f, 2026, 12)
        self.assertEqual((days, made), (10, 15))
        r = DayRoute.objects.get(date=self.day, direction='pickup')
        self.assertEqual((r.name, r.vehicle, r.driver, r.depart_time, r.stops.count()), ('1便', self.car, self.driver, T(14, 30), 2))
        self.assertEqual(r.stops.first().usual_time, T(14, 50))
        self.assertFalse(DayRoute.objects.filter(date=D(2026, 12, 2)).exists())       # 水曜はパターンなし
        # もう一度：入っている日はそのまま。直した日も保つ
        DayRouteStop.objects.filter(route=r, beneficiary=self.taro).update(time=T(16, 0))
        self.assertEqual(routes.apply_month(self.f, 2026, 12), (0, 0))
        self.assertEqual(DayRouteStop.objects.get(route=r, beneficiary=self.taro).time, T(16, 0))
        # 入れ直す
        self.assertEqual(routes.apply_month(self.f, 2026, 12, overwrite=True), (10, 15))
        self.assertEqual(DayRoute.objects.count(), 15)
        self.assertEqual(DayRouteStop.objects.get(route__date=self.day, route__direction='pickup', beneficiary=self.taro).time, T(14, 50))
        # 途中の日から（過ぎた日は変えない）・休業日は除く
        DayRoute.objects.all().delete()
        from family.models import DayEvent
        DayEvent.objects.create(facility=self.f, date=D(2026, 12, 22), is_closed=True)
        days, made = routes.apply_month(self.f, 2026, 12, start=D(2026, 12, 15))
        self.assertEqual(days, 5)                                                     # 火 15・29（22 は休業日）、木 17・24・31
        self.assertFalse(DayRoute.objects.filter(date__lt=D(2026, 12, 15)).exists())
        self.assertFalse(DayRoute.objects.filter(date=D(2026, 12, 22)).exists())

    def test_apply_from_screen(self):
        today = datetime.date.today()
        self.pattern('pickup', weekday=today.weekday(), riders=[(self.taro, T(14, 50))])
        url = reverse('transport:route_patterns')
        res = self.client.post(url, {'wd': today.weekday(), 'ym': f'{today.year}-{today.month:02d}'}, follow=True)
        self.assertContains(res, '便を')
        self.assertTrue(DayRoute.objects.filter(date=today).exists())
        self.assertFalse(DayRoute.objects.filter(date__lt=today).exists())
        res = self.client.post(url, {'wd': today.weekday(), 'ym': f'{today.year}-{today.month:02d}'}, follow=True)
        self.assertContains(res, '写す日はありませんでした')

    def test_day_board_marks(self):
        self.pattern('pickup', riders=[(self.taro, T(14, 50)), (self.hana, T(15, 10)), (self.jiro, T(15, 20))])
        routes.apply_month(self.f, 2026, 12)
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=self.day, has_dropoff=True)
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.hana, date=self.day, status='absent')
        r = DayRoute.objects.get(date=self.day)
        DayRouteStop.objects.filter(route=r, beneficiary=self.taro).update(time=T(15, 30))     # この日だけ遅い
        board = routes.day_board(self.f, self.day)
        pickup, dropoff = board['sections']
        marks = {s.beneficiary: (s.no_visit, s.absent, s.changed) for s in pickup['routes'][0].stop_list}
        self.assertEqual(marks, {self.taro: (False, False, True), self.hana: (False, True, False), self.jiro: (True, False, False)})
        self.assertEqual((board['alerts'], board['changed'], pickup['routes'][0].riders, pickup['routes'][0].over), (2, 1, 1, False))
        self.assertEqual(dropoff['unassigned'], [self.taro])            # 送りがあるのに、どの便にも乗っていない
        html = self.client.get(reverse('transport:routes') + '?date=2026-12-01').content.decode()
        for text in ('いつもは 14:50', '来所予定なし', '欠席', 'どの便にも乗っていない子', '見本 太郎', '来所予定が無い（または欠席の）子が 2 人'):
            self.assertIn(text, html)
        self.assertIn('?date=2026-11-30', html)
        self.assertIn('?date=2026-12-02', html)

    def test_capacity_and_profile_based_unassigned(self):
        self.pattern('pickup', riders=[(self.taro, T(14, 50)), (self.hana, T(15, 0)), (self.jiro, T(15, 10))])
        routes.apply_month(self.f, 2026, 12)
        for b in (self.taro, self.hana, self.jiro):
            ScheduledVisit.objects.create(facility=self.f, beneficiary=b, date=self.day)
        TransportProfile.objects.create(beneficiary=self.jiro, dropoff=True, dropoff_time=T(17, 0), dropoff_place='自宅')
        board = routes.day_board(self.f, self.day)
        self.assertTrue(board['sections'][0]['routes'][0].over)          # 2 人乗りに 3 人
        self.assertEqual(board['sections'][1]['unassigned'], [self.jiro])
        self.assertContains(self.client.get(reverse('transport:routes') + '?date=2026-12-01'), '定員をこえています')

    def test_day_route_add_edit_delete_and_usual_time(self):
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.jiro, date=self.day)
        TransportProfile.objects.create(beneficiary=self.jiro, dropoff=True, dropoff_time=T(17, 0), dropoff_place='自宅')
        url = reverse('transport:route_new')
        html = self.client.get(f'{url}?date=2026-12-01&direction=dropoff').content.decode()
        self.assertIn('12月1日（火）の送りの便', html)
        self.assertIn('data-time="17:00"', html)                         # 送迎の設定のいつもの時刻
        self.assertIn('来所予定なし', html)                               # 太郎・花子はこの日の予定が無い
        res = self.client.post(url, {'date': '2026-12-01', 'direction': 'dropoff', 'name': '帰り 1便', 'note': '買い物に寄る',
                                     'riders': [self.jiro.pk], f't_{self.jiro.pk}': '17:30', f'p_{self.jiro.pk}': '祖母宅'}, follow=True)
        self.assertContains(res, '送り「帰り 1便」を保存しました（1 人）')
        r = DayRoute.objects.get()
        s = r.stops.get()
        self.assertEqual((r.direction, r.note, s.time, s.place, s.usual_time, s.time_changed), ('dropoff', '買い物に寄る', T(17, 30), '祖母宅', T(17, 0), True))
        self.assertContains(res, 'いつもは 17:00')
        edit = reverse('transport:route_edit', args=[r.pk])
        self.client.post(edit, {'name': '帰り 1便', 'riders': [self.jiro.pk], f't_{self.jiro.pk}': '17:00'})
        self.assertFalse(r.stops.get().time_changed)                     # いつもの時刻に戻すと印が消える
        self.client.post(edit, {'action': 'delete'})
        self.assertFalse(DayRoute.objects.exists())
        other = DayRoute.objects.create(facility=self.other, date=self.day, direction='pickup', name='よその便')
        self.assertEqual(self.client.get(reverse('transport:route_edit', args=[other.pk])).status_code, 404)

    def test_apply_day_again(self):
        self.pattern('pickup', riders=[(self.taro, T(14, 50))])
        DayRoute.objects.create(facility=self.f, date=self.day, direction='pickup', name='手で作った便')
        res = self.client.post(reverse('transport:routes'), {'date': '2026-12-01', 'action': 'apply_day'}, follow=True)
        self.assertContains(res, '火曜のパターンから、便を 1 つ入れ直しました')
        self.assertEqual(list(DayRoute.objects.values_list('name', flat=True)), ['1便'])

    def test_merge_keeps_routes(self):
        from beneficiaries import merge
        p = self.pattern('pickup', riders=[(self.taro, T(14, 50)), (self.jiro, T(15, 0))])
        routes.apply_month(self.f, 2026, 12)
        merge.merge(self.taro, self.jiro)                                # 同じ便に 2 人とも乗っている → 1 人にまとめる
        self.assertEqual(list(p.stops.values_list('beneficiary_id', flat=True)), [self.taro.pk])
        self.assertEqual(DayRouteStop.objects.filter(route__date=self.day).count(), 1)


class RouteTrialTests(TestCase):
    """送迎の試作（2026-12 成）：添乗員・順番・当日の追加と外し・出発の時刻の計算・保護者の連絡・送迎記録・印刷。データは架空"""

    def setUp(self):
        from beneficiaries.models import School
        self.f = Facility.objects.create(name='見本の事業所', home_icons=True, use_family_page=True, address='見本市見本町 1-1')
        self.staff = StaffAccount.objects.create_user('tt_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.staff)
        school = School.objects.create(facility=self.f, name='見本小', address='見本市学校町 2-2')
        kw = dict(facility=self.f, date_of_birth=D(2016, 4, 1))
        self.a = Beneficiary.objects.create(last_name='架空', first_name='あい', last_name_kana='かくう', first_name_kana='あい',
                                            school=school, address='見本市自宅町 3-3', **kw)
        self.b = Beneficiary.objects.create(last_name='見本', first_name='かな', last_name_kana='みほん', first_name_kana='かな',
                                            address='見本市自宅町 4-4', **kw)
        self.c = Beneficiary.objects.create(last_name='見本', first_name='さき', last_name_kana='みほん', first_name_kana='さき', **kw)
        self.car = Vehicle.objects.create(facility=self.f, name='ワゴン', capacity=5)
        self.day = D(2026, 12, 1)
        for child in (self.a, self.b, self.c):
            ScheduledVisit.objects.create(facility=self.f, beneficiary=child, date=self.day, has_pickup=True, has_dropoff=True)
        self.board = reverse('transport:routes') + f'?date={self.day.isoformat()}'

    def route(self, direction='pickup', riders=(), **kw):
        r = DayRoute.objects.create(facility=self.f, date=self.day, direction=direction, name='1便', vehicle=self.car, **kw)
        for i, (child, t) in enumerate(riders):
            DayRouteStop.objects.create(route=r, beneficiary=child, time=t, order=i)
        return r

    def test_round_up_15(self):
        self.assertEqual([routes.round_up(m) for m in (0, 1, 14, 15, 16, 30, 32, 45, 46)], [0, 15, 15, 15, 30, 30, 45, 45, 60])

    def test_opens_without_setting_for_icon_home(self):
        self.assertFalse(self.f.use_transport)
        self.assertEqual(self.client.get(self.board).status_code, 200)

    def test_attendant_and_chosen_order(self):
        url = reverse('transport:route_new')
        html = self.client.get(f'{url}?date={self.day.isoformat()}&direction=pickup').content.decode()
        self.assertIn('name="attendant"', html)
        self.assertIn(f'name="o_{self.a.pk}"', html)
        # 順番：さき → あい → かな（時刻の順ではなく、入れた数の順）
        self.client.post(url, {'date': self.day.isoformat(), 'direction': 'pickup', 'name': '1便', 'vehicle': self.car.pk, 'attendant': ' 見本 花子 ',
                               'riders': [self.a.pk, self.b.pk, self.c.pk], f'o_{self.c.pk}': '1', f'o_{self.a.pk}': '2', f'o_{self.b.pk}': '3',
                               f't_{self.a.pk}': '14:30', f't_{self.b.pk}': '14:00', f't_{self.c.pk}': '15:00'})
        r = DayRoute.objects.get()
        self.assertEqual(r.attendant, '見本 花子')
        self.assertEqual([s.beneficiary for s in r.stops.all()], [self.c, self.a, self.b])
        html = self.client.get(self.board).content.decode()
        self.assertIn('添乗 見本 花子', html)
        # 曜日のパターンにも添乗員。月へ写すと、その日の便に入る
        self.client.post(reverse('transport:route_pattern_new'), {'wd': 1, 'direction': 'dropoff', 'name': '送り1便', 'attendant': '見本 次郎',
                                                                  'riders': [self.a.pk]})
        p = RoutePattern.objects.get()
        self.assertEqual(p.attendant, '見本 次郎')
        routes.apply_month(self.f, 2026, 12)
        self.assertEqual(DayRoute.objects.filter(pattern=p).first().attendant, '見本 次郎')

    def test_add_at_position_and_drop_absent(self):
        r = self.route(riders=[(self.a, T(14, 30)), (self.b, T(15, 0))])
        html = self.client.get(self.board).content.decode()
        self.assertIn('どの便にも乗っていない子', html)
        self.assertIn(f'name="child" value="{self.c.pk}"', html)
        res = self.client.post(reverse('transport:routes'), {'date': self.day.isoformat(), 'action': 'add', 'route': r.pk, 'child': self.c.pk,
                                                            'position': '2'}, follow=True)
        self.assertContains(res, '見本 さき さんを「1便」に足しました')
        self.assertEqual([s.beneficiary for s in r.stops.all()], [self.a, self.c, self.b])
        self.assertFalse(routes.add_to_route(self.f, r, self.c))                     # 二重には足さない
        # 欠席になった子を、便から外す
        ScheduledVisit.objects.filter(beneficiary=self.a, date=self.day).update(status='absent')
        self.assertContains(self.client.get(self.board), '便から外す')
        res = self.client.post(reverse('transport:routes'), {'date': self.day.isoformat(), 'action': 'drop_missing'}, follow=True)
        self.assertContains(res, '便から 1 人外しました')
        self.assertEqual([s.beneficiary for s in r.stops.all()], [self.c, self.b])

    def test_calc_times(self):
        from unittest import mock

        from .models import RouteEstimate
        minutes = {'見本市学校町 2-2': 16, '見本市自宅町 3-3': 32, '見本市自宅町 4-4': 15}

        def fake(origin, destination):
            m = minutes.get(destination)
            return RouteEstimate(origin=origin, destination=destination, minutes=m) if m else None

        with mock.patch('transport.routing.estimate', side_effect=fake):
            # 迎え：最初の子（学校 14:30）に着くように。16 分 → 30 分に切り上げ → 14:00 発
            r = self.route(riders=[(self.a, T(14, 30)), (self.b, T(15, 0))])
            res = self.client.post(reverse('transport:routes'), {'date': self.day.isoformat(), 'action': 'calc', 'route': r.pk}, follow=True)
            self.assertContains(res, '出発の時刻を 14:00 にしました')
            r.refresh_from_db()
            self.assertEqual(r.depart_time, T(14, 0))
            # 送り：17:00 発。自宅まで 32 分 → 45 分、15 分 → 15 分。時刻の入っている子は変えない。住所の無い子は知らせる
            d = self.route('dropoff', riders=[(self.a, None), (self.b, None), (self.c, None)], depart_time=T(17, 0))
            changed, problems = routes.calc_times(self.f, d)
            self.assertEqual(changed, 2)
            self.assertEqual([s.time for s in d.stops.all()], [T(17, 45), T(17, 15), None])
            self.assertIn('見本 さき さんの自宅の住所から、所要時間を出せませんでした。', problems)
            self.assertEqual(routes.calc_times(self.f, d)[0], 0)
        self.f.address = ''
        self.f.save()
        self.assertEqual(routes.calc_times(self.f, r), (0, ['事業所の住所が入っていません（施設設定）。']))

    def test_parent_time_change_shows_on_board(self):
        from family.models import FamilyMessage
        r = self.route(riders=[(self.a, T(14, 30))])
        for child in (self.a, self.b):
            FamilyMessage.objects.create(facility=self.f, beneficiary=child, kind=FamilyMessage.KIND_OTHER, target_date=self.day,
                                         sent_on=self.day, body=f'{routes.PICKUP_HEAD}\n13:30下校')
        FamilyMessage.objects.create(facility=self.f, beneficiary=self.c, kind=FamilyMessage.KIND_OTHER, target_date=self.day,
                                     sent_on=self.day, body='ふつうの連絡')
        self.assertEqual(routes.parent_notes(self.f, self.day), {self.a.pk: ['13:30下校'], self.b.pk: ['13:30下校']})
        html = self.client.get(self.board).content.decode()
        self.assertIn('お迎え時間・授業終了時間の変更の連絡があります', html)
        self.assertEqual(html.count('保護者より：13:30下校'), 2)              # 便に乗っている子の行と、乗っていない子の行
        self.assertNotIn('ふつうの連絡', html)
        self.assertContains(self.client.get(reverse('transport:route_record', args=[r.pk])), '保護者より：13:30下校')
        self.assertContains(self.client.get(reverse('transport:routes_print') + f'?date={self.day.isoformat()}'), '13:30下校')

    def test_record_and_print(self):
        r = self.route(riders=[(self.a, T(14, 30)), (self.b, T(15, 0))], depart_time=T(14, 0), attendant='見本 花子')
        s1, s2 = r.stops.all()
        url = reverse('transport:route_record', args=[r.pk])
        html = self.client.get(url).content.decode()
        for part in ('事業所を出た時刻', '乗った時刻', '事業所に戻った時刻', '車内と忘れ物を確認しました', f'name="a_{s1.pk}"'):
            self.assertIn(part, html)
        res = self.client.post(url, {'actual_depart': '14:05', 'actual_return': '15:40', f'a_{s1.pk}': '14:32', f'a_{s2.pk}': '', 'checked': '1'},
                               follow=True)
        self.assertContains(res, '送迎記録を保存しました')
        r.refresh_from_db()
        self.assertEqual((r.actual_depart, r.actual_return, r.checked_by), (T(14, 5), T(15, 40), self.staff))
        self.assertIsNotNone(r.checked_at)
        self.assertEqual([s.actual_time for s in r.stops.all()], [T(14, 32), None])
        html = self.client.get(self.board).content.decode()
        self.assertIn('14:05 発', html)
        self.assertIn('車内・忘れ物の確認ずみ', html)
        # 便を直しても、実際の時刻は残る
        self.client.post(reverse('transport:route_edit', args=[r.pk]), {'name': '1便', 'attendant': '見本 花子', 'riders': [self.a.pk, self.b.pk],
                                                                         f't_{self.a.pk}': '14:30', f't_{self.b.pk}': '15:00'})
        self.assertEqual(r.stops.get(beneficiary=self.a).actual_time, T(14, 32))
        # 確認の印を外す
        s1 = r.stops.get(beneficiary=self.a)                # 便を直すと、乗る子の行は作り直される
        self.client.post(url, {'actual_depart': '14:05', f'a_{s1.pk}': '14:32'})
        r.refresh_from_db()
        self.assertIsNone(r.checked_at)
        # 印刷：迎えと送りを分ける
        html = self.client.get(reverse('transport:routes_print') + f'?date={self.day.isoformat()}').content.decode()
        # 印刷（成のスタッフ用の様式）：左に迎え（行き）、右に送り
        for part in ('送迎表', '迎え（行き）', 'お客様名', '特記事項', '架空 あい', '見本 花子', '14:30', '送り<span>運転…'):
            self.assertIn(part, html)
        # よその事業所の便は開けない
        other = Facility.objects.create(name='よそ', home_icons=True)
        yoso = StaffAccount.objects.create_user('tt_yoso', password='pw12345678', facility=other, role=StaffAccount.ROLE_ADMIN)
        c = self.client_class()
        c.force_login(yoso)
        self.assertEqual(c.get(url).status_code, 404)


class RouteRecordTableTests(TestCase):
    """送迎実績管理表（月）と、学校の下校時刻・住所から入る最初の時刻と場所。データは架空"""

    def setUp(self):
        from beneficiaries.models import School
        self.f = Facility.objects.create(name='見本の事業所', home_icons=True, address='見本市見本町 1-1')
        self.staff = StaffAccount.objects.create_user('rm_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.staff)
        self.school = School.objects.create(facility=self.f, name='見本小', address='見本市学校町 2-2', dismissal_time=T(15, 0), dismissal_wed=T(13, 30))
        kw = dict(facility=self.f, date_of_birth=D(2016, 4, 1))
        self.a = Beneficiary.objects.create(last_name='架空', first_name='あい', last_name_kana='かくう', first_name_kana='あい',
                                            school=self.school, address='見本市自宅町 3-3', **kw)
        self.b = Beneficiary.objects.create(last_name='見本', first_name='かな', last_name_kana='みほん', first_name_kana='かな', **kw)
        self.car = Vehicle.objects.create(facility=self.f, name='ワゴン', capacity=5)
        self.tue, self.wed = D(2026, 12, 1), D(2026, 12, 2)

    def test_default_time_and_place_from_school(self):
        self.assertEqual(routes.default_stop(self.a, 'pickup', 1), (T(15, 0), '見本小'))         # 火曜：既定の下校時刻
        self.assertEqual(routes.default_stop(self.a, 'pickup', 2), (T(13, 30), '見本小'))        # 水曜：その曜日の下校時刻
        self.assertEqual(routes.default_stop(self.a, 'dropoff', 2), (None, '自宅'))
        self.assertEqual(routes.default_stop(self.b, 'pickup', 2), (None, ''))                   # 学校も住所も無い子
        # その子の送迎の設定があれば、そちらを使う
        p = TransportProfile.objects.create(beneficiary=self.a, pickup=True, pickup_time=T(14, 45), pickup_place='正門')
        self.assertEqual(routes.default_stop(self.a, 'pickup', 2, p), (T(14, 45), '正門'))
        p.delete()
        # 便を作る画面：チェックを付けると入る値
        html = self.client.get(reverse('transport:route_new') + f'?date={self.wed.isoformat()}&direction=pickup').content.decode()
        self.assertIn('data-time="13:30" data-place="見本小"', html)
        # 当日に足すと、下校時刻と学校名が入る
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.a, date=self.wed, has_pickup=True)
        r = DayRoute.objects.create(facility=self.f, date=self.wed, direction='pickup', name='1便')
        routes.add_to_route(self.f, r, self.a)
        s = r.stops.get()
        self.assertEqual((s.time, s.place), (T(13, 30), '見本小'))
        self.assertContains(self.client.get(reverse('transport:routes') + f'?date={self.wed.isoformat()}'), '学校・下校時刻')

    def test_record_month_table(self):
        url = reverse('transport:record_month') + '?ym=2026-12'
        self.assertContains(self.client.get(url), 'この月の便は、まだありません。')
        for child in (self.a, self.b):
            ScheduledVisit.objects.create(facility=self.f, beneficiary=child, date=self.tue)
        ScheduledVisit.objects.filter(beneficiary=self.b).update(status='absent')
        r = DayRoute.objects.create(facility=self.f, date=self.tue, direction='pickup', name='1便', vehicle=self.car, attendant='見本 花子',
                                    actual_depart=T(14, 5), actual_return=T(15, 40))
        DayRouteStop.objects.create(route=r, beneficiary=self.a, time=T(15, 0), place='見本小', actual_time=T(15, 2), order=0)
        DayRouteStop.objects.create(route=r, beneficiary=self.b, order=1)
        d = DayRoute.objects.create(facility=self.f, date=self.tue, direction='dropoff', name='送り1便')
        DayRouteStop.objects.create(route=d, beneficiary=self.a, order=0)
        DayRoute.objects.create(facility=self.f, date=D(2026, 11, 30), direction='pickup', name='先月の便')
        data = routes.record_month(self.f, 2026, 12)
        self.assertEqual((data['trips'], data['riders'], data['unchecked']), (2, 2, 2))
        self.assertEqual(data['days'][0]['routes'][0].minutes, 95)
        html = self.client.get(url).content.decode()
        for part in ('12月1日（火）', '迎え　1便', '14:05 発 → 15:40 戻り', '（95 分）', '架空 あい', '15:02', '送迎記録がまだです', '添乗 見本 花子'):
            self.assertIn(part, html)
        self.assertNotIn('見本 かな', html)                    # 欠席の子は載せない
        self.assertNotIn('先月の便', html)
        html = self.client.get(url + '&print=1').content.decode()
        # 印刷は成の行政用の様式（送迎記録実績表）：日・子どもごとの 1 行に、お迎えとお送り
        for part in ('送迎記録実績表　2026年12月', 'お迎え', 'お送り', '出発時間', '到着時間', '確認欄', '12/1（火）', '架空 あい'):
            self.assertIn(part, html)
        row = routes.record_rows(self.f, 2026, 12)['rows']
        self.assertEqual(len(row), 1)                                   # 欠席の子は載せない
        self.assertEqual((row[0]['pickup']['place'], row[0]['pickup']['depart'], row[0]['pickup']['arrive'], row[0]['pickup']['attendant']),
                         ('見本小', T(15, 2), T(15, 40), '見本 花子'))    # お迎え：乗った時刻 → 事業所に戻った時刻
        self.assertEqual((row[0]['dropoff']['depart'], row[0]['dropoff']['arrive'], row[0]['checked']), (None, None, False))
        d.actual_depart, d.checked_at = T(17, 0), timezone.now()
        d.save()
        r.checked_at = timezone.now()
        r.save()
        DayRouteStop.objects.filter(route=d).update(actual_time=T(17, 20), place='自宅')
        row = routes.record_rows(self.f, 2026, 12)['rows'][0]
        self.assertEqual((row['dropoff']['place'], row['dropoff']['depart'], row['dropoff']['arrive'], row['checked']), ('自宅', T(17, 0), T(17, 20), True))
