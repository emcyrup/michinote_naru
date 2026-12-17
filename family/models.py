"""
保護者ページ（公式 LINE から開く、保護者向けの画面）。2026-11 事業所「成」の要望。

保護者のアカウント（ID・パスワード）は作らない。公式 LINE につないだ保護者（Guardian.line_user_id）ごとに、
開くためのリンク（合い言葉つき）を 1 つ持つ。リンクを開くと、その端末に入場の印（セッション）が付き、
以後は合い言葉なしのアドレス（/family/）で使う。きょうだいは同じ LINE の人として 1 つのリンクでまとめて見られる。
"""
import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone

from beneficiaries.models import Beneficiary
from facilities.models import Facility
from facilities.uploads import book_photo_upload_to


def _new_token():
    # 43 文字（256 ビット）。当て推量では開けない長さ
    return secrets.token_urlsafe(32)


class FamilyAccess(models.Model):
    """保護者（LINE の 1 人）が保護者ページを開くためのリンク"""
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='family_accesses')
    line_user_id = models.CharField(max_length=100, verbose_name='LINE User ID')
    token = models.CharField(max_length=64, unique=True, default=_new_token, verbose_name='リンクの合い言葉')
    created_at = models.DateTimeField(auto_now_add=True)
    rotated_at = models.DateTimeField(null=True, blank=True, verbose_name='リンクを作り直した日時')
    last_used_at = models.DateTimeField(null=True, blank=True, verbose_name='最後に開いた日時')

    class Meta:
        verbose_name = '保護者ページのリンク'
        verbose_name_plural = '保護者ページのリンク'
        constraints = [models.UniqueConstraint(fields=['facility', 'line_user_id'], name='family_access_one_per_line_user')]

    def __str__(self):
        return f'{self.facility} の保護者ページ（{self.line_user_id[:6]}…）'

    def rotate(self):
        """リンクを作り直す（前のリンクは開けなくなる。開いたままの端末も次の操作で入り直しになる）"""
        self.token = _new_token()
        self.rotated_at = timezone.now()
        self.save(update_fields=['token', 'rotated_at'])
        return self


class FamilyAccount(models.Model):
    """
    保護者アプリ（別アプリ。メールアドレスとパスワードで入る）のアカウント。1 人の保護者に 1 つ。
    職員が、利用者の画面の保護者の欄から作る（保護者のメールアドレスを使う）。パスワードは保護者が設定用のリンクから決める。

    子どもとの結びつきは FamilyAccountLink（アカウント ↔ 保護者の記録 beneficiaries.Guardian）。
    保護者の記録は子どもごとに 1 件なので、きょうだいがいる保護者は 1 つのアカウントに複数の記録が付く。
    父と母は、それぞれのメールアドレスで別のアカウントにする。
    使い方は family/accounts.py（作る・入る・パスワード・子どもの一覧）。
    """
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='family_accounts')
    email = models.EmailField(verbose_name='メールアドレス（小文字で持つ）')
    password = models.CharField(max_length=128, verbose_name='パスワード（ハッシュ）')
    is_active = models.BooleanField(default=True, verbose_name='使える')
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', verbose_name='作った職員')
    invited_at = models.DateTimeField(null=True, blank=True, verbose_name='設定用のリンクを最後に出した日時')
    password_set_at = models.DateTimeField(null=True, blank=True, verbose_name='パスワードを決めた日時')
    last_login_at = models.DateTimeField(null=True, blank=True, verbose_name='最後に入った日時')
    failed_count = models.PositiveSmallIntegerField(default=0, verbose_name='続けてまちがえた回数')
    locked_until = models.DateTimeField(null=True, blank=True, verbose_name='この時刻まで入れない')
    # パスワード設定のリンクの版。リンクを出し直す・止めるたびに進めて、前のリンクを使えなくする
    link_version = models.PositiveIntegerField(default=0, verbose_name='設定用のリンクの版')

    class Meta:
        verbose_name = '保護者アプリのアカウント'
        verbose_name_plural = '保護者アプリのアカウント'
        constraints = [models.UniqueConstraint(fields=['facility', 'email'], name='family_account_email_per_facility')]

    def __str__(self):
        return f'{self.facility} の保護者アカウント（{self.pk}）'

    @property
    def has_password(self):
        from django.contrib.auth.hashers import is_password_usable
        return bool(self.password) and is_password_usable(self.password)

    @property
    def is_locked(self):
        return self.locked_until is not None and self.locked_until > timezone.now()


