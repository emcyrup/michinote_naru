"""連絡帳（2026-11-25 成の要望）：保護者からの文は連絡帳を送るまで出し続ける・3 つの書き方（メモから AI／評価して AI／自由に）"""
import datetime
import json
from unittest import mock

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from schedules.models import ScheduledVisit

from . import services
from .models import ContactBook, ParentNote
from .tests import Base


@override_settings(ANTHROPIC_API_KEY='test-key')
class BookWritingTests(Base):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.yesterday = self.today - datetime.timedelta(days=1)
        self.sc = self.client_class()
        self.sc.force_login(self.staff)
        ScheduledVisit.objects.create(facility=self.f, beneficiary=self.taro, date=self.today)
        self.edit = reverse('family:staff_book_edit', args=[self.taro.pk]) + f'?date={self.today.isoformat()}'
        self.ai = reverse('family:staff_book_ai', args=[self.taro.pk]) + f'?date={self.today.isoformat()}'

    def test_parent_note_stays_until_a_book_is_sent(self):
        ParentNote.objects.create(facility=self.f, beneficiary=self.taro, date=self.yesterday, body='きのうは寝不足です', sender_name='見本 母')
        html = self.sc.get(self.edit).content.decode()
        self.assertIn('きのうは寝不足です', html)                                    # ほかの日の文も、返すまで出る
        self.assertIn('の分（まだ連絡帳を返していません）', html)
        lst = self.sc.get(reverse('family:staff_book') + f'?date={self.today.isoformat()}').content.decode()
        self.assertIn('保護者より', lst)
        # 連絡帳を送ると、ほかの日の文は出なくなる（その日の文はいつも出る）
        with mock.patch('family.services.notify_book', return_value=(0, [])):
            self.sc.post(reverse('family:staff_book_edit', args=[self.taro.pk]),
                         {'date': self.today.isoformat(), 'body': '元気に過ごしました', 'action': 'send'})
        self.assertNotIn('きのうは寝不足です', self.sc.get(self.edit).content.decode())
        self.assertEqual(services.pending_note_children(self.f), {})
        ParentNote.objects.create(facility=self.f, beneficiary=self.taro, date=self.today, body='きょうの分です')
        self.assertIn('きょうの分です', self.sc.get(self.edit).content.decode())

    def test_three_ways_to_write(self):
        html = self.sc.get(self.edit).content.decode()
        for text in ('メモ書きから文章作成', '評価して文章作成', '文章作成', 'AI で文にする', '観点を出す'):
            self.assertIn(text, html)
        # メモから：名前は AI に渡さず、{名前} を「〇〇さん」に置き換える
        with mock.patch('ai_assist.quick.ask_ai', return_value=('{名前}は公園ですべり台を何回も楽しみました。', None)) as ask:
            res = self.sc.post(self.ai, json.dumps({'action': 'write', 'memo': '公園 すべり台 何回も'}), content_type='application/json')
        self.assertEqual(res.json()['result'], '太郎さんは公園ですべり台を何回も楽しみました。')
        self.assertNotIn('太郎', ask.call_args[0][1])
        # 評価して：活動 → 観点 → はい／いいえ → 文
        with mock.patch('ai_assist.quick.ask_ai', return_value=('{"viewpoints": ["順番を待てた", "最後まで参加できた"]}', None)):
            res = self.sc.post(self.ai, json.dumps({'action': 'viewpoints', 'activity': 'クッキー作り'}), content_type='application/json')
        self.assertEqual([p['text'] for p in res.json()['viewpoints']], ['順番を待てた', '最後まで参加できた'])
        with mock.patch('ai_assist.quick.ask_ai', return_value=('{名前}さんはクッキー作りで順番を待てました。', None)) as ask:
            res = self.sc.post(self.ai, json.dumps({'action': 'write', 'activity': 'クッキー作り', 'viewpoints': [
                {'text': '順番を待てた', 'answer': 'yes'}, {'text': '最後まで参加できた', 'answer': 'no'}]}), content_type='application/json')
        self.assertEqual(res.json()['result'], '太郎さんはクッキー作りで順番を待てました。')
        prompt = ask.call_args[0][1]
        self.assertIn('順番を待てた → はい', prompt)
        self.assertIn('最後まで参加できた → いいえ', prompt)
        # 空のとき・よその事業所
        self.assertEqual(self.sc.post(self.ai, json.dumps({'action': 'write'}), content_type='application/json').status_code, 400)
        self.assertEqual(self.sc.post(self.ai, json.dumps({'action': 'viewpoints'}), content_type='application/json').status_code, 400)
        other = type(self.staff).objects.create_user('other_book', password='pw12345678', facility=self.other)
        c = self.client_class()
        c.force_login(other)
        self.assertEqual(c.post(self.ai, json.dumps({'action': 'write', 'memo': 'x'}), content_type='application/json').status_code, 404)
        self.assertFalse(ContactBook.objects.exists())                                 # AI は文を作るだけ（保存・送信はしない）


