"""Narrow source-conditioned regressions, not a general semantic quality score."""
import re


def known_semantic_regressions(row: dict, lang: str, target: str) -> list[str]:
    if lang.lower() == 'en' and row.get('source_mode') != 'en':
        source = str(row.get('cn') or row.get('source_cn') or row.get('source') or '').strip()
        action = re.fullmatch(r'(收起|展开)(?:该|此)?面板[。！!]?', source)
        if action:
            opposite = 'open|expand|show' if action[1] == '收起' else 'close|collapse|hide'
            if re.fullmatch(rf'(?:please\s+)?(?:{opposite})\s+(?:(?:the|this)\s+)?panel[.!]?', target.strip(), re.I):
                return ['en_panel_action_reversed']
    if lang.lower() in {'vi', 'vn'}:
        source = str(row.get('cn') or row.get('source_cn') or row.get('source') or '')
        problems = []
        if '发现' in source and re.search(r'\bgửi\s+hiện\b', target, re.I):
            problems.append('vi_discover_compound_corrupted')
        if re.search(r'武者|战士|武士|勇士', source) and re.search(r'\bchiến\s+bunh\b', target, re.I):
            problems.append('vi_warrior_spelling_corrupted')
        if '加特林' in source and re.search(r'\bgalting\b', target, re.I):
            problems.append('vi_gatling_spelling_corrupted')
        if re.search(r'工厂|车间',source) and re.search(r'\bxường\b',target,re.I):
            problems.append('vi_factory_spelling_corrupted')
        if '高血量' in source and '最高' not in source and re.search(r'\bHP\s+cao\s+nhất\b', target, re.I):
            problems.append('vi_high_health_scope_narrowed')
        return problems
    if lang.upper() != "FR" or row.get("source_mode") != "en":
        return []
    source = str(row.get("translation_source") or row.get("reference_en") or "")
    # 不将普通的头痛/头部健康句子，或正确的 fatigue ... avec ça 习语误拦。
    source_idiom = re.search(r"\bworry your (?:pretty )?(?:little )?head about (?:it|this|that)\b", source, re.I)
    wrong_object = re.search(r"\bsoucis?\s+pour\s+(?:ta|votre)\s+(?:jolie\s+)?(?:petite\s+)?t[êe]te\b", target, re.I)
    return ["fr_worry_idiom_object_drift"] if source_idiom and wrong_object else []