class FamilyAccountLink(models.Model):
    """保護者アプリのアカウントと、保護者の記録（子どもごとに 1 件）の結びつき。保護者の記録 1 件にアカウントは 1 つまで"""
    account = models.ForeignKey(FamilyAccount, on_delete=models.CASCADE, related_name='links')
    guardian = models.OneToOneField('beneficiaries.Guardian', on_delete=models.CASCADE, related_name='family_link',
                                    verbose_name='保護者')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = '保護者アカウントと保護者の結びつき'
        verbose_name_plural = '保護者アカウントと保護者の結びつき'

    def __str__(self):
        return f'アカウント {self.account_id} ↔ 保護者 {self.guardian_id}'


class FamilyMessage(models.Model):
    """
    保護者からの連絡（欠席連絡・その他の連絡）。1 件が「1 人の子の 1 日ぶん」。
    保護者が複数の日を選んで送ったときは、日ごとに 1 件ずつ作る（職員は日ごとの画面で確認する）。

    職員の画面「保護者からの連絡」での出し方：
      - 連絡の対象日（target_date）のページに赤い字で出す
      - 先の日付の連絡は、まず届いた日（sent_on）のページに黒い字で出し、職員が「確認」を押すと対象日のページへ移る
      - 欠席連絡は、確認したときにその日の来所予定を「欠席」にする（日ごとの一覧で下にグレーで出る）
    """
    KIND_ABSENCE = 'absence'
    KIND_OTHER = 'other'
    KIND_CHOICES = [(KIND_ABSENCE, '欠席連絡'), (KIND_OTHER, 'その他の連絡')]
    REASON_SICK = 'sick'
    REASON_PERSONAL = 'personal'
    REASON_CHOICES = [(REASON_SICK, '病欠'), (REASON_PERSONAL, '都合欠')]
    VIA_PAGE = 'page'
    VIA_LINE = 'line'
    VIA_CHOICES = [(VIA_PAGE, '保護者ページ'), (VIA_LINE, 'LINE のトーク')]
    BODY_MAX = 1000

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='family_messages')
    # LINE のトークに直接書かれた連絡は、どの子のことか分からないので空のことがある（きょうだいがいる家庭）
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, null=True, blank=True,
                                    related_name='family_messages', verbose_name='利用者')
    line_user_id = models.CharField(max_length=100, blank=True, verbose_name='送った人の LINE User ID')
    sender_name = models.CharField(max_length=120, blank=True, verbose_name='送った保護者')
    account = models.ForeignKey('family.FamilyAccount', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+', verbose_name='送った保護者のアカウント（保護者アプリから）')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, verbose_name='種類')
    via = models.CharField(max_length=10, choices=VIA_CHOICES, default=VIA_PAGE, verbose_name='届き方')
    target_date = models.DateField(verbose_name='連絡の対象日')
    reason = models.CharField(max_length=10, choices=REASON_CHOICES, blank=True, verbose_name='欠席の理由')
    body = models.TextField(blank=True, verbose_name='内容')
    sent_on = models.DateField(verbose_name='届いた日')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='届いた日時')
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name='職員が確認した日時')
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='+', verbose_name='確認した職員')
    # 欠席連絡を確認して来所予定を「欠席」に変えたとき、変える前の状態（確認を取り消すときに戻す）。変えていなければ空
    visit_prev_status = models.CharField(max_length=20, blank=True, verbose_name='確認の前の来所予定の状態')

    class Meta:
        verbose_name = '保護者からの連絡'
        verbose_name_plural = '保護者からの連絡'
        ordering = ['created_at', 'pk']
        indexes = [
            models.Index(fields=['facility', 'target_date'], name='family_msg_target'),
            models.Index(fields=['facility', 'sent_on'], name='family_msg_sent'),
            models.Index(fields=['facility', 'confirmed_at'], name='family_msg_confirmed'),
        ]

    def __str__(self):
        return f'{self.target_date} {self.get_kind_display()}（{self.beneficiary or self.sender_name}）'

    @property
    def is_confirmed(self):
        return self.confirmed_at is not None

    @property
    def is_absence(self):
        return self.kind == self.KIND_ABSENCE

    @property
    def is_future_when_sent(self):
        """届いた日より先の日付の連絡か"""
        return self.target_date > self.sent_on

    @property
    def note(self):
        """保護者が書いた文（備考）。アプリが入れた決まり文句（利用日申請の都合欠）は出さない"""
        return '' if self.body in self.AUTO_BODIES else self.body

    # アプリが自動で入れる文（family.yotei.PERSONAL_OFF_BODY と同じ）
    AUTO_BODIES = ('利用日申請で「都合欠」を選びました',)

    @property
    def title(self):
        """一覧に出す短い見出し（欠席：病欠／その他の連絡）"""
        if self.is_absence:
            return f'欠席（{self.get_reason_display()}）' if self.reason else '欠席'
        return 'LINE のトークから' if self.via == self.VIA_LINE else 'その他の連絡'


