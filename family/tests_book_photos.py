"""連絡帳の写真（3 枚まで）と、LINE を使わない事業所では LINE の案内を出さないこと。写真はテストの中で作った色だけの画像"""
import datetime
import io
import shutil
import tempfile
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from schedules.models import ScheduledVisit

from . import services
from .models import ContactBook, ContactBookPhoto
from .tests import Base

MEDIA = tempfile.mkdtemp()


def picture(name='a.jpg', size=(2400, 1200), color=(200, 120, 60), fmt='JPEG', exif=False):
    buf = io.BytesIO()
    im = Image.new('RGB' if fmt == 'JPEG' else 'RGBA', size, color)
    kw = {}
    if exif:
        e = Image.Exif()
        e[0x010F] = 'TestCamera'          # 撮った機種（作り直したら消える）
        kw['exif'] = e
    im.save(buf, fmt, **kw)
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/jpeg' if fmt == 'JPEG' else 'image/png')


@override_settings(MEDIA_ROOT=MEDIA)
class BookPhotoTests(Base):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=self.today, status='scheduled')
        self.sc = self.client_class()
        self.sc.force_login(self.staff)
        self.url = reverse('family:staff_book_edit', args=[self.taro.pk])

    def post(self, action='send', body='公園へ行きました。', photos=(), delete=()):
        with mock.patch('line_integration.sending.push_text', return_value=(True, '')):
            return self.sc.post(self.url, {'date': self.today.isoformat(), 'body': body, 'action': action,
                                           'photos': list(photos), 'photo_delete': list(delete)})

    def book(self):
        return ContactBook.objects.get(beneficiary=self.taro, date=self.today)

    def test_page_has_photo_parts(self):
        with self.settings(ANTHROPIC_API_KEY='x'):          # AI の書き方（区分・観点を追加）は、AI を使える事業所だけ
            html = self.sc.get(f'{self.url}?date={self.today.isoformat()}').content.decode()
        for word in ('id="bk-sec"', 'value="自由時間"', 'value="活動時間"', 'id="bk-point-add-btn"', '追加しますか', 'id="bk-ph"', 'data-max="3"', 'name="photos"', '写真を入れる', 'id="bk-ed"', 'js/book-photos.js', 'multipart/form-data'):
            self.assertIn(word, html)

    def test_send_with_photos_reencodes_and_shrinks(self):
        res = self.post(photos=[picture(exif=True), picture('b.png', (300, 200), (0, 0, 255, 128), 'PNG')])
        self.assertEqual(res.status_code, 302)
        book = self.book()
        self.assertTrue(book.is_sent)
        a, b = services.book_photos(book)
        self.assertEqual((a.order, b.order, a.facility), (0, 1, self.f))
        self.assertTrue(a.image.name.startswith('contact_book_photos/') and a.image.name.endswith('.jpg'))
        with Image.open(a.image.path) as im:
            self.assertEqual((im.format, im.size), ('JPEG', (1600, 800)))
            self.assertFalse(dict(im.getexif()))                    # 撮影の情報は落ちる
        with Image.open(b.image.path) as im:
            self.assertEqual((im.format, im.mode, im.size), ('JPEG', 'RGB', (300, 200)))
        html = self.sc.get(f'{self.url}?date={self.today.isoformat()}').content.decode()
        self.assertIn(f'data-id="{a.pk}"', html)
        self.assertIn(a.image.url, html)
        # 写真は、その事業所の職員だけが開ける
        self.assertEqual(self.sc.get(a.image.url).status_code, 200)
        other = self.client_class()
        self.assertEqual(other.get(a.image.url).status_code, 302)

    def test_draft_keeps_photos_and_delete_removes_file(self):
        self.post(action='draft', body='', photos=[picture(), picture('b.jpg')])
        book = self.book()
        self.assertFalse(book.is_sent)
        a, b = services.book_photos(book)
        path = a.image.path
        self.post(action='draft', body='下書き', delete=[a.pk], photos=[picture('c.jpg', (100, 100))])
        left = services.book_photos(self.book())
        self.assertEqual([p.pk for p in left][0], b.pk)
        self.assertEqual(len(left), 2)
        import os
        self.assertFalse(os.path.exists(path))

    def test_at_most_three(self):
        self.post(action='draft', photos=[picture(), picture('b.jpg')])
        res = self.post(action='draft', photos=[picture('c.jpg'), picture('d.jpg')])
        self.assertContains(res, '写真は 3 枚までです', status_code=400)
        self.assertEqual(ContactBookPhoto.objects.count(), 2)
        res = self.post(photos=[picture(n) for n in 'abcd'])
        self.assertEqual(res.status_code, 400)

    def test_not_an_image(self):
        res = self.post(photos=[SimpleUploadedFile('x.jpg', b'<html>not image</html>', content_type='image/jpeg')])
        self.assertContains(res, '写真を読み込めませんでした', status_code=400)
        self.assertContains(res, '公園へ行きました。', status_code=400)          # 書いた文は残る
        self.assertFalse(ContactBook.objects.exists())

    def test_changing_photos_after_send_keeps_read(self):
        self.post(photos=[picture()])
        book = self.book()
        ContactBook.objects.filter(pk=book.pk).update(read_at=timezone.now())
        with mock.patch('line_integration.sending.push_text', return_value=(True, '')):
            res = self.sc.post(self.url, {'date': self.today.isoformat(), 'body': '公園へ行きました。', 'action': 'send'}, follow=True)
        self.assertContains(res, '内容は変わっていません')
        self.assertIsNotNone(self.book().read_at)
        sent_at = self.book().sent_at
        self.post(photos=[picture('b.jpg')])
        self.assertIsNotNone(self.book().read_at)                   # 写真を変えても、確認と送信した日時はそのまま
        self.assertEqual(self.book().sent_at, sent_at)
        self.assertEqual(self.book().photos.count(), 2)

    def test_other_facility_photo_is_not_deleted(self):
        self.post(photos=[picture()])
        mine = ContactBookPhoto.objects.get()
        from beneficiaries.models import Beneficiary
        from facilities.models import Facility
        f2 = Facility.objects.create(name='よその施設')
        kid = Beneficiary.objects.create(facility=f2, last_name='よそ', first_name='の子', date_of_birth='2016-05-01')
        b2 = ContactBook.objects.create(facility=f2, beneficiary=kid, date=self.today)
        theirs = ContactBookPhoto.objects.create(facility=f2, book=b2, image=services.clean_photo(picture()))
        self.post(delete=[theirs.pk])
        self.assertTrue(ContactBookPhoto.objects.filter(pk=theirs.pk).exists())
        self.assertTrue(ContactBookPhoto.objects.filter(pk=mine.pk).exists())


