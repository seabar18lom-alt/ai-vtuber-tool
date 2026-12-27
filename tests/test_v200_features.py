"""AI 버튜버 제작 툴 v2.0.0 종합 단위·통합 테스트 (파이프라인, 런타임, 업데이터, 환경 점검)."""
from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import logging
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from check_env import check_updater_channel, run_checks  # noqa: E402
from pipeline.live2d_bridge import inspect_pipeline_readiness  # noqa: E402
from runtime.brain_router import generate_reply  # noqa: E402
from runtime.pack_loader import get_pack  # noqa: E402
from runtime.paths import (  # noqa: E402
    APP_VERSION,
    DEFAULT_UPDATER_MANIFEST_URL,
    load_app_config,
    read_recent_logs,
    resolve_app_dir,
    save_app_config,
    setup_file_logging,
)
from runtime.server import app  # noqa: E402
from runtime.tts_engine import synthesize_speech  # noqa: E402
from runtime.updater import (  # noqa: E402
    UpdateError,
    UpdateInfo,
    apply_zip_update,
    check_for_update,
    download_update_zip,
    effective_app_version,
    perform_update,
    write_updater_bat,
)


class _FakeHttpResp:
    def __init__(self, payload=None, status_code=200, content=b"", chunks=None):
        self._payload = payload
        self.status_code = status_code
        self.content = content
        self._chunks = chunks
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            req = httpx.Request("GET", "https://example.invalid")
            resp = httpx.Response(self.status_code, request=req)
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def iter_bytes(self, chunk_size=1024):
        if self._chunks is not None:
            for c in self._chunks:
                yield c
        elif self.content:
            yield self.content


def _make_release_zip(zip_path: Path, extra_files: dict[str, bytes] | None = None) -> str:
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("ai-vtuber-tool/app_marker.txt", b"v2.1.0\n")
        zf.writestr("ai-vtuber-tool/AI-VTuber-Tool.exe", b"MZ-FAKE-EXE-2.1.0")
        zf.writestr("ai-vtuber-tool/config/app_config.json", b'{"overwrite": true}')
        zf.writestr("ai-vtuber-tool/character-pack/aki/brain.json", b'{"overwrite": true}')
        zf.writestr("ai-vtuber-tool/character-pack/aki/memory/memory.json", b'{"overwrite": true}')
        zf.writestr("ai-vtuber-tool/logs/keep.log", b"overwrite-log")
        zf.writestr("ai-vtuber-tool/outputs/clip.mp4", b"overwrite-video")
        zf.writestr("ai-vtuber-tool/.env", b"OVERWRITE=1")
        zf.writestr("ai-vtuber-tool/secrets.json", b'{"bad": 1}')
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
    return hashlib.sha256(zip_path.read_bytes()).hexdigest()