class ContactBook(models.Model):
    """
    連絡帳（事業所より）。1 件が「1 人の子の 1 日ぶん」。
    職員が書いて「送信」すると保護者ページの「連絡帳（事業所名）より」に出る。下書きのあいだは保護者には見えない。
    保護者がその日の連絡帳を開くと read_at が入り、職員の一覧に「確認済み」と出る。
    日誌（records.DailyRecord）とは別のもの（日誌は事業所の中の記録。連絡帳は保護者に見せる文）。
    """
    STATUS_DRAFT = 'draft'
    STATUS_SENT = 'sent'
    STATUS_CHOICES = [(STATUS_DRAFT, '下書き'), (STATUS_SENT, '送信済み')]
    BODY_MAX = 2000

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='contact_books')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='contact_books', verbose_name='利用者')
    date = models.DateField(verbose_name='日付')
    body = models.TextField(blank=True, verbose_name='内容')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, verbose_name='状態')
    sent_at = models.DateTimeField(null=True, blank=True, verbose_name='送信した日時')
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+', verbose_name='送信した職員')
    read_at = models.DateTimeField(null=True, blank=True, verbose_name='保護者が確認した日時')
    read_by = models.CharField(max_length=120, blank=True, verbose_name='確認した保護者')
    line_notified = models.BooleanField(default=False, verbose_name='LINE で知らせた')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', verbose_name='最後に書いた職員')

    class Meta:
        verbose_name = '連絡帳（事業所より）'
        verbose_name_plural = '連絡帳（事業所より）'
        constraints = [models.UniqueConstraint(fields=['beneficiary', 'date'], name='contact_book_one_per_day')]
        indexes = [models.Index(fields=['facility', 'date'], name='contact_book_day')]

    def __str__(self):
        return f'{self.date} {self.beneficiary}（{self.get_status_display()}）'

    @property
    def is_sent(self):
        return self.status == self.STATUS_SENT

    @property
    def is_read(self):
        return self.read_at is not None


class ContactBookPhoto(models.Model):
    """
    連絡帳（事業所より）に付ける写真。1 件の連絡帳に 3 枚まで（services.BOOK_PHOTO_MAX）。
    職員の画面で切り取り・スタンプ（名札などを隠す）をしてから送られてくる。保存のときに JPEG に作り直し、撮影場所などの情報は落とす。
    保護者に見えるのは、連絡帳と同じく送信済みのものだけ。
    """
    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='+')
    book = models.ForeignKey(ContactBook, on_delete=models.CASCADE, related_name='photos', verbose_name='連絡帳')
    image = models.ImageField(upload_to=book_photo_upload_to, verbose_name='写真')
    order = models.PositiveSmallIntegerField(default=0, verbose_name='並び順')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = '連絡帳の写真'
        verbose_name_plural = '連絡帳の写真'
        ordering = ['order', 'pk']

    def __str__(self):
        return f'{self.book} 写真{self.order + 1}'


