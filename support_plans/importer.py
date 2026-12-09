"""
いままで紙やエクセルで作っていた個別支援計画を、アプリに取り込む（support_plans/import_views.py）

- read(beneficiary, files) : PDF・写真・エクセル（.xlsx）を AI で読み、計画の欄の形（dict）にする。保存はしない
- from_post(post)          : 確かめる画面の入力を同じ形にする
- save(...)                : 計画（SupportPlan）・原案（PlanDraft）・目標（PlanGoal）を作る。「実施中」か「原案」かを選ぶ
読み取った内容は画面に流し込み、職員が確かめて直してから保存する。元のファイルは利用者の書類（BeneficiaryDocument）に残し、
計画の form_extra['import_docs'] に番号を持つ。
"""
import datetime
import io

from django.db import transaction
from django.utils import timezone

from beneficiaries.knowledge import READABLE_EXTS, MAX_PDF_BYTES, ReadError, _file_block, file_ext
from beneficiaries.models import DOCUMENT_MAX_BYTES, BeneficiaryDocument
from beneficiaries.sheet_reader import _ask
from schedules import jisseki_rules as rules

from .models import PlanGoal, SupportPlan

MAX_FILES = 6
EXCEL_EXTS = ('xlsx', 'xlsm')
EXCEL_MAX_CHARS = 40000
ACCEPT = '.pdf,.jpg,.jpeg,.png,.webp,.gif,.xlsx,.xlsm'
DOC_TITLE = '個別支援計画（取り込み元）'
MAX_LONG, MAX_SHORT = 5, 12

KIND_ACTIVE, KIND_DRAFT = 'active', 'draft'
KINDS = [(KIND_ACTIVE, '実施中', '保護者の同意が済んで、いま使っている計画。モニタリングから続けます（保護者アプリにも出ます）'),
         (KIND_DRAFT, '原案', 'これから会議・同意に進む計画。計画原案のステップから続けます')]

WEEKDAYS = [('mon', '月'), ('tue', '火'), ('wed', '水'), ('thu', '木'), ('fri', '金'), ('sat', '土'), ('sun', '日・祝')]
PLAN_TEXTS = [('family_wishes', '本人・家族の意向'), ('policy', '総合的な支援の方針'),
              ('service_hours', '支援の標準的な提供時間等（曜日・頻度、時間）'), ('notes', '留意事項')]
# 短期目標（支援目標の表の 1 行）の欄：(キー, 見出し, 置き場所)。goal は PlanGoal の列、extra は goal.form_extra
SHORT_COLS = [('item', '項目', 'extra'), ('content', '支援目標（具体的な到達目標）', 'goal'),
              ('support_content', '支援内容', 'goal'), ('frequency', '頻度・時間', 'goal'),
              ('timing', '達成時期', 'extra'), ('staff', '担当者・提供機関', 'extra'), ('notes', '留意事項', 'extra')]


def _str(props):
    return {'type': 'object', 'properties': {k: {'type': 'string'} for k in props}, 'required': list(props),
            'additionalProperties': False}


def _schema():
    return {
        'type': 'object',
        'properties': {
            'title': {'type': 'string'}, 'period_start': {'type': 'string'}, 'period_end': {'type': 'string'},
            'consent_date': {'type': 'string'},
            **{k: {'type': 'string'} for k, _ in PLAN_TEXTS},
            'long_goals': {'type': 'array', 'items': _str(['content', 'target_date'])},
            'short_goals': {'type': 'array', 'items': _str([k for k, _, _ in SHORT_COLS])},
            'weekly': {'type': 'array', 'items': {
                'type': 'object',
                'properties': {'day': {'type': 'string', 'enum': [k for k, _ in WEEKDAYS]},
                               'start': {'type': 'string'}, 'end': {'type': 'string'}},
                'required': ['day', 'start', 'end'], 'additionalProperties': False}},
            'unreadable': {'type': 'string'},
        },
        'required': ['title', 'period_start', 'period_end', 'consent_date', *[k for k, _ in PLAN_TEXTS],
                     'long_goals', 'short_goals', 'weekly', 'unreadable'],
        'additionalProperties': False,
    }


