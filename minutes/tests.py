"""議事録のテスト"""
import datetime
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import StaffAccount
from facilities.models import Facility

from .models import KEEP, Minutes


class MinutesTests(TestCase):
    def setUp(self):
        self.f = Facility.objects.create(name='発達支援ルーム　ゆあーず', use_therapy_record=True)
        self.user = StaffAccount.objects.create_user('ryo', password='pw12345678', facility=self.f,
                                                     role=StaffAccount.ROLE_STAFF, display_name='永山')
        self.client.login(username='ryo', password='pw12345678')
        self.url = reverse('minutes:index')

    def test_page_and_sidebar_link_opens_new_tab(self):
        res = self.client.get(self.url)
        self.assertContains(res, 'data-voice-target="transcript"')
        self.assertContains(res, 'id="mn-organize"')
        self.assertContains(res, 'id="voice-log-toggle"')        # うまく文字にならないときの記録
        self.assertContains(res, f'href="{self.url}" target="_blank"')

    def test_draft_autosave(self):
        """書きかけは static/js/draft-autosave.js が残す（新しい議事録・開いている議事録で別の下書き）"""
        res = self.client.get(self.url)
        self.assertContains(res, 'data-draft="minutes:new" data-draft-fields="#mn-title, #mn-date, #transcript, #summary" data-draft-new')
        m = Minutes.objects.create(facility=self.f, title='会議', held_on=datetime.date(2026, 9, 24), transcript='x', created_by=self.user)
        res = self.client.get(f'{self.url}?id={m.pk}')
        self.assertContains(res, f'data-draft="minutes:{m.pk}"')
        self.assertNotContains(res, f'data-draft="minutes:{m.pk}" data-draft-fields="#mn-title, #mn-date, #transcript, #summary" data-draft-new')

    def test_global_memo_draft_and_saved_message(self):
        res = self.client.get(self.url)
        self.assertContains(res, 'data-draft="memo" data-draft-new')
        res = self.client.post(reverse('records:memo_create'), {'content': '気づいたこと'}, follow=True)
        self.assertContains(res, 'メモを保存しました。')
        self.assertContains(res, 'window.DRAFT_SAVED = true || false;')

    def test_create_edit_delete(self):
        res = self.client.post(self.url, {'title': '職員会議', 'held_on': '2026-09-24', 'transcript': 'えー、来月の行事について', 'summary': ''})
        m = Minutes.objects.get()
        self.assertRedirects(res, f'{self.url}?id={m.pk}')
        self.assertEqual((m.title, m.held_on, m.created_by), ('職員会議', datetime.date(2026, 9, 24), self.user))
        res = self.client.get(f'{self.url}?id={m.pk}')
        self.assertContains(res, '来月の行事について')
        self.client.post(self.url, {'id': m.pk, 'title': '', 'held_on': 'bad', 'transcript': 'x', 'summary': '【概要】\n行事'})
        m.refresh_from_db()
        self.assertEqual(m.summary, '【概要】\n行事')
        self.assertTrue(m.title.endswith('の記録'))     # 件名が空なら日付から付ける
        self.assertEqual(Minutes.objects.count(), 1)
        res = self.client.get(reverse('minutes:print', args=[m.pk]))
        self.assertContains(res, '行事')
        self.assertNotContains(res, '来月の行事について')     # 話した内容（文字起こし）は印刷しない
        self.assertNotContains(res, '文字起こし')
        m.summary = ''
        m.save()
        res = self.client.get(reverse('minutes:print', args=[m.pk]))
        self.assertNotContains(res, '来月の行事について')
        self.assertContains(res, '議事録の欄がまだ空です')
        self.client.post(self.url, {'action': 'delete', 'id': m.pk})
        self.assertFalse(Minutes.objects.exists())

    def test_save_as_therapy_record(self):
        from beneficiaries.models import Beneficiary
        from therapy.models import TherapyRecord
        self.f.use_therapy_record = True
        self.f.save(update_fields=['use_therapy_record'])
        kid = Beneficiary.objects.create(facility=self.f, last_name='青木', first_name='子', date_of_birth=datetime.date(2019, 4, 1))
        res = self.client.get(self.url)
        self.assertContains(res, 'id="save-as-therapy"')
        self.assertContains(res, 'id="save-as-both"')
        self.assertContains(res, f'id="mn-kid-{kid.pk}"')
        # 利用者を選ばないと保存しない
        res = self.client.post(self.url, {'title': '面談', 'held_on': '2026-09-24', 'transcript': 'x', 'summary': '',
                                          'save_as': 'therapy', 'beneficiary': ''}, follow=True)
        self.assertContains(res, 'どの利用者の記録かを選んでください')
        self.assertFalse(TherapyRecord.objects.exists())
        res = self.client.post(self.url, {'title': '保護者面談', 'held_on': '2026-09-24', 'transcript': 'えー、母から',
                                          'summary': '【概要】\n母から家庭でのようすを聞いた', 'save_as': 'therapy',
                                          'beneficiary': kid.pk, 'time': '14:30'})
        rec = TherapyRecord.objects.get()
        self.assertRedirects(res, reverse('therapy:child', args=[kid.pk]) + f'?ym=2026-09#rec{rec.pk}', fetch_redirect_response=False)
        self.assertEqual((rec.beneficiary, rec.date, rec.time, rec.staff, rec.facility),
                         (kid, datetime.date(2026, 9, 24), datetime.time(14, 30), self.user, self.f))
        self.assertEqual(rec.body, '【保護者面談】\n【概要】\n母から家庭でのようすを聞いた')   # 議事録の欄を優先、件名を頭に
        self.assertFalse(Minutes.objects.exists())                                       # 「反映」だけなら議事録の履歴には残さない
        # 同じ日にもう一度入れると、その記録の後ろに足す（同じ日の記録を 2 つにしない）
        self.client.post(self.url, {'title': '追加の面談', 'held_on': '2026-09-24', 'transcript': 'x', 'summary': '父からも聞いた',
                                    'save_as': 'therapy', 'beneficiaries': [kid.pk]})
        rec.refresh_from_db()
        self.assertEqual(TherapyRecord.objects.filter(beneficiary=kid, date=datetime.date(2026, 9, 24)).count(), 1)
        self.assertTrue(rec.body.endswith('\n\n【追加の面談】\n父からも聞いた'))
        # 議事録の欄が空なら話した内容。ほかの事業所の利用者は選べない
        other_f = Facility.objects.create(name='ほか', use_therapy_record=True)
        other = Beneficiary.objects.create(facility=other_f, last_name='井上', first_name='子', date_of_birth=datetime.date(2019, 4, 1))
        res = self.client.post(self.url, {'title': '', 'held_on': '2026-09-25', 'transcript': '話した', 'summary': '',
                                          'save_as': 'therapy', 'beneficiary': other.pk}, follow=True)
        self.assertContains(res, 'どの利用者の記録かを選んでください')
        self.client.post(self.url, {'title': '', 'held_on': '2026-09-25', 'transcript': '話した', 'summary': '',
                                    'save_as': 'therapy', 'beneficiary': kid.pk})
        self.assertEqual(TherapyRecord.objects.order_by('-pk').first().body, '話した')
        # 療育記録を使わない事業所には選択肢が無い
        self.f.use_therapy_record = False
        self.f.save(update_fields=['use_therapy_record'])
        self.assertNotContains(self.client.get(self.url), 'id="save-as-therapy"')

    def test_empty_is_not_saved(self):
        self.client.post(self.url, {'title': '空', 'transcript': ' ', 'summary': ''})
        self.assertFalse(Minutes.objects.exists())

    def test_keeps_all_and_list_delete(self):
        """件数の上限は無い（以前は新しい 10 件だけ残していた）。履歴は新しい 10 件、一覧は全件。一覧から 1 件ずつ・まとめて消せる"""
        for i in range(KEEP + 2):
            self.client.post(self.url, {'title': f'会議{i}', 'transcript': f'内容{i}'})
        self.assertEqual(Minutes.objects.count(), KEEP + 2)
        res = self.client.get(self.url)
        self.assertContains(res, '会議2')
        self.assertNotContains(res, '>会議0<')
        self.assertContains(res, f'一覧（全 {KEEP + 2} 件）')
        self.assertNotContains(res, '一番古い議事録')
        lst = self.client.get(reverse('minutes:list'))
        self.assertContains(lst, '会議0')
        self.assertContains(lst, f'議事録は全 {KEEP + 2} 件')
        # 探す
        self.assertNotContains(self.client.get(reverse('minutes:list') + '?q=内容3'), '会議4')
        self.assertContains(self.client.get(reverse('minutes:list') + '?q=内容3'), '会議3')
        # 1 件ずつ
        m0 = Minutes.objects.get(title='会議0')
        res = self.client.post(reverse('minutes:list'), {'action': 'delete', 'id': m0.pk, 'q': '', 'page': '1'})
        self.assertRedirects(res, reverse('minutes:list') + '?page=1')
        self.assertFalse(Minutes.objects.filter(pk=m0.pk).exists())
        # まとめて
        ids = list(Minutes.objects.filter(title__in=['会議1', '会議2', '会議3']).values_list('pk', flat=True))
        res = self.client.post(reverse('minutes:list'), {'action': 'delete_many', 'ids': ids}, follow=True)
        self.assertContains(res, '議事録を 3 件削除しました')
        self.assertEqual(Minutes.objects.count(), KEEP - 2)
        # 何も選ばないと消えない
        res = self.client.post(reverse('minutes:list'), {'action': 'delete_many'}, follow=True)
        self.assertContains(res, '消す議事録を選んでください')
        self.assertEqual(Minutes.objects.count(), KEEP - 2)

    def test_other_facility_cannot_open(self):
        other = Facility.objects.create(name='ほか')
        m = Minutes.objects.create(facility=other, title='ひみつ', held_on=datetime.date(2026, 9, 1), transcript='x')
        self.assertEqual(self.client.get(f'{self.url}?id={m.pk}').status_code, 404)
        self.assertEqual(self.client.get(reverse('minutes:print', args=[m.pk])).status_code, 404)
        self.client.post(self.url, {'action': 'delete', 'id': m.pk})
        self.client.post(reverse('minutes:list'), {'action': 'delete', 'id': m.pk})
        self.client.post(reverse('minutes:list'), {'action': 'delete_many', 'ids': [m.pk]})
        self.assertTrue(Minutes.objects.filter(pk=m.pk).exists())
        self.assertNotContains(self.client.get(self.url), 'ひみつ')
        self.assertNotContains(self.client.get(reverse('minutes:list')), 'ひみつ')

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.get(reverse('minutes:list')).status_code, 302)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @mock.patch('ai_assist.quick.anthropic.Anthropic')
    def test_organize(self, client_cls):
        client_cls.return_value.messages.create.return_value = SimpleNamespace(content=[SimpleNamespace(type='text', text=(
            '# 概要\n来月の行事を話した。\n## 誕生日会\n- 日程：「25日にしよう」と決めた。\n【次にやること】\n* 永山：案内を作る'))])
        res = self.client.post(reverse('minutes:organize'), {'text': 'えー、誕生日会は25日にしよう', 'title': '職員会議'})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['result'], '【概要】\n来月の行事を話した。\n\n【誕生日会】\n・日程：「25日にしよう」と決めた。\n\n【次にやること】\n・永山：案内を作る')
        kwargs = client_cls.return_value.messages.create.call_args.kwargs
        self.assertIn('【決まったこと】', kwargs['system'])
        self.assertIn('【件名】職員会議', kwargs['messages'][0]['content'])
        self.assertFalse(Minutes.objects.exists())   # 整理するだけで保存しない

    def test_organize_empty(self):
        res = self.client.post(reverse('minutes:organize'), {'text': ''})
        self.assertEqual(res.status_code, 400)


