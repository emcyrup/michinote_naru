"""
複数の職員が同じ画面を同時に編集したときの競合対策。

1. 楽観ロック：編集フォームに開いた時点の版（updated_at）を隠し項目 version として持たせ、
   保存時に DB の版と違えば「他の職員が先に保存した」として保存を止める（force_save=1 なら上書き）。
2. 編集中の表示：フォームを開いている間、EditingSession に記録し、同じ画面を開いた他の職員に知らせる。
"""
import datetime
import logging

from django.apps import apps
from django.utils import timezone

VERSION_FIELD = 'version'
FORCE_FIELD = 'force_save'
EDITING_TTL = datetime.timedelta(seconds=120)   # この時間 touch が無ければ「編集中」とみなさない

# 画面上の種類 → (モデル, 事業所への絞り込み)
KINDS = {
    'daily_record':     ('records.DailyRecord', 'facility'),
    'memo':             ('records.StaffMemo', 'facility'),
    'template':         ('records.RecordTemplate', 'facility'),
    'beneficiary':      ('beneficiaries.Beneficiary', 'facility'),
    'guardian':         ('beneficiaries.Guardian', 'beneficiary__facility'),
    'certificate':      ('beneficiaries.RecipientCertificate', 'beneficiary__facility'),
    'facility':         ('facilities.Facility', 'pk'),
    'support_plan':     ('support_plans.SupportPlan', 'facility'),
    'assessment':       ('support_plans.Assessment', 'plan__facility'),
    'plan_draft':       ('support_plans.PlanDraft', 'plan__facility'),
    'staff_meeting':    ('support_plans.StaffMeeting', 'plan__facility'),
    'consent':          ('support_plans.ConsentDelivery', 'plan__facility'),
    'monitoring':       ('support_plans.Monitoring', 'plan__facility'),
    'goal':             ('support_plans.PlanGoal', 'plan__facility'),
    'meeting_report':   ('custom_forms.AgencyMeetingReport', 'facility'),
    'specialized_plan': ('custom_forms.SpecializedSupportPlan', 'facility'),
    'copayment':        ('billing.CopaymentManagement', 'facility'),
    'reservation_setting': ('reservations.ReservationSetting', 'facility'),
    'customer':         ('reservations.Customer', 'facility'),
    # ゆあーず（療育）の画面
    'therapy_profile':  ('therapy.TherapyProfile', 'beneficiary__facility'),
    'therapy_record':   ('therapy.TherapyRecord', 'facility'),
    'minutes':          ('minutes.Minutes', 'facility'),
    'face_sheet':       ('beneficiaries.FaceSheet', 'beneficiary__facility'),
    'assessment_sheet': ('beneficiaries.AssessmentSheet', 'beneficiary__facility'),
    'monthly_request':  ('reservations.MonthlyRequest', 'facility'),
    'staff_shift':      ('reservations.StaffShift', 'facility'),
    'beneficiary_assessment': ('beneficiaries.BeneficiaryAssessment', 'beneficiary__facility'),
    'knowledge':        ('beneficiaries.BeneficiaryKnowledge', 'beneficiary__facility'),
    'dev_assessment':   ('beneficiaries.DevelopmentAssessment', 'beneficiary__facility'),
    'transport_profile': ('transport.TransportProfile', 'beneficiary__facility'),
    'survey':           ('surveys.Survey', 'facility'),
    'self_evaluation':  ('surveys.SelfEvaluation', 'facility'),
    'group_session':    ('daily.GroupSession', 'group__facility'),
    'health_profile':   ('daily.HealthProfile', 'beneficiary__facility'),
    'dev_test':         ('beneficiaries.DevelopmentTest', 'beneficiary__facility'),
}
UNSAVED_KEY = 'unsaved_edits'
STEP_KINDS = {1: 'assessment', 2: 'plan_draft', 3: 'staff_meeting', 4: 'consent', 5: 'monitoring'}

logger = logging.getLogger(__name__)


def version_token(obj):
    """フォームに埋める版。updated_at のマイクロ秒までの文字列。新規や版を持たないものは空"""
    ts = getattr(obj, 'updated_at', None)
    if obj is None or getattr(obj, 'pk', None) is None or ts is None:
        return ''
    return ts.isoformat()


def saved_at_label(obj):
    ts = getattr(obj, 'updated_at', None)
    return timezone.localtime(ts).strftime('%H:%M') if ts else ''