PROMPT = """あなたは放課後等デイサービス・児童発達支援の事業所の職員を手伝うAIです。
事業所がこれまで紙やエクセルで作ってきた「個別支援計画書」（PDF・写真・エクセルの表を文字にしたもの。別表が付いていることもある）を読み、
決まった形（JSON）に書き写します。書き写した内容は、職員が画面で確かめてから保存します。

【取り出すもの】
- title：計画の名前（「個別支援計画書」「放課後等デイサービス計画」など、書類の見出し。無ければ空）
- period_start・period_end：計画の期間・支援期間の始まりと終わり（YYYY-MM-DD。令和 7 年は 2025 年、令和 8 年は 2026 年。
  「作成日から 6 か月」のように日付が書いていないときは空）
- consent_date：保護者が同意・署名した日（YYYY-MM-DD。説明同意日・同意年月日。書いていなければ空）
- family_wishes：本人・家族（保護者）の意向・希望・ニーズ（本人と家族で分かれていれば「本人：…」「家族：…」と改行して）
- policy：総合的な支援の方針
- service_hours：支援の標準的な提供時間等（曜日・頻度・時間。書いてあるとおりに 1〜2 行で）
- notes：計画全体の留意事項・備考（目標ごとの留意事項はここに入れない）
- long_goals：長期目標（content＝目標の文、target_date＝達成の時期が日付で分かれば YYYY-MM-DD、分からなければ空）。1 つのことが多い
- short_goals：短期目標と、支援目標の表の行（上から順に 1 行ずつ）
  - item：項目（本人支援・家族支援・移行支援・地域支援、5 領域の名前など。表の左の列）
  - content：具体的な到達目標・支援目標（200 字まで）
  - support_content：支援内容（内容・提供上のポイント・5 領域との関連など）
  - frequency：頻度・時間。timing：達成時期（「6か月」「2026年9月末」など書いてあるまま）
  - staff：担当者・提供機関。notes：留意事項（本人の役割など）
  表の上に「短期目標」が 1 文で書いてあるだけのときは、その文を content に入れた 1 行にする（表の行はそのあとに続ける）
- weekly：別表などに曜日ごとの提供時間（開始〜終了）が書いてあるとき、書いてある曜日だけ（day は mon・tue・wed・thu・fri・sat・sun、
  start・end は「16:20」の形。日曜・祝日は sun）。書いていなければ空の配列
- unreadable：読めなかった欄・迷ったところ（無ければ空）

【守ること】
- 書類に書いてあることだけを書き写す。推測で埋めない。読めない字は前後から分かる範囲で、分からなければ unreadable に書く
- 空欄の項目は空文字・空の配列にする
- 文は言い換えない（手書きの句読点は補ってよい）。常用漢字とひらがな・カタカナで書く。マークダウンや絵文字は使わない
- 氏名・生年月日・受給者証番号などは取り出さない（台帳にある）"""


def excel_text(f):
    """エクセル（.xlsx）のセルを、シートごとに文字にする（行ごとにタブ区切り。空の行・列は詰める）"""
    import openpyxl
    try:
        f.seek(0)
        wb = openpyxl.load_workbook(io.BytesIO(f.read()), data_only=True, read_only=True)
    except Exception:  # noqa: BLE001 - 壊れたファイル・パスワード付きなど
        raise ReadError(f'「{f.name}」を開けませんでした。パスワードが付いている・壊れているときは、PDF にして取り込んでください。')
    out = []
    for ws in wb.worksheets:
        lines = []
        for row in ws.iter_rows(values_only=True):
            cells = ['' if v is None else (v.strftime('%Y-%m-%d') if isinstance(v, (datetime.date, datetime.datetime))
                                           and not isinstance(v, datetime.time) and (not isinstance(v, datetime.datetime) or not (v.hour or v.minute))
                                           else str(v)).strip() for v in row]
            if any(cells):
                lines.append('\t'.join(cells).rstrip('\t'))
        if lines:
            out.append(f'【シート：{ws.title}】\n' + '\n'.join(lines))
    text = '\n\n'.join(out)
    if not text.strip():
        raise ReadError(f'「{f.name}」に文字がありませんでした。')
    return text[:EXCEL_MAX_CHARS]


