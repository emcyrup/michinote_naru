"""保護者ページの部品：だれの子か・リンクを作る・LINE で案内する"""
import datetime

from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone

from beneficiaries.models import Guardian
from schedules.models import ScheduledVisit

from .models import ContactBook, ContactBookPhoto, FamilyAccess, FamilyMessage, ParentNote

# 公式 LINE でこの言葉を送ると、保護者ページのリンクを返す（画面下のメニューのボタンにも同じ言葉を割り当てる）
MENU_WORDS = ('メニュー', 'めにゅー', 'ホーム', 'ほーむ', '保護者ページ', 'マイページ', 'アプリ', 'MENU', 'HOME')
SESSION_KEY = 'family_access'


def is_menu_word(text):
    return ''.join((text or '').split()).upper() in {w.upper() for w in MENU_WORDS}


def guardians_of(facility, line_user_id):
    """この LINE の人が保護者になっている、この事業所の子（在籍中）。きょうだいは複数"""
    if not line_user_id:
        return Guardian.objects.none()
    return (Guardian.objects.filter(beneficiary__facility=facility, line_user_id=line_user_id, line_linked=True)
            .filter(beneficiary__status='active')
            .select_related('beneficiary').order_by('beneficiary__last_name_kana', 'beneficiary__first_name_kana', 'pk'))


def access_for(facility, line_user_id):
    """この LINE の人のリンク（無ければ作る）。保護者として登録されていなければ None"""
    if not facility.use_family_page or not guardians_of(facility, line_user_id).exists():
        return None
    access, _ = FamilyAccess.objects.get_or_create(facility=facility, line_user_id=line_user_id)
    return access


def enter_url(access, base):
    """LINE に貼るアドレス。base は https://ドメイン/（request.build_absolute_uri('/')）"""
    return base.rstrip('/') + reverse('family:enter', args=[access.token])


def menu_reply(facility, line_user_id, base):
    """公式 LINE への返事の文（保護者ページを使わない事業所・保護者でない人には None）"""
    access = access_for(facility, line_user_id)
    if access is None:
        return None
    return (f'{facility.name} の保護者ページです。下のリンクから開いてください。\n{enter_url(access, base)}\n\n'
            'このリンクはご家庭専用です。ほかの方には送らないでください。')


# ---------------------------------------------------------------- 保護者からの連絡
# 保護者が選べる日：きょうから DATE_AHEAD_DAYS 日先まで。1 回に DATES_MAX 日まで
DATE_AHEAD_DAYS = 92
DATES_MAX = 31


def date_range():
    today = timezone.localdate()
    return today, today + datetime.timedelta(days=DATE_AHEAD_DAYS)


def clean_dates(values):
    """画面から届いた日付（YYYY-MM-DD の並び）を、選べる範囲の日付だけにして古い順に返す"""
    first, last = date_range()
    out = set()
    for v in values:
        try:
            d = datetime.date.fromisoformat(str(v).strip())
        except ValueError:
            continue
        if first <= d <= last:
            out.add(d)
    return sorted(out)[:DATES_MAX]


def sender_label(guardian):
    return f'{guardian.full_name}（{guardian.get_relation_display()}）' if guardian.relation else guardian.full_name


def account_of(guardian):
    """その保護者の記録に結びついた保護者アプリのアカウント（無ければ None）"""
    link = getattr(guardian, 'family_link', None) if guardian is not None else None
    return link.account if link is not None else None


def create_messages(facility, child, guardian, kind, dates, reason='', body=''):
    """
    保護者ページからの連絡を、日ごとに 1 件ずつ作る。
    同じ子・同じ日の欠席連絡がすでにあれば作らない（二重に送っても 1 件）。
    返り値：(作った連絡の並び, すでにあって作らなかった日付の並び)
    """
    body = (body or '').strip()[:FamilyMessage.BODY_MAX]
    today = timezone.localdate()
    made, skipped = [], []
    with transaction.atomic():
        for d in dates:
            if kind == FamilyMessage.KIND_ABSENCE and FamilyMessage.objects.filter(
                    facility=facility, beneficiary=child, kind=kind, target_date=d).exists():
                skipped.append(d)
                continue
            made.append(FamilyMessage.objects.create(
                facility=facility, beneficiary=child, line_user_id=guardian.line_user_id, sender_name=sender_label(guardian),
                account=account_of(guardian), kind=kind, via=FamilyMessage.VIA_PAGE, target_date=d, sent_on=today,
                reason=reason if kind == FamilyMessage.KIND_ABSENCE else '', body=body))
    return made, skipped