class ParentNote(models.Model):
    """
    連絡帳（保護者より）。保護者が、その日の子どもの様子・伝えたいことを書いて送る（1 日に何回送ってもよい）。
    職員は、連絡帳を書く画面でその日のぶんを読む。確認の返事が要る連絡（欠席・お迎えの変更など）は FamilyMessage のほう。
    """
    BODY_MAX = 1000

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='parent_notes')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='parent_notes', verbose_name='利用者')
    date = models.DateField(verbose_name='日付')
    body = models.TextField(verbose_name='内容')
    line_user_id = models.CharField(max_length=100, blank=True, verbose_name='送った人の LINE User ID')
    sender_name = models.CharField(max_length=120, blank=True, verbose_name='送った保護者')
    account = models.ForeignKey('family.FamilyAccount', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+', verbose_name='送った保護者のアカウント（保護者アプリから）')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='送った日時')

    class Meta:
        verbose_name = '連絡帳（保護者より）'
        verbose_name_plural = '連絡帳（保護者より）'
        ordering = ['created_at', 'pk']
        indexes = [models.Index(fields=['facility', 'date'], name='parent_note_day'),
                   models.Index(fields=['beneficiary', 'date'], name='parent_note_child_day')]

    def __str__(self):
        return f'{self.date} {self.beneficiary}（保護者より）'


class DayEvent(models.Model):
    """
    予定のカレンダーの予定 1 件（休業日・活動の予定・お出かけ先）。職員が入れ、保護者ページにも同じものが出る。
    title は日付の下に出す短い文。detail は日付を押したときに出す詳しい内容（持ち物・参加費など）。

    見せる相手（2026-11-22）：groups が空なら全員。グループ（お知らせと同じ NoticeGroup）を選ぶと、そのグループの子の保護者にだけ出る。
    小学生と未就学で活動の内容が違う日のために、同じ日に複数の予定を持てる（order の順。1 日に MAX_PER_DAY 件まで）。
    休業日（is_closed）は日ごとの印で、その日のどれか 1 件に付いていれば休業日。読み書きは family/yotei.py を通す。
    """
    TITLE_MAX = 40
    DETAIL_MAX = 1000
    MAX_PER_DAY = 4

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='day_events')
    date = models.DateField(verbose_name='日付')
    order = models.PositiveSmallIntegerField(default=0, verbose_name='その日の中の並び')
    groups = models.ManyToManyField('family.NoticeGroup', blank=True, related_name='day_events',
                                    verbose_name='見せるグループ（空なら全員）')
    title = models.CharField(max_length=TITLE_MAX, blank=True, verbose_name='予定（日付の下に出す）')
    is_closed = models.BooleanField(default=False, verbose_name='休業日')
    detail = models.TextField(blank=True, verbose_name='詳しい内容（持ち物・参加費など）')
    # 参加費（円）。実績記録票の備考に「参加費◯円」として入る。子どもの区分（未就学か・手帳の有無）で選ぶ
    FEE_CHOICES = [('fee_pre_book', '未就学・手帳あり'), ('fee_pre', '未就学・手帳なし'),
                   ('fee_school_book', '小学生以上・手帳あり'), ('fee_school', '小学生以上・手帳なし')]
    FEE_FIELDS = [k for k, _ in FEE_CHOICES]
    fee_pre_book = models.PositiveIntegerField(null=True, blank=True, verbose_name='参加費（未就学・手帳あり）')
    fee_pre = models.PositiveIntegerField(null=True, blank=True, verbose_name='参加費（未就学・手帳なし）')
    fee_school_book = models.PositiveIntegerField(null=True, blank=True, verbose_name='参加費（小学生以上・手帳あり）')
    fee_school = models.PositiveIntegerField(null=True, blank=True, verbose_name='参加費（小学生以上・手帳なし）')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', verbose_name='最後に書いた職員')

    @property
    def fee_values(self):
        return tuple(getattr(self, f) for f in self.FEE_FIELDS)

    @property
    def has_fee(self):
        return any(self.fee_values)

    class Meta:
        verbose_name = '予定（カレンダー）'
        verbose_name_plural = '予定（カレンダー）'
        ordering = ['date', 'order', 'pk']
        indexes = [models.Index(fields=['facility', 'date'], name='day_event_day')]

    def __str__(self):
        return f'{self.date} {"休業日 " if self.is_closed else ""}{self.title}'

    @property
    def label(self):
        """日付の下に出す文（休業日で予定の文が無ければ「休業日」）"""
        return self.title or ('休業日' if self.is_closed else '')

    @property
    def group_list(self):
        """見せるグループ（名前の順）。prefetch_related('groups') してあれば、その結果を使う"""
        return sorted(self.groups.all(), key=lambda g: (g.name, g.pk))

    @property
    def audience(self):
        """見せる相手を短く（全員／グループの名前）"""
        names = [g.name for g in self.group_list]
        return '・'.join(names) if names else '全員'

    @property
    def for_everyone(self):
        return not self.group_list


