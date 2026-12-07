from __future__ import annotations

import json
import os
import re
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

import app.db as db
from app.main import app
from app.workflow.asset_import_export import _is_large_project_language_table, archive_translation_artifact
from conftest import reset_data_root


@pytest.fixture(autouse=True)
def reset_test_state() -> None:
    reset_data_root(Path(os.environ["LWS_DATA_ROOT"]))
    db.init_db()


def _create_project(client: TestClient, name: str) -> dict:
    response = client.post("/api/projects", json={"name": name})
    assert response.status_code == 200, response.text
    return response.json()


def _upload_bytes(
    client: TestClient,
    project_id: str,
    filename: str,
    content: bytes,
    kind: str,
    mime: str = "application/octet-stream",
) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/files?kind={kind}",
        files={"file": (filename, content, mime)},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _workbook_bytes(sheets: list[tuple[str, list[list[object]]]]) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, rows in sheets:
        worksheet = workbook.create_sheet(title)
        for row in rows:
            worksheet.append(row)
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def _translation_rows(response_payload: dict) -> dict[tuple[str, str], dict]:
    return {
        (str(row.get("source") or ""), str(row.get("language") or "")): row
        for row in response_payload["entries"]
    }


def test_archive_translation_artifact_imports_only_requested_language(tmp_path: Path) -> None:
    project = db.insert_project("single language archive")
    path = tmp_path / "qa-final.xlsx"
    path.write_bytes(
        _workbook_bytes(
            [
                (
                    "Language",
                    [["ID", "CN", "EN", "KR", "JP"], ["A-1", "开始游戏", "Start Game", "게임 시작", "ゲーム開始"]],
                )
            ]
        )
    )
    artifact = db.add_artifact(project["id"], "QA final", path, "qa_final_workbook")

    result = archive_translation_artifact(project["id"], artifact["id"], language="en")

    assert result["languages"] == ["en"]
    persisted = db.list_translation_entries(project["id"])
    assert [(row["language"], row["target"]) for row in persisted] == [("en", "Start Game")]


def test_missing_explicit_target_column_never_falls_back_to_detected_language_column() -> None:
    content = _workbook_bytes([("Data", [["ID", "CN", "EN"], ["A-1", "开始游戏", "Start Game"]])])
    with TestClient(app) as client:
        translation_project = _create_project(client, "missing translation column")
        translation_artifact = _upload_bytes(
            client,
            translation_project["id"],
            "translations.xlsx",
            content,
            "language_table",
        )
        translation = client.post(
            f"/api/projects/{translation_project['id']}/translations/import",
            json={
                "artifact_id": translation_artifact["id"],
                "language": "en",
                "target_column": "MISSING",
            },
        )

        glossary_project = _create_project(client, "missing glossary column")
        glossary_artifact = _upload_bytes(client, glossary_project["id"], "glossary.xlsx", content, "term_base")
        glossary = client.post(
            f"/api/projects/{glossary_project['id']}/glossary/import-preview",
            json={
                "artifact_id": glossary_artifact["id"],
                "language": "en",
                "target_column": "MISSING",
            },
        )

    assert translation.status_code == 400, translation.text
    assert db.list_translation_entries(translation_project["id"]) == []
    assert glossary.status_code == 400, glossary.text
    assert db.list_glossary_terms(glossary_project["id"]) == []


def test_multilingual_translation_csv_api_roundtrip() -> None:
    content = "ID,CN,EN,KR\nA-1,开始游戏,Start Game,게임 시작\n".encode("utf-8-sig")
    with TestClient(app) as client:
        project = _create_project(client, "translation csv")
        artifact = _upload_bytes(client, project["id"], "translations.csv", content, "language_table", "text/csv")
        imported = client.post(
            f"/api/projects/{project['id']}/translations/import",
            json={"artifact_id": artifact["id"]},
        )

    assert imported.status_code == 200, imported.text
    rows = _translation_rows(imported.json())
    assert imported.json()["languages"] == ["en", "ko"]
    assert rows[("开始游戏", "en")]["target"] == "Start Game"
    assert rows[("开始游戏", "ko")]["target"] == "게임 시작"