def message_from_line(facility, line_user_id, text):
    """
    公式 LINE のトークに直接書かれた文も「保護者からの連絡」に出す（保護者ページを使う事業所）。
    きょうだいがいる家庭はどの子のことか分からないので、子どもが 1 人のときだけ子どもに結びつける。
    """
    text = (text or '').strip()
    guardians = list(guardians_of(facility, line_user_id))
    if not text or not guardians:
        return None
    today = timezone.localdate()
    return FamilyMessage.objects.create(
        facility=facility, beneficiary=guardians[0].beneficiary if len(guardians) == 1 else None,
        line_user_id=line_user_id, sender_name=sender_label(guardians[0]),
        kind=FamilyMessage.KIND_OTHER, via=FamilyMessage.VIA_LINE, target_date=today, sent_on=today,
        body=text[:FamilyMessage.BODY_MAX])


def confirm_message(message, staff):
    """
    職員が「確認」を押した。欠席連絡なら、その日の来所予定を「欠席」にする（予定がある日だけ。変える前の状態を覚えておく）。
    返り値：来所予定を欠席に変えたら True
    """
    if message.is_confirmed:
        return False
    changed = False
    with transaction.atomic():
        message.confirmed_at = timezone.now()
        message.confirmed_by = staff
        message.visit_prev_status = ''
        if message.is_absence and message.beneficiary_id:
            visit = (ScheduledVisit.objects.select_for_update()
                     .filter(facility=message.facility, beneficiary=message.beneficiary, date=message.target_date).first())
            if visit is not None and visit.status != ScheduledVisit.STATUS_ABSENT:
                message.visit_prev_status = visit.status
                visit.status = ScheduledVisit.STATUS_ABSENT
                note = f'保護者から欠席連絡（{message.get_reason_display() or "理由なし"}）'
                if note not in (visit.notes or ''):
                    visit.notes = f'{visit.notes}\n{note}'.strip() if visit.notes else note
                visit.save(update_fields=['status', 'notes', 'updated_at'])
                changed = True
        message.save(update_fields=['confirmed_at', 'confirmed_by', 'visit_prev_status'])
    return changed


def unconfirm_message(message):
    """確認を取り消す（押しまちがい）。確認のときに来所予定を欠席に変えていたら、元の状態に戻す"""
    if not message.is_confirmed:
        return False
    restored = False
    with transaction.atomic():
        if message.visit_prev_status and message.beneficiary_id:
            visit = (ScheduledVisit.objects.select_for_update()
                     .filter(facility=message.facility, beneficiary=message.beneficiary, date=message.target_date).first())
            if visit is not None and visit.status == ScheduledVisit.STATUS_ABSENT:
                visit.status = message.visit_prev_status
                visit.save(update_fields=['status', 'updated_at'])
                restored = True
        message.confirmed_at = None
        message.confirmed_by = None
        message.visit_prev_status = ''
        message.save(update_fields=['confirmed_at', 'confirmed_by', 'visit_prev_status'])
    return restored


def unconfirmed_count(facility):
    return FamilyMessage.objects.filter(facility=facility, confirmed_at__isnull=True).count()


def inbox_for_day(facility, day):
    """
    職員の「保護者からの連絡」の 1 日ぶん。
      today_rows ：この日が対象の連絡（赤い字）。先の日付として届いてまだ確認していないものには未確認の印
      future_rows：この日に届いた、先の日付の連絡のうち、まだ確認していないもの（黒い字。確認すると対象日のページへ移る）
    """
    base = FamilyMessage.objects.filter(facility=facility).select_related('beneficiary', 'confirmed_by')
    today_rows = list(base.filter(target_date=day).order_by('created_at', 'pk'))
    future_rows = list(base.filter(sent_on=day, target_date__gt=day, confirmed_at__isnull=True).order_by('target_date', 'created_at', 'pk'))
    return today_rows, future_rows