class NoLineWordsTests(Base):
    """LINE を使わない事業所（チャネルの設定が無い・LINE連携がオフ）では、LINE の案内と知らせを出さない"""

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.sc = self.client_class()
        self.sc.force_login(self.staff)
        self.book_url = reverse('family:staff_book_edit', args=[self.jiro.pk]) + f'?date={self.today.isoformat()}'

    def no_line(self):
        self.f.line_channel_access_token = ''
        self.f.save(update_fields=['line_channel_access_token'])

    def test_line_ready(self):
        self.assertTrue(services.line_ready(self.f))
        self.no_line()
        self.assertFalse(services.line_ready(self.f))
        self.f.line_channel_access_token, self.f.use_line = 'x', False
        self.assertFalse(services.line_ready(self.f))

    def test_book_and_notice_have_no_line_words(self):
        self.no_line()
        html = self.sc.get(self.book_url).content.decode()
        self.assertNotIn('公式 LINE', html)
        html = self.sc.get(reverse('family:staff_notice_new')).content.decode()
        self.assertNotIn('notify_line', html)
        self.assertNotIn('LINE でも知らせる', html)
        res = self.sc.post(reverse('family:staff_book_edit', args=[self.jiro.pk]),
                           {'date': self.today.isoformat(), 'body': 'こんにちは', 'action': 'send'}, follow=True)
        self.assertContains(res, '連絡帳を送信しました。')
        self.assertNotContains(res, '保護者の LINE')
        self.assertNotContains(res, 'LINE につながっている')
        html = self.sc.get(self.book_url).content.decode()           # 更新するの説明にも出ない
        self.assertIn('保護者への知らせも出ません', html)
        self.assertNotIn('LINE でもう一度', html)
        with_line = self.sc.get(reverse('family:staff_notice_new'))
        self.f.line_channel_access_token = 'tok-a'
        self.f.save(update_fields=['line_channel_access_token'])
        self.assertContains(self.sc.get(reverse('family:staff_notice_new')), 'notify_line')     # LINE を使う事業所には出る