def _duplicate_glossary_content() -> bytes:
    return _workbook_bytes([("Glossary", [
        ["ID", "CN", "EN", "FR", "DE", "分类", "备注"],
        ["823", "传说 · 徽章", "Legend Badge", "Insigne", "Abzeichen", "道具", "保留原译"],
        ["824", "传说·徽章", "Legend Badge", "Autre insigne", "Abzeichen", "道具", "另一译法"],
        [None, None, None, None, None, None, None],
        ["827", "史诗 · 徽章", "Epic Badge", "Épique", "Episch", "道具", ""],
        ["828", "史诗·徽章", "Epic Badge", "Autre épique", "Episch", "道具", ""],
        ["900", "金币", "Gold", "", "Gold", "货币", ""],
    ])])


@pytest.mark.parametrize("format", ["xlsx", "csv"])
def test_large_glossary_preview_reads_data_rows(format: str) -> None:
    rows = [["ID", "CN", "EN"], *[[f"A-{i}", f"源文{i}", f"Target {i}"] for i in range(1001)]]
    if format == "xlsx":
        content = _workbook_bytes([("填写说明", [["请在语言表页填写内容"]]), ("语言表", rows)])
    else:
        content = ("\n".join(",".join(row) for row in rows) + "\n").encode("utf-8-sig")
    with TestClient(app) as client:
        project = _create_project(client, f"large glossary preview {format}")
        artifact = _upload_bytes(client, project["id"], f"full-language.{format}", content, "language_table")
        preview = client.post(
            f"/api/projects/{project['id']}/glossary/import-preview", json={"artifact_id": artifact["id"]},
        )

    assert preview.status_code == 200, preview.text
    assert preview.json()["languages"] == ["en"]
    assert preview.json()["rows"][0]["source"] == "源文0"


def test_large_glossary_json_upload_and_preview_do_not_archive() -> None:
    wide_rows = [{"ID": f"A-{i}", "CN": f"源文{i}", "EN": f"Target {i}"} for i in range(1001)]
    long_rows = [
        {"term_key": f"T-{i}", "source": f"术语{i}", "target": f"Term {i}", "target_alt": "", "language": "en"}
        for i in range(1001)
    ]
    with TestClient(app) as client:
        wide_project = _create_project(client, "wide glossary JSON")
        wide_upload = _upload_bytes(
            client, wide_project["id"], "language-table.json", json.dumps(wide_rows).encode("utf-8"),
            "term_base", "application/json",
        )
        assert wide_upload["kind"] == "term_base"
        assert db.list_glossary_terms(wide_project["id"]) == []

        long_project = _create_project(client, "long glossary JSON")
        long_upload = _upload_bytes(
            client, long_project["id"], "glossary-export.json", json.dumps({"terms": long_rows}).encode("utf-8"),
            "term_base", "application/json",
        )
        client.post(
            f"/api/projects/{long_project['id']}/glossary/import-preview", json={"artifact_id": long_upload["id"]},
        ).raise_for_status()
        assert db.list_glossary_terms(long_project["id"]) == []


def test_large_language_table_preview_and_glossary_upload_respect_import_boundary() -> None:
    content = _workbook_bytes([("Language", [
        ["ID", "CN", "KR"], *[[i, f"完整语言表源文 {i}", f"완성 번역 {i}"] for i in range(1, 1002)],
    ])])
    with TestClient(app) as client:
        project = _create_project(client, "large language table import boundary")
        url = f"/api/projects/{project['id']}"
        artifact = _upload_bytes(client, project["id"], "full-language-table.xlsx", content, "language_table")
        payload = {"artifact_id": artifact["id"], "language": "ko"}
        preview = client.post(f"{url}/glossary/import-preview", json=payload)
        assert preview.status_code == 200, preview.text
        assert preview.json()["languages"] == ["ko"]
        assert client.get(f"{url}/glossary?language=ko").json() == []

        imported = client.post(f"{url}/glossary/import", json=payload)
        assert imported.status_code == 400, imported.text
        assert imported.json()["detail"]["code"] == "candidate_scan_required"

        _upload_bytes(client, project["id"], "full-language-table.xlsx", content, "term_base")
        assert len(client.get(f"{url}/assets?role=glossary_source").json()) == 1
        assert client.get(f"{url}/glossary").json() == []


