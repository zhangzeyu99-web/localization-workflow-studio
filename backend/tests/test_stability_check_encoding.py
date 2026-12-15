from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from scripts.stability_check import StabilityCheck


ENCODINGS = ("cp1252", "gbk", "ascii", "utf-8")


def _strict_stdout(monkeypatch: pytest.MonkeyPatch, encoding: str) -> tuple[io.TextIOWrapper, io.BytesIO]:
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding=encoding, errors="strict")
    monkeypatch.setattr(sys, "stdout", stream)
    return stream, buffer


def _bare_check() -> StabilityCheck:
    check = object.__new__(StabilityCheck)
    check.results = []
    return check


@pytest.mark.parametrize("encoding", ENCODINGS)
def test_success_json_round_trips_unicode_on_legacy_stdout(monkeypatch: pytest.MonkeyPatch, encoding: str) -> None:
    check = _bare_check()
    payload = {"name": "中文成品 café 🚀", "summary": {"message": "中文读写自检", "symbol": "⚠"}}
    stream, buffer = _strict_stdout(monkeypatch, encoding)

    assert check.run_step("成功步骤 🚀", lambda: payload) is payload

    stream.flush()
    raw = buffer.getvalue()
    assert raw.isascii()
    result = json.loads(raw.decode(encoding))
    assert result == check.results[0]
    assert result["name"] == "成功步骤 🚀"
    assert result["ok"] is True
    assert result["summary"] == payload
    assert len(check.results) == 1


@pytest.mark.parametrize("encoding", ENCODINGS)
def test_error_json_preserves_unicode_and_original_exception(monkeypatch: pytest.MonkeyPatch, encoding: str) -> None:
    check = _bare_check()
    error = RuntimeError("上传自检失败：中文错误 café 🚀")
    stream, buffer = _strict_stdout(monkeypatch, encoding)

    def fail() -> None:
        raise error

    with pytest.raises(RuntimeError) as caught:
        check.run_step("失败步骤 🚀", fail)

    stream.flush()
    raw = buffer.getvalue()
    assert raw.isascii()
    result = json.loads(raw.decode(encoding))
    assert caught.value is error
    assert result == check.results[0]
    assert result["name"] == "失败步骤 🚀"
    assert result["ok"] is False
    assert result["error"] == str(error)
    assert len(check.results) == 1


@pytest.mark.parametrize("encoding", ENCODINGS)
@pytest.mark.parametrize("delete_fails", (False, True))
def test_final_status_output_does_not_mask_failure_or_change_utf8_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, encoding: str, delete_fails: bool,
) -> None:
    check = _bare_check()
    check.base_url = "http://127.0.0.1:1"
    check.auth_user = None
    check.project_id = "fixture-project"
    check.keep_project = False
    check.fixture_dir = tmp_path / "中文路径 café 🚀"
    check.fixture_dir.mkdir()
    monkeypatch.setattr(check, "make_fixtures", lambda: {})
    original_error = RuntimeError("后端错误：中文 café 🚀")
    delete_error = RuntimeError("删除失败：中文 café 🚀")
    deleted: list[str] = []

    def fail_get(_path: str) -> None:
        raise original_error

    def delete(path: str) -> dict[str, bool]:
        deleted.append(path)
        if delete_fails:
            raise delete_error
        return {"ok": True}

    monkeypatch.setattr(check, "get", fail_get)
    monkeypatch.setattr(check, "delete", delete)
    stream, buffer = _strict_stdout(monkeypatch, encoding)

    with pytest.raises(RuntimeError) as caught:
        check.execute()

    stream.flush()
    lines = buffer.getvalue().decode(encoding).splitlines()
    report_path = check.fixture_dir / "stability-report.json"
    report_text = report_path.read_text(encoding="utf-8")
    assert caught.value is original_error
    assert len(lines) == 3
    assert json.loads(lines[0]) == check.results[0]
    assert lines[1] == f"report={report_path}".encode(encoding, errors="backslashreplace").decode(encoding)
    expected_delete = (
        f"delete_project_failed={check.project_id}: {delete_error}"
        if delete_fails
        else f"deleted_project={check.project_id}"
    )
    assert lines[2] == expected_delete.encode(encoding, errors="backslashreplace").decode(encoding)
    assert deleted == [f"/api/projects/{check.project_id}"]
    assert str(original_error) in report_text
    assert json.loads(report_text) == {
        "base_url": check.base_url,
        "project_id": check.project_id,
        "results": check.results,
    }
