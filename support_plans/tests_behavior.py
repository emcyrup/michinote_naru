"""支援計画シート（2 枚で 1 組）：作る・書く・写す・消す・印刷・欄ごとの AI の整文（2026-11-24 成の要望）"""
import json
from datetime import date
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import StaffAccount
from beneficiaries.models import Beneficiary
from facilities.models import Facility

from .models import BehaviorSheet


@override_settings(ANTHROPIC_API_KEY='test-key')
class BehaviorSheetTests(TestCase):
    def setUp(self):
        self.f = Facility.objects.create(name='見本の事業所')
        self.user = StaffAccount.objects.create_user('bs_staff', password='pass12345', facility=self.f,
                                                     role=StaffAccount.ROLE_ADMIN, last_name='見本', first_name='職員')
        self.client.force_login(self.user)
        self.b = Beneficiary.objects.create(facility=self.f, last_name='架空', first_name='一郎', last_name_kana='かくう',
                                            first_name_kana='いちろう', date_of_birth=date(2015, 4, 1))

    def create(self):
        res = self.client.post(reverse('support_plans:behavior_create'), {'child': self.b.pk})
        sheet = BehaviorSheet.objects.get()
        self.assertRedirects(res, reverse('support_plans:behavior_edit', args=[sheet.pk]))
        return sheet

    def form(self, **extra):
        data = {'made_on': '2026-11-24', 'planner': '見本 職員', 'intake': '・11歳 自閉症', 'bio': '・音に敏感',
                'psycho': '・見通しがないと不安', 'social': '・家庭では落ち着いている',
                'task_title_0': '見通しを持って過ごす', 'task_policy_0': '・写真カードで予定を伝える',
                'task_title_2': 'クールダウンの場所', 'task_policy_2': '・静かな部屋を用意する',
                'service_date': '2026-11-25', 'prov_office_0': '見本の事業所', 'prov_service_0': '放課後等デイサービス',
                'prov_time_0': '14:00-17:30', 'prov_staff_0': '担当A',
                'step_time_0': '14:00-14:30', 'step_activity_0': '来所', 'step_procedure_0': '玄関→静養室（着替え）',
                'step_time_3': '17:00-17:30', 'step_activity_3': '帰り', 'step_procedure_3': '静養室→玄関→送迎',
                'contact_note': '・活動の切り替えは静養室で', 'inquiry_note': ''}
        data.update(extra)
        return data

    def test_list_create_edit_print(self):
        html = self.client.get(reverse('support_plans:behavior_list')).content.decode()
        self.assertIn('架空 一郎', html)
        sheet = self.create()
        html = self.client.get(reverse('support_plans:behavior_edit', args=[sheet.pk])).content.decode()
        self.assertIn('value="見本の事業所"', html)                    # 事業所①に、この事業所の名前
        self.assertIn('value="放課後等デイサービス"', html)
        for text in ('1 枚目　支援計画シート', '生物的なこと', '心理的なこと', '社会的なこと', '支援課題', '対応・方針',
                     '2 枚目　支援手順書 兼 記録用紙', 'サービス手順', '連絡事項', '問い合わせ事項', '文にする'):
            self.assertIn(text, html)
        res = self.client.post(reverse('support_plans:behavior_edit', args=[sheet.pk]), self.form())
        self.assertEqual(res.status_code, 302)
        sheet.refresh_from_db()
        self.assertEqual([t['title'] for t in sheet.tasks], ['見通しを持って過ごす', 'クールダウンの場所'])   # 空の行は詰める
        self.assertEqual([s['activity'] for s in sheet.steps], ['来所', '帰り'])
        self.assertEqual(sheet.service_date, date(2026, 11, 25))
        pr = self.client.get(reverse('support_plans:behavior_print', args=[sheet.pk])).content.decode()
        for text in ('氏　名　（　架空 一郎　）', '支援計画者（　見本 職員　）', '支援計画シート（様式）', '令和　8　年　11　月　24　日', '支援手順書　兼　記録用紙（様式）', '①　見通しを持って過ごす', '②　クールダウンの場所',
                     '・写真カードで予定を伝える', '2026年11月25日', '玄関→静養室（着替え）',
                     '事業所名①', '14:00-17:30', '・活動の切り替えは静養室で'):
            self.assertIn(text, pr)
        # 読めない日付は保存しない
        res = self.client.post(reverse('support_plans:behavior_edit', args=[sheet.pk]), self.form(made_on='きのう', intake='x'))
        self.assertEqual(res.status_code, 400)
        sheet.refresh_from_db()
        self.assertEqual(sheet.intake, '・11歳 自閉症')

    def test_copy_and_delete(self):
        sheet = self.create()
        self.client.post(reverse('support_plans:behavior_edit', args=[sheet.pk]), self.form(step_check_0='✓', step_note_0='落ち着いていた'))
        res = self.client.post(reverse('support_plans:behavior_copy', args=[sheet.pk]))
        new = BehaviorSheet.objects.exclude(pk=sheet.pk).get()
        self.assertRedirects(res, reverse('support_plans:behavior_edit', args=[new.pk]))
        self.assertEqual(new.intake, '・11歳 自閉症')
        sheet.refresh_from_db()
        self.assertEqual(sheet.steps[0]['check'], '1')                                  # チェックは印だけ
        self.assertEqual((new.steps[0]['check'], new.steps[0]['note']), ('', ''))        # 記録の欄は空に
        self.client.post(reverse('support_plans:behavior_delete', args=[sheet.pk]))
        self.assertEqual(list(BehaviorSheet.objects.values_list('pk', flat=True)), [new.pk])

    def test_ai_turns_memo_into_text(self):
        sheet = self.create()
        url = reverse('support_plans:behavior_ai', args=[sheet.pk])
        with mock.patch('ai_assist.quick.ask_ai', return_value=('・大きな音が苦手で、耳をふさぐ\n・給食の時間に混乱しやすい', None)) as ask:
            res = self.client.post(url, json.dumps({'field': 'psycho', 'memo': '大きな音 苦手 耳ふさぐ 給食 混乱',
                                                    'context': {'情報': '・11歳'}}), content_type='application/json')
        self.assertEqual(res.json()['result'], '・大きな音が苦手で、耳をふさぐ\n・給食の時間に混乱しやすい')
        prompt = ask.call_args[0][1]
        self.assertIn('大きな音 苦手 耳ふさぐ', prompt)
        self.assertIn('心理的なこと', prompt)                                            # 欄の書き方
        self.assertIn('【情報】', prompt)                                                 # ほかの欄を前提に
        self.assertNotIn('架空', prompt)                                                  # 名前は渡さない
        # 支援課題の名前は 1 行だけ
        with mock.patch('ai_assist.quick.ask_ai', return_value=('・見通しを持って過ごす\n・補足', None)):
            res = self.client.post(url, json.dumps({'field': 'task_title_1', 'memo': '見通し'}), content_type='application/json')
        self.assertEqual(res.json()['result'], '見通しを持って過ごす')
        # 空のメモ・整えられない欄
        self.assertEqual(self.client.post(url, json.dumps({'field': 'bio', 'memo': ' '}), content_type='application/json').status_code, 400)
        self.assertEqual(self.client.post(url, json.dumps({'field': 'made_on', 'memo': 'x'}), content_type='application/json').status_code, 400)

    def test_ai_respects_trial_limit_and_off_switch(self):
        sheet = self.create()
        url = reverse('support_plans:behavior_ai', args=[sheet.pk])
        body = json.dumps({'field': 'bio', 'memo': '音 苦手'})
        self.f.trial_ai_limit, self.f.trial_ai_used = 1, 0
        self.f.save()
        with mock.patch('ai_assist.quick.ask_ai', return_value=('・音が苦手', None)):
            self.assertEqual(self.client.post(url, body, content_type='application/json').status_code, 200)
            self.assertEqual(self.client.post(url, body, content_type='application/json').status_code, 403)   # 使い切り
        self.f.refresh_from_db()
        self.f.trial_ai_limit, self.f.plan_no_ai = 0, True
        self.f.save()
        self.assertEqual(self.client.post(url, body, content_type='application/json').status_code, 403)
        self.assertIn('var aiOn = false;', self.client.get(reverse('support_plans:behavior_edit', args=[sheet.pk])).content.decode())

    def test_other_facility_cannot_open(self):
        sheet = self.create()
        other = Facility.objects.create(name='よその事業所')
        user = StaffAccount.objects.create_user('bs_other', password='pass12345', facility=other)
        c = self.client_class()
        c.force_login(user)
        for name in ('behavior_edit', 'behavior_print', 'behavior_copy', 'behavior_delete'):
            res = c.post(reverse(f'support_plans:{name}', args=[sheet.pk])) if name in ('behavior_copy', 'behavior_delete') \
                else c.get(reverse(f'support_plans:{name}', args=[sheet.pk]))
            self.assertEqual(res.status_code, 404, name)
        self.assertEqual(c.post(reverse('support_plans:behavior_create'), {'child': self.b.pk}).status_code, 404)
        self.assertEqual(BehaviorSheet.objects.count(), 1)