@pytest.mark.parametrize(("headers", "rows", "expected"), [
    (["ID", "CN", "EN", "分类", "note"], 3, False),
    (["ID", "CN", "KR"], 1000, False),
    (["ID", "CN", "KR"], 1001, True),
    (["ID", "CN"], 1001, False),
])
def test_project_material_language_table_classifier_boundary(
    tmp_path: Path, headers: list[str], rows: int, expected: bool,
) -> None:
    content = _workbook_bytes([("Language", [
        headers, *[[i, f"源文 {i}", *([""] * (len(headers) - 2))] for i in range(1, rows + 1)],
    ])])
    path = tmp_path / "classifier-input.xlsx"
    path.write_bytes(content)
    assert _is_large_project_language_table(path) is expected

    if expected:
        with TestClient(app) as client:
            project = _create_project(client, "large project material error detail")
            rejected = client.post(
                f"/api/projects/{project['id']}/files?kind=asset&purpose=project_material",
                files={"file": ("full-language-table.xlsx", content)},
            )
        assert rejected.status_code == 400, rejected.text
        detail = rejected.json()["detail"]
        assert detail.strip()
        assert "Traceback" not in detail
        assert "python.exe" not in detail
        assert not re.search(r"[A-Za-z]:[\\/]", detail)


def test_glossary_file_with_skipped_and_invalid_rows_cannot_be_imported() -> None:
    content = _workbook_bytes([("Glossary", [["ID", "CN", "EN"], [1, "战机", ""], [2, "", ""]])])
    with TestClient(app) as client:
        project = _create_project(client, "glossary with no valid rows")
        artifact = _upload_bytes(client, project["id"], "blank-target-terms.xlsx", content, "term_base")
        endpoint = f"/api/projects/{project['id']}/glossary/import"
        payload = {"artifact_id": artifact["id"]}
        response = client.post(f"{endpoint}/analyze", json={**payload, "confirmed_glossary": True})
        assert response.status_code == 200, response.text
        analysis = response.json()
        assert analysis["can_commit"] is False
        assert analysis["summary"]["skip"] == 1
        assert analysis["summary"]["conflict"] == 1
        assert analysis["conflict_groups"][0]["codes"] == ["missing_source"]
        assert analysis["conflict_groups"][0]["rows"][0]["row_key"] == "row:3"

        rejected = client.post(endpoint, json=payload)
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"]["code"] == "conflicts_present"
        stored = db.get_artifact(artifact["id"])
        assert Path(stored["path"]).read_bytes() == content