class TestV200VersionConfigAndPaths(unittest.TestCase):
    def test_version_and_default_config_contract(self):
        self.assertEqual(APP_VERSION, "3.1.0")
        default_cfg = json.loads((ROOT_DIR / "config" / "default_config.json").read_text(encoding="utf-8"))
        self.assertEqual(default_cfg["version"], "3.1.0")
        self.assertTrue(default_cfg["updater"]["enabled"])
        self.assertEqual(default_cfg["updater"]["manifest_url"], DEFAULT_UPDATER_MANIFEST_URL)
        # v3.0.1: 기본 auto_apply=true (실행 시 자동 적용), defaults_rev=2 (구버전 설정 1회 승계)
        self.assertTrue(default_cfg["updater"]["auto_apply"])
        self.assertEqual(default_cfg["updater"]["defaults_rev"], 2)
        self.assertEqual(default_cfg["updater"]["token_env"], "VTUBER_GITHUB_TOKEN")
        self.assertTrue((ROOT_DIR / "CHANGELOG_v2.4.0.md").exists())
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.0.0.md").exists())
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.0.1.md").exists())
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.0.2.md").exists())
        self.assertTrue((ROOT_DIR / "CHANGELOG_v2.3.1.md").exists())

    def test_save_and_load_app_config_strips_raw_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            saved = save_app_config(
                {
                    "port": 8770,
                    "token": "dummy-top-token-should-strip",
                    "api_key": "dummy-api-key-should-strip",
                    "updater": {
                        "enabled": False,
                        "manifest_url": "https://example.test/releases/latest",
                        "auto_apply": True,
                        "token_env": "MY_GH_TOKEN",
                        "token": "dummy-nested-token-should-strip",
                    },
                },
                base_dir=root,
            )
            self.assertNotIn("token", saved)
            self.assertNotIn("api_key", saved)
            self.assertNotIn("token", saved["updater"])
            loaded = load_app_config(base_dir=root)
            self.assertEqual(loaded["port"], 8770)
            self.assertFalse(loaded["updater"]["enabled"])
            self.assertTrue(loaded["updater"]["auto_apply"])
            self.assertEqual(loaded["updater"]["token_env"], "MY_GH_TOKEN")
            self.assertEqual(loaded["updater"]["manifest_url"], "https://example.test/releases/latest")

    def test_resolve_app_dir_for_frozen_exe_in_dist_folder(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "ai-vtuber-tool"
            (root / "character-pack").mkdir(parents=True)
            exe = root / "dist" / "AI-VTuber-Tool.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
                sys, "executable", str(exe)
            ):
                self.assertEqual(resolve_app_dir(), root.resolve())

    def test_file_logging_and_recent_log_read(self):
        root_logger = logging.getLogger()
        before_handlers = list(root_logger.handlers)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_path = setup_file_logging("unit", base_dir=root)
            try:
                self.assertTrue(log_path.exists())
                log_path.write_text("line1\nline2\n한글 오류 요약\n", encoding="utf-8")
                recent = read_recent_logs(base_dir=root, max_lines=2)
                self.assertEqual(recent["lines"], ["line2", "한글 오류 요약"])
            finally:
                for handler in list(root_logger.handlers):
                    if handler not in before_handlers:
                        root_logger.removeHandler(handler)
                        handler.close()