class BehaviorTargetTests(TestCase):
    """支援計画シートの該当者＝受給者証に強度行動障害児支援加算（Ⅰ）の印がある子（2026-12 成の要望）。データは架空"""

    def setUp(self):
        import datetime

        from accounts.models import StaffAccount
        from beneficiaries.models import Beneficiary, RecipientCertificate
        from facilities.models import Facility
        self.f = Facility.objects.create(name='見本の事業所', home_icons=True)
        self.staff = StaffAccount.objects.create_user('bt_admin', password='pw12345678', facility=self.f, role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.staff)
        kw = dict(facility=self.f, date_of_birth=datetime.date(2016, 4, 1))
        self.a = Beneficiary.objects.create(last_name='架空', first_name='あい', last_name_kana='かくう', first_name_kana='あい', **kw)
        self.b = Beneficiary.objects.create(last_name='見本', first_name='かな', last_name_kana='みほん', first_name_kana='かな', **kw)
        self.cert = RecipientCertificate.objects.create(beneficiary=self.b, valid_from=datetime.date(2026, 4, 1),
                                                        valid_until=datetime.date(2027, 3, 31), addon_behavior1=True, contract_days=10)

    def test_list_shows_targets(self):
        from django.urls import reverse
        html = self.client.get(reverse('support_plans:behavior_list')).content.decode()
        self.assertIn('支援計画シートの該当者（強度行動障害児支援加算（Ⅰ））：1 人', html)
        self.assertIn(f'href="#bs-c{self.b.pk}">見本 かな さん', html)
        self.assertIn('シートがまだ無い子が 1 人', html)
        self.assertLess(html.index(f'id="bs-c{self.b.pk}"'), html.index(f'id="bs-c{self.a.pk}"'))     # 該当者が上
        self.assertTrue(self.b.needs_behavior_sheet)
        self.assertFalse(self.a.needs_behavior_sheet)
        self.cert.addon_behavior1 = False
        self.cert.save()
        html = self.client.get(reverse('support_plans:behavior_list')).content.decode()
        self.assertIn('：0 人', html)
        self.assertIn('まだいません', html)

    def test_certificate_form_saves_new_fields(self):
        from django.urls import reverse
        html = self.client.get(reverse('beneficiaries:detail', args=[self.b.pk])).content.decode()
        for part in ('name="contract_days"', 'name="addon_behavior1"', 'name="addon_support1"', '契約日数', '10日/月', '強度行動障害児支援加算（Ⅰ）'):
            self.assertIn(part, html)
        res = self.client.post(reverse('beneficiaries:certificate_update', args=[self.b.pk, self.cert.pk]), {
            'certificate_number': '0000000001', 'granted_days': 23, 'contract_days': 12, 'monthly_cap': 4600,
            'valid_from': '2026-04-01', 'valid_until': '2027-03-31', 'addon_support1': 'on'})
        self.assertEqual(res.status_code, 302)
        self.cert.refresh_from_db()
        self.assertEqual((self.cert.contract_days, self.cert.addon_behavior1, self.cert.addon_support1), (12, False, True))
        res = self.client.post(reverse('beneficiaries:certificate_create', args=[self.a.pk]), {
            'granted_days': 10, 'contract_days': '', 'monthly_cap': 0, 'valid_from': '2026-04-01', 'valid_until': '2027-03-31',
            'addon_behavior1': 'on'})
        self.assertEqual(res.status_code, 302)
        c = self.a.recipient_certificates.get()
        self.assertEqual((c.contract_days, c.addon_behavior1), (None, True))
