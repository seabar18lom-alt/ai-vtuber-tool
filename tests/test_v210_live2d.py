"""AI 버튜버 제작 툴 v2.1.0 Live2D 외부 CLI 자동 리깅 실행기 & API 단위·통합 테스트.

외부 도구(psd2live / live2d-from-image)가 설치되지 않은 CI/로컬 환경에서도
Mock subprocess를 사용해 결정론적으로 전체 흐름과 보안·롤백 가드를 검증한다.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.live2d_bridge import (  # noqa: E402
    RiggingError,
    cancel_rigging_job,
    check_rigging_tools,
    deploy_live2d_atomically,
    get_latest_rigging_job,
    get_rigging_job_status,
    inspect_pipeline_readiness,
    save_pipeline_config,
    start_rigging_job,
    validate_pack_id,
    validate_source_path,
    verify_live2d_output,
)
from runtime.paths import CREATE_NO_WINDOW  # noqa: E402
from runtime.server import app  # noqa: E402


def _setup_demo_workspace(root: Path, pack_id: str = "demo") -> dict[str, Path]:
    pack_dir = root / "character-pack" / pack_id
    app_dir = pack_dir / "appearance"
    parts_dir = app_dir / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "character.json").write_text(json.dumps({"id": pack_id, "display_name": "데모"}), encoding="utf-8")
    (app_dir / "rigging.json").write_text("{}", encoding="utf-8")
    part_eye = parts_dir / "eye.png"
    part_eye.write_bytes(b"\x89PNG-ORIGINAL-PART")

    src_dir = root / "sources"
    src_dir.mkdir(parents=True, exist_ok=True)
    psd_file = src_dir / "avatar.psd"
    psd_file.write_bytes(b"8BPS-FAKE-PSD-INPUT")
    png_file = src_dir / "illust.png"
    png_file.write_bytes(b"\x89PNG-INPUT-IMAGE")

    fake_psd2live = root / "tools" / "fake_psd2live"
    fake_psd2live.parent.mkdir(parents=True, exist_ok=True)
    fake_psd2live.write_text("#!/bin/sh\n", encoding="utf-8")

    fake_l2i_dir = root / "tools" / "live2d-from-image"
    fake_l2i_dir.mkdir(parents=True, exist_ok=True)
    fake_l2i_exe = root / "tools" / "fake_l2i_runner"
    fake_l2i_exe.write_text("#!/bin/sh\n", encoding="utf-8")

    return {
        "root": root,
        "pack_dir": pack_dir,
        "appearance_dir": app_dir,
        "parts_dir": parts_dir,
        "part_eye": part_eye,
        "psd_file": psd_file,
        "png_file": png_file,
        "fake_psd2live": fake_psd2live,
        "fake_l2i_dir": fake_l2i_dir,
        "fake_l2i_exe": fake_l2i_exe,
    }


def _write_valid_live2d_model(out_dir: Path, *, tag: str = "v1") -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    tex_dir = out_dir / "textures"
    tex_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "character.moc3").write_bytes(f"MOC3-DATA-{tag}".encode("utf-8"))
    (tex_dir / "texture_00.png").write_bytes(f"PNG-TEX-{tag}".encode("utf-8"))
    model3 = {
        "Version": 3,
        "FileReferences": {
            "Moc": "character.moc3",
            "Textures": ["textures/texture_00.png"],
        },
    }
    (out_dir / "character.model3.json").write_text(json.dumps(model3, ensure_ascii=False, indent=2), encoding="utf-8")


def _wait_job_done(job_id: str, timeout_sec: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        st = get_rigging_job_status(job_id)
        if st and st["status"] != "running":
            return st
        time.sleep(0.02)
    raise AssertionError(f"Rigging job did not finish within {timeout_sec}s: {get_rigging_job_status(job_id)}")


class _FakePopen:
    """결정론적 subprocess.Popen 모의 객체 (로그 스트림·종료코드·지연·취소 지원)."""

    def __init__(
        self,
        *,
        returncode: int = 0,
        stdout_lines: list[str] | None = None,
        block_until_terminated: bool = False,
        on_start=None,
    ) -> None:
        self._target_rc = returncode
        self._block = block_until_terminated
        self._terminated = threading.Event()
        self.terminated_called = False
        self.killed_called = False
        self.returncode: int | None = None
        if on_start:
            on_start()
        self.stdout = io.StringIO("".join(stdout_lines or []))
        if not block_until_terminated:
            self.returncode = returncode

    def poll(self):
        if self._block and not self._terminated.is_set():
            return None
        if self.returncode is None:
            self.returncode = -15 if self.terminated_called else self._target_rc
        return self.returncode

    def wait(self, timeout=None):
        if self._block:
            self._terminated.wait(timeout=timeout)
        return self.poll()

    def terminate(self):
        self.terminated_called = True
        self.returncode = -15
        self._terminated.set()

    def kill(self):
        self.killed_called = True
        self.returncode = -9
        self._terminated.set()


class TestV210Live2DRiggingBridge(unittest.TestCase):
    def test_normal_conversion_verify_atomic_deploy_and_live2d_moc3_transition(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_demo_workspace(Path(td), "demo")
            save_pipeline_config(
                {
                    "psd2live_cmd": str(ws["fake_psd2live"]),
                    "psd2live_args_template": ["{input}", "--out", "{output}"],
                    "timeout_sec": 30,
                },
                base_dir=ws["root"],
            )

            captured_calls: list[dict] = []

            def fake_popen(cmd, **kwargs):
                captured_calls.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
                out_idx = cmd.index("--out") + 1
                out_dir = Path(cmd[out_idx])
                return _FakePopen(
                    returncode=0,
                    stdout_lines=["[psd2live] 레이어 분석 시작\n", "[psd2live] character.moc3 생성 완료\n"],
                    on_start=lambda: _write_valid_live2d_model(out_dir, tag="v210"),
                )

            with mock.patch("pipeline.live2d_bridge.subprocess.Popen", side_effect=fake_popen):
                job = start_rigging_job("demo", str(ws["psd_file"]), "psd2live", {}, base_dir=ws["root"])
                final = _wait_job_done(job["job_id"])

            self.assertEqual(final["status"], "done")
            self.assertEqual(final["stage"], "done")
            self.assertEqual(final["exit_code"], 0)
            self.assertFalse(final["rollback_performed"])
            self.assertTrue(any("character.moc3 생성 완료" in line for line in final["logs"]))

            # shell=False 검증
            self.assertEqual(len(captured_calls), 1)
            self.assertIs(captured_calls[0]["kwargs"].get("shell"), False)

            # 원자 배포 결과 확인 및 기존 parts/ 보존 확인
            live2d_dir = ws["appearance_dir"] / "live2d"
            self.assertTrue((live2d_dir / "character.moc3").is_file())
            self.assertTrue((live2d_dir / "character.model3.json").is_file())
            self.assertTrue((live2d_dir / "textures" / "texture_00.png").is_file())
            self.assertEqual(ws["part_eye"].read_bytes(), b"\x89PNG-ORIGINAL-PART")

            # inspect_pipeline_readiness -> live2d_moc3 전환 확인
            readiness = inspect_pipeline_readiness("demo", base_dir=ws["root"])
            self.assertEqual(readiness["stage"], "live2d_moc3")
            self.assertIn("live2d/character.moc3", readiness["moc3_files"])
            self.assertEqual(readiness["parts_png_count"], 1)

    def test_two_step_live2d_from_image_plus_psd2live_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_demo_workspace(Path(td), "demo")
            save_pipeline_config(
                {
                    "psd2live_cmd": str(ws["fake_psd2live"]),
                    "psd2live_args_template": ["--in", "{input}", "--out", "{output}"],
                    "live2d_from_image_dir": str(ws["fake_l2i_dir"]),
                    "live2d_from_image_cmd": str(ws["fake_l2i_exe"]),
                    "live2d_from_image_args_template": ["--src", "{input}", "--dst", "{output}"],
                    "timeout_sec": 30,
                },
                base_dir=ws["root"],
            )

            seen_steps: list[list[str]] = []

            def fake_popen(cmd, **kwargs):
                seen_steps.append(list(cmd))
                self.assertIs(kwargs.get("shell"), False)
                if "--src" in cmd:
                    dst = Path(cmd[cmd.index("--dst") + 1])
                    return _FakePopen(
                        returncode=0,
                        stdout_lines=["[l2i] 이미지 파츠 분리 완료\n"],
                        on_start=lambda: (dst.mkdir(parents=True, exist_ok=True), (dst / "layered.psd").write_bytes(b"8BPS-GEN")),
                    )
                out_dir = Path(cmd[cmd.index("--out") + 1])
                return _FakePopen(
                    returncode=0,
                    stdout_lines=["[psd2live] moc3 생성 완료\n"],
                    on_start=lambda: _write_valid_live2d_model(out_dir, tag="from-img"),
                )

            with mock.patch("pipeline.live2d_bridge.subprocess.Popen", side_effect=fake_popen):
                job = start_rigging_job(
                    "demo",
                    str(ws["png_file"]),
                    "live2d-from-image + psd2live",
                    {},
                    base_dir=ws["root"],
                )
                final = _wait_job_done(job["job_id"])

            self.assertEqual(final["status"], "done")
            self.assertEqual(len(seen_steps), 2)
            self.assertEqual(inspect_pipeline_readiness("demo", base_dir=ws["root"])["stage"], "live2d_moc3")
            self.assertEqual(ws["part_eye"].read_bytes(), b"\x89PNG-ORIGINAL-PART")

    def test_missing_external_tool_returns_clear_korean_error_and_preserves_parts(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_demo_workspace(Path(td), "demo")
            with mock.patch("pipeline.live2d_bridge.shutil.which", return_value=None):
                job = start_rigging_job("demo", str(ws["psd_file"]), "psd2live", {}, base_dir=ws["root"])
                final = _wait_job_done(job["job_id"])

            self.assertEqual(final["status"], "failed")
            self.assertEqual(final["stage"], "failed")
            self.assertIn("psd2live", final["error"])
            self.assertIn("설치되어 있지", final["error"])
            # 기존 parts/ 보존 확인
            self.assertEqual(ws["part_eye"].read_bytes(), b"\x89PNG-ORIGINAL-PART")
            self.assertEqual(inspect_pipeline_readiness("demo", base_dir=ws["root"])["stage"], "2d_cut_parts")

    def test_subprocess_nonzero_exit_and_timeout_fail_safely_and_preserve_parts(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_demo_workspace(Path(td), "demo")
            save_pipeline_config({"psd2live_cmd": str(ws["fake_psd2live"])}, base_dir=ws["root"])

            # 1) 비정상 종료 코드(exit=2)
            with mock.patch(
                "pipeline.live2d_bridge.subprocess.Popen",
                side_effect=lambda cmd, **kw: _FakePopen(returncode=2, stdout_lines=["[err] PSD 레이어 오류\n"]),
            ):
                job_err = start_rigging_job("demo", str(ws["psd_file"]), "psd2live", {}, base_dir=ws["root"])
                res_err = _wait_job_done(job_err["job_id"])

            self.assertEqual(res_err["status"], "failed")
            self.assertEqual(res_err["exit_code"], 2)
            self.assertIn("비정상 종료", res_err["error"])
            self.assertEqual(ws["part_eye"].read_bytes(), b"\x89PNG-ORIGINAL-PART")

            # 2) 타임아웃
            hang_proc = _FakePopen(block_until_terminated=True, stdout_lines=["[psd2live] 장시간 처리 중...\n"])
            with mock.patch("pipeline.live2d_bridge.subprocess.Popen", return_value=hang_proc):
                job_to = start_rigging_job(
                    "demo",
                    str(ws["psd_file"]),
                    "psd2live",
                    {"timeout_sec": 0.15},
                    base_dir=ws["root"],
                )
                res_to = _wait_job_done(job_to["job_id"])

            self.assertEqual(res_to["status"], "failed")
            self.assertTrue(hang_proc.terminated_called)
            self.assertIn("제한 시간", res_to["error"])
            self.assertEqual(ws["part_eye"].read_bytes(), b"\x89PNG-ORIGINAL-PART")

    def test_cancel_rigging_job(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_demo_workspace(Path(td), "demo")
            save_pipeline_config({"psd2live_cmd": str(ws["fake_psd2live"])}, base_dir=ws["root"])

            started_evt = threading.Event()
            hang_proc = _FakePopen(
                block_until_terminated=True,
                stdout_lines=["[psd2live] 변환 시작...\n"],
            )
            orig_poll = hang_proc.poll

            def signaling_poll():
                started_evt.set()
                return orig_poll()

            hang_proc.poll = signaling_poll  # type: ignore[method-assign]

            with mock.patch("pipeline.live2d_bridge.subprocess.Popen", return_value=hang_proc):
                job = start_rigging_job("demo", str(ws["psd_file"]), "psd2live", {"timeout_sec": 30}, base_dir=ws["root"])
                self.assertTrue(started_evt.wait(timeout=2.0))
                canceled_snap = cancel_rigging_job(job["job_id"])
                self.assertIsNotNone(canceled_snap)
                final = _wait_job_done(job["job_id"])

            self.assertEqual(final["status"], "canceled")
            self.assertEqual(final["stage"], "canceled")
            self.assertTrue(hang_proc.terminated_called)
            self.assertIn("취소", final["error"])
            self.assertEqual(ws["part_eye"].read_bytes(), b"\x89PNG-ORIGINAL-PART")

    def test_missing_moc3_or_broken_model3_blocks_deploy_and_backup_prev_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_demo_workspace(Path(td), "demo")
            save_pipeline_config(
                {
                    "psd2live_cmd": str(ws["fake_psd2live"]),
                    "psd2live_args_template": ["{input}", "{output}"],
                },
                base_dir=ws["root"],
            )

            # 기존 정상 v1 live2d 모델 설치
            existing_live2d = ws["appearance_dir"] / "live2d"
            _write_valid_live2d_model(existing_live2d, tag="v1-existing")

            # A) 출력 폴더에 .moc3 누락 -> 배포 차단, 기존 v1 유지
            def fake_missing_moc3(cmd, **kw):
                out_dir = Path(cmd[-1])
                def _make():
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "character.model3.json").write_text(
                        json.dumps({"FileReferences": {"Moc": "character.moc3", "Textures": ["t.png"]}}),
                        encoding="utf-8",
                    )
                return _FakePopen(returncode=0, on_start=_make)

            with mock.patch("pipeline.live2d_bridge.subprocess.Popen", side_effect=fake_missing_moc3):
                j1 = start_rigging_job("demo", str(ws["psd_file"]), "psd2live", {}, base_dir=ws["root"])
                r1 = _wait_job_done(j1["job_id"])

            self.assertEqual(r1["status"], "failed")
            self.assertIn(".moc3", r1["error"])
            self.assertEqual((existing_live2d / "character.moc3").read_bytes(), b"MOC3-DATA-v1-existing")

            # B) 출력 폴더에 깨진 model3.json -> 배포 차단, 기존 v1 유지
            def fake_broken_json(cmd, **kw):
                out_dir = Path(cmd[-1])
                def _make():
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "character.moc3").write_bytes(b"MOC3-NEW")
                    (out_dir / "character.model3.json").write_text("{broken json", encoding="utf-8")
                return _FakePopen(returncode=0, on_start=_make)

            with mock.patch("pipeline.live2d_bridge.subprocess.Popen", side_effect=fake_broken_json):
                j2 = start_rigging_job("demo", str(ws["psd_file"]), "psd2live", {}, base_dir=ws["root"])
                r2 = _wait_job_done(j2["job_id"])

            self.assertEqual(r2["status"], "failed")
            self.assertIn("model3.json", r2["error"])
            self.assertEqual((existing_live2d / "character.moc3").read_bytes(), b"MOC3-DATA-v1-existing")

            # C) 백업(.backup_prev) 생성 후 배포 중 재검증 실패 시 자동 롤백 검증
            new_v2_src = ws["root"] / "new_v2_model"
            _write_valid_live2d_model(new_v2_src, tag="v2-corrupt-on-post")

            real_verify = verify_live2d_output
            call_count = {"n": 0}

            def fail_on_post_deploy_verify(path: Path):
                call_count["n"] += 1
                if call_count["n"] == 2:
                    raise RiggingError("배포 후 최종 model3.json 손상 감지")
                return real_verify(path)

            with mock.patch("pipeline.live2d_bridge.verify_live2d_output", side_effect=fail_on_post_deploy_verify):
                with self.assertRaises(RiggingError) as ctx:
                    deploy_live2d_atomically("demo", new_v2_src, base_dir=ws["root"])
            self.assertTrue(ctx.exception.rollback_performed)
            self.assertIn(".backup_prev", str(ctx.exception))
            # v1 모델이 원래 live2d/로 완전 복원되었는지 확인
            self.assertEqual((existing_live2d / "character.moc3").read_bytes(), b"MOC3-DATA-v1-existing")
            self.assertEqual(ws["part_eye"].read_bytes(), b"\x89PNG-ORIGINAL-PART")

            # D) 정상 교체 시 .backup_prev에 기존 v1이 백업되고 inspect_pipeline_readiness는 .backup_prev를 제외함
            deploy_res = deploy_live2d_atomically("demo", new_v2_src, base_dir=ws["root"])
            self.assertTrue(deploy_res["backup_created"])
            self.assertEqual((existing_live2d / "character.moc3").read_bytes(), b"MOC3-DATA-v2-corrupt-on-post")
            self.assertEqual(
                (ws["appearance_dir"] / ".backup_prev" / "character.moc3").read_bytes(),
                b"MOC3-DATA-v1-existing",
            )
            readiness = inspect_pipeline_readiness("demo", base_dir=ws["root"])
            self.assertEqual(readiness["moc3_files"], ["live2d/character.moc3"])

    def test_pack_id_path_traversal_shell_false_and_win32_create_no_window(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_demo_workspace(Path(td), "demo")

            # pack_id 트래버설 차단
            for bad_pack in ("../evil", "aki/../../etc", "..\\evil", "", "bad pack!"):
                with self.assertRaises(ValueError):
                    validate_pack_id(bad_pack)
                with self.assertRaises(ValueError):
                    start_rigging_job(bad_pack, str(ws["psd_file"]), "psd2live", {}, base_dir=ws["root"])

            # 원본 경로 트래버설 및 미지원 확장자 차단
            for bad_src in ("../../etc/passwd", "character-pack/demo/../../secrets.json", "foo;rm -rf /"):
                with self.assertRaises(ValueError):
                    validate_source_path(bad_src, base_dir=ws["root"])

            bad_ext = ws["root"] / "script.exe"
            bad_ext.write_bytes(b"MZ")
            with self.assertRaises(ValueError):
                validate_source_path(str(bad_ext), base_dir=ws["root"])

            # 위험 명령/셸/시크릿 설정 차단
            for dangerous in (
                {"psd2live_cmd": "cmd.exe /c whoami"},
                {"psd2live_cmd": "powershell -Command calc"},
                {"psd2live_cmd": "psd2live; rm -rf /"},
                {"psd2live_cmd": "psd2live && echo hi"},
                {"output_dir": "../../escape"},
                {"api_key": "sk-secret-value-123456"},
                {"token": "ghp_1234567890abcdef"},
                {"psd2live_cmd": "psd2live --key sk-secret-value-12345678"},
                {"timeout_sec": 1},
            ):
                with self.assertRaises(ValueError):
                    save_pipeline_config(dangerous, base_dir=ws["root"])

            # Windows 플랫폼 시뮬레이션 시 shell=False 및 CREATE_NO_WINDOW 전달 확인
            save_pipeline_config({"psd2live_cmd": str(ws["fake_psd2live"])}, base_dir=ws["root"])
            seen_kw: dict = {}

            def fake_win_popen(cmd, **kw):
                seen_kw.update(kw)
                out_dir = Path(cmd[-1])
                return _FakePopen(returncode=0, on_start=lambda: _write_valid_live2d_model(out_dir, tag="win"))

            with mock.patch("runtime.paths.sys.platform", "win32"), mock.patch(
                "pipeline.live2d_bridge.subprocess.Popen", side_effect=fake_win_popen
            ):
                j = start_rigging_job("demo", str(ws["psd_file"]), "psd2live", {}, base_dir=ws["root"])
                _wait_job_done(j["job_id"])

            self.assertIs(seen_kw.get("shell"), False)
            self.assertEqual(seen_kw.get("creationflags"), CREATE_NO_WINDOW)

    def test_server_v210_endpoints_and_frontend_xss_guard(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_demo_workspace(Path(td), "demo")
            client = TestClient(app)

            with mock.patch("runtime.server.resolve_app_dir", return_value=ws["root"]):
                # 1) GET /api/pipeline/status
                st = client.get("/api/pipeline/status?pack=demo")
                self.assertEqual(st.status_code, 200)
                body = st.json()
                self.assertIn("tools", body)
                self.assertIn("rigging", body)
                self.assertIn("config", body["tools"])

                # 2) pack_id 트래버설 400 차단
                bad_st = client.get("/api/pipeline/status?pack=../etc")
                self.assertEqual(bad_st.status_code, 400)

                # 3) POST /api/pipeline/config — 위험 명령 및 시크릿 400 차단
                self.assertEqual(
                    client.post("/api/pipeline/config", json={"psd2live_cmd": "bash -c id"}).status_code,
                    400,
                )
                self.assertEqual(
                    client.post("/api/pipeline/config", json={"token": "ghp_secret1234567890"}).status_code,
                    400,
                )

                # 정상 설정 저장
                cfg_res = client.post(
                    "/api/pipeline/config",
                    json={
                        "psd2live_cmd": str(ws["fake_psd2live"]),
                        "live2d_from_image_dir": str(ws["fake_l2i_dir"]),
                        "timeout_sec": 120,
                    },
                )
                self.assertEqual(cfg_res.status_code, 200)
                self.assertTrue(cfg_res.json()["ok"])
                self.assertEqual(cfg_res.json()["config"]["timeout_sec"], 120)

                # 4) POST /api/pipeline/rig/start + status + latest
                def fake_api_popen(cmd, **kw):
                    out_dir = Path(cmd[-1])
                    return _FakePopen(
                        returncode=0,
                        stdout_lines=["<script>alert(1)</script> 변환 로그\n"],
                        on_start=lambda: _write_valid_live2d_model(out_dir, tag="api"),
                    )

                with mock.patch("pipeline.live2d_bridge.subprocess.Popen", side_effect=fake_api_popen):
                    start_res = client.post(
                        "/api/pipeline/rig/start",
                        json={"pack_id": "demo", "source_path": str(ws["psd_file"]), "mode": "psd2live"},
                    )
                    self.assertEqual(start_res.status_code, 200)
                    job_id = start_res.json()["job"]["job_id"]
                    _wait_job_done(job_id)

                stat_res = client.get(f"/api/pipeline/rig/status/{job_id}")
                self.assertEqual(stat_res.status_code, 200)
                self.assertEqual(stat_res.json()["job"]["status"], "done")

                latest_res = client.get("/api/pipeline/rig/latest?pack=demo")
                self.assertEqual(latest_res.status_code, 200)
                self.assertEqual(latest_res.json()["job"]["job_id"], job_id)

                # 5) 존재하지 않는 job status/cancel -> 404
                self.assertEqual(client.get("/api/pipeline/rig/status/nonexistent").status_code, 404)
                self.assertEqual(client.post("/api/pipeline/rig/cancel/nonexistent").status_code, 404)

                # 6) 완료 후 status 재조회 시 live2d_moc3 반영
                after = client.get("/api/pipeline/status?pack=demo").json()
                self.assertEqual(after["stage"], "live2d_moc3")

            # 프론트엔드 UI 요소 및 로그 XSS 방지(textContent) 정적 검증
            html = (ROOT_DIR / "runtime" / "frontend" / "index.html").read_text(encoding="utf-8")
            js = (ROOT_DIR / "runtime" / "frontend" / "app.js").read_text(encoding="utf-8")
            for elem_id in (
                "rigToolBadges",
                "rig-psd2liveCmd",
                "rig-l2iDir",
                "rig-sourceKind",
                "rig-mode",
                "startRigBtn",
                "cancelRigBtn",
                "rigStageBar",
                "rigLogBox",
            ):
                self.assertIn(elem_id, html)
            self.assertIn("logBox.textContent =", js)
            self.assertNotIn("logBox.innerHTML", js)


if __name__ == "__main__":
    unittest.main()