class BookEditingTests(Base):
    """連絡帳を 2 人で開いたとき：編集中の印（開くときの確認は画面の側）と、あとから保存した人の上書きの防止"""

    def setUp(self):
        super().setUp()
        from accounts.models import StaffAccount
        self.today = timezone.localdate()
        self.a = self.client_class()
        self.a.force_login(self.staff)
        self.other_staff = StaffAccount.objects.create_user('fam_b', password='pw12345678', facility=self.f,
                                                            role=StaffAccount.ROLE_ADMIN, display_name='見本 職員B')
        self.b = self.client_class()
        self.b.force_login(self.other_staff)
        self.url = reverse('family:staff_book_edit', args=[self.jiro.pk])
        from config import concurrency
        self.kind = concurrency.book_kind(self.today)
        self.editing = reverse('facilities:editing')

    def post(self, client, body, version, **extra):
        return client.post(self.url, {'date': self.today.isoformat(), 'body': body, 'action': 'draft', 'version': version, **extra})

    def test_form_has_marks(self):
        html = self.a.get(f'{self.url}?date={self.today.isoformat()}').content.decode()
        self.assertIn(f'data-concurrency="{self.kind}:{self.jiro.pk}"', html)
        self.assertIn('data-concurrency-ask', html)
        self.assertIn('name="version" value=""', html)

    def test_others_editing(self):
        res = self.a.get(self.editing, {'kind': self.kind, 'id': self.jiro.pk})
        self.assertEqual(res.json()['others'], [])
        self.b.post(self.editing, {'action': 'touch', 'kind': self.kind, 'id': self.jiro.pk})
        others = self.a.get(self.editing, {'kind': self.kind, 'id': self.jiro.pk}).json()['others']
        self.assertEqual([o['name'] for o in others], ['見本 職員B'])
        # 別の日・別の子は別のもの
        other_day = self.kind[:-1] + ('1' if self.kind[-1] != '1' else '2')
        self.assertEqual(self.a.get(self.editing, {'kind': other_day, 'id': self.jiro.pk}).json()['others'], [])
        self.assertEqual(self.a.get(self.editing, {'kind': self.kind, 'id': self.taro.pk}).json()['others'], [])
        self.b.post(self.editing, {'action': 'release', 'kind': self.kind, 'id': self.jiro.pk})
        self.assertEqual(self.a.get(self.editing, {'kind': self.kind, 'id': self.jiro.pk}).json()['others'], [])

    def test_bad_or_other_facility(self):
        self.assertEqual(self.a.get(self.editing, {'kind': 'book-20261399', 'id': self.jiro.pk}).status_code, 404)
        from beneficiaries.models import Beneficiary
        kid = Beneficiary.objects.create(facility=self.other, last_name='よそ', first_name='の子', date_of_birth='2016-05-01')
        self.assertEqual(self.a.get(self.editing, {'kind': self.kind, 'id': kid.pk}).status_code, 404)

    def test_later_save_is_stopped(self):
        # 2 人とも、まだ連絡帳が無いときに開いた（版は空）
        self.assertEqual(self.post(self.a, 'Aさんの文', '').status_code, 302)
        res = self.post(self.b, 'Bさんの文', '')
        self.assertContains(res, 'ほかの職員がこの連絡帳を保存しました', status_code=409)
        self.assertContains(res, 'Bさんの文', status_code=409)                  # 書いた文は残る
        self.assertEqual(ContactBook.objects.get().body, 'Aさんの文')
        # 版は、表示している版の値で確かめられる
        token = self.a.get(self.editing, {'kind': self.kind, 'id': self.jiro.pk}).json()['version']
        self.assertTrue(token)
        self.assertEqual(self.post(self.b, 'Bさんの文', token).status_code, 302)
        self.assertEqual(ContactBook.objects.get().body, 'Bさんの文')
        # 「上書きする」を選んだとき
        self.assertEqual(self.post(self.a, 'Aさんが上書き', '', force_save='1').status_code, 302)
        self.assertEqual(ContactBook.objects.get().body, 'Aさんが上書き')


