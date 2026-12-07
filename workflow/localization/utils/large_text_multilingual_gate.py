"""Agent-only large-text multilingual gate (preflight/cache-lint/apply-dry-run/readback-gate).

`backend/app/workflow/large_text.py` is the product-side port of this module's
readback-gate logic. Lint rule changes here (token/number/CJK detection, etc.)
must be mirrored there, and `backend/tests/test_large_text_productization.py`
parity tests must be extended to cover the change. Where the two sides
disagree, this module is authoritative.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from copy import copy
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from utils.punctuation_policy import punctuation_issues
from utils.quantity_guard import quantity_issues, visible_text, WORDS
from utils.review_findings import unresolved_review_detail
from utils.relay_wire_integrity import wire_markers_changed
from utils.semantic_constraints import semantic_constraint_issues
from utils.language_config import target_header_candidates
from utils.structured_text_template import json_structure_issues


TOKEN_RE = re.compile(r"\\n|<@\d+>|\{[^{}\s]+\}|%[sdif]|##\d+|#[A-Za-z]\d*#|</?[A-Za-z][^>\s]*[^>]*>|\[[A-Za-z0-9_:/#=.,-]+\]")
CJK_RE = re.compile(r"[\u3400-\u9fff]")
SOURCE_ANGLE_NAME_RE = re.compile(r"<(?=[^<>]*[\u3400-\u9fff])[\w \u00b7'\u2019-]+>")
_NAME_WORD = r"[^\W\d_]+(?:['\u2019-][^\W\d_]+)*"
TARGET_ANGLE_NAME_RE = re.compile(rf"<{_NAME_WORD}(?: +{_NAME_WORD})+>")
TECHNICAL_ANGLE_HEAD_RE = re.compile(
    r"<(?:a|align|alpha|b|br|c|color|cspace|div|font|font-weight|gradient|i|img|indent|line-height|"
    r"link|lowercase|margin|mark|mspace|nobr|noparse|outline|page|pos|quad|rotate|s|script|size|"
    r"smallcaps|space|span|sprite|style|sub|sup|u|uppercase|voffset|width)\b",
    re.I,
)
MOJIBAKE_RE = re.compile(r"\ufffd|\x00|\?{3}")
NUMBER_RE = re.compile(
    # 拉丁扩展及组合重音仍是词的一部分，不能把 Bäume/Mũ 的首字母识别为单位。
    r"\d+(?:[,.]\d+)?(?:\s*(?:千|万|萬|亿|億|(?i:thousand|million|millions|millionen|mio|billion|ribu|rb|juta|miliar|millones|millón|milhao|milhão|milhões|mil|тыс|тысяч|тысяча|тысячи|млн|миллион|миллиона|миллионов|млрд|миллиард|миллиарда|миллиардов)\b\.?|[KkMBWw](?![A-Za-z\u00c0-\u024f\u1e00-\u1eff\u0300-\u036f])))%?"
    r"|\d{1,3}(?:[,. \u00a0\u202f]\d{3})+(?:[,.]\d+)?%?"
    r"|\d+(?:[,.]\d+)?%?"
)
WORD_MULTIPLIERS = {
    "thousand": Decimal("1000"),
    "ribu": Decimal("1000"),
    "rb": Decimal("1000"),
    "mil": Decimal("1000"),
    "тыс": Decimal("1000"),
    "тысяч": Decimal("1000"),
    "тысяча": Decimal("1000"),
    "тысячи": Decimal("1000"),
    "million": Decimal("1000000"),
    "millions": Decimal("1000000"),
    "millionen": Decimal("1000000"),
    "mio": Decimal("1000000"),
    "juta": Decimal("1000000"),
    "millones": Decimal("1000000"),
    "millón": Decimal("1000000"),
    "milhao": Decimal("1000000"),
    "milhão": Decimal("1000000"),
    "milhões": Decimal("1000000"),
    "млн": Decimal("1000000"),
    "миллион": Decimal("1000000"),
    "миллиона": Decimal("1000000"),
    "миллионов": Decimal("1000000"),
    "billion": Decimal("1000000000"),
    "miliar": Decimal("1000000000"),
    "млрд": Decimal("1000000000"),
    "миллиард": Decimal("1000000000"),
    "миллиарда": Decimal("1000000000"),
    "миллиардов": Decimal("1000000000"),
}
NUMBER_WORDS = {
    "zero": Decimal("0"),
    "one": Decimal("1"),
    "once": Decimal("1"),
    "single": Decimal("1"),
    "two": Decimal("2"),
    "three": Decimal("3"),
    "four": Decimal("4"),
    "five": Decimal("5"),
    "six": Decimal("6"),
    "seven": Decimal("7"),
    "eight": Decimal("8"),
    "nine": Decimal("9"),
    "ten": Decimal("10"),
    "satu": Decimal("1"),
    "sekali": Decimal("1"),
    "dua": Decimal("2"),
    "tiga": Decimal("3"),
    "empat": Decimal("4"),
    "lima": Decimal("5"),
    "tujuh": Decimal("7"),
    "delapan": Decimal("8"),
    "sembilan": Decimal("9"),
    "sepuluh": Decimal("10"),
    "uno": Decimal("1"),
    "una": Decimal("1"),
    "un": Decimal("1"),
    "dos": Decimal("2"),
    "tres": Decimal("3"),
    "cuatro": Decimal("4"),
    "cinco": Decimal("5"),
    "seis": Decimal("6"),
    "siete": Decimal("7"),
    "ocho": Decimal("8"),
    "nueve": Decimal("9"),
    "diez": Decimal("10"),
    "um": Decimal("1"),
    "uma": Decimal("1"),
    "dois": Decimal("2"),
    "duas": Decimal("2"),
    "quatro": Decimal("4"),
    "sete": Decimal("7"),
    "oito": Decimal("8"),
    "nove": Decimal("9"),
    "dez": Decimal("10"),
}
CJK_ALLOWED_LANGS = {"CN", "ZH", "ZH-CN", "ZH-TW", "ZH_TW", "JA", "JP"}
PROCESS_SUFFIXES = {".jsonl", ".log", ".tmp", ".bak", ".manifest"}
SOURCE_HEADERS = {"CN", "ZH", "SOURCE", "TEXT", "原文", "中文", "简体中文", "CN配置"}
SUPPORT_WORKBOOK_NAMES = {"qa摘要.xlsx", "qa_summary.xlsx"}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8-sig").split('\n'), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no} is not valid JSONL: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_no} must be a JSON object")
        rows.append(value)
    return rows


def parse_langs(value: str | list[str]) -> list[str]:
    if isinstance(value, list):
        langs = value
    else:
        langs = [part.strip() for part in value.split(",")]
    return [lang.upper() for lang in langs if str(lang).strip()]


def row_key(row: dict[str, Any], fallback: int) -> str:
    return str(row.get("key") or row.get("id") or row.get("para_id") or fallback)


def source_text(row: dict[str, Any]) -> str:
    return str(row.get("cn") or row.get("CN") or row.get("source") or "")


def row_translation(row: dict[str, Any], lang: str) -> str:
    translations = row.get("translations")
    if isinstance(translations, dict):
        return "" if translations.get(lang) is None else str(translations.get(lang))
    return "" if row.get(lang) is None else str(row.get(lang))


def explicit_translation_langs(row: dict[str, Any]) -> set[str]:
    translations = row.get("translations")
    if isinstance(translations, dict):
        return {str(key).upper() for key in translations}
    return set()


def _protected_text_parts(text: str) -> tuple[bool, list[str]]:
    """Use decoded JSON values, never container syntax, as token surfaces."""
    from utils.structured_text_template import parse_template
    try:
        template = parse_template(text)
    except ValueError:
        # Invalid JSON remains subject to the independent strict structure gate.
        return False, [text]
    if not template.is_json:
        return False, [text]
    return True, ["".join(part.value for part in parts) for parts in template.leaves.values()]


def automatic_protected_tokens(text: str) -> set[str]:
    is_json, parts = _protected_text_parts(text)
    tokens = {token for part in parts for token in TOKEN_RE.findall(part)
              if is_auto_protected_token(token)}
    if is_json:
        # JSON encodes physical leaf newlines; distinguish these from literal \n.
        tokens.update(char for char in ("\r", "\n") if any(char in part for part in parts))
    return tokens


def protected_token_counts(text: str, tokens: list[str], *, reference: str | None = None) -> dict[str, int]:
    """Count in the source-selected surface, including unknown explicit contracts."""
    is_json, source_parts = _protected_text_parts(text if reference is None else reference)
    _, parts = _protected_text_parts(text)
    return {
        token: (sum(part.count(token) for part in parts)
                if is_json and any(token in part for part in source_parts)
                else text.count(token))
        for token in tokens
    }


def protected_tokens(row: dict[str, Any]) -> list[str]:
    tokens = []
    source = source_text(row)
    is_json, parts = _protected_text_parts(source)
    auto_tokens = automatic_protected_tokens(source)
    raw_tokens = row.get("tokens") or row.get("protected_tokens") or []
    if isinstance(raw_tokens, str):
        try:
            parsed = json.loads(raw_tokens)
            raw_tokens = parsed if isinstance(parsed, list) else [raw_tokens]
        except json.JSONDecodeError:
            raw_tokens = [raw_tokens]
    if isinstance(raw_tokens, list):
        tokens.extend(str(token) for token in raw_tokens if str(token))
    if is_json and tokens:
        from utils.structured_text_template import JSON_STRING_RE
        spans = [match.span() for match in JSON_STRING_RE.finditer(source)]
        legacy = list(TOKEN_RE.finditer(source))
        normalized = []
        for token in tokens:
            if any(token in part for part in parts):
                normalized.append(token)
                continue
            matches = [match for match in legacy if match[0] == token]
            if matches and all(not any(start < match.start() and match.end() < end
                                       for start, end in spans) for match in matches):
                # Old pack metadata can contain a whole compact JSON object/array.
                # Only discard tokens proven to cross this source's JSON boundary.
                continue
            if matches:
                try:
                    decoded = json.loads('"' + token + '"')
                except ValueError:
                    decoded = None
                if decoded in auto_tokens:
                    normalized.append(decoded)
                    continue
            normalized.append(token)  # Unrecognized explicit constraints stay strict.
        tokens = normalized
    tokens.extend(auto_tokens)
    return sorted(set(tokens), key=len, reverse=True)


def is_auto_protected_token(token: str) -> bool:
    if token.startswith("[") and token.endswith("]"):
        inner = token[1:-1]
        return bool(re.search(r"[\d_:/#=.,-]", inner) or (inner.isupper() and len(inner) <= 12))
    return True


def parse_number_token(token: str) -> Decimal | None:
    raw_with_spaces = token.strip()
    raw = re.sub(r"[ \u00a0\u202f]", "", raw_with_spaces)
    if not raw:
        return None

    if raw.endswith("%"):
        raw = raw[:-1]
        raw_with_spaces = raw_with_spaces[:-1].strip()

    suffix = ""
    word_multiplier: Decimal | None = None
    lowered = raw_with_spaces.lower()
    for word, multiplier in sorted(WORD_MULTIPLIERS.items(), key=lambda item: len(item[0]), reverse=True):
        match = re.search(rf"\s+{re.escape(word)}\.?$", lowered)
        if match:
            word_multiplier = multiplier
            raw = re.sub(r"[ \u00a0\u202f]", "", raw_with_spaces[: match.start()].strip())
            break
    if raw and raw[-1] in "KkMBWw":
        suffix = raw[-1].upper()
        raw = raw[:-1]
    elif raw.endswith(("千", "万", "萬", "亿", "億")):
        suffix = raw[-1]
        raw = raw[:-1]
    if not raw:
        return None

    has_comma = "," in raw
    has_dot = "." in raw
    has_unit = bool(suffix or word_multiplier)
    if has_unit and (has_comma or has_dot):
        if has_comma and has_dot:
            last_comma = raw.rfind(",")
            last_dot = raw.rfind(".")
            last_sep = max(last_comma, last_dot)
            after = raw[last_sep + 1 :]
            before = re.sub(r"[,.]", "", raw[:last_sep])
            raw = before + "." + after
        elif has_comma:
            raw = raw.replace(",", ".")
    elif has_comma or has_dot:
        last_comma = raw.rfind(",")
        last_dot = raw.rfind(".")
        last_sep = max(last_comma, last_dot)
        sep = raw[last_sep]
        after = raw[last_sep + 1 :]
        before = raw[:last_sep]
        thousands_like = len(after) == 3 and all(group.isdigit() for group in re.split(r"[,.]", before) if group)
        if has_comma and has_dot:
            if thousands_like:
                raw = re.sub(r"[,.]", "", raw)
            else:
                raw = re.sub(r"[,.]", "", before) + "." + after
        elif sep == "," and not thousands_like:
            raw = before.replace(",", "") + "." + after
        elif thousands_like:
            raw = re.sub(r"[,.]", "", raw)
        elif sep == ".":
            raw = before.replace(".", "") + "." + after

    try:
        multiplier = word_multiplier or {
            "千": Decimal("1000"),
            "万": Decimal("10000"),
            "萬": Decimal("10000"),
            "亿": Decimal("100000000"),
            "億": Decimal("100000000"),
            "K": Decimal("1000"),
            "M": Decimal("1000000"),
            "B": Decimal("1000000000"),
            "W": Decimal("10000"),
        }.get(suffix, Decimal(1))
        return (Decimal(raw) * multiplier).normalize()
    except InvalidOperation:
        return None


def normalize_spelled_multipliers(text: str) -> str:
    # Merge the amount first; the one in "one million" is not a separate 1.
    words = "zero|one|two|three|four|five|six|seven|eight|nine|ten"
    return re.sub(
        rf"\b({words})\s+(thousand|million|billion)\b",
        lambda match: str(int(NUMBER_WORDS[match[1].lower()] * WORD_MULTIPLIERS[match[2].lower()])),
        text,
        flags=re.IGNORECASE,
    )


def numeric_values(text: str) -> set[Decimal]:
    text = normalize_spelled_multipliers(text or "")
    text = re.sub(r"(\d(?:[\d,.]*))(?:<[^>]+>)+\s*([千万萬亿億KkMBWw])", r"\1\2", text)
    word_suffixes = "|".join(re.escape(word) for word in sorted(WORD_MULTIPLIERS, key=len, reverse=True))
    text = re.sub(
        rf"(\d(?:[\d,.]*))(?:<[^>]+>)+\s*({word_suffixes})\b\.?",
        r"\1 \2",
        text,
        flags=re.IGNORECASE,
    )
    text = text.replace("\uff0c", ";")
    values = set()
    for token in NUMBER_RE.findall(text):
        parsed = parse_number_token(token)
        if parsed is not None:
            values.add(parsed)
    lowered = text.lower()
    for word, value in NUMBER_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            values.add(value)
    return values


def source_numeric_values(row: dict[str, Any], *, preserve_small: bool = False) -> set[Decimal]:
    src = source_text(row)
    src = re.sub(r"\d+(?:[,.]\d+)?\s*(?:月|월)", "", src)
    src = re.sub(r"(?<=\d)\.(?=\d点)", " ", src)
    src = re.sub(r'(?m)^(\s*\d+)\.(?=\d+(?:级|[:：]))',r'\1. ',src)
    src = re.sub(r'([:：]\d{2}),(?=\d{1,2}[:：])',r'\1;',src)
    src = re.sub(r'第(\d+(?:[,，、]\d+)+)(?=次|名|天)',lambda match:'第'+re.sub(r'[,，、]',';',match[1]),src)
    src = re.sub(r'(?<=每天)(\d+(?:[,，、]\d+)+)(?=时|点)',lambda match:re.sub(r'[,，、]',';',match[1]),src)
    src = re.sub(r'([*×]\d+)(\r?\n)(?=[千万亿億][^\n*]{1,30}\*)',r'\1;\2',src)
    # In CN item lists, *10,5分钟 separates quantity 10 from the next item.
    if src.count('*') > 1 or re.search(r'\*\d+,\d+[Ww][\u3400-\u9fff]',src):
        src = re.sub(r'(\*\d+),(?=\d+(?:分钟|小时|[KkMWw]))', r'\1;', src)
    values = numeric_values(src)
    if CJK_RE.search(src) and not preserve_small:
        values = {
            value
            for value in values
            if not (
                value == value.to_integral_value()
                and Decimal("0") <= value <= Decimal("10")
                and not re.search(rf"(?<!\d){int(value)}\s*%", src)
            )
        }
    reference_en = str(row.get("reference_en") or "")
    for left, right in re.findall(r"(?<![\d:：])(\d+)\s*[-–—]\s*(\d+)(?![\d:：])", reference_en):
        joined = Decimal(left + right)
        if joined in values:
            values.discard(joined)
            values.update((Decimal(left), Decimal(right)))
    return values


def numeric_value_present(value: Decimal, targets: set[Decimal]) -> bool:
    if value in targets:
        return True
    if Decimal("1") <= value <= Decimal("99"):
        if (Decimal("1900") + value) in targets or (Decimal("2000") + value) in targets:
            return True
    return False


def preflight(
    items_jsonl: Path,
    *,
    target_langs: list[str],
    source_rows_jsonl: Path | None = None,
    workbook_count: int = 1,
    full_proofread: bool = False,
) -> dict[str, Any]:
    rows = read_jsonl(items_jsonl)
    from utils.structured_text_template import source_template_diagnostics
    template_findings = source_template_diagnostics(rows)
    unique_keys = {row_key(row, index) for index, row in enumerate(rows, 1)}
    long_text = [row for row in rows if int(row.get("char_len") or len(source_text(row))) > 300]
    source_rows = len(read_jsonl(source_rows_jsonl)) if source_rows_jsonl and source_rows_jsonl.exists() else None
    reasons = []
    if len(unique_keys) > 5000:
        reasons.append("unique_items>5000")
    if len(target_langs) > 4:
        reasons.append("target_languages>4")
    if workbook_count > 1:
        reasons.append("workbook_count>1")
    if full_proofread:
        reasons.append("full_proofread_requested")
    estimated_cells = len(unique_keys) * len(target_langs)
    recommended_shards = 1
    if reasons:
        recommended_shards = max(2, min(8, (estimated_cells // 25000) + 2))
    return {
        "items_jsonl": str(items_jsonl),
        "source_rows_jsonl": str(source_rows_jsonl) if source_rows_jsonl else "",
        "unique_items": len(unique_keys),
        "source_rows": source_rows,
        "target_languages": target_langs,
        "target_language_count": len(target_langs),
        "estimated_target_cells": estimated_cells,
        "long_text_items": len(long_text),
        "source_template_findings": template_findings,
        "source_template_roundtrip_passed": not any(
            item['type'] == 'source_template_invalid' for item in template_findings
        ),
        "workbook_count": workbook_count,
        "large_pack": bool(reasons),
        "large_pack_reasons": reasons,
        "recommended_translation_shards": recommended_shards,
        "recommended_deep_proofread_shards": max(recommended_shards, 4) if full_proofread else recommended_shards,
    }


def add_issue(issues: list[dict[str, Any]], issue_type: str, key: str, lang: str, detail: str) -> None:
    issues.append({"severity": "hard", "type": issue_type, "key": key, "lang": lang, "detail": detail})


def _term_hits(row: dict[str, Any]) -> list[dict[str, Any]]:
    raw = row.get("term_hits") or row.get("term_hits_json") or []
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        raw = parsed
    if not isinstance(raw, list):
        return []
    return [hit for hit in raw if isinstance(hit, dict)]


def _accepted_term_variants(hit: dict[str, Any], lang: str) -> list[str]:
    values: list[str] = []
    translations = hit.get("translations")
    if isinstance(translations, dict) and translations.get(lang):
        values.append(str(translations[lang]))
    if hit.get(lang):
        values.append(str(hit[lang]))

    variants = hit.get("accepted_variants") or hit.get("variants")
    if isinstance(variants, dict):
        raw = variants.get(lang) or []
    else:
        raw = variants or []
    if isinstance(raw, str):
        values.append(raw)
    elif isinstance(raw, list):
        values.extend(str(value) for value in raw if str(value))

    return sorted({value for value in values if value}, key=len, reverse=True)


def _check_required_terms(issues: list[dict[str, Any]], row: dict[str, Any], key: str, lang: str, target: str) -> None:
    for hit in _term_hits(row):
        if not (hit.get("required") or hit.get("strict")):
            continue
        variants = _accepted_term_variants(hit, lang)
        source = hit.get("source") or hit.get("CN") or hit.get("term") or ""
        missing = bool(variants) and not any(variant in target for variant in variants)
        if hit.get('enforcement') == 'shared' and variants:
            from utils.quality_harness_terms import _enforces_contextual_term, term_enforcement_kind
            from utils.quality_harness_rules import _check_person_name_terms, _check_terms
            from utils.term_checker import is_exact_term_metadata
            category = str(hit.get('category') or '')
            primary = str((hit.get('translations') or {}).get(lang) or variants[0])
            kind = term_enforcement_kind(source, primary, category, reference_en=hit.get('reference_en', ''))
            if kind in {'soft', 'skip'}:
                continue
            if kind == 'person':
                missing = all(_check_person_name_terms(key, source_text(row), target, [(source, variant)], lang=lang.lower())
                              for variant in variants)
            else:
                entry = {'primary': primary, 'variants': variants,
                         'enforce_in_context': _enforces_contextual_term(category),
                         'exact_match': is_exact_term_metadata(category)}
                missing = any(issue.severity == 'error' for issue in _check_terms(
                    key, source_text(row), target, {source: entry}, lang=lang.lower()))
        if missing:
            # 主控语境裁决只豁免这一格的精确源/译文，不能扩成全局代词变体。
            waivers = row.get("term_waivers") or []
            if any(isinstance(waiver, dict)
                   and waiver.get("source") == source and waiver.get("lang") == lang
                   and waiver.get("target") == target
                   and waiver.get("cn") == source_text(row)
                   and waiver.get("translation_source") == row.get("translation_source", row.get("cn", ""))
                   and waiver.get("context") == row.get("context", "")
                   and isinstance(waiver.get("reason"), str) and waiver["reason"].strip()
                   for waiver in waivers):
                continue
            add_issue(issues, "term_missing", key, lang, f"required term not used: {source}")


def _markup_surfaces(source: str, target: str) -> tuple[str, str, bool]:
    source_surface, names = SOURCE_ANGLE_NAME_RE.subn(' ', source)
    if not names:
        return source, target, False

    def mask_name(match: re.Match[str]) -> str:
        nonlocal names
        if not names or TECHNICAL_ANGLE_HEAD_RE.match(match[0]):
            return match[0]
        names -= 1
        return ' '

    # Single-word angle tokens are ambiguous with runtime tags. Only mask plain
    # multiword names, and only up to the number of source name slots.
    return source_surface, TARGET_ANGLE_NAME_RE.sub(mask_name, target), True


def pair_integrity_issues(row: dict[str, Any], lang: str, target: str, punctuation_mode: str | None = None) -> list[tuple[str, str]]:
    """Shared source/target checks for cache validation and actual file readback."""
    source = source_text(row)
    issues = json_structure_issues(source, target)
    if wire_markers_changed(source, target):
        issues.append(('relay_context_marker_mismatch', 'target adds, removes, or reorders relay context markers'))
    from utils.xlsx_translation_writeback import cell_text_issues
    issues.extend(cell_text_issues(target))
    from utils.localization_quality_policy import TRANSLATION_ERROR_VALUES
    if target.strip().upper() in TRANSLATION_ERROR_VALUES:
        issues.append(('translation_error_value', 'target is a spreadsheet error value, not a translation'))
    from utils.structured_text_template import json_punctuation_surface
    issues.extend(punctuation_issues(json_punctuation_surface(source, target), lang, punctuation_mode).items())
    tokens = protected_tokens(row)
    prose = target
    for token in tokens:
        prose = prose.replace(token, '')
    if lang.upper() not in CJK_ALLOWED_LANGS and CJK_RE.search(prose):
        issues.append(("cjk_residue", "target still contains CJK ideographs"))
    intentional_questions = bool(re.search(r'[?？]{3}', source))
    if re.search(r'\ufffd|\x00', target) or ('???' in target and not intentional_questions):
        issues.append(("mojibake", "target contains replacement, null, or repeated question marks"))
    from utils.semantic_regression import known_semantic_regressions
    issues.extend(("known_semantic_regression", detail) for detail in known_semantic_regressions(row, lang, target))
    source_counts = protected_token_counts(source, tokens)
    target_counts = protected_token_counts(target, tokens, reference=source)
    for token in tokens:
        required = max(1, source_counts[token])
        actual = target_counts[token]
        if actual < required:
            issues.append(("protected_token_missing", f"missing protected token {token}: expected {required}, got {actual}"))
        elif actual > required:
            issues.append(("protected_token_extra", f"extra protected token {token}: expected {required}, got {actual}"))
    source_markup = any(re.match(r"</?[A-Za-z]", token) for token in tokens)
    is_json, _ = _protected_text_parts(source)
    markup_source, markup_target, readable_angle_names = (source, target, False) if is_json else _markup_surfaces(source, target)
    if (source_markup or readable_angle_names) and not is_json:
        from utils.structured_text_template import _json_token_binding, tokenize_template
        try:
            if _json_token_binding(tokenize_template(markup_source)) != _json_token_binding(tokenize_template(markup_target)):
                issues.append(('markup_binding_mismatch', 'technical tag order or variable formatting scope changed'))
        except ValueError:
            issues.append(('markup_binding_mismatch', 'unterminated technical tag'))
    for token in automatic_protected_tokens(markup_target) - set(tokens):
        if not is_auto_protected_token(token):
            continue
        if token.startswith(("{", "<@", "%", "#")) or (not source_markup and re.match(r"</?[A-Za-z]", token)):
            issues.append(("protected_token_extra", f"unexpected protected token {token}"))
    base_lang = lang.lower().replace('_', '-').split('-')[0]
    source_visible, target_visible = visible_text(source), visible_text(target)
    if base_lang == 'en':
        target_visible = normalize_spelled_multipliers(target_visible)
    def evening(match):
        hour=int(match[1])+12
        return f'{hour}:{match[2]}' if re.search(rf'(?<!\d){hour}[:：]{match[2]}(?!\d)',target_visible) else match[0]
    source_visible=re.sub(r'(?:晚上?|晚间)\s*(1[01]|[1-9])[:：](\d{2})',evening,source_visible)
    if base_lang == 'es' and re.search(r'\bmayor\s+poder\b',target_visible,re.I):
        source_visible=re.sub(r'战力排名第1(?:名|者)?','战力最高',source_visible)
    if re.search(r'\b(?:off|discount|descuento|desconto)\b',target_visible,re.I):
        def discount(match):
            off=Decimal(100)-Decimal(match[1])*10
            return '折扣' if re.search(rf'(?<!\d){off.normalize():f}(?:[.,]0+)?\s*%',target_visible) else match[0]
        source_visible=re.sub(r'(\d+(?:\.\d+)?)折',discount,source_visible)
    target_numbers = numeric_values(target_visible)
    if base_lang in WORDS:
        # Strip cross-language words (PT "dos" is a preposition, ES "dos" is 2).
        target_numbers = {value for token in NUMBER_RE.findall(target_visible) if (value := parse_number_token(token)) is not None}
        words = {**WORDS[base_lang], **({'once': 1, 'twice': 2, 'single': 1} if base_lang == 'en' else {})}
        target_numbers.update(Decimal(value) for word, value in words.items() if re.search(rf'\b{re.escape(word)}\b', target_visible, re.I))
        if re.search(r'每[^，。；\n]{0,16}1\s*(?:次|个|名|辆)', source_visible):
            each = r'\b(?:each|every|per)\b' if base_lang == 'en' else r'\bcada\b'
            if re.search(each, target_visible, re.I): target_numbers.add(Decimal(1))
    for number in re.findall(r'双(\d{1,2})',source_visible):
        if re.search(rf'(?<!\d){number}[./]{number}\.?(?!\d)',target_visible):
            target_numbers.add(Decimal(number))
    if base_lang == 'de':
        months=('Januar','Februar','März','April','Mai','Juni','Juli','August','September','Oktober','November','Dezember')
        def localized_date_range(match):
            month,start,end_month,end=map(int,match.groups())
            if month!=end_month or not 1<=month<=12 or not (1<=start<=31 and 1<=end<=31):
                return match[0]
            pattern=rf'\b(?:vom|von)\s+{start}\.\s*(?:bis|[-–])\s*{end}\.\s+{months[month-1]}\b'
            return ' ' if re.search(pattern,target_visible,re.I) else match[0]
        # Only a complete, matching calendar range can replace these numeric tokens.
        source_visible=re.sub(r'(?<![\d.])(\d{1,2})\.(\d{1,2})\s*[-–~]\s*(\d{1,2})\.(\d{1,2})(?=日期间|活动期间|期间)',localized_date_range,source_visible)
    source_row = {**row, 'cn': source_visible}
    missing = {value for value in source_numeric_values(source_row, preserve_small=base_lang in WORDS) if not numeric_value_present(value, target_numbers)}
    if missing:
        issues.append(("number_missing", f"missing numeric value(s): {sorted(str(value) for value in missing)}"))
    issues.extend(quantity_issues(source, target, lang))
    issues.extend(semantic_constraint_issues(source, target, lang))
    from utils.variable_checker import check_bbcode_tags, check_newlines
    issues.extend((issue.check_type, issue.message) for issue in check_bbcode_tags(0, source, target) + check_newlines(0, source, target))
    if source.count('\n') != target.count('\n'):
        issues.append(('newline_mismatch', f"Physical newline count mismatch: source={source.count(chr(10))}, target={target.count(chr(10))}"))
    if re.findall(r'\r\n|\r|\n', source) != re.findall(r'\r\n|\r|\n', target):
        issues.append(('newline_mismatch', 'physical line-ending sequence changed'))
    return list(dict.fromkeys(issues))


def cache_lint(
    cache_jsonl: Path,
    *,
    target_langs: list[str],
    term_base: Path | None = None,
    punctuation_mode: str | None = None,
) -> dict[str, Any]:
    rows = read_jsonl(cache_jsonl)
    target_langs = parse_langs(target_langs)
    issues: list[dict[str, Any]] = []
    if not rows:
        add_issue(issues, "empty_cache", "", "", "cache contains no source rows")
    if not target_langs:
        add_issue(issues, "target_languages_missing", "", "", "no target languages requested")
    seen: set[str] = set()
    unauthorized = Counter()
    requested = set(target_langs)
    terms: list[dict[str, Any]] = []
    match_terms = None
    if term_base is not None:
        from utils.large_text_multilingual_pack import _load_terms, _term_hits as find_term_hits

        terms = _load_terms(term_base, target_langs)
        match_terms = find_term_hits
    for index, row in enumerate(rows, 1):
        key = row_key(row, index)
        if key in seen:
            add_issue(issues, "duplicate_key", key, "", "cache contains duplicate source key")
        seen.add(key)
        extras = explicit_translation_langs(row) - requested
        for lang in sorted(extras):
            unauthorized[lang] += 1
            add_issue(issues, "unauthorized_language", key, lang, "translation cache contains a language that was not requested")

        effective_row = row
        if match_terms is not None:
            expected_hits = match_terms(
                source_text(row), terms,
                source_en=str(row.get("translation_source") or row.get("reference_en") or "")
                if row.get("source_mode") == "en" else None,
            )
            actual_hits = _term_hits(row)
            expected_snapshot = json.dumps(expected_hits, ensure_ascii=False, sort_keys=True)
            actual_snapshot = json.dumps(actual_hits, ensure_ascii=False, sort_keys=True)
            if expected_snapshot != actual_snapshot:
                add_issue(
                    issues,
                    "term_hit_snapshot_mismatch",
                    key,
                    "",
                    "cached term hits do not match the selected term-base snapshot",
                )
            effective_row = {**row, "term_hits": expected_hits}

        unresolved = unresolved_review_detail(row)
        if unresolved:
            add_issue(issues, "unresolved_review_finding", key, "", unresolved)
        for lang in target_langs:
            target = row_translation(row, lang)
            if row.get("opaque_payload_preserved") is True:
                from utils.xlsx_translation_writeback import cell_text_issues
                for issue_type, detail in cell_text_issues(target):
                    add_issue(issues, issue_type, key, lang, detail)
                if target != source_text(row):
                    add_issue(issues, "opaque_payload_changed", key, lang, "opaque source payload must be preserved exactly")
                continue
            if not target.strip():
                add_issue(issues, "empty_translation", key, lang, "target translation is empty")
                continue
            for issue_type, detail in pair_integrity_issues(row, lang, target, punctuation_mode):
                add_issue(issues, issue_type, key, lang, detail)
            _check_required_terms(issues, effective_row, key, lang, target)

    by_type = Counter(issue["type"] for issue in issues)
    return {
        "cache_jsonl": str(cache_jsonl),
        "checked_items": len(rows),
        "target_languages": target_langs,
        "hard_blockers": len(issues),
        "hard_by_type": dict(sorted(by_type.items())),
        "unauthorized_languages": dict(sorted(unauthorized.items())),
        "issues": issues,
        "ok_to_apply": len(issues) == 0,
    }


def copy_cell_style(src: Any, dst: Any) -> None:
    if not src.has_style:
        return
    dst._style = copy(src._style)
    if src.number_format:
        dst.number_format = src.number_format
    if src.font:
        dst.font = copy(src.font)
    if src.fill:
        dst.fill = copy(src.fill)
    if src.border:
        dst.border = copy(src.border)
    if src.alignment:
        dst.alignment = copy(src.alignment)
    if src.protection:
        dst.protection = copy(src.protection)


def apply_dry_run(template_xlsx: Path, output_xlsx: Path) -> dict[str, Any]:
    if template_xlsx.resolve() == output_xlsx.resolve():
        raise ValueError("dry-run output must not overwrite the source workbook")
    workbook = load_workbook(template_xlsx)
    try:
        sheet = workbook.active
        source = sheet.cell(row=1, column=min(2, sheet.max_column))
        target = sheet.cell(row=2, column=source.column)
        target.value = "dry-run"
        copy_cell_style(source, target)
        output_xlsx.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(output_xlsx)
    finally:
        workbook.close()
    from utils.xlsx_translation_writeback import validate_xlsx

    validation = validate_xlsx(output_xlsx)
    return {
        "ok": validation["ok"],
        "template": str(template_xlsx),
        "output": str(output_xlsx),
        "style_copy": "safe_copy",
        "normal_open": validation["normal_open"],
        "invalid_style_refs": validation["invalid_style_refs"],
    }


def is_process_file(path: Path) -> bool:
    lowered = path.name.lower()
    return (
        path.name.startswith("_")
        or path.suffix.lower() in PROCESS_SUFFIXES
        or "manifest" in lowered
        or "workpack" in lowered
        or "response" in lowered
    )


def _looks_like_translation_sheet(headers: list[str], target_langs: list[str]) -> bool:
    header_set = {header.upper() for header in headers if header}
    aliases = {name.upper() for lang in target_langs for name in target_header_candidates(lang)}
    if header_set.intersection(aliases):
        return True
    return bool(header_set.intersection(SOURCE_HEADERS))


def readback_gate(delivery_dir: Path, *, target_langs: list[str], punctuation_mode: str | None = None,
                  scope_cache: Path | None = None) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    files = []
    checked_cells = 0
    checked_workbooks = 0
    scope = None
    scope_seen = set()
    scope_languages = {}
    if scope_cache is not None:
        scope = set()
        if not scope_cache.is_file():
            add_issue(issues, 'readback_scope_missing', str(scope_cache), '', 'scope cache is missing')
        else:
            for item in read_jsonl(scope_cache):
                for lang in target_langs:
                    if lang.upper() in explicit_translation_langs(item):
                        scope.add((str(item.get('source_file') or ''), str(item.get('sheet') or ''), int(item.get('row') or 0), lang.upper()))
            for name, sheet_name, _, lang in scope:
                scope_languages.setdefault((name, sheet_name), set()).add(lang)
        if not scope:
            add_issue(issues, 'readback_scope_empty', str(scope_cache), '', 'scope contains no requested target cells')
    if not delivery_dir.exists():
        add_issue(issues, "delivery_dir_missing", str(delivery_dir), "", "delivery directory does not exist")
        return {"delivery_dir": str(delivery_dir), "exists": False, "hard_blockers": len(issues), "issues": issues, "files": files}

    for path in sorted(p for p in delivery_dir.iterdir() if p.is_file()):
        files.append({"name": path.name, "bytes": path.stat().st_size})
        if is_process_file(path):
            add_issue(issues, "process_file_in_delivery", path.name, "", "delivery directory contains process/log/work files")
        if path.suffix.lower() != ".xlsx":
            continue
        if path.name.lower() in SUPPORT_WORKBOOK_NAMES:
            continue

        workbook = load_workbook(path, read_only=True, data_only=True)
        recognized = False
        try:
            for sheet in workbook.worksheets:
                if scope is not None and (path.name, sheet.title) not in scope_languages:
                    continue
                first_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
                headers = [str(value).strip().upper() if value is not None else "" for value in first_row]
                if not _looks_like_translation_sheet(headers, target_langs):
                    continue
                recognized = True
                source_col = next(
                    (index for index, header in enumerate(headers) if header in SOURCE_HEADERS),
                    None,
                )
                if source_col is None:
                    add_issue(issues, "source_column_missing", f"{path.name}:{sheet.title}", "", "cannot validate targets without a source column")
                    continue
                id_col = next(
                    (index for index, header in enumerate(headers) if header in {"ID", "KEY", "索引ID"}),
                    None,
                )
                target_columns: list[tuple[str, int]] = []
                for lang in target_langs:
                    if scope is not None and lang.upper() not in scope_languages[(path.name, sheet.title)]:
                        continue
                    candidates = {name.upper() for name in target_header_candidates(lang)}
                    matches = [i for i, header in enumerate(headers) if header in candidates and i != id_col]
                    if len(matches) > 1:
                        add_issue(issues, "ambiguous_target_column", f"{path.name}:{sheet.title}", lang, "multiple columns match target language")
                        continue
                    col_index = matches[0] if matches else None
                    if col_index is None:
                        add_issue(issues, "target_column_missing", f"{path.name}:{sheet.title}", lang, "target language column is missing")
                        continue
                    target_columns.append((lang, col_index))
                if not target_columns:
                    continue
                for row_index, row_values in enumerate(sheet.iter_rows(min_row=2, values_only=True), 2):
                    if source_col is not None:
                        source = row_values[source_col] if source_col < len(row_values) else None
                        row_id = row_values[id_col] if id_col is not None and id_col < len(row_values) else None
                        if (source is None or str(source).strip() == "") and (
                            row_id is None or str(row_id).strip() == ""
                        ):
                            continue
                    for lang, col_index in target_columns:
                        scoped_cell = (path.name, sheet.title, row_index, lang.upper())
                        if scope is not None and scoped_cell not in scope:
                            continue
                        scope_seen.add(scoped_cell)
                        checked_cells += 1
                        value = row_values[col_index] if col_index < len(row_values) else None
                        if value is None or str(value).strip() == "":
                            add_issue(issues, "blank_target_cell", f"{path.name}:{sheet.title}!R{row_index}C{col_index + 1}", lang, "target cell is blank")
                        else:
                            pair = {"cn": str(source or "")}
                            for issue_type, detail in pair_integrity_issues(pair, lang, str(value), punctuation_mode):
                                add_issue(issues, issue_type, f"{path.name}:{sheet.title}!R{row_index}C{col_index + 1}", lang, detail)
            if recognized:
                checked_workbooks += 1
            else:
                add_issue(issues, "translation_sheet_missing", path.name, "", "no recognized source/target sheet")
        finally:
            workbook.close()

    if scope is not None:
        for name, sheet, row_index, lang in sorted(scope - scope_seen):
            add_issue(issues, 'readback_scope_cell_missing', f'{name}:{sheet}!R{row_index}', lang, 'requested scope cell was not read')
    if not checked_workbooks or not checked_cells:
        add_issue(issues, "empty_delivery", str(delivery_dir), "", "no translated cells were checked")
    by_type = Counter(issue["type"] for issue in issues)
    return {
        "delivery_dir": str(delivery_dir),
        "exists": True,
        "file_count": len(files),
        "checked_workbooks": checked_workbooks,
        "checked_target_cells": checked_cells,
        "scope_cache": str(scope_cache) if scope_cache else None,
        "files": files,
        "target_languages": target_langs,
        "hard_blockers": len(issues),
        "hard_by_type": dict(sorted(by_type.items())),
        "issues": issues,
        "readback_verified": len(issues) == 0,
    }


def write_or_print(result: dict[str, Any], out_path: Path | None, *, quiet: bool = False) -> None:
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if quiet:
        summary = {key: result.get(key) for key in ["hard_blockers", "checked_items", "unique_items", "estimated_target_cells", "file_count", "ok_to_apply", "readback_verified"] if key in result}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Preflight and deterministic gates for large multilingual localization packs.")
    sub = parser.add_subparsers(dest="command", required=True)

    pre = sub.add_parser("preflight", help="Estimate task size and required large-pack gates before translation.")
    pre.add_argument("--items-jsonl", required=True, type=Path)
    pre.add_argument("--source-rows-jsonl", type=Path)
    pre.add_argument("--target-langs", required=True)
    pre.add_argument("--workbook-count", type=int, default=1)
    pre.add_argument("--full-proofread", action="store_true")
    pre.add_argument("--out", type=Path)
    pre.add_argument("--quiet", action="store_true")

    lint = sub.add_parser("cache-lint", help="Block workbook/docx writes until translation cache has no hard blockers.")
    lint.add_argument("--cache-jsonl", required=True, type=Path)
    lint.add_argument("--target-langs", required=True)
    lint.add_argument("--term-base", type=Path)
    lint.add_argument("--punctuation-mode", choices=["ascii", "typographic"])
    lint.add_argument("--out", type=Path)
    lint.add_argument("--quiet", action="store_true")

    dry = sub.add_parser("apply-dry-run", help="Verify workbook style copy/write/save before a large apply.")
    dry.add_argument("--template-xlsx", required=True, type=Path)
    dry.add_argument("--output-xlsx", required=True, type=Path)
    dry.add_argument("--out", type=Path)
    dry.add_argument("--quiet", action="store_true")

    readback = sub.add_parser("readback-gate", help="Verify final delivery directory is clean and target columns are filled.")
    readback.add_argument("--delivery-dir", required=True, type=Path)
    readback.add_argument("--target-langs", required=True)
    readback.add_argument("--punctuation-mode", choices=["ascii", "typographic"])
    readback.add_argument("--scope-cache", type=Path, help="Explicit accepted cache for a partial update; missing scope cells still block.")
    readback.add_argument("--out", type=Path)
    readback.add_argument("--quiet", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "preflight":
        result = preflight(
            args.items_jsonl,
            target_langs=parse_langs(args.target_langs),
            source_rows_jsonl=args.source_rows_jsonl,
            workbook_count=args.workbook_count,
            full_proofread=args.full_proofread,
        )
        write_or_print(result, args.out, quiet=args.quiet)
        return 0
    if args.command == "cache-lint":
        result = cache_lint(
            args.cache_jsonl,
            target_langs=parse_langs(args.target_langs),
            term_base=args.term_base,
            punctuation_mode=args.punctuation_mode,
        )
        write_or_print(result, args.out, quiet=args.quiet)
        return 0 if result["hard_blockers"] == 0 else 1
    if args.command == "apply-dry-run":
        result = apply_dry_run(args.template_xlsx, args.output_xlsx)
        write_or_print(result, args.out, quiet=args.quiet)
        return 0
    if args.command == "readback-gate":
        result = readback_gate(args.delivery_dir, target_langs=parse_langs(args.target_langs), punctuation_mode=args.punctuation_mode, scope_cache=args.scope_cache)
        write_or_print(result, args.out, quiet=args.quiet)
        return 0 if result["hard_blockers"] == 0 else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
