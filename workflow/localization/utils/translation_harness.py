"""Agent-operated full translation harness for language tables.

The harness does not call any model API. It prepares row-level workpacks for the
main agent, validates the agent-written response, and writes translations back
by ID so the existing QA pipeline can run unchanged.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from process_language import _load_term_base
from utils.excel_reader import get_text_pairs, read_language_file, resolve_language_index
from utils.language_config import SUPPORTED_TRANSLATION_LANGUAGES, normalize_language_code
from utils.localization_quality_policy import QUALITY_POLICY_VERSION, localization_quality_policy, requires_name_semantic_check
from utils.name_policy import build_name_policy, resolve_name_type
from utils.source_reference import (
    collect_english_references,
    normalize_source_mode,
)
from utils.term_checker import _select_longest_source_terms
from utils.text_normalize import extract_vars, strip_tags_and_vars
from utils.ui_detector import is_ui_text
from utils.ui_length_checker import assess_ui_length, is_short_text_candidate


_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_SENTENCE_PUNCT_RE = re.compile(r"[.!?\u3002\uff01\uff1f\uff1b;]")
_GENERIC_BBCODE_RE = re.compile(
    r"\[/?(?:size|color|b|i|u|s)(?:=[^\]]+)?\]",
    re.IGNORECASE,
)

_SOFT_TERMS = {
    "\u83b7\u5f97",
    "\u6392\u540d",
    "\u664b\u7ea7",
    "\u6982\u7387",
    "\u9009\u62e9",
    "\u4e0d\u8db3",
    "\u7ee7\u7eed",
    "\u52a0\u901f",
    "\u5f3a\u5316",
    "\u7ae0",
}

_SYSTEM_PROMPT_HINTS = (
    "\u8bf7",
    "\u5931\u8d25",
    "\u6210\u529f",
    "\u65e0\u6cd5",
    "\u4e0d\u80fd",
    "\u4e0d\u8db3",
    "\u672a",
    "\u5df2",
    "\u7a0d\u540e",
    "\u9891\u7e41",
    "\u606d\u559c",
    "\u9057\u61be",
)

_RULE_HINTS = (
    "\u53ef",
    "\u6bcf",
    "\u5f53",
    "\u82e5",
    "\u5982\u679c",
    "\u9700\u8981",
    "\u7528\u4e8e",
    "\u5f71\u54cd",
    "\u901a\u8fc7",
    "\u53c2\u4e0e",
    "\u5b8c\u6210",
)

RowId = int | str


@dataclass(frozen=True)
class TargetColumnStatus:
    total_rows: int
    empty_rows: int
    chinese_rows: int
    requires_full_translation: bool
    reason: str


@dataclass(frozen=True)
class PreparedTranslationHarness:
    workpack_path: Path
    manifest_path: Path
    response_template_path: Path
    target_status: TargetColumnStatus
    manifest: dict[str, Any]


@dataclass(frozen=True)
class AppliedTranslationHarness:
    final_workbook_path: Path
    cache_path: Path
    summary_path: Path
    row_count: int


def prepare_translation_harness(
    input_path: str | Path,
    term_base_path: str | Path | None = None,
    lang: str = "en",
    output_dir: str | Path | None = None,
    lang_index: int | None = None,
    style_hint: str = "",
    source_mode: str = "cn",
) -> PreparedTranslationHarness:
    """Prepare a translation workpack and strict manifest."""
    lang = _require_supported_translation_lang(lang)

    input_path = Path(input_path)
    output_dir = Path(output_dir) if output_dir else input_path.parent / "translation_harness"
    output_dir.mkdir(parents=True, exist_ok=True)
    style_hint = _normalize_style_hint(style_hint)
    source_mode = normalize_source_mode(source_mode)

    df, col_map = read_language_file(str(input_path))
    resolved_lang_index = resolve_language_index(col_map, lang, lang_index)
    pairs = get_text_pairs(df, col_map, lang_index=resolved_lang_index)
    term_lookup = _load_term_base(str(term_base_path) if term_base_path else None, lang=lang)
    active_indexes = [
        index
        for index, pair in pairs.iterrows()
        if _coerce_row_id(pair["id"]) is not None
    ]
    english_references, english_reference_status = collect_english_references(
        df,
        col_map,
        active_indexes,
        target_lang=lang,
        source_mode=source_mode,
    )
    cache = _load_translation_cache(
        input_path.parent,
        lang,
        style_hint=style_hint,
        source_mode=source_mode,
        term_lookup=term_lookup if term_base_path else None,
    )

    target_status = analyze_target_column(pairs, lang=lang)
    rows = []
    for pair_index, pair in pairs.iterrows():
        row_id = _coerce_row_id(pair["id"])
        if row_id is None:
            continue
        source = str(pair["original"])
        reference = english_references.get(pair_index)
        reference_en = reference.text if reference else ""
        reference_en_status = reference.status if reference else "not_requested"
        translation_source = reference_en if source_mode == "en" else source
        current_target = _seed_target(source, str(pair["translation"]), target_status, lang=lang)
        cached_translation = cache.get(
            (source, reference_en, reference_en_status),
            "",
        )
        term_hits = _term_hits(source, term_lookup)
        name_type = resolve_name_type(source, term_lookup)
        name_policy = build_name_policy(name_type, lang=lang)
        text_type = name_type or classify_text(source, current_target)
        ui_meta = _build_ui_length_meta(row_id, source, current_target, lang=lang)
        rows.append(
            {
                "id": row_id,
                "source": source,
                "source_cn": source,
                "translation_source": translation_source,
                "source_mode": source_mode,
                "reference_en": reference_en,
                "reference_en_status": reference_en_status,
                "current_target": current_target,
                "text_type": text_type,
                "placeholders": extract_vars(source),
                "tags": _extract_tags(source),
                "newline_shape": _newline_shape(source),
                "term_hits": term_hits,
                "ui_length_meta": ui_meta,
                "name_type": name_type,
                "name_policy": name_policy,
                "style_hint": style_hint,
                "language_quality_policy": localization_quality_policy(lang),
                "language_quality_policy_version": QUALITY_POLICY_VERSION,
                "cache_hit": bool(cached_translation),
                "cached_translation": cached_translation,
            }
        )

    manifest = {
        "version": 2,
        "language": lang,
        "source_mode": source_mode,
        "english_reference_status": (
            english_reference_status.to_dict() if english_reference_status else None
        ),
        "input_path": str(input_path),
        "input_sha256": _sha256_file(input_path),
        "lang_index": resolved_lang_index,
        "row_ids": [row["id"] for row in rows],
        "target_status": target_status.__dict__,
        "style_profile": _build_style_profile(
            rows,
            style_hint=style_hint,
            source_mode=source_mode,
        ),
        "response_protocol": "jsonl:{id:int|str,translation:str}",
    }

    workpack_path = output_dir / "translation_workpack.jsonl"
    manifest_path = output_dir / "translation_manifest.json"
    response_template_path = output_dir / "translation_response.jsonl"

    _write_jsonl(workpack_path, rows)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_jsonl(
        response_template_path,
        [{"id": row["id"], "translation": row.get("cached_translation", "")} for row in rows],
    )

    return PreparedTranslationHarness(
        workpack_path=workpack_path,
        manifest_path=manifest_path,
        response_template_path=response_template_path,
        target_status=target_status,
        manifest=manifest,
    )


def apply_translation_response(
    input_path: str | Path,
    manifest_path: str | Path,
    response_path: str | Path,
    output_dir: str | Path | None = None,
    lang: str = "en",
) -> AppliedTranslationHarness:
    """Validate a translation response and write a final workbook by ID."""
    input_path = Path(input_path)
    manifest_path = Path(manifest_path)
    response_path = Path(response_path)
    output_dir = Path(output_dir) if output_dir else input_path.parent / "translation_harness"
    output_dir.mkdir(parents=True, exist_ok=True)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    lang = _require_supported_translation_lang(lang)
    manifest_lang = _require_supported_translation_lang(manifest.get("language", lang))
    if lang != manifest_lang:
        raise ValueError(f"language mismatch: response apply requested {lang}, manifest is {manifest_lang}")
    if _sha256_file(input_path) != manifest.get("input_sha256"):
        raise ValueError("input drift detected before applying translation response")

    workpack_path = manifest_path.parent / "translation_workpack.jsonl"
    workpack = _read_jsonl(workpack_path)
    if not workpack or [row.get('id') for row in workpack] != manifest.get('row_ids'):
        raise ValueError('workpack coverage differs from manifest')
    source_frame, source_columns = read_language_file(str(input_path))
    source_pairs = get_text_pairs(source_frame, source_columns, lang_index=int(manifest.get('lang_index', 0)))
    bound_rows = [(_coerce_row_id(pair['id']), str(pair['original'])) for _, pair in source_pairs.iterrows()
                  if _coerce_row_id(pair['id']) is not None]
    if [(row.get('id'), row.get('source')) for row in workpack] != bound_rows:
        raise ValueError('workpack source/ID binding differs from input workbook')
    for row in workpack:
        source = row['source']
        if (row.get('source_cn', source) != source or row.get('placeholders') != extract_vars(source)
                or row.get('tags') != _extract_tags(source) or row.get('newline_shape') != _newline_shape(source)):
            raise ValueError('workpack format contract differs from input workbook')
    expected_ids = [_coerce_row_id(row["id"]) for row in workpack]
    responses = parse_translation_response(response_path)
    _validate_response_ids(expected_ids, responses)
    _validate_response_surface(workpack, responses)

    final_path = output_dir / f"{input_path.stem}_\u6700\u7ec8\u7248.xlsx"
    if final_path.exists():
        raise FileExistsError(f'output already exists: {final_path}')
    with tempfile.TemporaryDirectory(prefix='.translation-stage-', dir=output_dir) as directory:
        staged = Path(directory) / final_path.name
        shutil.copy2(input_path, staged)
        _write_translations_to_workbook(
            workbook_path=staged,
            responses=responses,
            lang_index=int(manifest.get("lang_index", 0)),
        )
        staged.rename(final_path)

    style_profile = manifest.get("style_profile", {})
    style_hint = ""
    source_mode = normalize_source_mode(manifest.get("source_mode", "cn"))
    if isinstance(style_profile, dict):
        style_hint = _normalize_style_hint(style_profile.get("project_hint", ""))
    cache_path = _update_translation_cache(
        input_path.parent,
        lang,
        workpack,
        responses,
        style_hint=style_hint,
        source_mode=source_mode,
    )
    summary_path = output_dir / "translation_apply_summary.json"
    summary = {
        "final_workbook": str(final_path),
        "row_count": len(expected_ids),
        "cache_path": str(cache_path),
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    return AppliedTranslationHarness(
        final_workbook_path=final_path,
        cache_path=cache_path,
        summary_path=summary_path,
        row_count=len(expected_ids),
    )


def analyze_target_column(pairs, lang: str = "en") -> TargetColumnStatus:
    total = 0
    empty = 0
    chinese = 0
    for _, row in pairs.iterrows():
        source = str(row["original"]).strip()
        target = str(row["translation"]).strip()
        if not source:
            continue
        total += 1
        if not target or target.lower() == "nan":
            empty += 1
        elif _looks_like_source_seed(target, lang):
            chinese += 1

    combined = empty + chinese
    requires = total > 0 and (empty / total >= 0.8 or chinese / total >= 0.5 or combined / total >= 0.5)
    if empty / max(total, 1) >= 0.8:
        reason = "empty_target_column"
    elif chinese / max(total, 1) >= 0.5:
        reason = "chinese_seed_target_column"
    elif combined / max(total, 1) >= 0.5:
        reason = "empty_or_chinese_seed_target_column"
    else:
        reason = "existing_target_translation"

    return TargetColumnStatus(
        total_rows=total,
        empty_rows=empty,
        chinese_rows=chinese,
        requires_full_translation=requires,
        reason=reason,
    )


def classify_text(source: str, current_target: str = "") -> str:
    visible = strip_tags_and_vars(source)
    is_ui, _, _ = is_ui_text(source, current_target or visible)
    if is_short_text_candidate(source, current_target or source) and is_ui:
        return "ui_short"
    if any(hint in source for hint in _SYSTEM_PROMPT_HINTS):
        return "system_prompt"
    if any(hint in source for hint in _RULE_HINTS):
        return "rule_text"
    if len(visible) <= 12 and not _SENTENCE_PUNCT_RE.search(visible):
        return "name_or_item"
    return "description"


def parse_translation_response(response_path: str | Path) -> dict[RowId, str]:
    responses: dict[RowId, str] = {}
    duplicate_ids: set[RowId] = set()
    for raw_line in Path(response_path).read_text(encoding="utf-8").split('\n'):
        line = raw_line.strip().lstrip("\ufeff")
        if not line:
            continue
        row_id: RowId | None
        translation: str
        try:
            from utils.structured_text_template import _strict_json_loads
            item = _strict_json_loads(line)
            row_id = _coerce_row_id(item["id"])
            translation = item["translation"]
            if not isinstance(translation, str):
                raise ValueError('translation response values must be strings')
        except json.JSONDecodeError:
            match = re.match(r"^(\d+)\s*\|\s*(.+)$", line)
            if not match:
                raise ValueError(f"invalid response line: {line}") from None
            row_id = _coerce_row_id(match.group(1))
            translation = match.group(2)
        if row_id is None:
            raise ValueError(f"invalid response ID: {line}")
        if row_id in responses:
            duplicate_ids.add(row_id)
        responses[row_id] = translation
    if duplicate_ids:
        raise ValueError(f"duplicate response IDs: {sorted(duplicate_ids)}")
    return responses


def _seed_target(source: str, target: str, status: TargetColumnStatus, lang: str = "en") -> str:
    target = str(target or "").strip()
    if not status.requires_full_translation:
        return target
    if not target or target.lower() == "nan" or _looks_like_source_seed(target, lang):
        return source
    return target


def _looks_like_source_seed(target: str, lang: str) -> bool:
    text = str(target or "")
    if not _CJK_RE.search(text):
        return False
    if lang == "ja" and re.search(r"[\u3040-\u30ff]", text):
        return False
    return lang != "ja"


def _build_ui_length_meta(row_id: RowId, source: str, target: str, lang: str = "en") -> dict[str, Any] | None:
    is_ui, _, _ = is_ui_text(source, target)
    assessment = assess_ui_length(row_id, source, target, is_ui=is_ui, lang=lang)
    if not assessment:
        return None
    return {
        "policy": assessment.policy,
        "source_length": assessment.source_length,
        "target_length": assessment.target_length,
        "budget": assessment.budget,
        "reason": assessment.reason,
    }


def _term_hits(source: str, term_lookup: dict[str, dict]) -> list[dict[str, Any]]:
    hits = []
    selected_terms = _select_longest_source_terms(
        source,
        (cn_term for cn_term in term_lookup if len(str(cn_term)) >= 2),
    )
    for cn_term in selected_terms:
        term = term_lookup[cn_term]
        cn = str(cn_term)
        primary = str(term.get("primary", "")) if isinstance(term, dict) else str(term)
        variants = term.get("variants", []) if isinstance(term, dict) else []
        category = str(term.get("category", "")) if isinstance(term, dict) else ""
        name_type = str(term.get("name_type", "")) if isinstance(term, dict) else ""
        strength = "soft" if cn in _SOFT_TERMS else "strong"
        hits.append(
            {
                "source": cn,
                "target": primary,
                "variants": [str(v) for v in variants],
                "strength": strength,
                "category": category,
                "name_type": name_type,
            }
        )
        if len(hits) >= 12:
            break
    return hits


def _build_style_profile(
    rows: list[dict[str, Any]],
    style_hint: str = "",
    source_mode: str = "cn",
) -> dict[str, Any]:
    buckets: dict[str, list[RowId]] = {}
    for row in rows:
        buckets.setdefault(str(row["text_type"]), []).append(row["id"])
    samples = {key: value[:5] for key, value in buckets.items()}
    return {
        "project_hint": _normalize_style_hint(style_hint),
        "source_mode": normalize_source_mode(source_mode),
        "source_policy": (
            "english_primary_with_chinese_backcheck"
            if source_mode == "en"
            else "chinese_primary_with_english_reference"
            if source_mode == "cn+en"
            else "chinese_primary"
        ),
        "quality_target": "production_readable",
        "case_policy": "sentence_case_for_status_prompt_text",
        "term_policy": "strong_terms_required_soft_terms_guidance",
        "name_policy": {
            "skill_names": "explicit_glossary_category_only; prefer_two_readable_words",
            "location_names": "explicit_glossary_category_only; prefer_two_content_words",
            "building_names": (
                "explicit_glossary_category_only; prefer_two_content_words; "
                "treat_as_mobile_map_ui; separate_level_and_tier_badges_when_supported"
            ),
            "priority": "meaning_and_uniqueness_before_length",
        },
        "calibration_samples": samples,
    }


def _extract_tags(text: str) -> list[str]:
    return _GENERIC_BBCODE_RE.findall(str(text))


def _newline_shape(text: str) -> dict[str, int]:
    raw = str(text)
    return {
        "actual": raw.count("\n"),
        "escaped": raw.count("\\n"),
    }


def _validate_response_ids(expected_ids: list[RowId | None], responses: dict[RowId, str]) -> None:
    if any(row_id is None for row_id in expected_ids):
        raise ValueError("manifest contains invalid row IDs")
    actual_ids = list(responses.keys())
    expected_set = set(row_id for row_id in expected_ids if row_id is not None)
    actual_set = set(actual_ids)
    missing = sorted(expected_set - actual_set, key=lambda value: str(value))
    extra = sorted(actual_set - expected_set, key=lambda value: str(value))
    if missing:
        raise ValueError(f"missing response IDs: {missing}")
    if extra:
        raise ValueError(f"extra response IDs: {extra}")
    if actual_ids != expected_ids:
        raise ValueError("response ID order differs from manifest")


def _validate_response_surface(workpack: list[dict[str, Any]], responses: dict[RowId, str]) -> None:
    for row in workpack:
        row_id = _coerce_row_id(row["id"])
        if row_id is None:
            raise ValueError(f"invalid workpack ID: {row.get('id')}")
        translation = responses[row_id]
        from utils.xlsx_translation_writeback import cell_text_issues
        if storage := cell_text_issues(translation):
            raise ValueError(f'invalid target for ID {row_id}: {storage}')
        if not translation.strip():
            raise ValueError(f"empty translation for ID {row_id}")
        expected_vars = Counter(row.get("placeholders", []))
        actual_vars = Counter(extract_vars(translation))
        if actual_vars != expected_vars:
            raise ValueError(f"placeholder mismatch for ID {row_id}: expected {dict(expected_vars)}, got {dict(actual_vars)}")
        expected_tags = Counter(row.get("tags", []))
        actual_tags = Counter(_extract_tags(translation))
        if actual_tags != expected_tags:
            raise ValueError(f"tag mismatch for ID {row_id}: expected {dict(expected_tags)}, got {dict(actual_tags)}")
        expected_newlines = row.get("newline_shape", {})
        if _newline_shape(translation) != expected_newlines:
            raise ValueError(f"newline mismatch for ID {row_id}")
        from utils.large_text_multilingual_gate import pair_integrity_issues
        from utils.structured_text_template import JSON_HARD_ISSUES
        format_types = JSON_HARD_ISSUES | {'markup_binding_mismatch', 'newline_mismatch',
                                          'protected_token_missing', 'protected_token_extra'}
        source = str(row.get('source_cn', row.get('source', '')))
        failures = [(kind, detail) for kind, detail in pair_integrity_issues({'cn': source}, '', translation)
                    if kind in format_types]
        if failures:
            raise ValueError(f'format integrity failed for ID {row_id}: {failures}')


def _write_translations_to_workbook(workbook_path: Path, responses: dict[RowId, str], lang_index: int) -> None:
    df, col_map = read_language_file(str(workbook_path))
    id_col_name = col_map["id_col"]
    trans_col_name = col_map["languages"][lang_index]["translation_col"]

    wb = load_workbook(workbook_path)
    ws = wb.worksheets[0]
    headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
    id_col = headers.index(id_col_name) + 1
    trans_col = headers.index(trans_col_name) + 1
    changed = []
    matched = set()
    try:
        for row_idx in range(2, ws.max_row + 1):
            row_id = _coerce_row_id(ws.cell(row_idx, id_col).value)
            if row_id in responses:
                if row_id in matched:
                    raise ValueError(f'duplicate target row ID: {row_id}')
                matched.add(row_id)
                from utils.xlsx_translation_writeback import cell_text_issues
                if storage := cell_text_issues(responses[row_id]):
                    raise ValueError(f'invalid target for ID {row_id}: {storage}')
                cell = ws.cell(row_idx, trans_col)
                cell.value = responses[row_id]
                cell.data_type = 's'
                changed.append((row_idx, responses[row_id]))
        if matched != set(responses):
            raise ValueError('response IDs were not all written to the workbook')
        wb.save(workbook_path)
    finally:
        wb.close()
    readback = load_workbook(workbook_path)
    try:
        for row_idx, expected in changed:
            cell = readback.worksheets[0].cell(row_idx, trans_col)
            if cell.value != expected or cell.data_type != 's':
                raise ValueError(f'target readback mismatch at row {row_idx}')
    finally:
        readback.close()


def _load_translation_cache(
    project_dir: Path,
    lang: str,
    style_hint: str = "",
    source_mode: str = "cn",
    term_lookup: dict[str, dict] | None = None,
) -> dict[tuple[str, str, str], str]:
    cache_path = project_dir / ".translation_cache" / f"{lang}.jsonl"
    if not cache_path.exists():
        return {}
    requested_hint = _normalize_style_hint(style_hint)
    requested_source_mode = normalize_source_mode(source_mode)
    cache: dict[tuple[str, str, str], str] = {}
    for row in _read_jsonl(cache_path):
        cached_hint = _normalize_style_hint(row.get("style_hint", ""))
        if cached_hint != requested_hint:
            continue
        cached_source_mode = normalize_source_mode(row.get("source_mode", "cn"))
        if cached_source_mode != requested_source_mode:
            continue
        source = str(row.get("source", ""))
        exact_term = (term_lookup or {}).get(source.strip(), {})
        exact_hits = [{'source': source, 'category': exact_term.get('category', '')}] if isinstance(exact_term, dict) else []
        is_name = requires_name_semantic_check({**row, 'cn': source, 'term_hits': exact_hits})
        if (lang == 'vi' or is_name) and row.get('language_quality_policy_version') != QUALITY_POLICY_VERSION:
            continue
        if is_name and term_lookup is not None and row.get('term_hits') != _term_hits(source, term_lookup):
            continue
        reference_en = str(row.get("reference_en", ""))
        reference_en_status = str(row.get("reference_en_status", "not_requested"))
        translation = str(row.get("translation", ""))
        if source and translation:
            cache[(source, reference_en, reference_en_status)] = translation
    return cache


def _update_translation_cache(
    project_dir: Path,
    lang: str,
    workpack: list[dict[str, Any]],
    responses: dict[RowId, str],
    style_hint: str = "",
    source_mode: str = "cn",
) -> Path:
    cache_dir = project_dir / ".translation_cache"
    cache_dir.mkdir(exist_ok=True)
    cache_path = cache_dir / f"{lang}.jsonl"
    style_hint = _normalize_style_hint(style_hint)
    source_mode = normalize_source_mode(source_mode)
    current = {}
    if cache_path.exists():
        for row in _read_jsonl(cache_path):
            cache_key = (
                str(row.get("source", "")),
                _normalize_style_hint(row.get("style_hint", "")),
                normalize_source_mode(row.get("source_mode", "cn")),
                str(row.get("reference_en", "")),
                str(row.get("reference_en_status", "not_requested")),
            )
            current[cache_key] = row
    for row in workpack:
        row_id = _coerce_row_id(row["id"])
        if row_id is None:
            continue
        source = str(row["source"])
        reference_en = str(row.get("reference_en", ""))
        reference_en_status = str(row.get("reference_en_status", "not_requested"))
        current[(source, style_hint, source_mode, reference_en, reference_en_status)] = {
            "source": source,
            "translation": responses[row_id],
            "text_type": row.get("text_type", ""),
            "term_hits": row.get("term_hits") or [],
            "lang": lang,
            "style_hint": style_hint,
            "source_mode": source_mode,
            "reference_en": reference_en,
            "reference_en_status": reference_en_status,
            "language_quality_policy_version": QUALITY_POLICY_VERSION,
        }
    _write_jsonl(cache_path, [row for _, row in sorted(current.items())])
    return cache_path


def _normalize_style_hint(style_hint: Any) -> str:
    text = str(style_hint or "").strip()
    return re.sub(r"\s+", " ", text)


def _require_supported_translation_lang(lang: str | None) -> str:
    code = normalize_language_code(lang)
    if code not in SUPPORTED_TRANSLATION_LANGUAGES:
        supported = ", ".join(SUPPORTED_TRANSLATION_LANGUAGES)
        raise ValueError(f"translation harness supports only: {supported}")
    return code


def _coerce_row_id(value: Any) -> RowId | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else str(value).strip()
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"-?(0|[1-9]\d*)", text):
        return int(text)
    return text


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").split('\n')
        if line.strip()
    ]
