from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest


@pytest.mark.parametrize("encoding", ["cp1252", "gbk", "ascii", "utf-8"])
@pytest.mark.parametrize("upload_result", ["success", "unreadable", "http_error"])
def test_deployment_check_preserves_unicode_results_on_strict_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    encoding: str,
    upload_result: str,
) -> None:
    script = Path(__file__).resolve().parents[2] / "scripts" / "deployment_check.py"
    spec = importlib.util.spec_from_file_location("deployment_check_encoding_test", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    probe_content = "deployment upload readability probe\n中文读写自检\n"
    preview = probe_content + "café / ภาษาไทย / 🧪"
    error_detail = "上传失败：café / ภาษาไทย / 🧪"
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.js").write_text("asset", encoding="utf-8")
    uploaded: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text='<script src="/assets/index.js"></script>', headers={"Cache-Control": "no-store"})
        if request.url.path == "/assets/index.js":
            return httpx.Response(200, text="asset", headers={"Cache-Control": "public, immutable"})
        profile = {"deployment_mode": "local", "auth_mode": "off", "runtime_profile": "local-off"}
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "1.7.4", "frontend_assets": ["index.js"], **profile}, headers={"Cache-Control": "no-store"})
        if request.url.path == "/api/health":
            return httpx.Response(200, json={
                "ok": True, **profile,
                "storage": {"data_root_writable": True, "uploads_writable": True},
                "database": {"connected": True},
            }, headers={"Cache-Control": "no-store"})
        assert request.url.path == "/api/diagnostics/upload-readability"
        uploaded.append(request.read())
        if upload_result == "http_error":
            return httpx.Response(403, json={"detail": error_detail})
        return httpx.Response(200, json={
            "ok": upload_result == "success", "readable": upload_result == "success",
            "sha256": "provided-by-server", "filename": "中文上传.txt", "preview": preview, "size": len(preview.encode("utf-8")),
        })

    real_client = httpx.Client

    def client_factory(*args: Any, **kwargs: Any) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(module.httpx, "Client", client_factory)
    monkeypatch.setattr(module, "unauthenticated_probe_status", lambda *args: 200)
    output = io.BytesIO()
    stdout = io.TextIOWrapper(output, encoding=encoding, errors="strict")
    with monkeypatch.context() as context:
        context.setattr(module.sys, "stdout", stdout)
        exit_code = module.run(
            "http://studio.test", expect_version="1.7.4", expect_runtime_profile="local-off", frontend_assets_dir=assets,
        )
        stdout.flush()
    steps = {step["step"]: step for step in (json.loads(line) for line in output.getvalue().decode(encoding).splitlines())}
    stdout.detach()

    assert len(uploaded) == 1
    assert probe_content.encode("utf-8") in uploaded[0].replace(b"\r\n", b"\n")
    assert steps["frontend_assets"]["ok"] is True
    assert steps["frontend_assets"]["result"]["assets_dir"] == str(assets)
    upload_step = steps["upload_readability"]
    assert exit_code == (0 if upload_result == "success" else 1)
    assert upload_step["ok"] is (upload_result == "success")
    if upload_result == "http_error":
        assert error_detail in upload_step["result"]
    else:
        assert upload_step["result"]["preview"] == preview
        assert upload_step["result"]["filename"] == "中文上传.txt"