class ConsentTests(TestCase):
    """面談の録音・文字起こしの同意書と、画面の「録音のご案内」"""

    def setUp(self):
        self.f = Facility.objects.create(name='発達支援ルーム　ゆあーず')
        self.user = StaffAccount.objects.create_user('ryo', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_STAFF)
        self.client.login(username='ryo', password='pw12345678')

    def test_notice_on_screen_and_consent_form(self):
        res = self.client.get(reverse('minutes:index'))
        self.assertContains(res, '録音のご案内')
        self.assertContains(res, '文字起こしと要約の作成に AI')
        self.assertContains(res, reverse('minutes:consent'))
        res = self.client.get(reverse('minutes:consent') + '?fmt=html')
        self.assertContains(res, '面談の録音・文字起こしに関する同意書')
        self.assertContains(res, '発達支援ルーム　ゆあーず')
        self.assertContains(res, '保護者氏名（署名）')
        self.assertContains(res, '撤回')
        self.client.logout()
        self.assertEqual(self.client.get(reverse('minutes:consent')).status_code, 302)


class MinutesConflictTests(TestCase):
    def setUp(self):
        self.f = Facility.objects.create(name='発達支援ルーム　ゆあーず')
        StaffAccount.objects.create_user('ryo', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_STAFF)
        self.client.login(username='ryo', password='pw12345678')

    def test_edit_conflict_keeps_text(self):
        from config.concurrency import version_token
        m = Minutes.objects.create(facility=self.f, title='職員会議', held_on=datetime.date(2026, 10, 1), summary='もとの議事録')
        opened = version_token(m)
        page = self.client.get(reverse('minutes:index') + f'?id={m.pk}')
        self.assertContains(page, f'data-concurrency="minutes:{m.pk}"')
        m.summary = '他の職員が直した議事録'
        m.save()
        res = self.client.post(reverse('minutes:index'), {'id': m.pk, 'title': '職員会議', 'held_on': '2026-10-01',
                                                          'summary': 'わたしの議事録', 'version': opened}, follow=True)
        self.assertContains(res, '他の職員が')
        self.assertContains(res, '保存できなかった内容')
        self.assertContains(res, 'わたしの議事録')
        m.refresh_from_db()
        self.assertEqual(m.summary, '他の職員が直した議事録')
        self.client.post(reverse('minutes:index'), {'id': m.pk, 'title': '職員会議', 'held_on': '2026-10-01',
                                                    'summary': 'わたしの議事録', 'version': version_token(m)})
        m.refresh_from_db()
        self.assertEqual(m.summary, 'わたしの議事録')