def check_conflict(request, obj):
    """
    フォームが送ってきた版と DB の版を比べる。
    競合していればメッセージ（文字列）を返し、問題なければ None。
    フォームが version を送っていない（古い画面・API）場合と、force_save=1 の場合は確認しない。
    """
    sent = request.POST.get(VERSION_FIELD)
    if sent is None or request.POST.get(FORCE_FIELD) == '1' or obj is None or obj.pk is None:
        return None
    if sent == version_token(obj):
        return None
    when = saved_at_label(obj)
    return (f'この画面を開いたあとに、他の職員が{f" {when} に" if when else ""}保存しています。'
            '保存を止めました。画面を開き直して最新の内容を確認してから、もう一度編集してください。')


def keep_unsaved(request, kind, pk, data):
    """競合で保存を止めたとき、職員が入れた内容をセッションに残す（開き直した画面で見せて、写せるようにする）"""
    store = request.session.get(UNSAVED_KEY, {})
    store[f'{kind}:{pk}'] = data
    request.session[UNSAVED_KEY] = store


def pop_unsaved(request, kind, pk):
    """keep_unsaved で残した内容を1回だけ取り出す（無ければ None）"""
    store = request.session.get(UNSAVED_KEY, {})
    data = store.pop(f'{kind}:{pk}', None)
    if data is not None:
        request.session[UNSAVED_KEY] = store
    return data


BOOK_PREFIX = 'book-'      # 連絡帳（1 人 1 日）。種類は 'book-YYYYMMDD'、ID は子どもの番号（連絡帳はまだ無いこともあるので）


def book_kind(day):
    return f'{BOOK_PREFIX}{day:%Y%m%d}'


def _resolve_book(kind, pk, facility):
    """連絡帳の書く画面：その子のその日の連絡帳の版（まだ無ければ版は空）。pk は子どもの番号"""
    from types import SimpleNamespace
    try:
        day = datetime.datetime.strptime(kind[len(BOOK_PREFIX):], '%Y%m%d').date()
        pk = int(pk)
    except (TypeError, ValueError):
        return None
    if not apps.get_model('beneficiaries.Beneficiary').objects.filter(pk=pk, facility=facility.pk).exists():
        return None
    book = apps.get_model('family.ContactBook').objects.filter(beneficiary_id=pk, date=day, facility=facility.pk).first()
    return SimpleNamespace(pk=pk, updated_at=book.updated_at if book else None)


def resolve(kind, pk, facility):
    """種類と ID から、その事業所のオブジェクトを返す（無ければ None）"""
    if facility is not None and str(kind or '').startswith(BOOK_PREFIX):
        return _resolve_book(kind, pk, facility)
    if kind not in KINDS or facility is None:
        return None
    label, lookup = KINDS[kind]
    try:
        pk = int(pk)
    except (TypeError, ValueError):
        return None
    if lookup == 'pk':      # 事業所そのもの（自分の事業所だけ）
        return apps.get_model(label).objects.filter(pk=pk).first() if pk == facility.pk else None
    return apps.get_model(label).objects.filter(pk=pk, **{lookup: facility.pk}).first()


# ---- 編集中の表示 -------------------------------------------------------
def touch(facility, kind, pk, user):
    from django.db import DatabaseError
    from facilities.models import EditingSession
    try:
        EditingSession.objects.update_or_create(kind=kind, target_id=pk, user=user, defaults={'facility': facility})
        # 古い行は掃除する
        EditingSession.objects.filter(touched_at__lt=timezone.now() - datetime.timedelta(minutes=15)).delete()
    except DatabaseError:       # 「編集中」の印は補助なので、DB が混み合っているとき（SQLite のロックなど）は諦める
        logger.warning('編集中の印を保存できなかった（%s:%s）', kind, pk)


def release(kind, pk, user):
    from facilities.models import EditingSession
    EditingSession.objects.filter(kind=kind, target_id=pk, user=user).delete()


def others_editing(facility, kind, pk, user):
    """同じものを開いている他の職員（表示名・開始時刻）"""
    from facilities.models import EditingSession
    qs = (EditingSession.objects.filter(facility=facility, kind=kind, target_id=pk, touched_at__gte=timezone.now() - EDITING_TTL)
          .exclude(user=user).select_related('user').order_by('started_at'))
    return [{'name': s.user.display_name or s.user.username, 'since': timezone.localtime(s.started_at).strftime('%H:%M')} for s in qs]
