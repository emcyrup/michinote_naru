"""いままでの個別支援計画の取り込み（importer.py・import_views.py）。AI は呼ばず、返答を差し替える。データはすべて架空"""
import io
import shutil
import tempfile
from datetime import date
from unittest import mock

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import StaffAccount
from beneficiaries.models import Beneficiary, BeneficiaryDocument
from facilities.models import Facility
from schedules import jisseki_rules as rules

from . import importer
from .models import PlanGoal, SupportPlan

MEDIA = tempfile.mkdtemp()
PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'

RAW = {
    'title': '個別支援計画書', 'period_start': '2026-10-01', 'period_end': '2027-03-31', 'consent_date': '2026-09-25',
    'family_wishes': '本人：友だちと遊びたい\n家族：身のまわりのことを自分でしてほしい', 'policy': '見通しを持って過ごせるよう支援する',
    'service_hours': '月・水 16:20〜18:00', 'notes': '',
    'long_goals': [{'content': '自分から気持ちを伝える', 'target_date': ''}],
    'short_goals': [
        {'item': '本人支援', 'content': '帰りの支度を自分でする', 'support_content': '手順の絵カードを見せる', 'frequency': '毎回',
         'timing': '6か月', 'staff': '児童指導員', 'notes': ''},
        {'item': '家族支援', 'content': '', 'support_content': '月 1 回の面談で様子を伝える', 'frequency': '月1回', 'timing': '', 'staff': '', 'notes': ''},
        {'item': '', 'content': '', 'support_content': '', 'frequency': '', 'timing': '', 'staff': '', 'notes': ''},
    ],
    'weekly': [{'day': 'mon', 'start': '16:20', 'end': '18:00'}, {'day': 'wed', 'start': '16時20分', 'end': '17時40分'}],
    'unreadable': '担当者の欄の 2 行目',
}