class TestV200PipelineAndRuntimeEdgeCases(unittest.TestCase):
    def test_pipeline_readiness_detects_vector_2d_parts_and_moc3(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = root / "character-pack" / "demo" / "appearance"
            parts_dir = app_dir / "parts"
            parts_dir.mkdir(parents=True)
            (app_dir / "rigging.json").write_text("{}", encoding="utf-8")

            st0 = inspect_pipeline_readiness("demo", base_dir=root)
            self.assertEqual(st0["stage"], "vector_fallback")
            self.assertTrue(st0["rigging_json_exists"])

            (parts_dir / "eye.png").write_bytes(b"PNG")
            st1 = inspect_pipeline_readiness("demo", base_dir=root)
            self.assertEqual(st1["stage"], "2d_cut_parts")
            self.assertEqual(st1["parts_png_count"], 1)

            (app_dir / "model.moc3").write_bytes(b"MOC3")
            st2 = inspect_pipeline_readiness("demo", base_dir=root)
            self.assertEqual(st2["stage"], "live2d_moc3")
            self.assertEqual(st2["moc3_files"], ["model.moc3"])

    def test_brain_router_handles_ollama_timeout_with_korean_notice(self):
        pack = get_pack("aki")
        with mock.patch(
            "runtime.brain_router.httpx.AsyncClient.post",
            new=mock.AsyncMock(side_effect=httpx.ReadTimeout("timed out")),
        ):
            res = asyncio.run(generate_reply("안녕", pack, force_no_api=True))
        self.assertEqual(res["engine"], "offline-local")
        self.assertIn("시간 초과", res["notice"])
        self.assertTrue(res["reply"])

    def test_tts_gptsovits_payload_and_json_error_fallback(self):
        captured = {}

        async def fake_post(self_client, url, json=None, **kwargs):
            captured["url"] = url
            captured["json"] = json
            req = httpx.Request("POST", url)
            return httpx.Response(200, request=req, json={"error": "bad ref"}, headers={"content-type": "application/json"})

        with mock.patch("runtime.tts_engine.httpx.AsyncClient.post", new=fake_post):
            res = asyncio.run(
                synthesize_speech(
                    "테스트 문장",
                    {
                        "provider": "gptsovits",
                        "local_endpoint": "http://127.0.0.1:9880",
                        "ref_audio_path": "assets/ref.wav",
                        "rate": 1.1,
                    },
                )
            )
        self.assertEqual(captured["url"], "http://127.0.0.1:9880/tts")
        self.assertEqual(captured["json"]["ref_audio_path"], "assets/ref.wav")
        self.assertEqual(captured["json"]["text_lang"], "ko")
        self.assertTrue(res["fallback_browser"])
        self.assertIsNone(res["audio_url"])


class TestV200UpdaterEndToEnd(unittest.TestCase):
    def test_http_manifest_download_verify_apply_preserve_and_exe_bat(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv_dir = root / "srv"
            srv_dir.mkdir()
            zip_file = srv_dir / "ai-vtuber-tool-2.1.0.zip"
            good_sha = _make_release_zip(zip_file)

            class Handler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, directory=str(srv_dir), **kwargs)

                def log_message(self, format, *args):
                    pass

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()

            try:
                base_url = f"http://127.0.0.1:{port}"
                good_manifest = {
                    "tag_name": "v2.1.0",
                    "body": f"## ai-vtuber-tool v2.1.0\n- SHA-256: sha256: {good_sha}\n",
                    "assets": [
                        {
                            "name": "ai-vtuber-tool-2.1.0.zip",
                            "browser_download_url": f"{base_url}/ai-vtuber-tool-2.1.0.zip",
                            "digest": "",  # 빈 digest -> 본문 sha256 폴백 검증
                        }
                    ],
                }
                bad_manifest = dict(good_manifest, body=f"- SHA-256: sha256: {'0'*64}\n")
                (srv_dir / "latest.json").write_text(json.dumps(good_manifest), encoding="utf-8")
                (srv_dir / "latest_bad.json").write_text(json.dumps(bad_manifest), encoding="utf-8")

                # 1) 해시 불일치 차단 + 임시 파일 정리
                upd_bad = check_for_update({"enabled": True, "manifest_url": f"{base_url}/latest_bad.json"}, "2.0.0")
                self.assertTrue(upd_bad.has_update)
                dl_dir = root / "dl"
                with self.assertRaises(UpdateError):
                    download_update_zip(upd_bad.download_url, dl_dir, upd_bad.sha256)
                self.assertFalse((dl_dir / "update_download.zip.part").exists())
                self.assertFalse((dl_dir / "update_download.zip").exists())

                # 2) 정상 적용 + 사용자 데이터/캐릭터팩/설정 보존 + .backup_prev 생성
                target = root / "app"
                (target / "config").mkdir(parents=True)
                (target / "character-pack" / "aki" / "memory").mkdir(parents=True)
                (target / "logs").mkdir(parents=True)
                (target / "outputs").mkdir(parents=True)
                (target / "app_marker.txt").write_text("v2.0.0\n", encoding="utf-8")
                (target / "config" / "app_config.json").write_text('{"keep": true}', encoding="utf-8")
                (target / "character-pack" / "aki" / "brain.json").write_text('{"model": "keep"}', encoding="utf-8")
                (target / "character-pack" / "aki" / "memory" / "memory.json").write_text('{"keep": 1}', encoding="utf-8")
                (target / "logs" / "keep.log").write_text("keep-log", encoding="utf-8")
                (target / "outputs" / "clip.mp4").write_bytes(b"keep-video")
                (target / ".env").write_text("KEEP=1", encoding="utf-8")
                (target / "secrets.json").write_text('{"keep": 1}', encoding="utf-8")

                upd = check_for_update({"enabled": True, "manifest_url": f"{base_url}/latest.json"}, "2.0.0")
                self.assertEqual(upd.sha256, good_sha)
                res = perform_update(upd, target, is_frozen_exe=False)
                self.assertEqual(res["mode"], "in_place")
                self.assertFalse(res["requires_exit"])
                self.assertEqual((target / "app_marker.txt").read_text(encoding="utf-8"), "v2.1.0\n")
                self.assertEqual((target / ".backup_prev" / "app_marker.txt").read_text(encoding="utf-8"), "v2.0.0\n")
                # 사용자 데이터 보존 검증
                self.assertEqual((target / "config" / "app_config.json").read_text(encoding="utf-8"), '{"keep": true}')
                self.assertEqual((target / "character-pack" / "aki" / "brain.json").read_text(encoding="utf-8"), '{"model": "keep"}')
                self.assertEqual((target / "character-pack" / "aki" / "memory" / "memory.json").read_text(encoding="utf-8"), '{"keep": 1}')
                self.assertEqual((target / "logs" / "keep.log").read_text(encoding="utf-8"), "keep-log")
                self.assertEqual((target / "outputs" / "clip.mp4").read_bytes(), b"keep-video")
                self.assertEqual((target / ".env").read_text(encoding="utf-8"), "KEEP=1")
                self.assertEqual((target / "secrets.json").read_text(encoding="utf-8"), '{"keep": 1}')

                # 3) frozen .exe 모드 + 한글 폴더에서도 순수 ASCII + CRLF updater.bat
                launched = []
                exe_target = root / "한글_설치폴더" / "ai-vtuber-tool"
                exe_target.mkdir(parents=True)
                res_exe = perform_update(
                    upd,
                    exe_target,
                    is_frozen_exe=True,
                    launcher=lambda cmd, **kwargs: launched.append((cmd, kwargs)),
                )
                self.assertEqual(res_exe["mode"], "exe_updater")
                self.assertTrue(res_exe["requires_exit"])
                self.assertEqual(len(launched), 1)
                bat_bytes = Path(res_exe["updater_bat"]).read_bytes()
                bat_text = bat_bytes.decode("ascii")
                self.assertIn("\r\n", bat_text)
                self.assertNotIn(b"\n", bat_bytes.replace(b"\r\n", b""))
                self.assertIn("AI-VTuber-Tool.exe", bat_text)
                self.assertIn("character-pack", bat_text)
                self.assertIn("app_config.json", bat_text)
                self.assertIn("%~dp0", bat_text)
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_private_repo_token_auth_and_public_no_auth_and_edge_cases(self):
        sha = "e" * 64
        payload = {
            "tag_name": "v2.1.0",
            "body": "",
            "assets": [
                {
                    "name": "ai-vtuber-tool-2.1.0.zip",
                    "url": "https://api.github.com/repos/seabar18lom-alt/ai-vtuber-tool/releases/assets/999",
                    "browser_download_url": "https://github.com/seabar18lom-alt/ai-vtuber-tool/releases/download/v2.1.0/ai-vtuber-tool-2.1.0.zip",
                    "digest": f"sha256:{sha}",
                }
            ],
        }

        # Private 토큰 환경변수 설정 시 Bearer 헤더 포함 + API asset URL 사용
        seen_check = {}
        seen_dl = {}
        with mock.patch.dict(os.environ, {"VTUBER_GITHUB_TOKEN": "dummy-private-token-value"}):
            info = check_for_update(
                {"enabled": True, "manifest_url": DEFAULT_UPDATER_MANIFEST_URL, "token_env": "VTUBER_GITHUB_TOKEN"},
                "2.0.0",
                http_get=lambda url, timeout=10, headers=None: (seen_check.update({"url": url, "headers": headers}), _FakeHttpResp(payload))[1],
            )
            self.assertEqual(seen_check["headers"].get("Authorization"), "Bearer dummy-private-token-value")
            self.assertEqual(info.sha256, sha)

            zip_bytes = b"PK\x05\x06" + b"\x00" * 18
            zip_sha = hashlib.sha256(zip_bytes).hexdigest()
            with tempfile.TemporaryDirectory() as td:
                download_update_zip(
                    info.download_url,
                    Path(td),
                    zip_sha,
                    asset_api_url=info.asset_api_url,
                    updater_cfg={"token_env": "VTUBER_GITHUB_TOKEN"},
                    http_get=lambda url, stream=True, timeout=60, headers=None: (
                        seen_dl.update({"url": url, "headers": headers}),
                        _FakeHttpResp(content=zip_bytes),
                    )[1],
                )
            self.assertIn("api.github.com/repos/seabar18lom-alt/ai-vtuber-tool/releases/assets/999", seen_dl["url"])
            self.assertEqual(seen_dl["headers"].get("Accept"), "application/octet-stream")
            self.assertEqual(seen_dl["headers"].get("Authorization"), "Bearer dummy-private-token-value")

        # Public 무인증 모드 (토큰 없음)
        seen_pub = {}
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VTUBER_GITHUB_TOKEN", None)
            check_for_update(
                {"enabled": True, "manifest_url": DEFAULT_UPDATER_MANIFEST_URL, "token_env": "VTUBER_GITHUB_TOKEN"},
                "2.0.0",
                http_get=lambda url, timeout=10, headers=None: (seen_pub.update({"headers": headers}), _FakeHttpResp(payload))[1],
            )
        self.assertNotIn("Authorization", seen_pub["headers"])

        # 이미 최신 버전은 다운로드 없이 up_to_date 반환
        up_to_date = UpdateInfo("2.0.0", "v2.0.0", "https://x/a.zip", sha, has_update=False)
        with tempfile.TemporaryDirectory() as td:
            res = perform_update(up_to_date, Path(td), http_get=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not download")))
        self.assertEqual(res["mode"], "up_to_date")
        self.assertEqual(effective_app_version("1.1.0", "2.0.0"), "2.0.0")

        # 네트워크/HTTP 404 오류는 한국어 UpdateError 반환
        with self.assertRaises(UpdateError) as ctx404:
            check_for_update(
                {"enabled": True, "manifest_url": DEFAULT_UPDATER_MANIFEST_URL},
                "2.0.0",
                http_get=lambda url, timeout=10, headers=None: _FakeHttpResp(status_code=404),
            )
        self.assertIn("VTUBER_GITHUB_TOKEN", str(ctx404.exception))

    def test_zip_traversal_blocked_and_rollback_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "app"
            target.mkdir()
            (target / "good.txt").write_text("original", encoding="utf-8")

            bad_zip = root / "evil.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("pkg/good.txt", "modified")
                zf.writestr("pkg/../../escape.txt", "evil")
            bad_sha = hashlib.sha256(bad_zip.read_bytes()).hexdigest()

            with self.assertRaises(UpdateError):
                apply_zip_update(bad_zip, target, bad_sha)
            # 롤백 확인
            self.assertEqual((target / "good.txt").read_text(encoding="utf-8"), "original")
            self.assertFalse((root / "escape.txt").exists())


class TestV200EnvCheckAndServerAPI(unittest.TestCase):
    def test_check_env_includes_gpu_cuda_ffmpeg_and_updater_channel(self):
        res = run_checks(pack_id="aki", port=8765, ignore_port_in_use=True, check_remote_updater=False)
        self.assertEqual(res["version"], "3.1.0")
        names = {c["name"] for c in res["checks"]}
        for expected in ("Python 버전", "필수 패키지", "GPU / CUDA (선택)", "FFmpeg", "업데이트 채널"):
            self.assertIn(expected, names)

        # check_updater_channel 세부 상태 검증 (토큰 비노출 포함)
        with mock.patch.dict(os.environ, {"VTUBER_GITHUB_TOKEN": "dummy-secret-do-not-leak"}):
            diag = check_updater_channel(
                {"version": "2.3.0", "updater": {"enabled": True, "manifest_url": DEFAULT_UPDATER_MANIFEST_URL}},
                check_remote=True,
                http_get=lambda url, timeout=4, headers=None: _FakeHttpResp(
                    {
                        "tag_name": "v2.3.0",
                        "body": "",
                        "assets": [{"name": "ai-vtuber-tool-2.3.0.zip", "browser_download_url": "https://x/a.zip", "digest": f"sha256:{'a'*64}"}],
                    }
                ),
            )
        self.assertEqual(diag["status"], "OK")
        self.assertIn("최신 버전", diag["detail"])
        self.assertNotIn("dummy-secret-do-not-leak", diag["detail"])

    def test_server_v200_endpoints(self):
        client = TestClient(app)
        h = client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.json()["version"], "3.1.0")

        p = client.get("/api/pipeline/status?pack=aki")
        self.assertEqual(p.status_code, 200)
        self.assertIn("stage", p.json())
        self.assertIn("tools", p.json())

        logs = client.get("/api/logs/recent?lines=10")
        self.assertEqual(logs.status_code, 200)
        self.assertIn("lines", logs.json())

        # 존재하지 않는 팩 speak-test는 500 대신 404 반환
        miss = client.post("/api/speak-test", json={"pack_id": "nonexistent_pack_xyz", "text": "hi"})
        self.assertEqual(miss.status_code, 404)

        # 잘못된 포트 저장은 400 차단
        bad_port = client.put("/api/app-config", json={"port": 80})
        self.assertEqual(bad_port.status_code, 400)

        # /api/updater/check 예외 시 죽지 않고 한국어 응답 반환
        with mock.patch("runtime.server.check_for_update", side_effect=UpdateError("네트워크 확인 불가")):
            u = client.get("/api/updater/check")
            self.assertEqual(u.status_code, 200)
            self.assertFalse(u.json()["ok"])
            self.assertIn("네트워크", u.json()["message"])


if __name__ == "__main__":
    unittest.main()