# ---------------------------------------------------------------- 連絡帳
# 保護者が「連絡帳（保護者より）」を書ける日：NOTE_BACK_DAYS 日前から NOTE_AHEAD_DAYS 日先まで（それより外は読むだけ）
NOTE_BACK_DAYS = 7
NOTE_AHEAD_DAYS = 14


def note_writable(day):
    today = timezone.localdate()
    return today - datetime.timedelta(days=NOTE_BACK_DAYS) <= day <= today + datetime.timedelta(days=NOTE_AHEAD_DAYS)


def book_url(access, base, child, day):
    """LINE の知らせに貼るアドレス：入ってそのまま、その子・その日の「連絡帳（事業所より）」を開く"""
    return f'{enter_url(access, base)}?to=book&c={child.pk}&date={day.isoformat()}'


BOOK_PHOTO_MAX = 3                       # 連絡帳 1 件に付けられる写真の数
BOOK_PHOTO_BYTES = 12 * 1024 * 1024      # 1 枚の上限（画面で縮めてから送られてくるので、ふつうは 1MB に満たない）
BOOK_PHOTO_SIDE = 1600                   # 保存する写真の長辺（px）


class PhotoError(ValueError):
    """連絡帳の写真を受け取れない（画像でない・多すぎる など）。文は画面にそのまま出す"""


def line_ready(facility):
    """公式 LINE で保護者に知らせられる事業所か（LINE連携がオンで、チャネルの設定が入っている）。LINE を使わない事業所では、LINE の案内を出さない"""
    return bool(facility.use_line and facility.line_channel_access_token)


def clean_photo(f):
    """受け取った写真を JPEG に作り直す（向きを直す・長辺を縮める・撮影場所などの情報を落とす）。画像でなければ PhotoError"""
    import io

    from django.core.files.base import ContentFile
    from PIL import Image, ImageOps
    if f.size > BOOK_PHOTO_BYTES:
        raise PhotoError(f'写真が大きすぎます（1 枚 {BOOK_PHOTO_BYTES // (1024 * 1024)} MB まで）。')
    try:
        f.seek(0)
        im = Image.open(f)
        im = ImageOps.exif_transpose(im)
        if im.mode != 'RGB':
            back = Image.new('RGB', im.size, (255, 255, 255))
            rgba = im.convert('RGBA')
            back.paste(rgba, mask=rgba.split()[3])
            im = back
        im.thumbnail((BOOK_PHOTO_SIDE, BOOK_PHOTO_SIDE))
        out = io.BytesIO()
        im.save(out, 'JPEG', quality=85)
    except PhotoError:
        raise
    except Exception:  # noqa: BLE001 - 画像でない・壊れている・開けない種類
        raise PhotoError('写真を読み込めませんでした。JPEG か PNG の写真を選んでください。')
    return ContentFile(out.getvalue(), name='photo.jpg')


def book_photos(book):
    """連絡帳の写真（並び順）。book が None なら空"""
    return list(book.photos.all()) if book else []


def save_book(facility, child, day, body, staff, send=False, new_photos=(), delete_photos=()):
    """
    連絡帳（事業所より）を保存する。send=True で保護者に見えるようにする。
    送信済みのものを書き直したときは、文と写真だけ差し替える（送信した日時・保護者の確認はそのまま。知らせも出さない）。
    new_photos は足す写真（アップロードされたファイル）、delete_photos は消す写真の番号。合わせて BOOK_PHOTO_MAX 枚まで。
    返り値：(連絡帳, 今回の操作で新しく保護者に届いたか)。写真を受け取れないときは PhotoError（何も保存しない）
    """
    body = (body or '').strip()[:ContactBook.BODY_MAX]
    cleaned = [clean_photo(f) for f in new_photos]
    gone = []
    with transaction.atomic():
        book, _ = ContactBook.objects.select_for_update().get_or_create(
            facility=facility, beneficiary=child, date=day)
        photos = list(book.photos.all())
        drop = [p for p in photos if p.pk in {int(v) for v in delete_photos if str(v).isdigit()}]
        if len(photos) - len(drop) + len(cleaned) > BOOK_PHOTO_MAX:
            raise PhotoError(f'写真は {BOOK_PHOTO_MAX} 枚までです。')
        for p in drop:
            gone.append(p.image.name)
            p.delete()
        order = max([p.order for p in photos if p not in drop], default=-1) + 1
        for i, content in enumerate(cleaned):
            ContactBookPhoto.objects.create(facility=facility, book=book, image=content, order=order + i)
        changed = book.body != body or bool(drop or cleaned)
        book.body = body
        book.updated_by = staff
        delivered = False
        book.was_changed = changed            # 画面の知らせ用（送信済みを書き直した＝更新した）
        if send:
            # 送信済みを書き直したときは、文と写真だけ差し替える。送信した日時・保護者の確認はそのまま、知らせも出さない
            # （2026-12-24 成の要望。以前は送り直し＝確認の付け直しだった）
            if not book.is_sent:
                book.status = ContactBook.STATUS_SENT
                book.sent_at = timezone.now()
                book.sent_by = staff
                book.read_at = None
                book.read_by = ''
                book.line_notified = False
                delivered = True
        book.save()
    from django.core.files.storage import default_storage
    for name in gone:            # 表から消えたあとで、ファイルも消す
        try:
            default_storage.delete(name)
        except Exception:  # noqa: BLE001
            pass
    return book, delivered


