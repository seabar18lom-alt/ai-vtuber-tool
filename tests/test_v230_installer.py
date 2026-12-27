"""AI 버튜버 제작 툴 v2.3.0 사양 감지 · 화이트리스트 자동 설치 · 동의 검증 · Inno Setup 테스트."""
from __future__ import annotations

import io
import json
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

from pipeline.live2d_bridge import load_pipeline_config  # noqa: E402
from runtime.hardware import (  # noqa: E402
    detect_gpu_info,
    detect_hardware_profile,
    load_installed_components,
)
from runtime.installer import (  # noqa: E402
    cancel_install_job,
    get_install_job,
    start_install_job,
)
from runtime.paths import CREATE_NO_WINDOW  # noqa: E402
from runtime.server import app  # noqa: E402


def _wait_install_done(job_id: str, timeout_sec: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        job = get_install_job(job_id)
        if job and job["status"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError(f"Install job did not finish within {timeout_sec}s: {get_install_job(job_id)}")


class _FakeInstallPopen:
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
        self.terminated_called = True
        self.returncode = -9
        self._terminated.set()


class TestV230HardwareAndInstaller(unittest.TestCase):
    def test_hardware_tier_classification_across_all_gpu_tiers(self):
        # 1) GPU 없음 (nvidia-smi 미존재) -> low
        with mock.patch("runtime.hardware.shutil.which", return_value=None):
            gpu_none = detect_gpu_info()
            self.assertFalse(gpu_none["detected"])
            prof_none = detect_hardware_profile(gpu_override=gpu_none, ram_gb_override=16.0, disk_free_gb_override=100.0)
            self.assertEqual(prof_none["recommendation"]["tier"], "low")
            self.assertEqual(prof_none["recommendation"]["recommended_items"], ["edge_tts"])

        # 2) VRAM < 4GB 또는 RAM < 8GB -> low
        prof_low_ram = detect_hardware_profile(
            gpu_override={"detected": True, "name": "GTX 1660", "vram_mb": 6144, "vram_gb": 6.0},
            ram_gb_override=6.0,
            disk_free_gb_override=100.0,
        )
        self.assertEqual(prof_low_ram["recommendation"]["tier"], "low")

        # 3) nvidia-smi Mock: GTX 1660 6GB (6144MB) -> entry (qwen2.5:3b / llama3.2:3b + edge_tts)
        seen_kw: dict = {}

        def _fake_nvsmi(cmd, **kw):
            seen_kw.update(kw)
            return mock.Mock(returncode=0, stdout="NVIDIA GeForce GTX 1660, 6144\n", stderr="")

        with mock.patch("runtime.hardware.shutil.which", return_value="/usr/bin/nvidia-smi"), mock.patch(
            "runtime.paths.sys.platform", "win32"
        ), mock.patch("runtime.hardware.subprocess.run", side_effect=_fake_nvsmi):
            gpu_1660 = detect_gpu_info()
        self.assertTrue(gpu_1660["detected"])
        self.assertEqual(gpu_1660["vram_mb"], 6144)
        self.assertIs(seen_kw.get("shell"), False)
        self.assertEqual(seen_kw.get("creationflags"), CREATE_NO_WINDOW)

        prof_entry = detect_hardware_profile(gpu_override=gpu_1660, ram_gb_override=16.0, disk_free_gb_override=50.0)
        self.assertEqual(prof_entry["recommendation"]["tier"], "entry")
        self.assertEqual(prof_entry["recommendation"]["recommended_model_tag"], "qwen2.5:3b")
        self.assertIn("llama3.2:3b", prof_entry["recommendation"]["alternative_models"])

        # 4) VRAM 12GB (12288MB) -> mid (qwen2.5:7b)
        prof_mid = detect_hardware_profile(
            gpu_override={"detected": True, "name": "RTX 3060", "vram_mb": 12288, "vram_gb": 12.0},
            ram_gb_override=32.0,
            disk_free_gb_override=80.0,
        )
        self.assertEqual(prof_mid["recommendation"]["tier"], "mid")
        self.assertEqual(prof_mid["recommendation"]["recommended_model_tag"], "qwen2.5:7b")

        # 5) VRAM 24GB (24576MB) -> high (qwen2.5:14b + GPT-SoVITS + Live2D)
        prof_high = detect_hardware_profile(
            gpu_override={"detected": True, "name": "RTX 4090", "vram_mb": 24576, "vram_gb": 24.0},
            ram_gb_override=64.0,
            disk_free_gb_override=200.0,
        )
        self.assertEqual(prof_high["recommendation"]["tier"], "high")
        self.assertEqual(prof_high["recommendation"]["recommended_model_tag"], "qwen2.5:14b")
        self.assertIn("gpt_sovits", prof_high["recommendation"]["recommended_items"])
        self.assertIn("psd2live", prof_high["recommendation"]["recommended_items"])

    def test_whitelist_security_consent_and_disk_guards_return_400(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            client = TestClient(app)

            with mock.patch("runtime.server.resolve_app_dir", return_value=root):
                # 1) confirmed=False 거부 (400)
                r_unconfirmed = client.post(
                    "/api/setup/install",
                    json={"items": ["edge_tts"], "confirmed": False},
                )
                self.assertEqual(r_unconfirmed.status_code, 400)

                # 2) 화이트리스트 외 패키지 / 임의 URL / 셸 메타문자 거부 (400)
                for bad_item in (
                    "arbitrary-pkg",
                    "https://evil.example/install.sh",
                    "ollama; calc",
                    "ollama && whoami",
                    "ollama | sh",
                ):
                    r = client.post(
                        "/api/setup/install",
                        json={"items": [bad_item], "confirmed": True},
                    )
                    self.assertEqual(r.status_code, 400, f"Should block item: {bad_item}")

                # 3) 허용되지 않은 Ollama 모델 태그 및 메타문자 차단 (400)
                for bad_tag in ("evil:latest", "qwen2.5:3b; rm -rf /", "qwen2.5:7b && calc"):
                    r = client.post(
                        "/api/setup/install",
                        json={"items": ["ollama_model"], "model_tag": bad_tag, "confirmed": True},
                    )
                    self.assertEqual(r.status_code, 400, f"Should block tag: {bad_tag}")

                # 4) 외부 오픈소스 3종 포함 시 third_party_consent=False 차단 (400)
                for tp in ("live2d_from_image", "psd2live", "gpt_sovits"):
                    r = client.post(
                        "/api/setup/install",
                        json={"items": [tp], "confirmed": True, "third_party_consent": False},
                    )
                    self.assertEqual(r.status_code, 400)
                    self.assertIn("동의", r.json()["detail"])

                # 5) 디스크 여유 15GB 미만일 때 외부 오픈소스 설치 차단 (400)
                with mock.patch("runtime.installer.get_disk_free_gb", return_value=12.4):
                    r_disk = client.post(
                        "/api/setup/install",
                        json={"items": ["gpt_sovits"], "confirmed": True, "third_party_consent": True},
                    )
                    self.assertEqual(r_disk.status_code, 400)
                    self.assertIn("15GB", r_disk.json()["detail"])

                # 6) 동의 + 디스크 충분 시 통과 및 git clone Mock 실행 + 경로 자동 연결 확인
                captured: list[dict] = []

                def fake_git_popen(cmd, **kw):
                    captured.append({"cmd": list(cmd), "kwargs": dict(kw)})
                    target = Path(cmd[-1])
                    return _FakeInstallPopen(
                        returncode=0,
                        stdout_lines=["Cloning into live2d-from-image...\n"],
                        on_start=lambda: (target / ".git").mkdir(parents=True, exist_ok=True),
                    )

                with mock.patch("runtime.installer.get_disk_free_gb", return_value=40.0), mock.patch(
                    "runtime.installer.shutil.which", return_value="/usr/bin/git"
                ), mock.patch("runtime.installer.subprocess.Popen", side_effect=fake_git_popen):
                    r_ok = client.post(
                        "/api/setup/install",
                        json={"items": ["live2d_from_image"], "confirmed": True, "third_party_consent": True},
                    )
                    self.assertEqual(r_ok.status_code, 200)
                    job_id = r_ok.json()["job"]["job_id"]
                    final = _wait_install_done(job_id)

                self.assertEqual(final["status"], "done")
                self.assertIs(captured[0]["kwargs"].get("shell"), False)
                self.assertIn("https://github.com/shino369/live2d-from-image.git", captured[0]["cmd"])
                # config 자동 연결 확인
                pipe_cfg = load_pipeline_config(root)
                self.assertTrue(pipe_cfg["live2d_from_image_dir"].endswith("live2d-from-image"))

    def test_winget_missing_korean_notice_shell_false_create_no_window_and_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1) Windows에서 winget 미설치 시 가짜 성공 없이 명확한 한국어 안내
            with mock.patch("runtime.installer.shutil.which", return_value=None):
                j_miss = start_install_job(
                    ["ollama"],
                    confirmed=True,
                    base_dir=root,
                    platform_name="win32",
                )
                r_miss = _wait_install_done(j_miss["job_id"])
            self.assertEqual(r_miss["status"], "failed")
            self.assertIn("winget", r_miss["item_results"]["ollama"]["message"])
            self.assertIn("https://ollama.com/download", r_miss["item_results"]["ollama"]["message"])

            # 2) 비-Windows 환경에서 winget 항목 -> 예외 없이 unsupported 반환
            j_linux = start_install_job(
                ["ollama"],
                confirmed=True,
                base_dir=root,
                platform_name="linux",
            )
            r_linux = _wait_install_done(j_linux["job_id"])
            self.assertEqual(r_linux["status"], "unsupported")
            self.assertEqual(r_linux["item_results"]["ollama"]["status"], "unsupported")

            # 3) Windows winget 정상 실행 시 shell=False + CREATE_NO_WINDOW 검증
            seen_kw: dict = {}

            def fake_winget(cmd, **kw):
                seen_kw.update(kw)
                return _FakeInstallPopen(returncode=0, stdout_lines=["Successfully installed Ollama.Ollama\n"])

            with mock.patch("runtime.paths.sys.platform", "win32"), mock.patch(
                "runtime.installer.shutil.which", return_value=r"C:\Windows\System32\winget.exe"
            ), mock.patch("runtime.installer.subprocess.Popen", side_effect=fake_winget):
                j_ok = start_install_job(["ollama"], confirmed=True, base_dir=root, platform_name="win32")
                r_ok = _wait_install_done(j_ok["job_id"])
            self.assertEqual(r_ok["status"], "done")
            self.assertIs(seen_kw.get("shell"), False)
            self.assertEqual(seen_kw.get("creationflags"), CREATE_NO_WINDOW)

            # 4) 비동기 설치 작업 취소(cancel) 검증
            started_evt = threading.Event()
            hang = _FakeInstallPopen(block_until_terminated=True, stdout_lines=["pulling qwen2.5:3b...\n"])
            orig_poll = hang.poll

            def sig_poll():
                started_evt.set()
                return orig_poll()

            hang.poll = sig_poll  # type: ignore[method-assign]

            with mock.patch("runtime.installer.shutil.which", return_value="/usr/bin/ollama"), mock.patch(
                "runtime.installer.subprocess.Popen", return_value=hang
            ):
                j_cancel = start_install_job(
                    ["ollama_model"],
                    model_tag="qwen2.5:3b",
                    confirmed=True,
                    base_dir=root,
                    platform_name="win32",
                )
                self.assertTrue(started_evt.wait(timeout=2.0))
                cancel_install_job(j_cancel["job_id"])
                r_cancel = _wait_install_done(j_cancel["job_id"])

            self.assertEqual(r_cancel["status"], "canceled")
            self.assertTrue(hang.terminated_called)

    def test_components_json_runtime_only_detection_and_setup_api(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "components.json").write_text(
                json.dumps({"version": "2.3.0", "runtime": True, "studio": False}),
                encoding="utf-8",
            )
            comp = load_installed_components(root)
            self.assertTrue(comp["runtime"])
            self.assertFalse(comp["studio"])

            client = TestClient(app)
            with mock.patch("runtime.server.resolve_app_dir", return_value=root):
                hw_res = client.get("/api/setup/hardware")
                self.assertEqual(hw_res.status_code, 200)
                body = hw_res.json()
                self.assertFalse(body["components"]["studio"])
                self.assertIn("recommendation", body)
                self.assertIn("installed_status", body)

                cat_res = client.get("/api/setup/catalog")
                self.assertEqual(cat_res.status_code, 200)
                self.assertEqual(cat_res.json()["min_external_tools_disk_gb"], 15.0)
                self.assertEqual(client.get("/api/setup/jobs/missing").status_code, 404)
                self.assertEqual(client.post("/api/setup/jobs/missing/cancel").status_code, 404)

    def test_inno_setup_iss_and_frontend_consent_xss_static_checks(self):
        iss_path = ROOT_DIR / "installer" / "setup.iss"
        self.assertTrue(iss_path.is_file())
        iss_raw = iss_path.read_bytes()
        # Inno Setup 6 한글 UTF-8 BOM 확인
        self.assertTrue(iss_raw.startswith(b"\xef\xbb\xbf"))
        iss_text = iss_raw.decode("utf-8-sig")
        for token in (
            "[Components]",
            'Name: "runtime"',
            'Name: "studio"',
            "PrivilegesRequired=lowest",
            "AI-VTuber-Tool-Setup",
            "components.json",
            "WizardIsComponentSelected('studio')",
            "[UninstallDelete]",
        ):
            self.assertIn(token, iss_text)

        html = (ROOT_DIR / "runtime" / "frontend" / "index.html").read_text(encoding="utf-8")
        wiz_js = (ROOT_DIR / "runtime" / "frontend" / "setup_wizard.js").read_text(encoding="utf-8")
        for elem_id in (
            "homeOpenWizardBtn",
            "studioNeedInstallBadge",
            "view-wizard",
            "wizardCatalogList",
            "wizardLogBox",
            "thirdPartyConsentModal",
            "consentCheck1",
            "consentCheck2",
            "consentConfirmBtn",
        ):
            self.assertIn(elem_id, html)
        self.assertIn("logBox.textContent =", wiz_js)
        self.assertNotIn("logBox.innerHTML", wiz_js)
        self.assertIn("this.escapeHtml(", wiz_js)


if __name__ == "__main__":
    unittest.main()