class CalendarLookTests(Base):
    """職員の日ごとの画面のカレンダー（保護者アプリと同じ見え方）・予定の年月・保護者からの連絡の表示"""

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.sc = self.client_class()
        self.sc.force_login(self.staff)

    def test_day_screens_have_calendar(self):
        import json
        import re
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=self.today - datetime.timedelta(days=2))
        ContactBook.objects.create(facility=self.f, beneficiary=self.jiro, date=self.today - datetime.timedelta(days=3),
                                   body='x', status=ContactBook.STATUS_SENT)
        for name in ('family:staff_book', 'family:staff_inbox', 'records:day', 'schedules:jisseki'):
            html = self.sc.get(reverse(name)).content.decode()
            self.assertNotIn('{#', html)
            for part in ('id="dn-toggle"', 'id="dn-cal"', 'id="dn-picker"', 'js/day-calendar.js', 'js/ym-wheel.js', 'id="dn-holidays"'):
                self.assertIn(part, html, f'{name} に {part} が無い')
        html = self.sc.get(reverse('family:staff_book')).content.decode()
        marks = json.loads(re.search(r'id="dn-marks"[^>]*>(.*?)</script>', html).group(1))
        alerts = json.loads(re.search(r'id="dn-alerts"[^>]*>(.*?)</script>', html).group(1))
        self.assertIn((self.today - datetime.timedelta(days=3)).isoformat(), marks)       # 送った日
        self.assertIn((self.today - datetime.timedelta(days=2)).isoformat(), alerts)      # 来所したのに送っていない日
        self.assertIn('まだ送っていない連絡帳がある日', html)

    def test_staff_calendar_has_ym_picker(self):
        html = self.sc.get(reverse('family:staff_calendar')).content.decode()
        self.assertIn('id="ymp-btn"', html)
        self.assertIn(f'{self.today.year}/{self.today.month:02d}', html)

    def test_inbox_hides_sender_and_confirm_detail(self):
        from .models import FamilyMessage
        m = FamilyMessage.objects.create(facility=self.f, beneficiary=self.taro, kind=FamilyMessage.KIND_ABSENCE,
                                         target_date=self.today, reason=FamilyMessage.REASON_PERSONAL, sent_on=self.today,
                                         sender_name='見本 母（母）', confirmed_at=timezone.now(), confirmed_by=self.staff)
        html = self.sc.get(reverse('family:staff_inbox') + f'?date={self.today.isoformat()}').content.decode()
        self.assertIn('確認済み', html)
        self.assertNotIn('見本 母（母）', html)
        self.assertNotIn('欠席します', html)
        self.assertNotIn('取り消す', html)
        self.assertIn(timezone.localtime(m.created_at).strftime('%-m/%-d %H:%M') + ' 受信', html)