def check_files(files):
    """入れられるファイルか（種類・数・大きさ）。だめなら ReadError"""
    if not files:
        raise ReadError('計画書の PDF・写真・エクセルを選んでください。')
    if len(files) > MAX_FILES:
        raise ReadError(f'一度に読めるのは {MAX_FILES} ファイルまでです。')
    for f in files:
        ext = file_ext(f.name)
        if ext == 'xls':
            raise ReadError(f'「{f.name}」は古い形のエクセル（.xls）です。エクセルで「.xlsx」に保存し直すか、PDF にして取り込んでください。')
        if ext in ('heic', 'heif'):
            raise ReadError(f'「{f.name}」は読み取れません。写真は JPEG か PNG にしてください（iPhone は「互換性優先」で撮るか、スクリーンショットで）。')
        if ext not in READABLE_EXTS + EXCEL_EXTS:
            raise ReadError(f'「{f.name}」は読み取れません。PDF・写真（JPEG・PNG など）・エクセル（.xlsx）にしてください。')
        if f.size > min(DOCUMENT_MAX_BYTES, MAX_PDF_BYTES):
            raise ReadError(f'「{f.name}」が大きすぎます（{min(DOCUMENT_MAX_BYTES, MAX_PDF_BYTES) // (1024 * 1024)} MB まで）。')
    if sum(1 for f in files if file_ext(f.name) == 'pdf') > 1:
        raise ReadError('PDF は 1 回に 1 つだけにしてください（写真なら何枚かまとめて読めます）。')


def _blocks(files):
    blocks = []
    for f in files:
        if file_ext(f.name) in EXCEL_EXTS:
            blocks.append({'type': 'text', 'text': f'（エクセル「{f.name}」のセルを文字にしたもの）\n{excel_text(f)}'})
        else:
            blocks.append(_file_block(f, f.name))
    return blocks


def _s(v, limit=4000):
    return (v if isinstance(v, str) else '').strip()[:limit]


def _date(v):
    try:
        return datetime.date.fromisoformat(str(v or '').strip()[:10])
    except ValueError:
        return None


def _hm(v):
    m = rules.parse_clock(v)
    return f'{m // 60:02d}:{m % 60:02d}' if m is not None else ''


def empty():
    return {'title': '', 'period_start': None, 'period_end': None, 'consent_date': None,
            **{k: '' for k, _ in PLAN_TEXTS}, 'long_goals': [], 'short_goals': [], 'weekly': {}, 'unreadable': ''}


def _clean(raw, weekly):
    """AI の返答・画面の入力を、同じ形（日付は date、時間は 'HH:MM'）に"""
    d = empty()
    d['title'] = _s(raw.get('title'), 100)
    for k in ('period_start', 'period_end', 'consent_date'):
        d[k] = _date(raw.get(k))
    for k, _ in PLAN_TEXTS:
        d[k] = _s(raw.get(k), 300 if k == 'service_hours' else 4000)
    for g in (raw.get('long_goals') or [])[:MAX_LONG]:
        content = _s((g or {}).get('content'), 200)
        if content:
            d['long_goals'].append({'content': content, 'target_date': _date((g or {}).get('target_date'))})
    for g in (raw.get('short_goals') or [])[:MAX_SHORT]:
        row = {k: _s((g or {}).get(k), {'content': 200, 'support_content': 4000, 'notes': 1000}.get(k, 100)) for k, _, _ in SHORT_COLS}
        if row['content'] or row['support_content']:
            d['short_goals'].append(row)
    for key, _ in WEEKDAYS:
        s, e = _hm((weekly.get(key) or {}).get('start')), _hm((weekly.get(key) or {}).get('end'))
        if s or e:
            d['weekly'][key] = {'start': s, 'end': e}
    d['unreadable'] = _s(raw.get('unreadable'), 1000)
    return d


def read(beneficiary, files):
    """ファイルを AI で読む。戻り値は empty() と同じ形"""
    check_files(files)
    note = (f'この計画書は {beneficiary.full_name}さんのものとして取り込まれました。'
            f'ファイル：{"、".join(f.name for f in files)}（{len(files)} 件。写真が複数なら 1 枚目から順）')
    raw = _ask(PROMPT, _schema(), _blocks(files), note)
    weekly = {(w or {}).get('day'): w for w in (raw.get('weekly') or []) if isinstance(w, dict)}
    return _clean(raw, weekly)


def copies(files):
    """読み取りの前に、ファイルの中身を写しておく（読み取りでファイルが閉じられても、あとで保存できるように）"""
    from django.core.files.base import ContentFile
    check_files(files)
    out = []
    for f in files:
        f.seek(0)
        out.append(ContentFile(f.read(), name=f.name))
        f.seek(0)
    return out


def keep_files(beneficiary, files, user):
    """元のファイルを、利用者の書類に残す。戻り値は BeneficiaryDocument の一覧"""
    return [BeneficiaryDocument.objects.create(beneficiary=beneficiary, file=f, file_name=(f.name or '')[:200],
                                               title=DOC_TITLE, uploaded_by=user) for f in files]