def test_glossary_conflicts_are_grouped_and_explicit_row_ignores_preserve_other_terms() -> None:
    content = _duplicate_glossary_content()
    with TestClient(app) as client:
        project = _create_project(client, "resolved glossary rows")
        artifact = _upload_bytes(client, project["id"], "terms.xlsx", content, "term_base")
        endpoint = f"/api/projects/{project['id']}/glossary/import"
        request = {"artifact_id": artifact["id"], "confirmed_glossary": True}
        unresolved = client.post(f"{endpoint}/analyze", json=request)
        assert unresolved.status_code == 200, unresolved.text
        preview = unresolved.json()
        assert preview["summary"]["conflict"] == 2
        assert preview["summary"]["conflict_records"] == 12
        assert [{row["row_key"] for row in group["rows"]} for group in preview["conflict_groups"]] == [
            {"row:2", "row:3"}, {"row:5", "row:6"},
        ]
        assert preview["conflict_groups"][0]["rows"][1]["targets"]["fr"] == "Autre insigne"
        blocked = client.post(f"{endpoint}/commit", json={"token": preview["token"]})
        assert blocked.status_code == 409, blocked.text
        resolved = client.post(f"{endpoint}/analyze", json={
            **request,
            "row_decisions": [{"row_key": key, "action": "ignore"} for key in ("row:3", "row:6")],
        })
        assert resolved.status_code == 200, resolved.text
        preview = resolved.json()
        assert preview["can_commit"] is True
        assert preview["summary"]["conflict"] == 0
        assert preview["summary"]["ignored_rows"] == 2
        assert preview["summary"]["insert"] == 8
        assert preview["summary"]["skip"] == 1
        committed = client.post(f"{endpoint}/commit", json={"token": preview["token"]})
        assert committed.status_code == 200, committed.text
        terms = db.list_glossary_terms(project["id"])
        assert len(terms) == 8
        assert {term["term_key"] for term in terms} == {"823", "827", "900"}
        assert next(term["target"] for term in terms if term["term_key"] == "823" and term["language"] == "fr") == "Insigne"
        assert Path(db.get_artifact(artifact["id"])["path"]).read_bytes() == content
        with db.connect() as connection:
            stored = connection.execute("SELECT request_json FROM archive_import_batches WHERE id = ?", (preview["batch_id"],)).fetchone()
        assert [decision["row_key"] for decision in json.loads(stored["request_json"])["row_decisions"]] == ["row:3", "row:6"]


def test_glossary_row_edits_are_revalidated_across_all_selected_languages() -> None:
    with TestClient(app) as client:
        project = _create_project(client, "edited glossary rows")
        artifact = _upload_bytes(client, project["id"], "terms.xlsx", _duplicate_glossary_content(), "term_base")
        endpoint = f"/api/projects/{project['id']}/glossary/import"
        request = {"artifact_id": artifact["id"], "confirmed_glossary": True, "row_decisions": [
            {"row_key": "row:3", "action": "edit", "source": "传说徽章（特殊）", "note": "用户修订", "targets": {"fr": "Insigne spécial"}},
            {"row_key": "row:6", "action": "ignore"},
        ]}
        resolved = client.post(f"{endpoint}/analyze", json=request)
        assert resolved.status_code == 200, resolved.text
        preview = resolved.json()
        assert preview["conflict_groups"] == []
        assert preview["summary"]["ignored_rows"] == 1
        assert preview["summary"]["insert"] == 11
        committed = client.post(f"{endpoint}/commit", json={"token": preview["token"]})
        assert committed.status_code == 200, committed.text
        edited_terms = [row for row in db.list_glossary_terms(project["id"]) if row["term_key"] == "824"]
        assert len(edited_terms) == 3
        assert {row["source"] for row in edited_terms} == {"传说徽章（特殊）"}
        assert {row["note"] for row in edited_terms} == {"用户修订"}
        assert next(row["target"] for row in edited_terms if row["language"] == "fr") == "Insigne spécial"
        repeated = client.post(f"{endpoint}/analyze", json=request)
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["summary"]["unchanged"] == 11
        still_conflicting = client.post(f"{endpoint}/analyze", json={
            **request, "row_decisions": [{"row_key": "row:3", "action": "edit", "source": "史诗·徽章"}],
        })
        assert still_conflicting.status_code == 200, still_conflicting.text
        assert still_conflicting.json()["can_commit"] is False