class MinutesToManyTherapyRecordsTests(TestCase):
    """オウル（2026-11-07）：小集団の会や面談の議事録を、何人かの療育記録にまとめて入れる。「両方」なら議事録にも残す"""

    def setUp(self):
        from beneficiaries.models import Beneficiary
        self.f = Facility.objects.create(name='児童発達支援センター　オウル', use_therapy_record=True)
        self.user = StaffAccount.objects.create_user('owl', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.user)
        self.url = reverse('minutes:index')
        self.kids = [Beneficiary.objects.create(facility=self.f, last_name=n, first_name='子', date_of_birth=datetime.date(2020, 4, 1))
                     for n in ('青木', '石田', '上野')]

    def test_reflects_to_several_children_and_keeps_minutes(self):
        from therapy.models import TherapyRecord
        res = self.client.post(self.url, {'title': '小集団の会', 'held_on': '2026-11-06', 'transcript': 'x',
                                          'summary': '【概要】\n3 人で順番に話した', 'save_as': 'both', 'time': '10:30',
                                          'beneficiaries': [self.kids[0].pk, self.kids[1].pk]}, follow=True)
        self.assertEqual(TherapyRecord.objects.count(), 2)
        for kid in self.kids[:2]:
            rec = TherapyRecord.objects.get(beneficiary=kid)
            self.assertEqual((rec.date, rec.time, rec.staff), (datetime.date(2026, 11, 6), datetime.time(10, 30), self.user))
            self.assertEqual(rec.body, '【小集団の会】\n【概要】\n3 人で順番に話した')
        self.assertFalse(TherapyRecord.objects.filter(beneficiary=self.kids[2]).exists())
        m = Minutes.objects.get()
        self.assertEqual(m.title, '小集団の会')                 # 両方：議事録にも残る
        self.assertContains(res, '2 人（青木 子・石田 子）の 11/6 の療育記録に入れました')
        self.assertContains(res, '議事録「小集団の会」としても残しました')
        self.assertContains(res, f'id="mn-kid-{self.kids[2].pk}"')   # 戻り先は議事録の画面（開いた状態）
        # 選ばないと入れない。ほかの事業所の子は数に入らない
        res = self.client.post(self.url, {'title': 'x', 'held_on': '2026-11-06', 'transcript': 'x', 'summary': '',
                                          'save_as': 'therapy'}, follow=True)
        self.assertContains(res, 'どの利用者の記録かを選んでください')
        self.assertEqual(TherapyRecord.objects.count(), 2)


