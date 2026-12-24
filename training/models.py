"""
職員の研修（2026-12 成の要望）。研修の種類と実施の月を年度ごとに登録し、だれが受けたかを記録する。

- Training：研修 1 件（年度・実施月・名前・やり方・動画や外部ページのリンク・内容）
- TrainingAttendance：職員 1 人が受けた記録（受けた日・感想やメモ）。1 つの研修に 1 人 1 件
研修は、動画を見るほか、外部の講義に出る・職員どうしで話し合う形もある。
"""
import datetime

from django.conf import settings
from django.db import models

from facilities.models import Facility


def fiscal_year(day=None):
    """年度（4 月はじまり）。2027 年 1 月は 2026 年度"""
    day = day or datetime.date.today()
    return day.year if day.month >= 4 else day.year - 1


FISCAL_MONTHS = [4, 5, 6, 7, 8, 9, 10, 11, 12, 1, 2, 3]


class Training(models.Model):
    METHOD_VIDEO, METHOD_EXTERNAL, METHOD_TALK, METHOD_OTHER = 'video', 'external', 'talk', 'other'
    METHOD_CHOICES = [(METHOD_VIDEO, '動画を見る'), (METHOD_EXTERNAL, '外部の講義・研修に出る'),
                      (METHOD_TALK, '職員どうしで話し合う'), (METHOD_OTHER, 'そのほか')]
    TITLE_MAX, NOTE_MAX = 80, 2000

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='trainings')
    year = models.PositiveSmallIntegerField(verbose_name='年度')
    month = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name='実施する月')
    title = models.CharField(max_length=TITLE_MAX, verbose_name='研修の名前')
    method = models.CharField(max_length=10, choices=METHOD_CHOICES, default=METHOD_VIDEO, verbose_name='やり方')
    url = models.URLField(max_length=500, blank=True, verbose_name='動画・外部ページのリンク')
    note = models.TextField(blank=True, verbose_name='内容・ねらい・メモ')
    held_on = models.DateField(null=True, blank=True, verbose_name='実施した日（みんなで行ったとき）')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '研修'
        verbose_name_plural = '研修'
        ordering = ['year', 'pk']
        indexes = [models.Index(fields=['facility', 'year'], name='training_year')]

    def __str__(self):
        return f'{self.year}年度 {self.title}'

    @property
    def month_order(self):
        """年度の中の並び（4 月が先、3 月が最後。月が決まっていないものは最後）"""
        return FISCAL_MONTHS.index(self.month) if self.month in FISCAL_MONTHS else 99


class TrainingAttendance(models.Model):
    NOTE_MAX = 1000

    training = models.ForeignKey(Training, on_delete=models.CASCADE, related_name='attendances')
    staff = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='training_attendances', verbose_name='職員')
    attended_on = models.DateField(verbose_name='受けた日')
    note = models.TextField(blank=True, verbose_name='感想・学んだこと')
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                    verbose_name='記録した人')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '研修の受講'
        verbose_name_plural = '研修の受講'
        constraints = [models.UniqueConstraint(fields=['training', 'staff'], name='training_one_per_staff')]

    def __str__(self):
        return f'{self.training} {self.staff}'
