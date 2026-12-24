from django.db import models
from facilities.models import Facility
from beneficiaries.models import Beneficiary


class ScheduledVisit(models.Model):
    """
    利用者の来所予定を1日1レコードで管理する。
    「一括生成」機能では、利用者の登録曜日をもとに1ヶ月分をまとめて作成する。
    """

    STATUS_SCHEDULED = 'scheduled'
    STATUS_ATTENDED  = 'attended'
    STATUS_ABSENT    = 'absent'
    STATUS_TRANSFERRED = 'transferred'
    STATUS_CHOICES = [
        (STATUS_SCHEDULED,   '予定'),
        (STATUS_ATTENDED,    '来所'),
        (STATUS_ABSENT,      '欠席'),
        (STATUS_TRANSFERRED, '振替'),
    ]

    facility    = models.ForeignKey(Facility,    on_delete=models.PROTECT, verbose_name='施設')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE,
                                    related_name='scheduled_visits', verbose_name='利用者')
    date        = models.DateField(verbose_name='来所日')
    status      = models.CharField(max_length=20, choices=STATUS_CHOICES,
                                   default=STATUS_SCHEDULED, verbose_name='状態')
    has_pickup  = models.BooleanField(default=False, verbose_name='送迎あり（迎え）')
    has_dropoff = models.BooleanField(default=False, verbose_name='送迎あり（送り）')
    notes       = models.TextField(blank=True, verbose_name='備考')
    # 実績の時間（2026-11 実績記録票。来た時刻・帰った時刻。日誌の入室・退室時間と同じ事実）
    actual_start = models.TimeField(null=True, blank=True, verbose_name='実績 開始')
    actual_end   = models.TimeField(null=True, blank=True, verbose_name='実績 終了')
    # 実績記録票（2026-12 成の要望）。空なら自動：提供形態は土日祝・学校の長期休みが 2、ほかは 1（schedules/jisseki_rules.py）
    provide_form = models.CharField(max_length=1, blank=True, choices=[('1', '1'), ('2', '2')], verbose_name='提供形態（その日だけ変える）')
    # 送迎：False のあいだは、子どもの設定（送迎なし）どおり往・復とも付く。True なら has_pickup・has_dropoff のとおり
    ride_manual = models.BooleanField(default=False, verbose_name='送迎をその日だけ変えた')
    remark = models.CharField(max_length=100, blank=True, verbose_name='実績記録票の備考')
    # 延長支援加算：空なら時間から自動（基本の時間＋1 時間で 2・＋2 時間で 3）。'0' は付けない、'1'〜'3' はその区分に固定
    extend_manual = models.CharField(max_length=1, blank=True, choices=[('0', 'なし'), ('1', '1'), ('2', '2'), ('3', '3')],
                                     verbose_name='延長支援加算（その日だけ変える）')
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name        = '来所予定'
        verbose_name_plural = '来所予定'
        ordering            = ['date', 'beneficiary__last_name_kana']
        unique_together = [['beneficiary', 'date']]

    def __str__(self):
        return f'{self.date} {self.beneficiary.full_name} ({self.get_status_display()})'


class SchoolHoliday(models.Model):
    """学校の長期休み（夏休み・冬休み・春休みなど）。この期間の来所は、実績記録票の提供形態が 2（休業日）"""
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='school_holidays')
    # 空＝事業所の全員。子どもを入れると、その子だけの休み（学校ごとに日がちがうので。2026-12 成の要望「休業日の設定」）
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, null=True, blank=True,
                                    related_name='school_holidays', verbose_name='利用者（空＝全員）')
    KINDS = ['春休み', '夏休み', '冬休み']          # 子どもごとの設定で選ぶ種別（name に入れる）
    name = models.CharField(max_length=40, blank=True, verbose_name='名前（例：夏休み）')
    start = models.DateField(verbose_name='はじめ')
    end = models.DateField(verbose_name='おわり')

    class Meta:
        verbose_name = '学校の長期休み'
        verbose_name_plural = '学校の長期休み'
        ordering = ['start']

    def __str__(self):
        return f'{self.name or "長期休み"}（{self.start}〜{self.end}）'