class UseRequest(models.Model):
    """
    利用日申請。保護者が保護者ページのカレンダーから送る。職員が代わりに入れることもある（口頭・紙で受けたとき）。
    申請した日は、そのまま来所予定（schedules.ScheduledVisit）になり、実績記録票にも出る。これはその控え（だれが・いつ）。
    """
    VIA_PARENT = 'parent'
    VIA_STAFF = 'staff'
    VIA_CHOICES = [(VIA_PARENT, '保護者ページ'), (VIA_STAFF, '職員が代わりに')]

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='use_requests')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='use_requests', verbose_name='利用者')
    date = models.DateField(verbose_name='利用する日')
    via = models.CharField(max_length=10, choices=VIA_CHOICES, default=VIA_PARENT, verbose_name='申請のしかた')
    line_user_id = models.CharField(max_length=100, blank=True, verbose_name='送った人の LINE User ID')
    sender_name = models.CharField(max_length=120, blank=True, verbose_name='申請した保護者')
    account = models.ForeignKey('family.FamilyAccount', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+', verbose_name='送った保護者のアカウント（保護者アプリから）')
    staff = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='+', verbose_name='代わりに入れた職員')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='申請した日時')
    seen_at = models.DateTimeField(null=True, blank=True, verbose_name='職員が確認した日時')
    seen_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+', verbose_name='確認した職員')

    class Meta:
        verbose_name = '利用日申請'
        verbose_name_plural = '利用日申請'
        ordering = ['date', 'pk']
        indexes = [models.Index(fields=['facility', 'seen_at'], name='use_request_unseen'),
                   models.Index(fields=['beneficiary', 'date'], name='use_request_child_day')]

    def __str__(self):
        return f'{self.date} {self.beneficiary}（{self.get_via_display()}）'


class NoticeGroup(models.Model):
    """お知らせの配信先のグループ（職員が自由に作る。例：低学年・土曜の利用・送迎あり）"""
    NAME_MAX = 30

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='notice_groups')
    name = models.CharField(max_length=NAME_MAX, verbose_name='グループの名前')
    members = models.ManyToManyField(Beneficiary, blank=True, related_name='notice_groups', verbose_name='入っている子')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'お知らせのグループ'
        verbose_name_plural = 'お知らせのグループ'
        ordering = ['name', 'pk']
        constraints = [models.UniqueConstraint(fields=['facility', 'name'], name='notice_group_name')]

    def __str__(self):
        return self.name


class Notice(models.Model):
    """
    お知らせ（事業所から保護者へ）。職員が、題・配信先・本文を書いて「送信」すると、宛先の子の保護者ページ「お知らせ」に出る。
    下書きのあいだは保護者には見えない。宛先は送信したときに NoticeRecipient に控える（あとでグループを変えても、送った相手は変わらない）。
    """
    STATUS_DRAFT = 'draft'
    STATUS_SENT = 'sent'
    STATUS_CHOICES = [(STATUS_DRAFT, '下書き'), (STATUS_SENT, '送信済み')]
    TARGET_ALL = 'all'
    TARGET_GROUP = 'group'
    TARGET_CHILDREN = 'children'
    TARGET_CHOICES = [(TARGET_ALL, '全員'), (TARGET_GROUP, 'グループ'), (TARGET_CHILDREN, '児童個別')]
    TITLE_MAX = 60
    BODY_MAX = 3000

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='notices')
    title = models.CharField(max_length=TITLE_MAX, blank=True, verbose_name='タイトル')
    body = models.TextField(blank=True, verbose_name='本文')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, verbose_name='状態')
    target_kind = models.CharField(max_length=10, choices=TARGET_CHOICES, default=TARGET_ALL, verbose_name='配信先')
    group = models.ForeignKey(NoticeGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name='notices',
                              verbose_name='配信先のグループ')
    children = models.ManyToManyField(Beneficiary, blank=True, related_name='notice_drafts', verbose_name='配信先の子（児童個別）')
    target_label = models.CharField(max_length=120, blank=True, verbose_name='配信先（送信したときの控え）')
    line_count = models.PositiveIntegerField(default=0, verbose_name='LINE で知らせた人数')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', verbose_name='書いた職員')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    sent_at = models.DateTimeField(null=True, blank=True, verbose_name='送信した日時')
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+', verbose_name='送信した職員')

    class Meta:
        verbose_name = 'お知らせ'
        verbose_name_plural = 'お知らせ'
        ordering = ['-sent_at', '-updated_at', '-pk']
        indexes = [models.Index(fields=['facility', 'status'], name='notice_facility_status')]

    def __str__(self):
        return f'{self.title or "（題なし）"}（{self.get_status_display()}）'

    @property
    def is_sent(self):
        return self.status == self.STATUS_SENT


