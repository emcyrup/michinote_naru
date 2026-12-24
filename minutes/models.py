"""
議事録。会議・打ち合わせ・面談などで話したことを音声入力で残し、AI で見出しと箇条書きに整理する。
利用者（児童）には、保存先に面談・担当者会議を選んだときだけ結びつける（2026-12 成）。件数の上限は設けず、すべて残す（消すのは職員が一覧から。2026-11-06 ゆあーず）。
"""
from django.db import models

from facilities.models import Facility

KEEP = 10   # 議事録の画面の右の「履歴」に出す件数（残す件数の上限ではない。全件は「一覧」で見る）
LIST_PER_PAGE = 50


class Minutes(models.Model):
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='minutes')
    title = models.CharField(max_length=100, verbose_name='件名')
    held_on = models.DateField(verbose_name='日付')
    transcript = models.TextField(blank=True, verbose_name='話した内容（文字起こし・メモ）')
    summary = models.TextField(blank=True, verbose_name='議事録（整理したもの）')
    # 保存先（2026-12 成の要望）：保存するときに、面談・担当者会議（だれの）／研修（何の）を選ぶ。選ばなければ、分けない議事録
    KIND_NONE, KIND_INTERVIEW, KIND_MEETING, KIND_TRAINING = '', 'interview', 'meeting', 'training'
    KIND_CHOICES = [(KIND_NONE, '議事録（分けない）'), (KIND_INTERVIEW, '面談'), (KIND_MEETING, '担当者会議'), (KIND_TRAINING, '研修')]
    CHILD_KINDS = (KIND_INTERVIEW, KIND_MEETING)       # 「だれの」を選ぶ保存先
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, blank=True, default='', verbose_name='保存先')
    beneficiary = models.ForeignKey('beneficiaries.Beneficiary', on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='minutes_about', verbose_name='だれの（面談・担当者会議）')
    topic = models.CharField(max_length=100, blank=True, verbose_name='何の（研修）')
    created_by = models.ForeignKey('accounts.StaffAccount', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', verbose_name='作成者')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '議事録'
        verbose_name_plural = '議事録'
        ordering = ['-created_at', '-pk']

    def __str__(self):
        return f'{self.held_on} {self.title}'

    @property
    def dest_label(self):
        """保存先の短い表示（面談：見本 太郎 さん／研修：虐待防止）。分けない議事録は空"""
        if not self.kind:
            return ''
        name = self.get_kind_display()
        if self.kind in self.CHILD_KINDS:
            return f'{name}：{self.beneficiary.full_name} さん' if self.beneficiary_id else name
        return f'{name}：{self.topic}' if self.topic else name