class DestinationTests(TestCase):
    """保存先（2026-12 成の要望）：面談・担当者会議 → だれの／研修 → 何の。データは架空"""

    def setUp(self):
        from beneficiaries.models import Beneficiary
        self.f = Facility.objects.create(name='見本の事業所')
        self.other = Facility.objects.create(name='よその事業所')
        self.staff = StaffAccount.objects.create_user('mn_dest', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.staff)
        self.kid = Beneficiary.objects.create(facility=self.f, last_name='見本', first_name='太郎', date_of_birth=datetime.date(2016, 4, 1))
        self.yoso = Beneficiary.objects.create(facility=self.other, last_name='よそ', first_name='の子', date_of_birth=datetime.date(2016, 4, 1))
        self.url = reverse('minutes:index')

    def save(self, **extra):
        return self.client.post(self.url, {'title': '記録', 'held_on': '2026-12-20', 'summary': '話した内容', **extra}, follow=True)

    def test_page_has_destination_dialog(self):
        html = self.client.get(self.url).content.decode()
        for part in ('id="mn-dest"', 'name="kind"', 'value="interview"', 'value="meeting"', 'value="training"',
                     'name="dest_child"', '見本 太郎', 'name="dest_topic"', 'だれの？', '何の研修？'):
            self.assertIn(part, html)
        self.assertNotIn('よそ の子', html)

    def test_save_with_destination(self):
        res = self.save(kind='interview', dest_child=self.kid.pk)
        self.assertContains(res, '保存先：面談：見本 太郎 さん')
        m = Minutes.objects.get()
        self.assertEqual((m.kind, m.beneficiary, m.topic), ('interview', self.kid, ''))
        # 開き直すと選んだものが入っている。研修に変える
        html = self.client.get(f'{self.url}?id={m.pk}').content.decode()
        self.assertIn('value="interview" checked', html)
        res = self.save(id=m.pk, kind='training', dest_topic='虐待防止研修', dest_child=self.kid.pk)
        m.refresh_from_db()
        self.assertEqual((m.kind, m.beneficiary, m.topic, m.dest_label), ('training', None, '虐待防止研修', '研修：虐待防止研修'))
        self.save(kind='meeting', dest_child=self.kid.pk)
        self.save(kind='')
        self.assertEqual(Minutes.objects.count(), 3)
        # 一覧：保存先の列と絞り込み
        html = self.client.get(reverse('minutes:list')).content.decode()
        self.assertIn('担当者会議：見本 太郎 さん', html)
        self.assertIn('研修：虐待防止研修', html)
        self.assertEqual(len(self.client.get(reverse('minutes:list') + '?kind=meeting').context['page'].object_list), 1)
        self.assertEqual(len(self.client.get(reverse('minutes:list') + '?kind=none').context['page'].object_list), 1)
        self.assertEqual(len(self.client.get(reverse('minutes:list') + '?q=虐待').context['page'].object_list), 1)

    def test_needs_who_or_what(self):
        self.assertContains(self.save(kind='interview'), 'だれのものかを選んでください')
        self.assertContains(self.save(kind='meeting', dest_child=self.yoso.pk), 'だれのものかを選んでください')    # よその事業所の子は選べない
        self.assertContains(self.save(kind='training', dest_topic='  '), '何の研修かを書いてください')
        self.assertFalse(Minutes.objects.exists())

    def test_old_screen_without_kind_keeps_destination(self):
        self.save(kind='training', dest_topic='感染症')
        m = Minutes.objects.get()
        self.client.post(self.url, {'id': m.pk, 'title': '直した', 'held_on': '2026-12-20', 'summary': 'x'})
        m.refresh_from_db()
        self.assertEqual((m.title, m.kind, m.topic), ('直した', 'training', '感染症'))