class StyleRulesTests(Base):
    """施設設定の「文章の決まり」（ai_assist/style.py）：AI の指示の最後に足す。空なら何も足さない"""

    def test_rules_text_and_forbidden(self):
        from ai_assist import style
        self.assertEqual(style.rules_text(self.f), '')
        self.assertEqual(style.rules_text(None), '')
        self.f.ai_tone_instruction = 'です・ます調で書いてください'
        self.f.ai_extra_instruction = '専門用語を避けてください'
        self.f.ai_style_rules = '前向きに書く'
        self.f.ai_forbidden_words = '問題行動→気になる行動\nパニック'
        self.f.ai_good_examples = 'きょうは最後まで座れました。'
        self.f.ai_bad_examples = '指示に従えなかった。'
        text = style.rules_text(self.f)
        for part in ('【文章スタイル指定', '文章のトーン・文体：です・ます調で書いてください', '専門用語を避けてください', '書き方の決まり', '- 前向きに書く', '- 問題行動→気になる行動', '良い例', '悪い例'):
            self.assertIn(part, text)
        self.assertEqual(style.forbidden_found(self.f, '問題行動とパニックが無かった'), ['問題行動', 'パニック'])
        self.assertEqual(style.forbidden_found(self.f, '楽しく過ごした'), [])

    def test_saved_in_settings_and_sent_to_the_book_ai(self):
        from . import book_ai
        sc = self.client_class()
        sc.force_login(self.staff)
        url = reverse('facilities:settings')
        html = sc.get(url).content.decode()
        for part in ('AI 文章スタイル設定', 'name="ai_tone_instruction"', 'name="ai_extra_instruction"', 'name="ai_forbidden_words"', 'name="ai_style_rules"'):
            self.assertIn(part, html)
        sc.post(reverse('facilities:feature_settings'), {'style_form': '1', 'home_icons': 'on', 'use_family_page': 'on',
                      'journal_sections': ['observation'], 'ai_style_rules': '短い文で書く\r\nやさしい言葉で', 'ai_forbidden_words': 'できなかった',
                      'ai_tone_instruction': '体言止めで書いてください', 'ai_extra_instruction': '強みを前向きに',
                      'ai_good_examples': '', 'ai_bad_examples': ''})
        self.f.refresh_from_db()
        self.assertEqual(self.f.ai_style_rules, '短い文で書く\nやさしい言葉で')
        self.taro.refresh_from_db()
        with mock.patch('ai_assist.quick.ask_ai', return_value=('{名前}は楽しみました。', None)) as ask:
            book_ai.write(self.taro, memo='公園')
        self.assertEqual((self.f.ai_tone_instruction, self.f.ai_extra_instruction), ('体言止めで書いてください', '強みを前向きに'))
        self.assertIn('- 短い文で書く', ask.call_args[0][0])
        self.assertIn('文章のトーン・文体：体言止めで書いてください', ask.call_args[0][0])
        self.assertIn('- できなかった', ask.call_args[0][0])
        # 決まりが空なら、指示はいままでどおり
        self.f.ai_style_rules = self.f.ai_forbidden_words = self.f.ai_tone_instruction = self.f.ai_extra_instruction = ''
        self.f.save()
        self.taro.refresh_from_db()
        with mock.patch('ai_assist.quick.ask_ai', return_value=('{名前}は楽しみました。', None)) as ask:
            book_ai.write(self.taro, memo='公園')
        self.assertEqual(ask.call_args[0][0], book_ai.BOOK_PROMPT)


class MenuYoteiTests(Base):
    """アイコンのホームの事業所：メニューの「予定」は、ホームの「予定」と同じ画面（行事と利用日のカレンダー）"""

    def test_menu_yotei_matches_home(self):
        self.f.home_icons = self.f.use_schedule = True
        self.f.save()
        sc = self.client_class()
        sc.force_login(self.staff)
        html = sc.get(reverse('facilities:home_icons')).content.decode()
        cal = reverse('family:staff_calendar')
        self.assertIn(f'class="sidebar-nav-item " href="{cal}"', html)
        self.assertNotIn(f'href="{reverse("schedules:calendar")}"', html)
        self.assertNotIn('行事・利用日申請', html)
        self.assertIn('sidebar-nav-item active" href="' + cal, sc.get(cal).content.decode())