def from_post(post):
    """確かめる画面の入力を empty() と同じ形に"""
    raw = {k: post.get(k, '') for k in ['title', 'period_start', 'period_end', 'consent_date', *[k for k, _ in PLAN_TEXTS]]}
    raw['long_goals'] = [{'content': post.get(f'l{i}_content', ''), 'target_date': post.get(f'l{i}_target_date', '')}
                         for i in range(MAX_LONG)]
    raw['short_goals'] = [{k: post.get(f's{i}_{k}', '') for k, _, _ in SHORT_COLS} for i in range(MAX_SHORT)]
    weekly = {key: {'start': post.get(f'w_{key}_s', ''), 'end': post.get(f'w_{key}_e', '')} for key, _ in WEEKDAYS}
    return _clean(raw, weekly)


def problems(data, kind):
    """保存の前に確かめること。戻り値は直してほしい点の一覧（無ければ空）"""
    out = []
    if kind not in (KIND_ACTIVE, KIND_DRAFT):
        out.append('「実施中」か「原案」かを選んでください。')
    if not data['title']:
        out.append('計画名を入れてください。')
    if data['period_start'] and data['period_end'] and data['period_end'] < data['period_start']:
        out.append('計画期間の終わりが、始まりより前になっています。')
    if kind == KIND_ACTIVE and not (data['period_start'] and data['period_end']):
        out.append('実施中の計画は、計画期間（始まりと終わり）を入れてください。')
    for key, label in WEEKDAYS:
        w = data['weekly'].get(key)
        if w and (not w['start'] or not w['end'] or w['end'] <= w['start']):
            out.append(f'提供時間（{label}）：開始と終了の時間を入れてください（終了は、開始より後）。')
    return out


@transaction.atomic
def save(facility, beneficiary, data, kind, user, docs=(), manager=None):
    """計画を作る。kind が active なら実施中（モニタリングのステップ）、draft なら計画原案のステップから"""
    extra = {'service_hours': data['service_hours'], 'imported': True,
             'import_docs': [d.pk for d in docs]}
    weekly = {}
    for key, w in data['weekly'].items():
        s, e = rules.parse_clock(w['start']), rules.parse_clock(w['end'])
        weekly[key] = {'start': rules.fmt_clock(s), 'end': rules.fmt_clock(e), 'hours': f'{(e - s) // 60}時間{(e - s) % 60:02d}分'}
    if weekly:
        extra['weekly'] = weekly
    active = kind == KIND_ACTIVE
    plan = SupportPlan.objects.create(
        facility=facility, beneficiary=beneficiary, title=data['title'], form_extra=extra, created_by=user,
        manager=manager,
        current_step=SupportPlan.STEP_MONITORING if active else SupportPlan.STEP_DRAFT,
        status=SupportPlan.STATUS_ACTIVE if active else SupportPlan.STATUS_IN_PROGRESS)
    now = timezone.now()
    for n, _ in SupportPlan.STEPS:
        step = plan.get_step(n)
        if n < plan.current_step:
            step.completed_at, step.completed_by = now, user
            step.save(update_fields=['completed_at', 'completed_by', 'updated_at'])
    draft = plan.draft
    draft.period_start, draft.period_end = data['period_start'], data['period_end']
    draft.policy, draft.family_wishes, draft.notes = data['policy'], data['family_wishes'], data['notes']
    draft.save()
    if active:
        consent = plan.consent
        consent.consent_method = consent.METHOD_PAPER
        consent.consent_date = data['consent_date']
        consent.service_start_date = data['period_start']
        consent.save()
    for i, g in enumerate(data['long_goals']):
        PlanGoal.objects.create(plan=plan, goal_type=PlanGoal.TYPE_LONG, content=g['content'],
                                target_date=g['target_date'] or data['period_end'], order=i)
    for i, g in enumerate(data['short_goals']):
        PlanGoal.objects.create(
            plan=plan, goal_type=PlanGoal.TYPE_SHORT, content=g['content'] or g['support_content'][:200],
            support_content=g['support_content'], frequency=g['frequency'], target_date=data['period_end'], order=i,
            form_extra={k: g[k] for k, _, where in SHORT_COLS if where == 'extra' and g[k]})
    return plan


def source_docs(plan):
    """取り込み元のファイル（消されていれば出ない）"""
    ids = (plan.form_extra or {}).get('import_docs') or []
    if not ids:
        return []
    return list(BeneficiaryDocument.objects.filter(pk__in=ids, beneficiary_id=plan.beneficiary_id).order_by('pk'))
