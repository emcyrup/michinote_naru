"""
事業所ごとの「文章の決まり」（元のみちノートから。表現のルール・使わない言葉・良い例・悪い例を画面で決める）。

施設設定で入れた決まりを、AI（連絡帳の文・日誌の一括生成と整える・個別支援計画の下書き・支援計画シートの「文にする」・議事録の整理）の指示の最後に足す。
空なら何も足さない（いままでどおり）。言葉づかいの辞書（ai_assist/wording.py：保存の前に知らせる）とは別で、
こちらは AI が文を作るときに守らせるもの。
"""

RULES_MAX = 1500        # 欄ごとの字数（指示が長くなりすぎないように）


def _lines(text):
    return [x.strip().lstrip('・-●○').strip() for x in (text or '').splitlines() if x.strip()]


def rules_text(facility):
    """AI の指示（system）の最後に足す文。決まりが無ければ空"""
    if facility is None:
        return ''
    parts = []
    # AI 文章スタイル設定：文体と、そのほかの指示
    head = []
    tone = (facility.ai_tone_instruction or '').strip()[:200]
    if tone:
        head.append(f'文章のトーン・文体：{tone}')
    extra = (facility.ai_extra_instruction or '').strip()[:RULES_MAX]
    if extra:
        head.append(extra)
    if head:
        parts.append('【文章スタイル指定（必ず守る）】\n' + '\n'.join(head))
    rules = _lines((facility.ai_style_rules or '')[:RULES_MAX])
    if rules:
        parts.append('【この事業所の書き方の決まり（必ず守る）】\n' + '\n'.join(f'- {x}' for x in rules))
    words = _lines((facility.ai_forbidden_words or '')[:RULES_MAX])
    if words:
        parts.append('【使わない言葉（言いかえる）】\n' + '\n'.join(f'- {x}' for x in words))
    good = (facility.ai_good_examples or '').strip()[:RULES_MAX]
    if good:
        parts.append('【良い例（この調子で書く。内容は写さない）】\n' + good)
    bad = (facility.ai_bad_examples or '').strip()[:RULES_MAX]
    if bad:
        parts.append('【悪い例（このようには書かない）】\n' + bad)
    return ('\n\n' + '\n\n'.join(parts)) if parts else ''


def forbidden_found(facility, text):
    """できた文に、使わない言葉が残っていれば、その言葉のリスト（画面で知らせる）"""
    words = [w.split('→')[0].split('=')[0].strip() for w in _lines(getattr(facility, 'ai_forbidden_words', '') or '')]
    return [w for w in words if w and w in (text or '')]