def xlsx(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '計画'
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile('計画.xlsx', buf.getvalue())


@override_settings(MEDIA_ROOT=MEDIA, ANTHROPIC_API_KEY='x')
class PlanImportTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.facility = Facility.objects.create(name='テスト施設')
        self.user = StaffAccount.objects.create_user('staff', password='pass12345', facility=self.facility,
                                                     role=StaffAccount.ROLE_ADMIN)
        self.client.force_login(self.user)
        self.b = Beneficiary.objects.create(facility=self.facility, last_name='見本', first_name='はな', date_of_birth=date(2016, 5, 1))
        self.url = reverse('support_plans:import')

    def read(self, files=None, raw=RAW):
        with mock.patch('support_plans.importer._ask', return_value=raw) as ask:
            res = self.client.post(self.url, {'action': 'read', 'beneficiary': self.b.pk,
                                              'files': files or [SimpleUploadedFile('計画.pdf', PDF)]})
        return res, ask

    def post_data(self, res, **over):
        """確かめる画面の入力欄を、そのまま送る形に"""
        import re
        html = res.content.decode()
        data = {}
        for m in re.finditer(r'<input[^>]*name="([^"]+)"[^>]*>', html):
            tag, name = m.group(0), m.group(1)
            if 'type="radio"' in tag or name == 'csrfmiddlewaretoken':
                continue
            v = re.search(r'value="([^"]*)"', tag)
            data.setdefault(name, []).append(v.group(1) if v else '')
        for m in re.finditer(r'<textarea[^>]*name="([^"]+)"[^>]*>(.*?)</textarea>', html, re.S):
            data[m.group(1)] = [m.group(2).strip()]
        import html as h
        data = {k: [h.unescape(x) for x in v] for k, v in data.items()}
        data.update({k: [v] for k, v in over.items()})
        return data

    def test_entry_and_form(self):
        self.assertContains(self.client.get(reverse('support_plans:list')), 'いままでの計画を取り込む')
        res = self.client.get(self.url)
        self.assertContains(res, 'name="files"')
        self.assertContains(res, '見本 はな')

    def test_read_shows_review_and_keeps_file_without_making_plan(self):
        res, ask = self.read()
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'まだ保存されていません')
        self.assertContains(res, '帰りの支度を自分でする')
        self.assertContains(res, 'value="2026-10-01"')
        self.assertContains(res, 'value="16:20"')
        self.assertContains(res, '担当者の欄の 2 行目')
        self.assertEqual(SupportPlan.objects.count(), 0)
        doc = BeneficiaryDocument.objects.get()
        self.assertEqual((doc.beneficiary, doc.title, doc.file_name), (self.b, importer.DOC_TITLE, '計画.pdf'))
        blocks = ask.call_args.args[2]
        self.assertEqual(blocks[0]['type'], 'document')

    def test_save_active(self):
        res, _ = self.read()
        res = self.client.post(self.url, self.post_data(res, kind='active'))
        plan = SupportPlan.objects.get()
        self.assertRedirects(res, reverse('support_plans:detail', args=[plan.pk]))
        self.assertEqual((plan.status, plan.current_step, plan.title), (SupportPlan.STATUS_ACTIVE, SupportPlan.STEP_MONITORING, '個別支援計画書'))
        self.assertTrue(all(plan.is_step_done(n) for n in range(1, 5)))
        self.assertIsNotNone(plan.consent.completed_at)
        self.assertEqual(plan.consent.consent_date, date(2026, 9, 25))
        d = plan.draft
        self.assertEqual((d.period_start, d.period_end, d.policy), (date(2026, 10, 1), date(2027, 3, 31), '見通しを持って過ごせるよう支援する'))
        self.assertIn('家族：身のまわり', d.family_wishes)
        self.assertEqual(plan.form_extra['service_hours'], '月・水 16:20〜18:00')
        long, = plan.goals.filter(goal_type=PlanGoal.TYPE_LONG)
        self.assertEqual((long.content, long.target_date), ('自分から気持ちを伝える', date(2027, 3, 31)))
        s1, s2 = plan.goals.filter(goal_type=PlanGoal.TYPE_SHORT)
        self.assertEqual((s1.content, s1.support_content, s1.frequency), ('帰りの支度を自分でする', '手順の絵カードを見せる', '毎回'))
        self.assertEqual(s1.form_extra, {'item': '本人支援', 'timing': '6か月', 'staff': '児童指導員'})
        self.assertEqual(s2.content, '月 1 回の面談で様子を伝える')          # 目標が空の行は、支援内容を目標に
        # 別表の提供時間 → 実績記録票の算定時間数（1 時間 40 分・1 時間 20 分）
        self.assertEqual(plan.form_extra['weekly']['mon'], {'start': '16時20分', 'end': '18時00分', 'hours': '1時間40分'})
        self.assertEqual(rules.weekly_minutes(plan.form_extra['weekly']), {0: 100, 2: 80})
        # 元のファイル
        doc = BeneficiaryDocument.objects.get()
        self.assertEqual(plan.form_extra['import_docs'], [doc.pk])
        res = self.client.get(reverse('support_plans:detail', args=[plan.pk]))
        self.assertContains(res, '取り込み元')
        self.assertContains(res, '計画.pdf')
        self.assertEqual(self.client.get(reverse('support_plans:sheet', args=[plan.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('support_plans:print', args=[plan.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('support_plans:step', args=[plan.pk, 5])).status_code, 200)

    def test_save_draft_with_edits(self):
        res, _ = self.read()
        res = self.client.post(self.url, self.post_data(res, kind='draft', title='第3期 計画', policy='直した方針', consent_date=''))
        plan = SupportPlan.objects.get()
        self.assertEqual((plan.status, plan.current_step, plan.title), (SupportPlan.STATUS_IN_PROGRESS, SupportPlan.STEP_DRAFT, '第3期 計画'))
        self.assertEqual(plan.draft.policy, '直した方針')
        self.assertTrue(plan.is_step_done(1))
        self.assertIsNone(plan.draft.completed_at)
        self.assertEqual(plan.draft.requirements() and [r['done'] for r in plan.draft.requirements()], [True] * 4)
        self.assertEqual(self.client.get(reverse('support_plans:step', args=[plan.pk, 2])).status_code, 200)

    def test_save_needs_kind_and_period(self):
        res, _ = self.read()
        data = self.post_data(res)
        res2 = self.client.post(self.url, data)
        self.assertEqual(res2.status_code, 400)
        self.assertContains(res2, '「実施中」か「原案」かを選んでください', status_code=400)
        self.assertContains(res2, '帰りの支度を自分でする', status_code=400)        # 入れた内容は残る
        res3 = self.client.post(self.url, {**data, 'kind': ['active'], 'period_end': [''], 'w_mon_e': ['16:00']})
        self.assertContains(res3, '計画期間（始まりと終わり）を入れてください', status_code=400)
        self.assertContains(res3, '提供時間（月）', status_code=400)
        self.assertEqual(SupportPlan.objects.count(), 0)

    def test_excel_goes_as_text(self):
        f = xlsx([['個別支援計画書', None], ['長期目標', '自分から気持ちを伝える'], ['作成日', date(2026, 10, 1)]])
        res, ask = self.read(files=[f])
        self.assertEqual(res.status_code, 200)
        text = ask.call_args.args[2][0]['text']
        self.assertIn('【シート：計画】', text)
        self.assertIn('長期目標\t自分から気持ちを伝える', text)
        self.assertIn('2026-10-01', text)
        self.assertEqual(BeneficiaryDocument.objects.get().file_name, '計画.xlsx')

    def test_bad_files(self):
        for files, word in [([SimpleUploadedFile('計画.xls', b'x')], '.xlsx」に保存し直す'),
                            ([SimpleUploadedFile('計画.docx', b'x')], '読み取れません'),
                            ([SimpleUploadedFile('a.pdf', PDF), SimpleUploadedFile('b.pdf', PDF)], 'PDF は 1 回に 1 つ'),
                            ([SimpleUploadedFile('こわれた.xlsx', b'not excel')], '開けませんでした')]:
            res, ask = self.read(files=files)
            self.assertContains(res, word, status_code=400)
            ask.assert_not_called()
        self.assertEqual(BeneficiaryDocument.objects.count(), 0)

    def test_ai_error_keeps_nothing(self):
        with mock.patch('support_plans.importer._ask', side_effect=importer.ReadError('AI での読み取りに失敗しました（529）。')):
            res = self.client.post(self.url, {'action': 'read', 'beneficiary': self.b.pk, 'files': [SimpleUploadedFile('計画.pdf', PDF)]})
        self.assertContains(res, '529', status_code=400)
        self.assertEqual(BeneficiaryDocument.objects.count(), 0)

    def test_other_facility(self):
        other = Facility.objects.create(name='よその施設')
        b2 = Beneficiary.objects.create(facility=other, last_name='よそ', first_name='の子', date_of_birth=date(2016, 5, 1))
        doc = BeneficiaryDocument.objects.create(beneficiary=b2, file=SimpleUploadedFile('x.pdf', PDF), file_name='x.pdf', title=importer.DOC_TITLE)
        self.assertEqual(self.client.post(self.url, {'action': 'save', 'beneficiary': b2.pk, 'kind': 'draft', 'title': 'x'}).status_code, 404)
        res = self.client.post(self.url, {'action': 'save', 'beneficiary': self.b.pk, 'kind': 'draft', 'title': '計画', 'docs': [doc.pk]})
        self.assertEqual(SupportPlan.objects.get().form_extra['import_docs'], [])       # よその子の書類はひも付かない
        self.assertEqual(res.status_code, 302)

    def test_warns_when_active_plan_exists(self):
        SupportPlan.objects.create(facility=self.facility, beneficiary=self.b, title='いまの計画', status=SupportPlan.STATUS_ACTIVE,
                                   current_step=5, created_by=self.user)
        res, _ = self.read()
        self.assertContains(res, '実施中の計画がすでにあります')