def notify_book(book, base):
    """
    連絡帳が届いたことを、その子の保護者の LINE に知らせる（文そのものは送らず、保護者ページのリンクだけ）。
    返り値：(知らせた人数, 送れなかった理由の並び)
    """
    from line_integration.sending import push_text
    facility = book.facility
    sent, errors = 0, []
    if not (facility.use_line and facility.use_family_page):
        return sent, errors
    line_ids = []
    for g in Guardian.objects.filter(beneficiary=book.beneficiary, line_linked=True).exclude(line_user_id=''):
        if g.line_user_id not in line_ids:
            line_ids.append(g.line_user_id)
    for line_id in line_ids:
        access = access_for(facility, line_id)
        if access is None:
            continue
        text = (f'{book.beneficiary.full_name}さんの連絡帳（{book.date.month}月{book.date.day}日）が届きました。\n'
                f'{book_url(access, base, book.beneficiary, book.date)}')
        ok, why = push_text(facility, line_id, text)
        if ok:
            sent += 1
        else:
            errors.append(why)
    if sent:
        ContactBook.objects.filter(pk=book.pk).update(line_notified=True)
    return sent, errors


def mark_book_read(book, guardian):
    """保護者がその日の連絡帳を開いた（最初の 1 回だけ記録する）"""
    if book.is_sent and not book.is_read:
        ContactBook.objects.filter(pk=book.pk, read_at__isnull=True).update(read_at=timezone.now(), read_by=sender_label(guardian))
        return True
    return False


def unread_books(facility, child):
    """その子の、送信ずみでまだ保護者が開いていない連絡帳（新しい順）"""
    return ContactBook.objects.filter(facility=facility, beneficiary=child, status=ContactBook.STATUS_SENT,
                                      read_at__isnull=True).order_by('-date')


def add_parent_note(facility, child, guardian, day, body):
    body = (body or '').strip()[:ParentNote.BODY_MAX]
    if not body:
        return None
    return ParentNote.objects.create(facility=facility, beneficiary=child, date=day, body=body,
                                     line_user_id=guardian.line_user_id, sender_name=sender_label(guardian),
                                     account=account_of(guardian))