@pytest.mark.parametrize("decisions", [
    [{"row_key": "row:999", "action": "ignore"}],
    [{"row_key": "row:2", "action": "ignore"}, {"row_key": "row:2", "action": "edit", "source": "不同"}],
    [{"row_key": "row:2", "action": "edit", "source": "  "}],
    [{"row_key": "row:2", "action": "edit", "targets": {"ko": "잘못된 언어"}}],
    [{"row_key": "row:2", "action": "edit", "targets": {"unknown": "Bad language"}}],
])
def test_glossary_invalid_row_decisions_fail_without_writing_terms(decisions: list[dict]) -> None:
    with TestClient(app) as client:
        project = _create_project(client, "invalid glossary decisions")
        artifact = _upload_bytes(client, project["id"], "terms.xlsx", _duplicate_glossary_content(), "term_base")
        result = client.post(f"/api/projects/{project['id']}/glossary/import/analyze", json={
            "artifact_id": artifact["id"], "confirmed_glossary": True, "row_decisions": decisions,
        })
    assert result.status_code == 400, result.text
    assert result.json()["detail"]["code"] == "invalid_row_decision"
    assert db.list_glossary_terms(project["id"]) == []


@pytest.mark.parametrize(("languages", "target_column"), [([], None), (["en", "fr"], None), (["en"], "target")])
def test_glossary_json_row_keys_use_original_array_positions_before_language_filtering(languages: list[str], target_column: str | None) -> None:
    mappings = [
        {"term_key": "A", "source": "相同", "language": "en", "target": "First"},
        None,
        {"term_key": "A", "source": "相同", "language": "fr", "target": "Premier"},
        {"term_key": "B", "source": "相 同", "language": "en", "target": "Second"},
    ]
    with TestClient(app) as client:
        project = _create_project(client, "json glossary row positions")
        artifact = _upload_bytes(client, project["id"], "terms.json", json.dumps(mappings).encode("utf-8"), "term_base")
        endpoint = f"/api/projects/{project['id']}/glossary/import"
        request = {"artifact_id": artifact["id"], "confirmed_glossary": True, "languages": languages, "target_column": target_column}
        original = client.post(f"{endpoint}/analyze", json=request)
        assert original.status_code == 200, original.text
        expected_keys = {"row:1", "row:4"} if target_column else {"row:1", "row:3", "row:4"}
        assert {row["row_key"] for row in original.json()["conflict_groups"][0]["rows"]} == expected_keys
        resolved = client.post(f"{endpoint}/analyze", json={
            **request, "row_decisions": [{"row_key": "row:4", "action": "ignore"}],
        })
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["summary"]["conflict"] == 0
        assert resolved.json()["summary"]["insert"] == (1 if target_column else 2)
        assert resolved.json()["summary"]["ignored_rows"] == 1


def test_glossary_row_decisions_keep_protection_and_state_drift_guards() -> None:
    content = "ID,CN,EN\nA,战力,New Power\nB,金币,Gold\n".encode("utf-8-sig")
    with TestClient(app) as client:
        project = _create_project(client, "glossary decision protection")
        seeded = client.post(f"/api/projects/{project['id']}/glossary", json={
            "term_key": "A", "source": "战力", "target": "Manual Power", "language": "en",
        })
        assert seeded.status_code == 200, seeded.text
        artifact = _upload_bytes(client, project["id"], "terms.csv", content, "term_base")
        endpoint = f"/api/projects/{project['id']}/glossary/import"
        request = {"artifact_id": artifact["id"], "confirmed_glossary": True, "row_decisions": [
            {"row_key": "row:2", "action": "edit", "targets": {"en": "Edited Power"}},
        ]}
        protected = client.post(f"{endpoint}/analyze", json=request)
        assert protected.status_code == 200, protected.text
        assert protected.json()["conflict_groups"][0]["codes"] == ["protected_source"]
        blocked = client.post(f"{endpoint}/commit", json={"token": protected.json()["token"]})
        assert blocked.status_code == 409, blocked.text
        resolved = client.post(f"{endpoint}/analyze", json={
            **request, "row_decisions": [{"row_key": "row:2", "action": "ignore"}],
        })
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["can_commit"] is True
        assert resolved.json()["summary"]["insert"] == 1
        changed = client.post(f"/api/projects/{project['id']}/glossary", json={
            "term_key": "C", "source": "宝石", "target": "Gem", "language": "en",
        })
        assert changed.status_code == 200, changed.text
        stale = client.post(f"{endpoint}/commit", json={"token": resolved.json()["token"]})
        assert stale.status_code == 409, stale.text
        assert stale.json()["detail"]["code"] == "state_drift"
        assert db.get_glossary_term(seeded.json()["id"])["target"] == "Manual Power"


