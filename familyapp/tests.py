"""保護者アプリ（familyapp。config/urls_family.py で動かす）の画面。データはすべて架空"""
import datetime
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffAccount
from beneficiaries.models import Beneficiary, Guardian
from facilities.models import Facility
from family import accounts, notices, services, yotei
from family.models import ContactBook, FamilyMessage, Notice, NoticeRecipient, ParentNote, UseRequest
from schedules.models import ScheduledVisit

from . import auth, views

GOOD_PW = 'niji-no-hashi-2026'


@override_settings(ROOT_URLCONF='config.urls_family', FAMILY_APP_URL='https://family.example.test')
class FamilyAppTestCase(TestCase):
    def setUp(self):
        self.f = Facility.objects.create(name='見本の事業所', use_family_page=True, home_icons=True, use_line=False)
        self.staff = StaffAccount.objects.create_user('fa_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        kw = dict(date_of_birth=datetime.date(2016, 4, 1))
        self.taro = Beneficiary.objects.create(facility=self.f, last_name='見本', first_name='太郎', last_name_kana='みほん', first_name_kana='たろう', **kw)
        self.hana = Beneficiary.objects.create(facility=self.f, last_name='見本', first_name='花子', last_name_kana='みほん', first_name_kana='はなこ', **kw)
        self.jiro = Beneficiary.objects.create(facility=self.f, last_name='よそ', first_name='次郎', last_name_kana='よそ', first_name_kana='じろう', **kw)
        self.mother_taro = Guardian.objects.create(beneficiary=self.taro, last_name='見本', first_name='母', relation='mother', email='haha@example.test')
        self.mother_hana = Guardian.objects.create(beneficiary=self.hana, last_name='見本', first_name='母', relation='mother', email='haha@example.test')
        self.other_parent = Guardian.objects.create(beneficiary=self.jiro, last_name='よそ', first_name='父', relation='father', email='yoso@example.test')
        self.account, _ = accounts.link_guardian(self.mother_taro, self.staff)
        accounts.link_guardian(self.mother_hana, self.staff, confirm=True)   # きょうだい：確かめたうえで同じアカウントへ（2026-11-22〜）
        accounts.set_password(self.account, GOOD_PW)
        self.other_account, _ = accounts.link_guardian(self.other_parent, self.staff)
        accounts.set_password(self.other_account, GOOD_PW)
        self.today = timezone.localdate()

    def login(self, email='haha@example.test', password=GOOD_PW, **extra):
        return self.client.post(reverse('familyapp:login'), {'email': email, 'password': password, **extra})


class LoginTests(FamilyAppTestCase):
    def test_pages_need_login_and_staff_screens_are_not_served(self):
        for name in ('home', 'book_from', 'book_to', 'absence', 'message', 'calendar', 'notice', 'plan', 'record'):
            r = self.client.get(reverse(f'familyapp:{name}'))
            self.assertEqual(r.status_code, 302, name)
            self.assertTrue(r['Location'].startswith(reverse('familyapp:login')), name)
            self.assertEqual(r['Cache-Control'], 'no-store')
        # 職員向けの画面・管理画面は、この URL には無い
        for path in ('/accounts/login/', '/admin/', '/users/', '/family/', '/family/staff/inbox/'):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.get('/healthz/').status_code, 200)

    def test_login_logout(self):
        r = self.client.get(reverse('familyapp:login'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Cache-Control'], 'no-store')
        r = self.login(password='chigau-password')
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, 'メールアドレスかパスワードが違います', status_code=400)
        r = self.login(email='inai@example.test')
        self.assertContains(r, 'メールアドレスかパスワードが違います', status_code=400)   # あるかないかは出さない
        r = self.login(email=' HAHA@example.test ')
        self.assertRedirects(r, reverse('familyapp:home'))
        # セッションにはアカウントの番号・印だけ
        self.assertEqual(self.client.session[auth.SESSION_ACCOUNT], self.account.pk)
        self.assertNotIn(GOOD_PW, str(dict(self.client.session)))
        r = self.client.get(reverse('familyapp:home'))
        self.assertContains(r, '見本 太郎')
        self.assertContains(r, '連絡帳')
        self.assertEqual(r['Cache-Control'], 'no-store')
        self.assertRedirects(self.client.get(reverse('familyapp:login')), reverse('familyapp:home'))
        self.assertEqual(self.client.get(reverse('familyapp:logout')).status_code, 405)   # ログアウトは POST だけ
        self.client.post(reverse('familyapp:logout'))
        self.assertEqual(self.client.get(reverse('familyapp:home')).status_code, 302)

    def test_next_is_kept_only_inside_this_site(self):
        r = self.client.get(reverse('familyapp:notice'))
        self.assertIn('next=%2Fnotice%2F', r['Location'])
        self.assertRedirects(self.login(next='/notice/'), '/notice/')
        self.client.post(reverse('familyapp:logout'))
        for bad in ('https://evil.example/', '//evil.example/', 'javascript:alert(1)'):
            self.assertRedirects(self.login(next=bad), reverse('familyapp:home'), msg_prefix=bad)
            self.client.post(reverse('familyapp:logout'))

    def test_stopped_account_is_out_from_the_next_request(self):
        self.login()
        self.assertEqual(self.client.get(reverse('familyapp:home')).status_code, 200)
        accounts.set_active(self.account, False)
        self.assertEqual(self.client.get(reverse('familyapp:home')).status_code, 302)
        accounts.set_active(self.account, True)
        self.assertEqual(self.client.get(reverse('familyapp:home')).status_code, 302)   # 入り直しが要る
        self.assertEqual(self.login().status_code, 302)

    def test_password_change_ends_other_sessions(self):
        self.login()
        accounts.set_password(self.account, 'atarashii-kotoba-77')
        self.assertEqual(self.client.get(reverse('familyapp:home')).status_code, 302)

    def test_family_page_off_closes_the_app(self):
        self.login()
        self.f.use_family_page = False
        self.f.save(update_fields=['use_family_page'])
        self.assertEqual(self.client.get(reverse('familyapp:home')).status_code, 302)
        self.assertEqual(self.login().status_code, 400)


class SetupTests(FamilyAppTestCase):
    def setUp(self):
        super().setUp()
        father = Guardian.objects.create(beneficiary=self.taro, last_name='見本', first_name='父', relation='father', email='chichi@example.test')
        self.new_account, _ = accounts.link_guardian(father, self.staff)
        self.url = accounts.setup_url(self.new_account)
        self.path = self.url.replace('https://family.example.test', '')

    def test_setup_path_matches_the_link_staff_hand_out(self):
        token = accounts.setup_token(self.new_account)
        self.assertEqual(reverse('familyapp:setup', args=[token]), accounts.SETUP_PATH.format(token=token))

    def test_set_password_then_logged_in_and_link_is_used_up(self):
        r = self.client.get(self.path)
        self.assertContains(r, 'chichi@example.test')
        self.assertEqual(r['Cache-Control'], 'no-store')
        self.assertEqual(r['Referrer-Policy'], 'same-origin')
        r = self.client.post(self.path, {'password': GOOD_PW, 'password2': GOOD_PW + 'x'})
        self.assertContains(r, '同じではありません', status_code=400)
        r = self.client.post(self.path, {'password': '12345678', 'password2': '12345678'})
        self.assertEqual(r.status_code, 400)                        # ありふれている・数字だけ
        self.new_account.refresh_from_db()
        self.assertFalse(self.new_account.has_password)
        r = self.client.post(self.path, {'password': GOOD_PW, 'password2': GOOD_PW})
        self.assertRedirects(r, reverse('familyapp:home') + '?welcome=1')
        self.assertEqual(self.client.session[auth.SESSION_ACCOUNT], self.new_account.pk)
        # 1 回使ったリンクは使えない
        self.client.post(reverse('familyapp:logout'))
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.assertEqual(self.client.post(self.path, {'password': 'betsu-no-kotoba-9', 'password2': 'betsu-no-kotoba-9'}).status_code, 404)
        self.assertEqual(self.login(email='chichi@example.test').status_code, 302)

    def test_bad_or_stopped_link(self):
        self.assertEqual(self.client.get('/account/setup/dame/').status_code, 404)
        accounts.set_active(self.new_account, False)
        self.assertEqual(self.client.get(self.path).status_code, 404)


class ScreenTests(FamilyAppTestCase):
    def setUp(self):
        super().setUp()
        self.login()

    def pick(self, child):
        return self.client.post(reverse('familyapp:child'), {'child': child.pk})

    # ---- きょうだい・ほかの家庭
    def test_sibling_switch_and_other_family_is_never_reachable(self):
        self.assertContains(self.client.get(reverse('familyapp:home')), '見本 花子')
        self.pick(self.hana)
        r = self.client.get(reverse('familyapp:book_to'))
        self.assertContains(r, '見本 花子 さんの様子')
        # よその子の番号を送っても切り替わらない
        self.pick(self.jiro)
        r = self.client.get(reverse('familyapp:book_to'))
        self.assertContains(r, '見本 花子 さんの様子')
        self.assertNotContains(self.client.get(reverse('familyapp:home')), 'よそ 次郎')

    # ---- 連絡帳（成より）
    def test_book_switches_day_and_month_separately(self):
        for page in ('book_from', 'book_to'):
            r = self.client.get(reverse('familyapp:' + page) + '?date=2024-02-29')
            self.assertContains(r, 'id="bk-pick-month"')
            self.assertContains(r, 'id="bk-cal-toggle"')
            self.assertContains(r, '2024/02<')
            self.assertContains(r, '?date=2024-02-28')
            self.assertContains(r, '?date=2024-03-01')
            self.assertContains(r, 'id="bk-picker"')
            self.assertNotContains(r, 'bk-cal-ic')

    def test_book_from_shows_only_sent_and_mark_read(self):
        book, _ = services.save_book(self.f, self.taro, self.today, 'きょうは公園で遊びました。', self.staff, send=True)
        services.save_book(self.f, self.taro, self.today - datetime.timedelta(days=1), '下書きの文', self.staff, send=False)
        theirs, _ = services.save_book(self.f, self.jiro, self.today, 'よその子の連絡帳', self.staff, send=True)
        r = self.client.get(reverse('familyapp:home'))
        self.assertContains(r, 'まだ読んでいないもの 1 件')
        r = self.client.get(reverse('familyapp:book_from'))
        self.assertContains(r, 'きょうは公園で遊びました。')
        self.assertNotContains(r, 'よその子の連絡帳')
        self.assertNotContains(r, 'これまでの連絡帳')
        self.assertContains(r, 'id="bk-cal-toggle"')
        self.assertContains(r, self.today.isoformat())
        r = self.client.get(reverse('familyapp:book_from') + f'?date={self.today - datetime.timedelta(days=1)}')
        self.assertNotContains(r, '下書きの文')
        self.assertContains(r, 'この日の連絡帳はありません')
        # 開いただけ（GET）では確認済みにならない。画面のスクリプトか「確認しました」が POST を送る
        book.refresh_from_db()
        self.assertFalse(book.is_read)
        r = self.client.post(reverse('familyapp:book_from'), {'book': theirs.pk}, headers={'X-Requested-With': 'fetch'})
        self.assertEqual(r.status_code, 404)
        theirs.refresh_from_db()
        self.assertFalse(theirs.is_read)
        r = self.client.post(reverse('familyapp:book_from'), {'book': book.pk}, headers={'X-Requested-With': 'fetch'})
        self.assertTrue(r.json()['ok'])
        book.refresh_from_db()
        self.assertTrue(book.is_read)
        self.assertIn('見本 母', book.read_by)

    def test_book_read_on_open_switch(self):
        services.save_book(self.f, self.taro, self.today, '本文', self.staff, send=True)
        self.assertContains(self.client.get(reverse('familyapp:book_from')), "'X-Requested-With': 'fetch'")
        old = views.BOOK_READ_ON_OPEN
        views.BOOK_READ_ON_OPEN = False
        try:
            r = self.client.get(reverse('familyapp:book_from'))
            self.assertNotContains(r, "'X-Requested-With': 'fetch'")
            self.assertContains(r, '確認しました')
        finally:
            views.BOOK_READ_ON_OPEN = old

    def test_book_from_photos_and_access_control(self):
        import io
        import os
        import shutil
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)

        def make_jpg(name, color):
            buf = io.BytesIO()
            Image.new('RGB', (400, 300), color).save(buf, 'JPEG')
            return SimpleUploadedFile(name, buf.getvalue(), content_type='image/jpeg')

        with override_settings(MEDIA_ROOT=media):
            book, _ = services.save_book(
                self.f, self.taro, self.today, '写真つきの連絡帳です。', self.staff, send=True,
                new_photos=[make_jpg('a.jpg', (200, 100, 50)), make_jpg('b.jpg', (50, 120, 200))])
            p1, p2 = services.book_photos(book)
            u1 = reverse('familyapp:book_photo', args=[p1.pk])
            u2 = reverse('familyapp:book_photo', args=[p2.pk])
            r = self.client.get(reverse('familyapp:book_from'))
            html = r.content.decode()
            self.assertIn(u1, html)
            self.assertIn(u2, html)
            self.assertLess(html.index(u1), html.index(u2))
            self.assertNotIn('/media/', html)
            self.assertIn('<dialog class="bk-lightbox" id="bk-lightbox"', html)

            # ログイン中の保護者が自分の子の送信済み写真を取得できる（GET / HEAD）
            img_r = self.client.get(u1)
            try:
                self.assertEqual(img_r.status_code, 200)
                self.assertEqual(img_r['Content-Type'], 'image/jpeg')
                self.assertEqual(img_r['Cache-Control'], 'no-store')
                self.assertEqual(img_r['X-Content-Type-Options'], 'nosniff')
                self.assertIn('sandbox', img_r['Content-Security-Policy'])
                data = b''.join(img_r.streaming_content)
                self.assertTrue(data.startswith(b'\xff\xd8'))
            finally:
                img_r.close()
            head_r = self.client.head(u1)
            try:
                self.assertEqual(head_r.status_code, 200)
                self.assertEqual(head_r['Content-Type'], 'image/jpeg')
                self.assertEqual(head_r['Cache-Control'], 'no-store')
            finally:
                head_r.close()

            # 下書きの連絡帳の写真は見せない
            draft, _ = services.save_book(
                self.f, self.taro, self.today - datetime.timedelta(days=1), '下書き', self.staff, send=False,
                new_photos=[make_jpg('d.jpg', (10, 20, 30))])
            draft_photo = services.book_photos(draft)[0]
            self.assertEqual(self.client.get(reverse('familyapp:book_photo', args=[draft_photo.pk])).status_code, 404)

            # よその子の送信済み連絡帳の写真は見せない
            theirs, _ = services.save_book(
                self.f, self.jiro, self.today, 'よその子', self.staff, send=True,
                new_photos=[make_jpg('t.jpg', (80, 90, 100))])
            their_photo = services.book_photos(theirs)[0]
            self.assertEqual(self.client.get(reverse('familyapp:book_photo', args=[their_photo.pk])).status_code, 404)

            # 別事業所の送信済み連絡帳の写真は見せない
            f2 = Facility.objects.create(name='よその事業所', use_family_page=True, home_icons=True, use_line=False)
            staff2 = StaffAccount.objects.create_user('fa_other_admin', password='pw12345678', facility=f2, role=StaffAccount.ROLE_ADMIN)
            other_kid = Beneficiary.objects.create(
                facility=f2, last_name='別', first_name='子', last_name_kana='べつ', first_name_kana='こ',
                date_of_birth=datetime.date(2016, 4, 1))
            other_fac_book, _ = services.save_book(
                f2, other_kid, self.today, '別事業所', staff2, send=True,
                new_photos=[make_jpg('o.jpg', (90, 80, 70))])
            other_fac_photo = services.book_photos(other_fac_book)[0]
            self.assertEqual(self.client.get(reverse('familyapp:book_photo', args=[other_fac_photo.pk])).status_code, 404)

            # 本文なし・写真 3 枚（.is-3）の表示
            day_3 = self.today - datetime.timedelta(days=2)
            book_3, _ = services.save_book(
                self.f, self.taro, day_3, '', self.staff, send=True,
                new_photos=[make_jpg(f'p{i}.jpg', (i * 50, 100, 150)) for i in range(3)])
            r3 = self.client.get(f'{reverse("familyapp:book_from")}?date={day_3.isoformat()}')
            html3 = r3.content.decode()
            self.assertNotIn('<div class="fm-text">', html3)
            self.assertIn('bk-photos is-3', html3)
            self.assertIn('<dialog class="bk-lightbox" id="bk-lightbox"', html3)
            for p in services.book_photos(book_3):
                self.assertIn(reverse('familyapp:book_photo', args=[p.pk]), html3)

            # きょうだい・本文なし写真 1 枚（.is-1）は閲覧でき、紐付け解除後は 404
            hana_book, _ = services.save_book(
                self.f, self.hana, self.today, '', self.staff, send=True,
                new_photos=[make_jpg('h.jpg', (150, 60, 120))])
            hana_photo = services.book_photos(hana_book)[0]
            hana_url = reverse('familyapp:book_photo', args=[hana_photo.pk])
            self.pick(self.hana)
            rh = self.client.get(reverse('familyapp:book_from'))
            htmlh = rh.content.decode()
            self.assertNotIn('<div class="fm-text">', htmlh)
            self.assertIn('bk-photos is-1', htmlh)
            self.assertIn(hana_url, htmlh)
            self.pick(self.taro)
            hr = self.client.get(hana_url)
            try:
                self.assertEqual(hr.status_code, 200)
            finally:
                hr.close()
            accounts.unlink_guardian(self.mother_hana)
            self.assertEqual(self.client.get(hana_url).status_code, 404)

            # 実ファイルが無い場合は 404（500 にしない）
            os.remove(p2.image.path)
            self.assertEqual(self.client.get(u2).status_code, 404)

            # アカウント停止後はログイン画面へ
            accounts.set_active(self.account, False)
            stopped = self.client.get(u1)
            self.assertEqual(stopped.status_code, 302)
            self.assertTrue(stopped['Location'].startswith(reverse('familyapp:login')))
            self.assertEqual(stopped['Cache-Control'], 'no-store')

            # 未ログイン時はログイン画面へ
            accounts.set_active(self.account, True)
            self.client.post(reverse('familyapp:logout'))
            unauth = self.client.get(u1)
            self.assertEqual(unauth.status_code, 302)
            self.assertTrue(unauth['Location'].startswith(reverse('familyapp:login')))
            self.assertEqual(unauth['Cache-Control'], 'no-store')

    # ---- 連絡帳（保護者より）
    def test_book_to(self):
        url = reverse('familyapp:book_to')
        r = self.client.get(url)
        self.assertContains(r, 'id="fm-note"')
        self.assertNotContains(r, 'id="fm-note" hidden')
        self.assertNotContains(r, '追加で連絡する')

        r = self.client.post(url, {'date': self.today.isoformat(), 'body': ' 朝ごはんをよく食べました。 '})
        self.assertRedirects(r, f'{url}?date={self.today.isoformat()}')
        note = ParentNote.objects.get()
        self.assertEqual((note.beneficiary, note.body, note.account), (self.taro, '朝ごはんをよく食べました。', self.account))
        sent_at = timezone.localtime(note.created_at).strftime('%-m/%-d %H:%M')
        r = self.client.get(url)
        self.assertContains(r, '朝ごはんをよく食べました。')
        self.assertNotContains(r, '送りました。')
        self.assertContains(r, 'fm-state ok')
        self.assertContains(r, 'bi-check-circle-fill')
        self.assertContains(r, '送信済み')
        self.assertContains(r, f'<div class="fm-meta mt-2">{sent_at}</div>')
        self.assertNotContains(r, '見本 母')
        self.assertContains(r, 'id="fm-add-btn"')
        self.assertContains(r, '追加で連絡する')
        self.assertContains(r, 'id="fm-note" hidden')

        r = self.client.get(f'{url}?date={self.today.isoformat()}&add=1')
        self.assertContains(r, 'id="fm-note"')
        self.assertNotContains(r, 'id="fm-note" hidden')
        self.assertNotContains(r, 'id="fm-add-btn"')

        err = self.client.post(url, {'date': self.today.isoformat(), 'body': '  '})
        self.assertEqual(err.status_code, 400)
        self.assertContains(err, 'id="fm-note"', status_code=400)
        self.assertNotContains(err, 'id="fm-note" hidden', status_code=400)
        old = self.today - datetime.timedelta(days=services.NOTE_BACK_DAYS + 1)
        self.assertEqual(self.client.post(url, {'date': old.isoformat(), 'body': '古い日'}).status_code, 400)
        self.assertEqual(ParentNote.objects.count(), 1)

    # ---- 欠席連絡・その他の連絡
    def test_absence_goes_to_staff_inbox_and_becomes_absent_after_staff_confirms(self):
        day = self.today + datetime.timedelta(days=2)
        visit = ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=day)
        url = reverse('familyapp:absence')
        self.assertEqual(self.client.post(url, {'dates': [day.isoformat()], 'body': '熱'}).status_code, 400)   # 理由が無い
        self.assertEqual(self.client.post(url, {'reason': 'sick'}).status_code, 400)                           # 日にちが無い
        r = self.client.post(url, {'use_today': '1', 'dates': [day.isoformat(), '2000-01-01'], 'reason': 'sick', 'body': '熱があります'})
        self.assertRedirects(r, url + '?done=1', fetch_redirect_response=False)
        rows = FamilyMessage.objects.order_by('target_date')
        self.assertEqual([m.target_date for m in rows], [self.today, day])
        self.assertTrue(all(m.beneficiary == self.taro and m.account == self.account and m.kind == FamilyMessage.KIND_ABSENCE for m in rows))
        visit.refresh_from_db()
        self.assertNotEqual(visit.status, ScheduledVisit.STATUS_ABSENT)      # 職員が確認するまでは変わらない
        r = self.client.get(url + '?done=1')
        self.assertContains(r, '下記の連絡を送りました。')
        self.assertContains(r, '熱があります', count=2)
        self.assertContains(r, '病欠', count=2)
        self.assertNotContains(r, 'に送信')
        self.assertNotContains(r, '見本 母')
        for m in rows:
            self.assertContains(r, f'<div class="small text-muted">{timezone.localtime(m.created_at).strftime("%-m/%-d %H:%M")}</div>')
        self.assertEqual(list(r.context['made']), list(rows))
        self.assertContains(r, f'href="{url}">追加で連絡する')
        self.assertNotContains(r, 'id="fm-form"')
        self.assertNotContains(r, 'これまでに送った連絡')
        self.assertContains(r, '未確認')
        # 同じ日をもう一度送っても増えない
        r = self.client.post(url, {'dates': [day.isoformat()], 'reason': 'personal'}, follow=True)
        self.assertContains(r, 'すでに欠席の連絡をいただいています')
        self.assertNotContains(r, '送りました')
        self.assertNotContains(r, '熱があります')
        self.assertEqual(FamilyMessage.objects.count(), 2)
        services.confirm_message(rows[1], self.staff)
        visit.refresh_from_db()
        self.assertEqual(visit.status, ScheduledVisit.STATUS_ABSENT)
        r = self.client.get(url)
        self.assertContains(r, '確認済み')
        self.assertContains(r, '未確認')
        self.assertContains(r, 'これまでに送った連絡</div>')
        self.assertNotContains(r, 'に送信')
        self.assertNotContains(r, '見本 母')
        for m in rows:
            self.assertContains(r, f'<div class="small text-muted">{timezone.localtime(m.created_at).strftime("%-m/%-d %H:%M")}</div>')

    def test_absence_receipt_separates_skipped_days(self):
        url = reverse('familyapp:absence')
        self.client.post(url, {'use_today': '1', 'reason': 'sick', 'body': '先の連絡'}, follow=True)
        tomorrow = self.today + datetime.timedelta(days=1)
        r = self.client.post(url, {'use_today': '1', 'dates': [tomorrow.isoformat()], 'reason': 'personal'}, follow=True)
        self.assertEqual([m.target_date for m in r.context['made']], [tomorrow])
        self.assertEqual(r.context['skipped'], [self.today])
        self.assertContains(r, '都合欠')
        self.assertNotContains(r, '先の連絡')

    def test_message_receipt_only_shows_this_submission_for_current_child_and_kind(self):
        url = reverse('familyapp:message')
        self.client.post(url, {'use_today': '1', 'body': '同じ日の前の連絡'}, follow=True)
        response = self.client.post(url, {'use_today': '1', 'body': '16:45自宅送り'})
        self.assertNotContains(self.client.get(reverse('familyapp:absence') + '?done=1'), '16:45自宅送り')
        self.pick(self.hana)
        self.assertNotContains(self.client.get(response.url), '16:45自宅送り')
        self.pick(self.taro)
        r = self.client.get(response.url)
        self.assertContains(r, '下記の連絡を送りました。')
        self.assertContains(r, '16:45自宅送り', count=1)
        self.assertNotContains(r, 'に送信')
        self.assertNotContains(r, '見本 母')
        latest = FamilyMessage.objects.get(body='16:45自宅送り')
        self.assertContains(r, f'<div class="small text-muted">{timezone.localtime(latest.created_at).strftime("%-m/%-d %H:%M")}</div>')
        self.assertContains(r, f'href="{url}">追加で連絡する')
        for text in ('同じ日の前の連絡', '職員が確認すると', 'id="fm-form"', 'これまでに送った連絡', '<details'):
            self.assertNotContains(r, text)
        r = self.client.get(url)
        self.assertContains(r, 'id="fm-step1"')
        self.assertContains(r, '同じ日の前の連絡')
        self.assertContains(r, 'これまでに送った連絡</div>')
        self.assertNotContains(r, 'に送信')
        self.assertNotContains(r, '見本 母')
        self.assertNotContains(r, '追加で連絡する')

    def test_other_message_and_only_this_childs_history(self):
        url = reverse('familyapp:message')
        self.assertEqual(self.client.post(url, {'use_today': '1', 'body': ''}).status_code, 400)
        self.assertRedirects(self.client.post(url, {'use_today': '1', 'body': '17:30 に迎えに行きます'}), url + '?done=1')
        m = FamilyMessage.objects.get()
        self.assertEqual((m.kind, m.beneficiary, m.target_date), (FamilyMessage.KIND_OTHER, self.taro, self.today))
        services.create_messages(self.f, self.jiro, self.other_parent, FamilyMessage.KIND_OTHER, [self.today], body='よその家の連絡')
        r = self.client.get(url)
        self.assertContains(r, '17:30 に迎えに行きます')
        self.assertNotContains(r, 'よその家の連絡')
        self.assertContains(r, '例：17:00自宅送り')
        self.assertNotContains(r, '日にちを押すと選べます')
        self.assertNotContains(r, 'id="fm-picked"')
        self.assertContains(r, 'id="fm-picked2"')

    def test_contact_history_grouped_by_month_and_book_calendar_marks(self):
        prev_day = self.today.replace(day=1) - datetime.timedelta(days=1)
        FamilyMessage.objects.create(
            facility=self.f, beneficiary=self.taro, kind=FamilyMessage.KIND_OTHER,
            target_date=self.today, sent_on=self.today, body='今月の連絡', sender_name='見本 母')
        FamilyMessage.objects.create(
            facility=self.f, beneficiary=self.taro, kind=FamilyMessage.KIND_OTHER,
            target_date=prev_day, sent_on=prev_day, body='先月の連絡', sender_name='見本 母')
        r = self.client.get(reverse('familyapp:message'))
        html = r.content.decode()
        now_label = f'{self.today.year}年{self.today.month}月の連絡'
        prev_label = f'{prev_day.year}年{prev_day.month}月の連絡'
        self.assertContains(r, '<details class="fm-month">')
        self.assertContains(r, f'<span>{now_label}</span>')
        self.assertContains(r, f'<span>{prev_label}</span>')
        self.assertLess(html.index(now_label), html.index(prev_label))

        # 連絡帳（保護者より）のカレンダー：来所日（欠席を除く）に印が付き、よその子は付かない
        visit_day = self.today - datetime.timedelta(days=2)
        absent_day = self.today - datetime.timedelta(days=3)
        other_day = self.today - datetime.timedelta(days=4)
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=visit_day)
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=absent_day, status=ScheduledVisit.STATUS_ABSENT)
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.jiro, date=other_day)
        r = self.client.get(reverse('familyapp:book_to'))
        self.assertContains(r, 'id="bk-cal-toggle"')
        self.assertContains(r, visit_day.isoformat())
        self.assertNotContains(r, absent_day.isoformat())
        self.assertNotContains(r, other_day.isoformat())

    # ---- 予定と利用日申請
    def test_calendar_and_request(self):
        start = views.request_window()[0]          # 申請できる最初の日（来月の 1 日）
        day = start + datetime.timedelta(days=3)
        closed = start + datetime.timedelta(days=4)
        yotei.save_event(self.f, day, 'クッキング', False, '持ち物：エプロン', self.staff)
        yotei.save_event(self.f, closed, '', True, '', self.staff)
        url = reverse('familyapp:calendar')
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get(f'{url}?ym={day.year}-{day.month:02d}'), 'クッキング')
        self.assertEqual(self.client.get(f'{url}?ym={day.year}-{day.month:02d}&apply=1').status_code, 200)
        r = self.client.get(reverse('familyapp:calendar_day', args=[day.isoformat()]))
        self.assertContains(r, '持ち物：エプロン')
        self.assertEqual(self.client.get(reverse('familyapp:calendar_day', args=['nani'])).status_code, 404)
        ym = f'{day.year}-{day.month:02d}'
        r = self.client.post(url, {'ym': ym, 'dates': []})
        self.assertRedirects(r, f'{url}?ym={ym}&apply=1&err=1')
        r = self.client.post(url, {'ym': ym, 'dates': [day.isoformat(), closed.isoformat(), self.today.isoformat()]})
        self.assertRedirects(r, f'{url}?ym={ym}&done=1', fetch_redirect_response=False)
        # 承認なしで来所予定になる。休業日・きょう（締め切りずみ）は入らない
        self.assertEqual(list(ScheduledVisit.objects.filter(beneficiary=self.taro).values_list('date', flat=True)), [day])
        req = UseRequest.objects.get()
        self.assertEqual((req.beneficiary, req.account), (self.taro, self.account))
        r_done = self.client.get(f'{url}?ym={ym}&done=1')
        self.assertContains(r_done, '利用日を申請しました：')
        self.assertNotContains(r_done, '見本 太郎 さんの')

    # ---- 利用日申請：利用曜日の選び漏れ（2026-11-25 成の要望）
    def test_regular_weekday_days_must_be_decided(self):
        url = reverse('familyapp:calendar')
        first = views.request_window()[0]
        ym = f'{first.year}-{first.month:02d}'
        last = (first + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
        tuesdays = [first + datetime.timedelta(days=n) for n in range((last - first).days + 1)
                    if (first + datetime.timedelta(days=n)).weekday() == 1]
        # 曜日を決めていない子には聞かない（これまでどおり）
        r = self.client.post(url, {'ym': ym, 'dates': [tuesdays[0].isoformat()]})
        self.assertIn('done=1', r['Location'])
        ScheduledVisit.objects.all().delete()
        UseRequest.objects.all().delete()
        # 火曜の子：選んでいない火曜を、日ごとに「都合欠／利用」で決めるまで送れない
        self.taro.weekday_tue = True
        self.taro.save()
        r = self.client.post(url, {'ym': ym, 'dates': [tuesdays[0].isoformat()]})
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        rest = tuesdays[1:]
        names = '、'.join(f'{d.day}日(火)' for d in rest)
        self.assertIn(f'{names}が選択されていません。チェックを入れて送信ボタンを押してください。', html)
        for d in rest:
            self.assertIn(f'name="choice_{d.isoformat()}" value="off"', html)
        self.assertFalse(ScheduledVisit.objects.exists())                                 # まだ何も入れない
        data = {'ym': ym, 'step': 'confirm', 'dates': [tuesdays[0].isoformat()], f'choice_{rest[0].isoformat()}': 'off'}
        r = self.client.post(url, data)                                                     # 1 日でも選んでいなければ送れない
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, 'まだ選んでいない日があります', status_code=400)
        for d in rest[1:]:
            data[f'choice_{d.isoformat()}'] = 'use'
        r = self.client.post(url, data)
        self.assertIn('done=1', r['Location'])
        self.assertEqual(sorted(ScheduledVisit.objects.filter(beneficiary=self.taro).exclude(status=ScheduledVisit.STATUS_ABSENT)
                                .values_list('date', flat=True)), [tuesdays[0]] + rest[1:])
        # 都合欠の日は、来所予定に「欠席」で入る（職員の確認なし。2026-12-17 成の要望）
        self.assertEqual(ScheduledVisit.objects.get(beneficiary=self.taro, date=rest[0]).status, ScheduledVisit.STATUS_ABSENT)
        off = FamilyMessage.objects.get(beneficiary=self.taro)
        self.assertEqual((off.target_date, off.reason), (rest[0], FamilyMessage.REASON_PERSONAL))
        page = self.client.get(f'{url}?ym={ym}&done=1').content.decode()
        self.assertIn(f'都合欠で連絡しました：{rest[0].day}日(火)', page)
        self.assertNotIn('class="cal-mark is-pers"', page)
        self.assertIn('<span class="cal-mark is-absent">欠席</span>', page)
        r = self.client.get(reverse('familyapp:calendar_day', args=[rest[0].isoformat()]))
        self.assertNotContains(r, 'で連絡ずみです')
        self.assertNotContains(r, 'id="day-apply"')
        # もう決めたので、次からは聞かない
        self.assertEqual(yotei.missing_regular_days(self.f, self.taro, first, last), [])

    # ---- 利用日申請：締め切り・1 日ずつの申請・未申請の印（2026-11-24 成の要望）
    def test_request_window_starts_next_month(self):
        first, last = views.request_window()
        self.assertEqual(first.day, 1)
        self.assertEqual((first.year * 12 + first.month) - (self.today.year * 12 + self.today.month), 1)
        self.assertEqual(last, yotei.parent_window()[1])
        # 今月の日は、まとめての申請でも入らない
        url = reverse('familyapp:calendar')
        late = self.today + datetime.timedelta(days=1)
        if late < first:
            r = self.client.post(url, {'ym': f'{late.year}-{late.month:02d}', 'dates': [late.isoformat()]})
            self.assertIn('err=1', r['Location'])
            self.assertFalse(ScheduledVisit.objects.filter(beneficiary=self.taro).exists())

    def test_status_marks_only_on_month_calendar(self):
        day = views.request_window()[0]
        yotei.save_event(self.f, day, '運動', False, '', self.staff)
        visit = ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=day)
        url = reverse('familyapp:calendar')
        detail = reverse('familyapp:calendar_day', args=[day.isoformat()])
        for status, mark in [(visit.status, '利用'), (ScheduledVisit.STATUS_ABSENT, '欠席')]:
            visit.status = status
            visit.save()
            for tab in ('activity', 'request'):
                with self.subTest(mark=mark, tab=tab):
                    calendar = self.client.get(f'{url}?ym={day:%Y-%m}&tab={tab}')
                    self.assertContains(calendar, f'>{mark}</span>', count=2)
                    r = self.client.get(f'{detail}?tab={tab}')
                    self.assertContains(r, '運動')
                    self.assertContains(r, 'カレンダーへもどる')
                    self.assertNotContains(r, 'さんは、この日')
                    self.assertNotContains(r, 'id="day-apply"')

    def test_calendar_combines_absence_marks(self):
        first = views.request_window()[0]
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=first,
                                      status=ScheduledVisit.STATUS_ABSENT)
        yotei.apply_personal_off(self.f, self.taro, self.mother_taro, [first.replace(day=2)])
        services.create_messages(self.f, self.taro, self.mother_taro, FamilyMessage.KIND_ABSENCE,
                                 [first.replace(day=3)], reason='sick')
        yotei.save_event(self.f, first.replace(day=4), '', True, '', self.staff)
        url = reverse('familyapp:calendar')
        for query in ('tab=activity', 'tab=request', 'apply=1'):
            with self.subTest(query=query):
                r = self.client.get(f'{url}?ym={first:%Y-%m}&{query}')
                self.assertNotContains(r, '都合欠')
                self.assertContains(r, 'class="cal-ev is-closed">休業日')
                self.assertContains(r, '<span class="cal-mark is-absent">欠席</span>',
                                    count=3 if query == 'apply=1' else 4)
                if query != 'apply=1':
                    self.assertContains(r, '利用予定日')
                    self.assertContains(r, '欠席予定日')
                    self.assertContains(r, '日付を押すと活動内容が全て表示されます。')

    def test_apply_one_day_from_day_page(self):
        day = views.request_window()[0] + datetime.timedelta(days=5)
        url = reverse('familyapp:calendar_day', args=[day.isoformat()])
        r = self.client.get(url)
        self.assertContains(r, '利用する')
        self.assertNotContains(r, '見本 太郎 さんの')
        self.assertContains(r, f'data-confirm="{day.month}月{day.day}日（')
        self.assertNotContains(r, '利用の予定はありません')
        r = self.client.post(url)
        self.assertRedirects(r, url + '?done=1', fetch_redirect_response=False)
        self.assertEqual(list(ScheduledVisit.objects.filter(beneficiary=self.taro).values_list('date', flat=True)), [day])
        self.assertEqual(UseRequest.objects.get().account, self.account)
        r = self.client.get(url + '?done=1')
        self.assertContains(r, f'{day.month}月{day.day}日の利用を申請しました。')
        self.assertNotContains(r, '見本 太郎 さんの')
        self.assertNotContains(r, '利用の予定')
        self.assertNotContains(r, '>利用する<')
        # もう一度押しても、増えない
        self.client.post(url)
        self.assertEqual(ScheduledVisit.objects.filter(beneficiary=self.taro).count(), 1)
        # 休業日は押せない
        closed = day + datetime.timedelta(days=1)
        yotei.save_event(self.f, closed, '', True, '', self.staff)
        self.assertNotContains(self.client.get(reverse('familyapp:calendar_day', args=[closed.isoformat()])), '>利用する<')

    def test_day_page_after_deadline(self):
        first = views.request_window()[0]
        late = self.today + datetime.timedelta(days=1)
        if late >= first:
            self.skipTest('月末の日は、あしたがもう来月')
        url = reverse('familyapp:calendar_day', args=[late.isoformat()])
        r = self.client.get(url)
        self.assertNotContains(r, '>利用する<')
        self.assertContains(r, '締め切りました')
        self.client.post(url)
        self.assertFalse(ScheduledVisit.objects.exists())
        self.assertEqual(self.client.session.get(views.CalendarDayView.FLASH), 'skipped')
        # 過ぎた日は、何も出さない
        past = self.today - datetime.timedelta(days=1)
        r = self.client.get(reverse('familyapp:calendar_day', args=[past.isoformat()]))
        self.assertNotContains(r, '締め切りました')
        self.assertNotContains(r, '利用の予定はありません')

    def test_home_icon_order_and_due_flag(self):
        # 「利用日申請をしてください」は毎月 25 日から（2026-11-25 成の要望）
        with mock.patch('django.utils.timezone.localdate', return_value=self.today.replace(day=24)):
            self.assertIsNone(views.request_due(self.f, self.taro))
            self.assertNotContains(self.client.get(reverse('familyapp:home')), '未申請')
        with mock.patch('django.utils.timezone.localdate', return_value=self.today.replace(day=25)):
            self._due_flag_from_25th()

    def _due_flag_from_25th(self):
        r = self.client.get(reverse('familyapp:home'))
        html = r.content.decode()
        order = ['保護者より', '見本の事業所より', 'お知らせ', '欠席連絡', 'その他の連絡', '活動予定\n利用日申請', '実績記録票', '個別支援計画']
        nav = html[html.index('fm-icons'):]
        pos = [nav.index(f'<span class="fm-label">{t}' if 'より' not in t else t) for t in order]
        self.assertEqual(pos, sorted(pos))
        due = views.request_due(self.f, self.taro)
        self.assertEqual(due, views.request_window()[0])   # 来月の 1 日
        self.assertContains(r, '未申請')
        self.assertContains(r, f'{due.month}月分の利用日申請をしてください。')
        self.assertContains(self.client.get(reverse('familyapp:calendar')), f'{due.month}月分の利用日申請をしてください。')
        # 来月の予定が 1 日でも入れば（職員の代理申請でも）消える
        yotei.apply_days(self.f, self.taro, [due + datetime.timedelta(days=2)], via='staff', staff=self.staff)
        r = self.client.get(reverse('familyapp:home'))
        self.assertNotContains(r, '未申請')
        self.assertNotContains(r, '利用日申請をしてください')
        # きょうだいは、その子のぶんで見る
        self.pick(self.hana)
        self.assertContains(self.client.get(reverse('familyapp:home')), '未申請')

    def test_calendar_has_no_month_agenda(self):
        day = views.request_window()[0] + datetime.timedelta(days=3)
        yotei.save_event(self.f, day, 'クッキング', False, '持ち物：エプロン', self.staff)
        r = self.client.get(f"{reverse('familyapp:calendar')}?ym={day.year}-{day.month:02d}")
        self.assertContains(r, 'クッキング')                  # カレンダーの中には出る
        self.assertNotContains(r, f'{day.month}月の予定')     # 下の一覧は出さない
        self.assertNotContains(r, '<ul class="cal-agenda"')

    def test_activity_and_request_tabs_across_year_end(self):
        url = reverse('familyapp:calendar')
        with mock.patch('django.utils.timezone.localdate', return_value=datetime.date(2026, 12, 14)):
            r = self.client.get(url)
            self.assertContains(r, 'aria-current="page">活動予定')
            self.assertEqual(r.context['ym'], '2026-12')
            self.assertNotContains(r, '利用日を一括申請する')
            self.assertContains(r, '/calendar/day/2026-12-01/?tab=activity')
            r = self.client.get(url + '?tab=request')
            self.assertContains(r, 'aria-current="page">利用日申請')
            self.assertEqual(r.context['ym'], '2027-01')
            self.assertContains(r, '?ym=2027-01&apply=1')
            self.assertContains(r, '?ym=2027-02&amp;tab=request')
            self.assertContains(r, '/calendar/day/2027-01-01/?tab=request')
            day_url = reverse('familyapp:calendar_day', args=['2027-01-01'])
            self.assertNotContains(self.client.get(day_url + '?tab=activity'), 'id="day-apply"')
            self.assertContains(self.client.get(day_url + '?tab=request'), 'id="day-apply"')

    def test_bulk_selection_uses_only_this_childs_available_weekdays(self):
        self.taro.weekday_mon = self.taro.weekday_wed = self.taro.weekday_fri = True
        self.taro.save()
        first = views.request_window()[0]
        last = yotei.month_span(first.year, first.month)[1]
        days = [first + datetime.timedelta(days=i) for i in range(last.day)]
        regular = [d for d in days if d.weekday() in (0, 2, 4)]
        yotei.save_event(self.f, regular[0], '', True, '', self.staff)
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=regular[1])
        yotei.apply_personal_off(self.f, self.taro, self.mother_taro, [regular[2]])
        url = reverse('familyapp:calendar') + '?apply=1'
        r = self.client.get(url)
        self.assertContains(r, '利用したい日を選択してください。')
        self.assertContains(r, '月、水、金を一括で選択する')
        self.assertEqual(r.context['regular_dates'], [d.isoformat() for d in regular[3:]])
        self.assertFalse(UseRequest.objects.exists())
        self.pick(self.hana)
        r = self.client.get(url)
        self.assertNotContains(r, 'id="cal-regular"')
        self.assertContains(r, 'name="dates"')

    def test_calendar_shows_only_events_for_this_childs_groups(self):
        # 予定ごとの見せる相手（2026-11-22〜）：全員向けと、その子が入っているグループ向けだけ。グループの名前は出さない
        from family.models import NoticeGroup
        mine = NoticeGroup.objects.create(facility=self.f, name='すいえいぐみ')
        mine.members.set([self.taro])
        theirs = NoticeGroup.objects.create(facility=self.f, name='よそぐみ')
        theirs.members.set([self.jiro, self.hana])
        day = self.today + datetime.timedelta(days=3)
        yotei.save_day(self.f, day, False, [
            {'title': 'おやつづくり', 'detail': '持ち物：エプロン', 'group_ids': []},
            {'title': 'プール', 'detail': '持ち物：水着', 'group_ids': [mine.pk]},
            {'title': 'えんそく', 'detail': '持ち物：おべんとう', 'group_ids': [theirs.pk]},
        ], self.staff)
        ym = f'{day.year}-{day.month:02d}'
        cal = self.client.get(f"{reverse('familyapp:calendar')}?ym={ym}")
        one = self.client.get(reverse('familyapp:calendar_day', args=[day.isoformat()]))
        for r in (cal, one):
            self.assertContains(r, 'おやつづくり')
            self.assertContains(r, 'プール')
            self.assertNotContains(r, 'えんそく')
            self.assertNotContains(r, 'すいえいぐみ')
            self.assertNotContains(r, 'よそぐみ')
        self.assertContains(one, '持ち物：水着')
        self.assertNotContains(one, '持ち物：おべんとう')
        # きょうだいに切り替えると、その子のグループの予定になる
        self.pick(self.hana)
        one = self.client.get(reverse('familyapp:calendar_day', args=[day.isoformat()]))
        self.assertContains(one, 'えんそく')
        self.assertNotContains(one, 'プール')
        self.assertNotContains(one, '持ち物：水着')

    # ---- お知らせ
    def test_notices_newest_first_and_marked_read(self):
        def send(title, children=None):
            n = Notice.objects.create(facility=self.f, title=title, body=title + 'の本文',
                                      target_kind=Notice.TARGET_CHILDREN if children else Notice.TARGET_ALL, created_by=self.staff)
            if children:
                n.children.set(children)
            notices.send(n, self.staff)
            return n
        send('ふるいお知らせ')
        newer = send('あたらしいお知らせ')
        send('よその子だけのお知らせ', [self.jiro])
        Notice.objects.create(facility=self.f, title='下書きのお知らせ', body='x', created_by=self.staff)
        self.assertContains(self.client.get(reverse('familyapp:home')), 'まだ読んでいないもの 2 件')
        r = self.client.get(reverse('familyapp:notice'))
        body = r.content.decode()
        self.assertContains(r, '<details class="nt-card')
        self.assertContains(r, '<summary class="nt-sum">')
        local_sent = timezone.localtime(newer.sent_at)
        week_jp = ('月', '火', '水', '木', '金', '土', '日')[local_sent.weekday()]
        sent_label = f'{local_sent.year}年{local_sent.month}月{local_sent.day}日（{week_jp}）{local_sent:%H:%M}'
        self.assertContains(r, f'<div class="fm-meta mt-1">{sent_label}</div>')
        self.assertNotContains(r, '見本の事業所より')
        self.assertLess(body.index('あたらしいお知らせ'), body.index('ふるいお知らせ'))
        self.assertNotContains(r, 'よその子だけのお知らせ')
        self.assertNotContains(r, '下書きのお知らせ')
        r = self.client.post(reverse('familyapp:notice'), headers={'X-Requested-With': 'fetch'})
        self.assertEqual(r.json(), {'ok': True, 'read': 2})
        self.assertEqual(notices.unread_count(self.f, self.taro), 0)
        self.assertEqual(NoticeRecipient.objects.filter(beneficiary=self.jiro, read_at__isnull=True).count(), 3)

    # ---- 個別支援計画・実績記録票・そのほか
    def test_plan_record_manifest_and_404(self):
        self.assertContains(self.client.get(reverse('familyapp:plan')), '確認できる個別支援計画は、まだありません')
        self.assertContains(self.client.get(reverse('familyapp:record')), 'この月はまだ表示できる実績がありません')
        r = self.client.get(reverse('familyapp:manifest'))
        self.assertEqual(r.json()['start_url'], '/')
        self.assertIn('見本の事業所', r.json()['name'])
        self.assertEqual(self.client.get('/nai/').status_code, 404)

    def test_record_rows_sign_once(self):
        from family.models import AbsenceRecord
        from schedules import jisseki_rules
        from schedules.models import CalcHours

        day_use = (self.today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
        day_abs = day_use + datetime.timedelta(days=1)
        day_off = day_use + datetime.timedelta(days=2)
        ym = f'{day_use.year}-{day_use.month:02d}'

        # 算定時間数
        CalcHours.objects.create(beneficiary=self.taro, valid_from=day_use,
                                 mon=3, tue=3, wed=3, thu=3, fri=3, sat=5, sun=5)
        # 来所日
        ScheduledVisit.objects.create(
            facility=self.f, beneficiary=self.taro, date=day_use,
            actual_start=datetime.time(14, 0), actual_end=datetime.time(18, 0), remark='代休')
        # 欠席日（欠席時対応加算＝該当・欠席理由つき）
        ScheduledVisit.objects.create(
            facility=self.f, beneficiary=self.taro, date=day_abs, status=ScheduledVisit.STATUS_ABSENT)
        AbsenceRecord.objects.create(
            facility=self.f, beneficiary=self.taro, date=day_abs,
            addon=AbsenceRecord.ADDON_YES, reasons=['fever'])
        # 利用日申請の「都合欠」は載せない
        yotei.apply_personal_off(self.f, self.taro, self.mother_taro, [day_off])
        # よその子の実績は見えない
        ScheduledVisit.objects.create(
            facility=self.f, beneficiary=self.jiro, date=day_use,
            actual_start=datetime.time(10, 0), actual_end=datetime.time(12, 0), remark='よその備考')

        url = reverse('familyapp:record')
        r = self.client.get(f'{url}?ym={ym}')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Cache-Control'], 'no-store')
        self.assertContains(r, '14:00 〜 18:00')
        self.assertContains(r, '送迎：往・復')
        self.assertContains(r, '代休')
        self.assertContains(r, '欠席')
        self.assertNotContains(r, 'よその備考')
        self.assertNotContains(r, f'{day_off.day}日<small>')
        self.assertContains(r, 'value="見本"')

        data = {'ym': ym, 'action': 'sign', 'name': '見本', 'record_version': r.context['record_version']}
        self.assertContains(self.client.post(url, {**data, 'name': '   '}),
                            '確認者のお名前を入力してください', status_code=400)
        r = self.client.post(url, data)
        self.assertRedirects(r, f'{url}?ym={ym}&done=signed')
        sign = jisseki_rules.sign_of(self.taro, day_use.year, day_use.month)
        checks = jisseki_rules.day_checks(self.taro, day_use, day_off)
        self.assertEqual(set(checks), {day_use, day_abs})
        self.assertTrue(all(c.account == self.account and c.name == '見本' for c in checks.values()))
        self.assertIsNotNone(sign)
        self.assertEqual(sign.name, '見本')
        self.assertEqual(sign.account, self.account)
        self.assertIsNone(jisseki_rules.sign_of(self.hana, day_use.year, day_use.month))

        r = self.client.get(f'{url}?ym={ym}&done=signed')
        self.assertContains(r, '最終確認者：見本')
        self.assertContains(r, '☑確認済み', count=2)
        self.assertContains(r, f'disabled>{day_use.month}月分の内容は確認済みです')
        self.assertNotContains(r, '確認し直す')
        self.assertNotContains(r, '確認を取り消す')
        for action in ('sign', 'unsign'):
            self.assertEqual(self.client.post(url, {**data, 'action': action, 'name': '別名'}).status_code, 400)
        self.assertEqual(jisseki_rules.sign_of(self.taro, day_use.year, day_use.month).name, '見本')

    def test_record_late_entries_and_updates(self):
        from records.models import DailyRecord
        from schedules import jisseki_print, jisseki_rules

        first = (self.today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
        ym = first.strftime('%Y-%m')
        url = reverse('familyapp:record')
        page = f'{url}?ym={ym}'
        child = dict(facility=self.f, beneficiary=self.taro)
        late = ScheduledVisit.objects.create(**child, date=first, actual_start=datetime.time(9))
        day = first.replace(day=10)
        ScheduledVisit.objects.create(**child, date=day)
        ScheduledVisit.objects.create(**child, date=first.replace(day=3), status=ScheduledVisit.STATUS_ABSENT)
        self.assertIsNone(views.record_due(self.f, self.taro))
        self.assertNotContains(self.client.get(page), '内容を確認しました')
        data = {'ym': ym, 'name': '見本'}
        self.assertEqual(self.client.post(url, data).status_code, 400)

        journal = DailyRecord.objects.create(**child, date=day, entry_time=datetime.time(13), exit_time=datetime.time(17))
        r = self.client.get(page)
        self.assertContains(r, '13:00 〜 17:00')
        self.assertNotContains(r, '未入力')
        self.assertNotContains(r, '欠席（確認中）')
        self.assertEqual(len(r.context['rows']), 1)
        data['record_version'] = r.context['record_version']
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertIsNone(views.record_due(self.f, self.taro))

        original = jisseki_rules.day_checks(self.taro, first, day)
        self.assertEqual(set(original), {day})
        journal.reaction_text = '内部メモ'
        journal.save()
        self.assertIsNone(views.record_due(self.f, self.taro))

        # 10日の確認後に1日分が完成したら、1日だけ未確認になる。
        late.actual_end = datetime.time(12)
        late.save()
        r = self.client.get(page)
        self.assertEqual([row['checked'] for row in r.context['rows']], [False, True])
        self.assertContains(r, 'rec-row is-checked', count=1)
        self.assertContains(r, '内容を確認しました')
        self.assertEqual(views.record_due(self.f, self.taro), first)
        data['record_version'] = r.context['record_version']
        self.assertEqual(self.client.post(url, {**data, 'name': '別名'}).status_code, 302)
        checks = jisseki_rules.day_checks(self.taro, first, day)
        self.assertEqual(checks[day].checked_at, original[day].checked_at)
        self.assertEqual(checks[day].name, '見本')
        self.assertEqual(checks[first].name, '別名')
        self.assertContains(self.client.get(page), '☑確認済み', count=2)

        journal.exit_time = datetime.time(18)
        journal.save()
        r = self.client.get(page)
        self.assertEqual([row['checked'] for row in r.context['rows']], [True, False])
        sheet = jisseki_print.sheet(self.f, self.taro, first.year, first.month)
        self.assertEqual([row['sign'] for row in sheet['pages'][0]['rows']], ['別名', ''])
        data['record_version'] = r.context['record_version']
        late.actual_end = datetime.time(11)
        late.save()
        self.assertContains(self.client.post(url, data), '最新の内容をご確認ください', status_code=409)
        self.assertNotContains(self.client.get(page), '☑確認済み')

    def test_record_month_signature_and_stale_form_do_not_confirm_new_days(self):
        from schedules import jisseki_rules

        day = (self.today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
        ym = day.strftime('%Y-%m')
        url = reverse('familyapp:record')
        jisseki_rules.sign_month(self.f, self.taro, day.year, day.month, '以前の確認者')
        visit = dict(facility=self.f, beneficiary=self.taro, actual_start=datetime.time(9), actual_end=datetime.time(12))
        ScheduledVisit.objects.create(**visit, date=day)
        r = self.client.get(f'{url}?ym={ym}')
        self.assertContains(r, '内容を確認しました')
        self.assertNotContains(r, '☑確認済み')
        data = {'ym': ym, 'name': '見本', 'record_version': r.context['record_version']}
        second = day.replace(day=2)
        ScheduledVisit.objects.create(**visit, date=second)
        r = self.client.post(url, data)
        self.assertEqual(r.status_code, 409)
        self.assertFalse(jisseki_rules.day_checks(self.taro, day, second))
        data['record_version'] = r.context['record_version']
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(set(jisseki_rules.day_checks(self.taro, day, second)), {day, second})

    def test_record_future_month_cannot_be_signed(self):
        from schedules import jisseki_rules

        nxt = views._first_of_next_month(self.today)
        ym = f'{nxt.year}-{nxt.month:02d}'
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=nxt)

        url = reverse('familyapp:record')
        r = self.client.get(f'{url}?ym={ym}')
        self.assertContains(r, 'この月はまだ表示できる実績がありません')
        r = self.client.post(url, {'ym': ym, 'action': 'sign', 'name': '見本'})
        self.assertEqual(r.status_code, 400)
        self.assertIsNone(jisseki_rules.sign_of(self.taro, nxt.year, nxt.month))

    def test_record_due_notice_for_last_month(self):
        prev_last = self.today.replace(day=1) - datetime.timedelta(days=1)
        prev_first = prev_last.replace(day=1)
        prev_ym = f'{prev_first.year}-{prev_first.month:02d}'

        # 先月の実績が無ければ出ない
        self.assertIsNone(views.record_due(self.f, self.taro))
        self.assertNotContains(self.client.get(reverse('familyapp:home')), '未確認')

        # 都合欠だけの日も出ない
        yotei.apply_personal_off(self.f, self.taro, self.mother_taro, [prev_first])
        self.assertIsNone(views.record_due(self.f, self.taro))

        # 先月の利用実績があると、ホームと実績記録票に先月分の確認案内が出る
        ScheduledVisit.objects.create(
            facility=self.f, beneficiary=self.taro, date=prev_first + datetime.timedelta(days=1),
            actual_start=datetime.time(13, 0), actual_end=datetime.time(18, 0))
        self.assertEqual(views.record_due(self.f, self.taro), prev_first)
        home = self.client.get(reverse('familyapp:home'))
        self.assertContains(home, '未確認')
        self.assertContains(home, f'先月分（{prev_first.month}月）の実績の確認を行ってください。')
        self.assertContains(home, f"{reverse('familyapp:record')}?ym={prev_ym}")
        rec_now = self.client.get(reverse('familyapp:record'))
        self.assertContains(rec_now, f'{prev_first.month}月分を開く')

        # きょうだいには出ない
        self.pick(self.hana)
        self.assertNotContains(self.client.get(reverse('familyapp:home')), '未確認')
        self.pick(self.taro)

        # 先月分を確認すると消える
        url = reverse('familyapp:record')
        version = self.client.get(f'{url}?ym={prev_ym}').context['record_version']
        r = self.client.post(url, {'ym': prev_ym, 'action': 'sign', 'name': '見本', 'record_version': version})
        self.assertRedirects(r, f"{reverse('familyapp:record')}?ym={prev_ym}&done=signed")
        self.assertIsNone(views.record_due(self.f, self.taro))
        home = self.client.get(reverse('familyapp:home'))
        self.assertNotContains(home, '未確認')
        self.assertNotContains(home, '先月分（')

    def test_dev_banner_only_on_dev_and_local_hosts(self):
        hosts = ['st-naru-family.example.test', 'naru-family.example.test', 'localhost']
        with self.settings(ALLOWED_HOSTS=hosts + ['testserver']):
            for url in (reverse('familyapp:home'), reverse('familyapp:absence')):
                self.assertContains(self.client.get(url, headers={'host': hosts[0]}), '開発環境（試し用）')
                self.assertContains(self.client.get(url, headers={'host': 'localhost:8001'}), '開発環境（試し用）')
                self.assertNotContains(self.client.get(url, headers={'host': hosts[1]}), '開発環境（試し用）')
            self.client.post(reverse('familyapp:logout'))
            self.assertContains(self.client.get(reverse('familyapp:login'), headers={'host': hosts[0]}), '開発環境（試し用）')
            self.assertNotContains(self.client.get(reverse('familyapp:login'), headers={'host': hosts[1]}), '開発環境（試し用）')

    def test_session_expired_fetch_gets_401_not_a_login_page(self):
        book, _ = services.save_book(self.f, self.taro, self.today, '本文', self.staff, send=True)
        self.client.post(reverse('familyapp:logout'))
        r = self.client.post(reverse('familyapp:book_from'), {'book': book.pk}, headers={'X-Requested-With': 'fetch'})
        self.assertEqual(r.status_code, 401)
        book.refresh_from_db()
        self.assertFalse(book.is_read)


class PickupChangeTests(FamilyAppTestCase):
    """カレンダーの日の画面の「お迎え時間・授業終了時間の変更」（2026-12 成の要望）。職員の「保護者からの連絡」のその日に届く"""

    def setUp(self):
        super().setUp()
        self.login()
        self.day = self.today + datetime.timedelta(days=5)
        self.url = reverse('familyapp:calendar_day', args=[self.day.isoformat()])

    def test_form_and_send(self):
        html = self.client.get(self.url).content.decode()
        for part in ('お迎え時間・授業終了時間の変更', 'placeholder="例：13:30下校"', '>送信</button>',
                     '短縮授業や、普段と下校時間が変わる場合等はこちらでお知らせください'):
            self.assertIn(part, html)
        self.assertLess(html.index('id="fm-pickup"'), html.index('カレンダーへもどる</a>'))
        r = self.client.post(self.url, {'action': 'pickup', 'body': ' 13:30下校 '}, follow=True)
        self.assertContains(r, '送信しました。')
        self.assertContains(r, '13:30下校')
        self.assertContains(r, '送信済み')
        m = FamilyMessage.objects.get()
        self.assertEqual((m.kind, m.target_date, m.beneficiary, m.account), (FamilyMessage.KIND_OTHER, self.day, self.taro, self.account))
        self.assertEqual(m.body, '【お迎え時間・授業終了時間の変更】\n13:30下校')
        self.assertFalse(m.is_confirmed)
        self.assertEqual(FamilyMessage.objects.filter(facility=self.f, target_date=self.day, confirmed_at__isnull=True).count(), 1)

    def test_empty_and_past(self):
        r = self.client.post(self.url, {'action': 'pickup', 'body': '   '}, follow=True)
        self.assertContains(r, '内容を書いてから送信してください')
        past = self.today - datetime.timedelta(days=1)
        url = reverse('familyapp:calendar_day', args=[past.isoformat()])
        self.assertNotContains(self.client.get(url), 'id="fm-pickup"')
        self.client.post(url, {'action': 'pickup', 'body': '13:30下校'})
        self.assertFalse(FamilyMessage.objects.exists())

    def test_apply_still_works(self):
        """「利用する」（action なし）は、これまでどおり"""
        day = views.request_window()[0]
        r = self.client.post(reverse('familyapp:calendar_day', args=[day.isoformat()]), follow=True)
        self.assertContains(r, 'の利用を申請しました')