def book_rows(facility, day):
    """
    職員の「連絡帳」の 1 日ぶん：その日に来る子（coming）・欠席の子（absent）・予定に無いが連絡帳や保護者の文がある子（extra）。
    各行に、連絡帳（book）と、保護者がその日に書いた文の数（notes）を付ける。
    """
    from schedules.daylist import day_visits
    coming, absent = day_visits(facility, day)
    books = {b.beneficiary_id: b for b in ContactBook.objects.filter(facility=facility, date=day).select_related('beneficiary')}
    notes = {}
    for n in ParentNote.objects.filter(facility=facility, date=day).select_related('beneficiary'):
        notes.setdefault(n.beneficiary_id, []).append(n)

    pending = pending_note_children(facility)       # ほかの日の、まだ連絡帳を返していない保護者の文

    def row(child, visit):
        # 「保護者より」の印：その日の文か、まだ返していない文があれば
        return {'beneficiary': child, 'visit': visit, 'book': books.get(child.pk),
                'notes': len(notes.get(child.pk, [])) or pending.get(child.pk, 0)}

    listed = {v.beneficiary_id for v in coming} | {v.beneficiary_id for v in absent}
    extra = {}
    for b_id, b in books.items():
        if b_id not in listed and (b.is_sent or b.body):
            extra[b_id] = b.beneficiary
    for b_id, ns in notes.items():
        if b_id not in listed:
            extra[b_id] = ns[0].beneficiary
    extra_rows = [row(c, None) for c in sorted(extra.values(), key=lambda c: (c.last_name_kana, c.first_name_kana, c.pk))]
    # 欠席の子：欠席時の対応の記録の有無（押すと、その記録を書く画面へ）
    from .models import AbsenceRecord
    done = {r.beneficiary_id: r for r in AbsenceRecord.objects.filter(facility=facility, date=day)}
    absent_rows = [row(v.beneficiary, v) for v in absent]
    # 来所予定は無いが、この日の欠席連絡がある子も、欠席の欄に出す（2026-11-26 成の要望。利用日申請の「都合欠」も）
    with_visit = {v.beneficiary_id for v in coming} | {v.beneficiary_id for v in absent}
    off = {}
    for m in FamilyMessage.objects.filter(facility=facility, kind=FamilyMessage.KIND_ABSENCE, target_date=day,
                                          beneficiary__isnull=False).select_related('beneficiary'):
        if m.beneficiary_id not in with_visit:
            off[m.beneficiary_id] = m.beneficiary
    absent_rows += [row(c, None) for c in off.values()]
    absent_rows.sort(key=lambda r: (r['beneficiary'].last_name_kana, r['beneficiary'].first_name_kana, r['beneficiary'].pk))
    extra_rows = [r for r in extra_rows if r['beneficiary'].pk not in off]
    for r in absent_rows:
        r['absence'] = done.get(r['beneficiary'].pk)
    return [row(v.beneficiary, v) for v in coming], absent_rows, extra_rows


# 保護者からの連絡帳（ParentNote）は、事業所からの連絡帳を送るまで、どの日の画面にも出し続ける（2026-11-25 成の要望）
PENDING_NOTE_DAYS = 31


def _answered(note, sent_books):
    """その文のあとに、その日かそれより後の日付の連絡帳を送っていれば「返した」"""
    return any(b.date >= note.date and b.sent_at and b.sent_at >= note.created_at for b in sent_books)


def notes_for_book(facility, child, day):
    """
    連絡帳を書く画面に出す、保護者からの文：その日の文（いつも）と、ほかの日の文でまだ連絡帳を送っていないもの。
    返り値：(その日の文, ほかの日のまだの文)
    """
    since = timezone.now() - datetime.timedelta(days=PENDING_NOTE_DAYS)
    notes = list(ParentNote.objects.filter(facility=facility, beneficiary=child)
                 .filter(models.Q(date=day) | models.Q(created_at__gte=since)).order_by('date', 'created_at'))
    sent = list(ContactBook.objects.filter(facility=facility, beneficiary=child, status=ContactBook.STATUS_SENT,
                                           sent_at__gte=since - datetime.timedelta(days=1)))
    same = [n for n in notes if n.date == day]
    other = [n for n in notes if n.date != day and not _answered(n, sent)]
    return same, other


def pending_note_children(facility):
    """まだ連絡帳を返していない保護者の文がある子 {利用者の番号: 件数}（一覧の「保護者より」の印に使う）"""
    since = timezone.now() - datetime.timedelta(days=PENDING_NOTE_DAYS)
    notes = list(ParentNote.objects.filter(facility=facility, created_at__gte=since))
    if not notes:
        return {}
    sent = {}
    for b in ContactBook.objects.filter(facility=facility, status=ContactBook.STATUS_SENT,
                                        beneficiary_id__in={n.beneficiary_id for n in notes},
                                        sent_at__gte=since - datetime.timedelta(days=1)):
        sent.setdefault(b.beneficiary_id, []).append(b)
    out = {}
    for n in notes:
        if not _answered(n, sent.get(n.beneficiary_id, [])):
            out[n.beneficiary_id] = out.get(n.beneficiary_id, 0) + 1
    return out