def test_glossary_conflict_rows_are_not_truncated_by_the_change_sample_limit() -> None:
    mappings = [
        {"ID": f"{index}-{variant}", "CN": f"徽章{index}", "EN": "Badge", "FR": "Insigne"}
        for index in range(30) for variant in range(2)
    ]
    with TestClient(app) as client:
        project = _create_project(client, "complete glossary conflict groups")
        artifact = _upload_bytes(client, project["id"], "terms.json", json.dumps(mappings).encode("utf-8"), "term_base")
        result = client.post(f"/api/projects/{project['id']}/glossary/import/analyze", json={
            "artifact_id": artifact["id"], "confirmed_glossary": True,
        })
    assert result.status_code == 200, result.text
    preview = result.json()
    assert len(preview["changes"]) == 50
    assert len(preview["conflict_groups"]) == 30
    assert sum(len(group["rows"]) for group in preview["conflict_groups"]) == 60
    assert preview["conflict_groups"][-1]["rows"][-1]["row_key"] == "row:60"


def test_glossary_shared_field_edit_keeps_unselected_protected_language_resolvable() -> None:
    with TestClient(app) as client:
        project = _create_project(client, "shared protected glossary decisions")
        endpoint = f"/api/projects/{project['id']}/glossary/import"
        initial = _upload_bytes(client, project["id"], "initial.csv", "ID,CN,EN,FR,备注\nA,战力,Power,Puissance,旧备注\n".encode("utf-8-sig"), "term_base")
        imported = client.post(endpoint, json={"artifact_id": initial["id"]})
        assert imported.status_code == 200, imported.text
        french = next(term for term in db.list_glossary_terms(project["id"]) if term["language"] == "fr")
        protected = client.patch(f"/api/projects/{project['id']}/glossary/{french['id']}", json={"target": "Puissance"})
        assert protected.status_code == 200, protected.text
        request = {
            "artifact_id": initial["id"], "confirmed_glossary": True, "languages": ["en"],
            "row_decisions": [{"row_key": "row:2", "action": "edit", "note": ""}],
        }
        analysis = client.post(f"{endpoint}/analyze", json=request)
        assert analysis.status_code == 200, analysis.text
        assert analysis.json()["summary"]["conflict"] == 1
        assert analysis.json()["conflict_groups"][0]["rows"][0]["row_key"] == "row:2"
        assert analysis.json()["conflicts"][0]["language"] == "fr"
        allowed = client.post(f"{endpoint}/analyze", json={**request, "override_protected": True})
        assert allowed.status_code == 200, allowed.text
        committed = client.post(f"{endpoint}/commit", json={"token": allowed.json()["token"]})
        assert committed.status_code == 200, committed.text
        terms = [db.get_glossary_term(term["id"]) for term in imported.json()["terms"]]
        assert {term["note"] for term in terms} == {""}
        assert {term["language"]: term["target"] for term in terms} == {"en": "Power", "fr": "Puissance"}
        assert db.get_glossary_term(french["id"])["confirmed"] is False


