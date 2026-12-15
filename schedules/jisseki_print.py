"""
実績記録票の印刷（成の様式。2026-12）。
未就学の子は児童発達支援提供実績記録票（様式３）、ほかは放課後等デイサービス提供実績記録票（様式５）。
1 枚に 24 日。行の中身は schedules/jisseki_rules.py（画面と同じ決まり）。
- 家族支援・集中的支援・専門的支援・子育てサポート：請求の画面でその日に付けた加算
- 延長支援加算：入れた時間から自動（jisseki_rules.extend。区分 1〜3）
- 保護者等確認欄：保護者がその月を確認していれば、その名前（保護者アプリから）
"""
import calendar
import datetime


from .daylist import WEEK_JP

ROWS_PER_PAGE = 24
ADDON_COLUMNS = [('family', '家族支援加算'), ('extend', '延長支援加算'), ('intensive', '集中的支援加算'), ('special', '専門的支援実施加算'),
                 ('kosodate', '子育てサポート加算')]


def _addon_key(name):
    if name.startswith('家族支援加算'):
        return 'family', '1'
    if name.startswith('延長支援加算'):
        level = '3' if '2時間以上' in name else '2' if '1時間以上' in name else '1'
        return 'extend', level
    if name.startswith('集中的支援加算'):
        return 'intensive', '1'
    if name.startswith('専門的支援実施加算'):
        return 'special', '1'
    if name.startswith('子育てサポート加算'):
        return 'kosodate', '1'
    return None, None


def _billing(facility, child, first, last):
    """{日: (時間区分, {列: 値})}（請求の画面で付けたもの。無ければ空）"""
    try:
        from billing.models import BillingMatrixAddon, BillingMatrixEntry
    except ImportError:          # pragma: no cover
        return {}
    out = {e.date: [e.time_kubun, {}] for e in BillingMatrixEntry.objects.filter(
        facility=facility, beneficiary=child, date__range=(first, last))}
    for a in BillingMatrixAddon.objects.filter(entry__facility=facility, entry__beneficiary=child,
                                               entry__date__range=(first, last), is_applied=True).select_related('addon', 'entry'):
        key, value = _addon_key(a.addon.name)
        if key:
            out[a.entry.date][1][key] = value
    return out


def digits(text, n=10):
    """番号を 1 けたずつのマスに（足りない分は空）"""
    chars = [c for c in str(text or '') if not c.isspace()][:n]
    return chars + [''] * (n - len(chars))


def sheet(facility, child, year, month):
    """1 人 1 か月ぶんの印刷：{'pages': [[行…]…], 'totals': {…}, 'kind': 'jihatsu'（様式３）か 'houday'（様式５）, 見出しの項目…}"""
    from . import jisseki_rules as rules
    first = datetime.date(year, month, 1)
    last = datetime.date(year, month, calendar.monthrange(year, month)[1])
    bill = _billing(facility, child, first, last)
    sign = rules.sign_of(child, year, month)
    source = rules.with_checks(child, rules.month_rows(facility, child, first, last))
    # 保護者等確認欄：日ごとに確認していれば、その日の名前（確認のあとで中身が変わった日は空ける）。
    # 日ごとの確認がまだ 1 件も無い月は、これまでどおり月の確認の名前を全部の行に
    by_day = any(r['check'] for r in source)
    rows = []
    for r in source:
        if r['absent'] and not r['addon']:
            continue                                # 欠席時対応加算を選んでいない欠席は、選ぶまで載せない（画面では赤）
        _kubun, addons = bill.get(r['date'], (None, {}))
        attended = not r['absent']
        rows.append({
            'date': r['date'], 'weekday': WEEK_JP[r['date'].weekday()], 'state': r['state'], 'form': r['form'],
            'start': r['start'], 'end': r['end'], 'hours': r['hours'],
            'pickup': '1' if r['pickup'] else '', 'dropoff': '1' if r['dropoff'] else '',
            **{key: (addons.get(key, '') if attended or key == 'family' else '') for key, _ in ADDON_COLUMNS},
            'extend': r['extend'],                  # 延長支援加算は、入れた時間から（その日だけ変えていればそのとおり）
            'sign': (r['check'].name if r['checked'] else '') if by_day else (sign.name if sign else ''), 'remark': r['remark'],
        })
    totals = {k: sum(1 for r in rows if r[k]) for k in ('pickup', 'dropoff', *[k for k, _ in ADDON_COLUMNS])}
    pages = [rows[i:i + ROWS_PER_PAGE] for i in range(0, len(rows), ROWS_PER_PAGE)] or [[]]
    pages = [{'rows': p, 'blank': range(ROWS_PER_PAGE - len(p)), 'no': i + 1} for i, p in enumerate(pages)]
    cert = child.latest_certificate
    guardian = child.guardians.order_by('pk').first() if hasattr(child, 'guardians') else None
    return {
        'child': child, 'year': year, 'month': month, 'reiwa': year - 2018, 'pages': pages, 'page_count': len(pages),
        'kind': 'jihatsu' if rules.is_preschool(child, first) else 'houday',
        'totals': totals, 'cert_digits': digits(cert.certificate_number if cert else ''),
        'granted_days': cert.granted_days if cert and cert.granted_days else '',
        'office_digits': digits(getattr(facility, 'office_number', '')),
        'guardian_name': f'{guardian.last_name} {guardian.first_name}'.strip() if guardian else '',
    }
