"""Small product/canonical parity gate for the synchronized runtime helpers."""
from __future__ import annotations

import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from app.workflow.large_text import _check_required_terms, cache_lint_rows, pair_integrity_issues
from app.workflow.jsonl_helpers import read_jsonl


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / "workflow" / "localization"
PAIR_CASES = (
    ({"cn": "金币数量：1000000"}, "EN", "Gold: one million", None),
    ({"cn": "金币数量：1000000"}, "EN", "Gold: two million", "number_missing"),
    ({"cn": "金币数量：one million"}, "EN", "Gold: 1004000", "number_missing"),
    ({"cn": "攻击3次"}, "EN", "Attack 3 times.", None),
    ({"cn": "攻击3次"}, "EN", "Attack 2 times.", "number_missing"),
    ({"cn": '{"text":"奖励。","code":"READY…"}'}, "EN",
     '{"text":"Reward.","code":"READY…"}', None),
    ({"cn": '{"text":"奖励。","code":"READY…"}'}, "EN",
     '{"text":"Reward…","code":"READY…"}', "incompatible_punctuation"),
    ({"cn": '{"text":"奖励。","code":"READY…"}'}, "EN",
     '{"text":"Reward.","code":"READY..."}', "json_value_changed"),
    ({"cn": '{"text":"奖励"}'}, "EN", '{"text":"Reward"}}', "target_json_invalid"),
    ({"cn": '<color=#fff>奖励</color> <@0>'}, "EN",
     '<color=#fff>Reward <@0></color>', "markup_binding_mismatch"),
)
TERM_CASES = (
    ("高塔", "Watch Tower", "建筑名", "watch towers", False),
    ("高塔", "Watch Tower", "建筑名", "Farm", True),
    ("高塔附近见。", "Watch Tower", "建筑名", "See you there.", False),
    ("高塔附近见。", "Watch Tower", "强术语", "See you there.", True),
    ("艾拉", "Ella", "主角", "Ella", False),
    ("艾拉", "Ella", "主角", "Emma", True),
    ("艾拉", "Ella", "soft 角色名", "Emma", False),
)


def _term_row(source, term, category):
    source_term = "高塔" if "高塔" in source else source
    return {"key": "one", "cn": source, "term_hits": [{
        "source": source_term, "translations": {"EN": term},
        "category": category, "required": True, "enforcement": "shared",
    }]}


def _canonical(script, payload=None):
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", "-c", script], cwd=WORKFLOW,
        input=json.dumps(payload, ensure_ascii=True), capture_output=True,
        text=True, encoding="utf-8", timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def canonical_results():
    pairs = [[row, lang, target] for row, lang, target, _ in PAIR_CASES]
    terms = [[_term_row(source, term, category), target] for source, term, category, target, _ in TERM_CASES]
    return _canonical(
        """import json, sys
from utils.large_text_multilingual_gate import pair_integrity_issues, _check_required_terms
data = json.load(sys.stdin)
terms = []
for row, target in data['terms']:
    issues = []
    _check_required_terms(issues, row, 'one', 'EN', target)
    terms.append(issues)
print(json.dumps({'pairs': [pair_integrity_issues(*args) for args in data['pairs']], 'terms': terms}))
""", {"pairs": pairs, "terms": terms},
    )


def test_generated_product_pair_and_term_rules_match_canonical(canonical_results):
    for index, (row, lang, target, expected) in enumerate(PAIR_CASES):
        actual = pair_integrity_issues(row, lang, target)
        assert json.loads(json.dumps(actual)) == canonical_results["pairs"][index]
        kinds = {kind for kind, _ in actual}
        assert expected in kinds if expected else not kinds, (index, actual)
    for index, (source, term, category, target, missing) in enumerate(TERM_CASES):
        actual = []
        _check_required_terms(actual, _term_row(source, term, category), "one", "EN", target)
        assert actual == canonical_results["terms"][index]
        assert bool(actual) is missing


@pytest.mark.parametrize(("targets", "hard_blockers"), [
    (("Reward 100,000", "Reward 1231000"), 0),
    (("Reward 100,020", "Reward 1231005"), 2),
])
def test_cache_lint_matches_canonical_for_quantity_multipliers(tmp_path, targets, hard_blockers):
    rows = [
        {"id": "k", "source": "奖励 100K", "translations": {"EN": targets[0]}},
        {"id": "wan", "source": "奖励 123.1万", "translations": {"EN": targets[1]}},
    ]
    cache = tmp_path / "cache.jsonl"
    cache.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    canonical = _canonical(
        """import json, sys
from pathlib import Path
from utils.large_text_multilingual_gate import cache_lint
print(json.dumps(cache_lint(Path(json.load(sys.stdin)), target_langs=['EN'])))
""", str(cache),
    )
    product = cache_lint_rows(rows, target_languages=["en"])
    assert product["hard_blockers"] == canonical["hard_blockers"] == hard_blockers
    if hard_blockers:
        assert product["hard_by_type"]["number_missing"] == 2


def test_generated_rules_are_current_and_exclude_workbook_io():
    generator = runpy.run_path(str(ROOT / "scripts" / "sync_large_text_product_rules.py"))
    for name, text in generator["generated_files"]().items():
        assert (generator["DEST"] / name).read_text(encoding="utf-8") == text, name
        assert "from utils." not in text, name
    assert "def apply" not in (generator["DEST"] / "xlsx_translation_writeback.py").read_text(encoding="utf-8")
    assert "load_workbook" not in (generator["DEST"] / "quality_harness_terms.py").read_text(encoding="utf-8")


def test_embedded_response_readers_preserve_unicode_jsonl_records(tmp_path):
    value = " First\u0085next\u2028line\u2029last\r\n "
    response = tmp_path / "response.jsonl"
    response.write_text(json.dumps({"id": 1, "translation": value}, ensure_ascii=False) + "\n",
                        encoding="utf-8")
    parsed = _canonical(
        """import json, sys
from pathlib import Path
from utils.translation_harness import parse_translation_response
from utils.large_text_multilingual_gate import read_jsonl
path = Path(json.load(sys.stdin))
print(json.dumps([parse_translation_response(path)[1], read_jsonl(path)[0]['translation']]))
""", str(response),
    )
    assert parsed == [value, value]
    assert read_jsonl(response)[0]["translation"] == value