@pytest.mark.parametrize("column_field", ["target_column", "target_alt_column"])
def test_glossary_explicit_target_column_cannot_be_assigned_to_multiple_languages(column_field: str) -> None:
    with TestClient(app) as client:
        project = _create_project(client, "single mapped glossary language")
        content = _workbook_bytes([("Glossary", [["ID", "CN", "EN", "FR"], ["A", "金币", "Gold", "Or"]])])
        artifact = _upload_bytes(client, project["id"], "terms.xlsx", content, "term_base")
        endpoint = f"/api/projects/{project['id']}/glossary/import/analyze"
        request = {"artifact_id": artifact["id"], "confirmed_glossary": True, column_field: "EN"}
        blocked = client.post(endpoint, json={**request, "languages": ["en", "fr"]})
        assert blocked.status_code == 400, blocked.text
        assert "指定单个译文列时只能选择一种目标语言" in blocked.json()["detail"]["message"]
        allowed = client.post(endpoint, json={**request, "languages": ["en", "EN"]})
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["languages"] == ["en"]
        assert allowed.json()["summary"]["insert"] == 1
        assert db.list_glossary_terms(project["id"]) == []


@pytest.mark.parametrize("format", ["xlsx", "csv", "json"])
@pytest.mark.parametrize("explicit_target", [False, True])
def test_glossary_nonempty_rows_without_source_are_resolvable_not_silently_omitted(format: str, explicit_target: bool) -> None:
    if format == "xlsx":
        content = _workbook_bytes([("Glossary", [["ID", "CN", "EN"], ["A", "金币", "Gold"], [], ["B", "", "Gem"]])])
    elif format == "csv":
        content = "ID,CN,EN\nA,金币,Gold\n,,\nB,,Gem\n".encode("utf-8-sig")
    else:
        content = json.dumps([{"ID": "A", "CN": "金币", "EN": "Gold"}, {}, {"ID": "B", "CN": "", "EN": "Gem"}]).encode("utf-8")
    invalid_key = "row:3" if format == "json" else "row:4"
    with TestClient(app) as client:
        project = _create_project(client, "glossary missing source row")
        artifact = _upload_bytes(client, project["id"], f"terms.{format}", content, "term_base")
        endpoint = f"/api/projects/{project['id']}/glossary/import"
        request = {"artifact_id": artifact["id"], "confirmed_glossary": True}
        if explicit_target:
            request.update({"target_column": "EN", "languages": ["en"]})
        initial = client.post(f"{endpoint}/analyze", json=request)
        assert initial.status_code == 200, initial.text
        preview = initial.json()
        assert preview["can_commit"] is False
        assert preview["summary"]["insert"] == 1
        assert preview["summary"]["conflict"] == 1
        assert preview["conflict_groups"][0]["codes"] == ["missing_source"]
        assert preview["conflict_groups"][0]["rows"][0]["row_key"] == invalid_key
        ignored = client.post(f"{endpoint}/analyze", json={
            **request, "row_decisions": [{"row_key": invalid_key, "action": "ignore"}],
        })
        assert ignored.status_code == 200, ignored.text
        assert ignored.json()["can_commit"] is True
        assert ignored.json()["summary"]["ignored_rows"] == 1
        edited = client.post(f"{endpoint}/analyze", json={
            **request, "row_decisions": [{"row_key": invalid_key, "action": "edit", "source": "宝石"}],
        })
        assert edited.status_code == 200, edited.text
        assert edited.json()["can_commit"] is True
        assert edited.json()["summary"]["insert"] == 2
        committed = client.post(f"{endpoint}/commit", json={"token": edited.json()["token"]})
        assert committed.status_code == 200, committed.text
        assert {(term["source"], term["target"]) for term in db.list_glossary_terms(project["id"])} == {("金币", "Gold"), ("宝石", "Gem")}