class JissekiChildSetting(models.Model):
    """実績記録票の、子どもごとの設定（送迎なし・手帳）"""
    beneficiary = models.OneToOneField(Beneficiary, on_delete=models.CASCADE, related_name='jisseki_setting', verbose_name='利用者')
    no_transport = models.BooleanField(default=False, verbose_name='送迎なし')
    has_handbook = models.BooleanField(default=False, verbose_name='手帳あり（参加費の区分）')

    class Meta:
        verbose_name = '実績記録票の子どもの設定'
        verbose_name_plural = '実績記録票の子どもの設定'


class CalcHours(models.Model):
    """
    算定時間数（子ども・曜日ごと）を手で入れたもの。valid_from の日からこの数。変わるときは新しい日付で足す。
    個別支援計画の別表の提供時間（SupportPlan.form_extra['weekly']）がある曜日は、そちらが先（schedules/jisseki_rules.py）
    """
    WEEKDAYS = [('mon', '月'), ('tue', '火'), ('wed', '水'), ('thu', '木'), ('fri', '金'), ('sat', '土'), ('sun', '日')]
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='calc_hours', verbose_name='利用者')
    valid_from = models.DateField(verbose_name='この日から')
    mon = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name='月')
    tue = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name='火')
    wed = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name='水')
    thu = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name='木')
    fri = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name='金')
    sat = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name='土')
    sun = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name='日')

    class Meta:
        verbose_name = '算定時間数'
        verbose_name_plural = '算定時間数'
        ordering = ['beneficiary', '-valid_from']
        constraints = [models.UniqueConstraint(fields=['beneficiary', 'valid_from'], name='calc_hours_one_per_day')]

    def for_day(self, day):
        return getattr(self, self.WEEKDAYS[day.weekday()][0])


class JissekiSign(models.Model):
    """
    実績記録票の保護者の確認（月ごと）。保護者アプリで、登録した名前をボタンで入れる（2026-12 成の要望）。
    印刷では「保護者等確認欄」にこの名前を出す。作る・消すは schedules/jisseki_rules.py の sign_month・unsign_month
    """
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='jisseki_signs')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='jisseki_signs', verbose_name='利用者')
    year = models.PositiveSmallIntegerField(verbose_name='年')
    month = models.PositiveSmallIntegerField(verbose_name='月')
    name = models.CharField(max_length=40, verbose_name='確認した名前')
    signed_at = models.DateTimeField(auto_now=True, verbose_name='確認した日時')
    account = models.ForeignKey('family.FamilyAccount', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                verbose_name='確認した保護者のアカウント')

    class Meta:
        verbose_name = '実績記録票の保護者の確認'
        verbose_name_plural = '実績記録票の保護者の確認'
        constraints = [models.UniqueConstraint(fields=['beneficiary', 'year', 'month'], name='jisseki_sign_one_per_month')]

    def __str__(self):
        return f'{self.beneficiary} {self.year}/{self.month} {self.name}'


class JissekiDayCheck(models.Model):
    """
    実績記録票の保護者の確認（日ごと。2026-12 成の要望）。保護者アプリで「内容を確認しました」を押したとき、
    そのとき見えていた日の行ごとに 1 件。digest は確認したときの行の中身（jisseki_rules.row_digest）で、
    あとから職員がその日の時間・送迎・備考などを変えると digest が合わなくなり、その日は「未確認」に戻る。
    作るのは schedules/jisseki_rules.py の check_days、確認ずみかは with_checks
    """
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='jisseki_day_checks')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='jisseki_day_checks', verbose_name='利用者')
    date = models.DateField(verbose_name='日付')
    name = models.CharField(max_length=40, verbose_name='確認した名前')
    digest = models.CharField(max_length=64, verbose_name='確認したときの行の中身（要約）')
    checked_at = models.DateTimeField(auto_now=True, verbose_name='確認した日時')
    account = models.ForeignKey('family.FamilyAccount', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                verbose_name='確認した保護者のアカウント')

    class Meta:
        verbose_name = '実績記録票の保護者の確認（日ごと）'
        verbose_name_plural = '実績記録票の保護者の確認（日ごと）'
        constraints = [models.UniqueConstraint(fields=['beneficiary', 'date'], name='jisseki_day_check_one_per_day')]

    def __str__(self):
        return f'{self.beneficiary} {self.date} {self.name}'