class NoticeRecipient(models.Model):
    """お知らせの宛先（子どもごと）。保護者がお知らせの画面を開くと read_at が入る"""
    notice = models.ForeignKey(Notice, on_delete=models.CASCADE, related_name='recipients')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='notices_received', verbose_name='利用者')
    read_at = models.DateTimeField(null=True, blank=True, verbose_name='保護者が読んだ日時')
    read_by = models.CharField(max_length=120, blank=True, verbose_name='読んだ保護者')

    class Meta:
        verbose_name = 'お知らせの宛先'
        verbose_name_plural = 'お知らせの宛先'
        constraints = [models.UniqueConstraint(fields=['notice', 'beneficiary'], name='notice_recipient_once')]
        indexes = [models.Index(fields=['beneficiary', 'read_at'], name='notice_recipient_unread')]

    def __str__(self):
        return f'{self.notice} → {self.beneficiary}'


class AbsenceRecord(models.Model):
    """
    欠席時の対応の記録（2026-11-23 成の要望）。1 件が「1 人の子の 1 日ぶん」。
    欠席の連絡を受けて、職員が何をしたか（相談援助の概要・方法・欠席理由・次回利用予定日・備考）と、
    欠席時対応加算に当たるかどうかを書く。加算に当たるかは実績記録票の表示（【欠席】か【−】）に使う。
    項目の一覧と、画面に最初に入れる値は family/absence.py。
    """
    ADDON_YES = 'yes'
    ADDON_NO = 'no'
    ADDON_CHOICES = [(ADDON_YES, '該当'), (ADDON_NO, '該当しない')]
    NOTE_MAX = 2000

    facility = models.ForeignKey(Facility, on_delete=models.CASCADE, related_name='absence_records')
    beneficiary = models.ForeignKey(Beneficiary, on_delete=models.CASCADE, related_name='absence_records', verbose_name='利用者')
    date = models.DateField(verbose_name='利用日（休んだ日）')
    staff_name = models.CharField(max_length=60, blank=True, verbose_name='対応した職員')
    contact_date = models.CharField(max_length=30, blank=True, verbose_name='連絡日')
    contact_time = models.CharField(max_length=30, blank=True, verbose_name='時間')
    contact_person = models.CharField(max_length=30, blank=True, verbose_name='連絡者')
    # 印を付けた項目のキー（family/absence.py の SUPPORTS・METHODS・REASONS）
    supports = models.JSONField(default=list, blank=True, verbose_name='相談援助の概要')
    methods = models.JSONField(default=list, blank=True, verbose_name='相談支援の方法')
    reasons = models.JSONField(default=list, blank=True, verbose_name='欠席理由')
    next_date = models.DateField(null=True, blank=True, verbose_name='次回利用予定日')
    note = models.TextField(blank=True, verbose_name='備考')
    addon = models.CharField(max_length=3, choices=ADDON_CHOICES, blank=True, verbose_name='欠席時対応加算')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', verbose_name='最後に書いた職員')

    class Meta:
        verbose_name = '欠席時の対応の記録'
        verbose_name_plural = '欠席時の対応の記録'
        constraints = [models.UniqueConstraint(fields=['beneficiary', 'date'], name='absence_record_one_per_day')]
        indexes = [models.Index(fields=['facility', 'date'], name='absence_record_day')]

    def __str__(self):
        return f'{self.date} {self.beneficiary}（欠席時の対応）'