@pytest.mark.parametrize("invalid_language", ["", "not-a-language"])
@pytest.mark.parametrize("explicit_target", [False, True])
def test_glossary_invalid_json_language_rows_need_explicit_ignore(invalid_language: str, explicit_target: bool) -> None:
    content = json.dumps([
        {"term_key": "A", "source": "金币", "language": "en", "target": "Gold"},
        None,
        {"term_key": "B", "source": "宝石", "language": invalid_language, "target": "Gem"},
    ]).encode("utf-8")
    with TestClient(app) as client:
        project = _create_project(client, "glossary invalid JSON language")
        artifact = _upload_bytes(client, project["id"], "terms.json", content, "term_base")
        endpoint = f"/api/projects/{project['id']}/glossary/import"
        request = {"artifact_id": artifact["id"], "confirmed_glossary": True, "languages": ["en"]}
        if explicit_target:
            request["target_column"] = "target"
        initial = client.post(f"{endpoint}/analyze", json=request)
        assert initial.status_code == 200, initial.text
        preview = initial.json()
        assert preview["can_commit"] is False
        assert preview["summary"]["insert"] == 1
        assert preview["summary"]["conflict"] == 1
        group = preview["conflict_groups"][0]
        assert group["codes"] == ["invalid_language"]
        assert group["rows"][0]["row_key"] == "row:3"
        assert group["rows"][0]["edit_blocked_reason"]
        assert list(group["rows"][0]["targets"].values()) == ["Gem"]
        falsely_edited = client.post(f"{endpoint}/analyze", json={
            **request, "row_decisions": [{"row_key": "row:3", "action": "edit", "source": "新宝石"}],
        })
        assert falsely_edited.status_code == 400, falsely_edited.text
        ignored = client.post(f"{endpoint}/analyze", json={
            **request, "row_decisions": [{"row_key": "row:3", "action": "ignore"}],
        })
        assert ignored.status_code == 200, ignored.text
        assert ignored.json()["can_commit"] is True
        assert ignored.json()["summary"]["ignored_rows"] == 1
        committed = client.post(f"{endpoint}/commit", json={"token": ignored.json()["token"]})
        assert committed.status_code == 200, committed.text
        assert [(term["source"], term["language"]) for term in db.list_glossary_terms(project["id"])] == [("金币", "en")]


@pytest.mark.parametrize("kind", ["missing_source", "invalid_language", "invalid_language_empty"])
def test_glossary_file_with_only_invalid_rows_still_offers_a_row_decision(kind: str) -> None:
    if kind == "missing_source":
        filename = "only-invalid.xlsx"
        content = _workbook_bytes([("Glossary", [["ID", "CN", "EN"], ["A", "", "Gold"]])])
    else:
        filename = "only-invalid.json"
        raw_language = "" if kind == "invalid_language_empty" else "unknown"
        content = json.dumps([{"term_key": "A", "source": "金币", "language": raw_language, "target": "Gold"}]).encode("utf-8")
    with TestClient(app) as client:
        project = _create_project(client, "only invalid glossary rows")
        artifact = _upload_bytes(client, project["id"], filename, content, "term_base")
        result = client.post(f"/api/projects/{project['id']}/glossary/import/analyze", json={
            "artifact_id": artifact["id"], "confirmed_glossary": True,
        })
    assert result.status_code == 200, result.text
    assert result.json()["can_commit"] is False
    assert result.json()["conflict_groups"][0]["codes"] == ["missing_source" if kind == "missing_source" else "invalid_language"]


@pytest.mark.parametrize(("file_state", "status", "code"), [
    ("missing", 404, "artifact_file_missing"), ("invalid", 400, "invalid_glossary_file"),
])
def test_glossary_analyze_reports_missing_or_invalid_files_without_server_error(
    tmp_path: Path, file_state: str, status: int, code: str,
) -> None:
    with TestClient(app, raise_server_exceptions=False) as client:
        project = _create_project(client, "unreadable glossary source")
        if file_state == "missing":
            artifact = db.add_artifact(project["id"], "missing.xlsx", tmp_path / "missing.xlsx", "term_base")
        else:
            artifact = _upload_bytes(client, project["id"], "broken.xlsx", b"not an xlsx archive", "term_base")
        result = client.post(f"/api/projects/{project['id']}/glossary/import/analyze", json={
            "artifact_id": artifact["id"], "confirmed_glossary": True,
        })
    assert result.status_code == status, result.text
    assert result.json()["detail"]["code"] == code
    assert db.get_artifact(artifact["id"])["id"] == artifact["id"]
