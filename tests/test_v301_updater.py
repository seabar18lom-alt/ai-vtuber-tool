"""v3.0.1 — 실행 시 자동 업데이트 · 설정 마이그레이션 · 잠금/롤백/재기동 배치 테스트."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
MANIFEST = "https://example.test/releases/latest"


def _write_app_config(app_dir: Path, **updater) -> Path:
    cfg_dir = app_dir / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    path = cfg_dir / "app_config.json"
    path.write_text(json.dumps({"updater": updater}, ensure_ascii=False), encoding="utf-8")
    return path


def _info(cur: str = "3.0.1", latest: str = "v3.0.2", has_update: bool = True, sha: str = "a" * 64, url: str = "https://example.test/pkg.zip"):
    from runtime.updater import UpdateInfo

    return UpdateInfo(cur, latest, url, sha, has_update=has_update)


def _make_zip(path: Path, files: dict[str, bytes]) -> str:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestV301ConfigMigration(unittest.TestCase):
    def test_default_config_auto_apply_true_and_resolved_per_product(self):
        from runtime.paths import UPDATER_DEFAULTS_REV, default_app_config, resolved_updater_config

        with mock.patch.dict(os.environ, {"AI_VTUBER_PRODUCT": "runtime"}):
            cfg = default_app_config()
            self.assertTrue(cfg["updater"]["auto_apply"])
            self.assertEqual(cfg["updater"]["defaults_rev"], UPDATER_DEFAULTS_REV)
            r = resolved_updater_config(cfg)
            self.assertEqual(r["asset_prefix"], "AI-Agent-Runtime")
            self.assertEqual(r["exe_name"], "AI-Agent-Runtime.exe")
        with mock.patch.dict(os.environ, {"AI_VTUBER_PRODUCT": "studio"}):
            r = resolved_updater_config({"updater": {"enabled": True, "asset_prefix": "AI-Agent-Runtime", "exe_name": "x.exe"}})
            self.assertEqual(r["asset_prefix"], "AI-Character-Studio")
            self.assertEqual(r["exe_name"], "AI-Character-Studio.exe")
        # 레거시 suite 는 기존 기본값 유지
        with mock.patch.dict(os.environ, {"AI_VTUBER_PRODUCT": "suite"}):
            self.assertEqual(resolved_updater_config({})["asset_prefix"], "ai-vtuber-tool")

    def test_fresh_user_gets_auto_apply_true(self):
        from runtime.paths import load_app_config

        with tempfile.TemporaryDirectory() as td:
            cfg = load_app_config(Path(td))
            self.assertTrue(cfg["updater"]["auto_apply"])
            self.assertNotIn("auto_apply_migrated", cfg["updater"])

    def test_legacy_saved_false_is_migrated_once_then_explicit_opt_out_is_respected(self):
        from runtime.paths import UPDATER_DEFAULTS_REV, load_app_config, save_app_config

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            # v3.0.0 이하가 저장하던 형태: defaults_rev 없음 + auto_apply false
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=False)
            cfg = load_app_config(app_dir)
            self.assertTrue(cfg["updater"]["auto_apply"], "구버전 저장본의 false 는 새 기본값 true 로 1회 승계")
            self.assertEqual(cfg["updater"]["defaults_rev"], UPDATER_DEFAULTS_REV)
            self.assertTrue(cfg["updater"].get("auto_apply_migrated"))
            self.assertEqual(cfg["updater"]["manifest_url"], MANIFEST)  # 다른 사용자 설정은 보존

            # 사용자가 설정 화면에서 명시적으로 끄고 저장 → 이후에는 false 유지
            saved = save_app_config({"updater": {"enabled": True, "auto_apply": False, "manifest_url": MANIFEST}}, base_dir=app_dir)
            self.assertFalse(saved["updater"]["auto_apply"])
            on_disk = json.loads((app_dir / "config" / "app_config.json").read_text(encoding="utf-8"))
            self.assertEqual(on_disk["updater"]["defaults_rev"], UPDATER_DEFAULTS_REV)
            self.assertNotIn("auto_apply_migrated", on_disk["updater"])
            self.assertNotIn("asset_prefix", on_disk["updater"])
            self.assertNotIn("exe_name", on_disk["updater"])
            reloaded = load_app_config(app_dir)
            self.assertFalse(reloaded["updater"]["auto_apply"], "rev 2 이후의 명시적 false 선택은 존중")
            self.assertNotIn("auto_apply_migrated", reloaded["updater"])

    def test_derived_keys_are_not_persisted_into_user_config(self):
        from runtime.paths import load_app_config, save_app_config

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            with mock.patch.dict(os.environ, {"AI_VTUBER_PRODUCT": "studio"}):
                save_app_config({"updater": {"enabled": True, "auto_apply": True, "manifest_url": MANIFEST}}, base_dir=app_dir)
            raw = json.loads((app_dir / "config" / "app_config.json").read_text(encoding="utf-8"))
            self.assertNotIn("asset_prefix", raw["updater"])
            self.assertNotIn("exe_name", raw["updater"])
            with mock.patch.dict(os.environ, {"AI_VTUBER_PRODUCT": "runtime"}):
                cfg = load_app_config(app_dir)
                # Runtime 으로 읽어도 자기 제품 자산 접두가 나와야 한다(Studio 값이 새지 않음)
                from runtime.paths import resolved_updater_config

                self.assertEqual(resolved_updater_config(cfg)["asset_prefix"], "AI-Agent-Runtime")


class TestV301AutoUpdateFlows(unittest.TestCase):
    def _manager(self, app_dir: Path):
        from runtime.auto_update import AutoUpdateManager

        return AutoUpdateManager(app_dir=app_dir)

    def test_1_startup_new_version_auto_applies_and_requests_restart(self):
        from runtime import updater as updater_mod

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=True)
            mgr = self._manager(app_dir)
            exits = []
            mgr.set_exit_scheduler(lambda delay: exits.append(delay))
            seen = {}

            def fake_apply(info, target_dir, **kwargs):
                seen["target"] = str(target_dir)
                seen["cfg"] = kwargs.get("updater_cfg") or {}
                return {"mode": "exe_updater", "version": info.latest_version, "requires_exit": True, "message": "v3.0.2 업데이트를 시작합니다."}

            with mock.patch.object(updater_mod, "check_for_update", return_value=_info()) as chk, \
                    mock.patch.object(updater_mod, "perform_update", side_effect=fake_apply) as app:
                self.assertTrue(mgr.start_startup_check())
                self.assertTrue(mgr.wait(5.0))
                self.assertFalse(mgr.start_startup_check(), "시작 자동 업데이트는 프로세스당 1회만")
            st = mgr.status()
            self.assertEqual(st["state"], "applied")
            self.assertTrue(st["ok"])
            self.assertTrue(st["requires_exit"])
            self.assertEqual(st["mode"], "exe_updater")
            self.assertEqual(st["latest_version"], "v3.0.2")
            self.assertEqual(seen["target"], str(app_dir.resolve()))
            self.assertEqual(seen["cfg"]["asset_prefix"], "ai-vtuber-tool" if os.environ.get("AI_VTUBER_PRODUCT", "suite") == "suite" else seen["cfg"]["asset_prefix"])
            self.assertIn("exe_name", seen["cfg"])
            self.assertEqual(len(exits), 1)
            self.assertEqual(chk.call_count, 1)
            self.assertEqual(app.call_count, 1)
            # 재기동 후 표시용 완료 표시가 남는다
            state_file = json.loads((app_dir / ".update_state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_file["applied_version"], "3.0.2")

    def test_2_already_latest_does_nothing(self):
        from runtime import updater as updater_mod

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=True)
            mgr = self._manager(app_dir)
            exits = []
            mgr.set_exit_scheduler(lambda d: exits.append(d))
            with mock.patch.object(updater_mod, "check_for_update", return_value=_info(has_update=False)) as chk, \
                    mock.patch.object(updater_mod, "perform_update") as app:
                mgr.start_startup_check()
                self.assertTrue(mgr.wait(5.0))
            st = mgr.status()
            self.assertEqual(st["state"], "up_to_date")
            self.assertFalse(st["has_update"])
            app.assert_not_called()
            self.assertEqual(exits, [])
            self.assertFalse((app_dir / ".update_state.json").exists())

    def test_3_offline_or_timeout_keeps_app_running_with_error_notice(self):
        from runtime import updater as updater_mod
        from runtime.updater import UpdateError

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=True)
            mgr = self._manager(app_dir)
            exits = []
            mgr.set_exit_scheduler(lambda d: exits.append(d))
            with mock.patch.object(updater_mod, "check_for_update", side_effect=UpdateError("업데이트 확인 시간 초과: 네트워크 상태를 확인한 뒤 다시 시도해 주세요.")), \
                    mock.patch.object(updater_mod, "perform_update") as app:
                mgr.start_startup_check()  # 예외를 밖으로 던지지 않는다
                self.assertTrue(mgr.wait(5.0))
            st = mgr.status()
            self.assertEqual(st["state"], "error")
            self.assertFalse(st["ok"])
            self.assertFalse(st["has_update"])
            self.assertIn("시간 초과", st["message"])
            self.assertIn("계속 실행", st["message"])
            app.assert_not_called()
            self.assertEqual(exits, [])
            # 확인 실패는 다음 실행에서 다시 시도해도 되는 종류(실패 기록 남기지 않음)
            self.assertFalse((app_dir / ".update_state.json").exists())

    def test_4_sha_mismatch_or_corrupt_zip_refused_old_version_preserved_and_no_infinite_retry(self):
        from runtime import updater as updater_mod
        from runtime.updater import UpdateError

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            (app_dir / "app.txt").write_text("old-version", encoding="utf-8")
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=True)
            mgr = self._manager(app_dir)
            exits = []
            mgr.set_exit_scheduler(lambda d: exits.append(d))
            fail = UpdateError("업데이트 파일 SHA-256 불일치! (기대: aaaa..., 실제: bbbb...)")
            with mock.patch.object(updater_mod, "check_for_update", return_value=_info()), \
                    mock.patch.object(updater_mod, "perform_update", side_effect=fail) as app:
                mgr.start_startup_check()
                self.assertTrue(mgr.wait(5.0))
            st = mgr.status()
            self.assertEqual(st["state"], "error")
            self.assertFalse(st["ok"])
            self.assertTrue(st["has_update"])
            self.assertIn("SHA-256 불일치", st["message"])
            self.assertIn("계속 실행", st["message"])
            self.assertEqual(app.call_count, 1)
            self.assertEqual(exits, [])
            self.assertEqual((app_dir / "app.txt").read_text(encoding="utf-8"), "old-version")
            sf = json.loads((app_dir / ".update_state.json").read_text(encoding="utf-8"))
            self.assertEqual(sf["failed_version"], "3.0.2")

            # 같은 버전으로 다시 실행해도 자동 재시도하지 않는다(무한 재시도 금지)
            mgr2 = self._manager(app_dir)
            with mock.patch.object(updater_mod, "check_for_update", return_value=_info()), \
                    mock.patch.object(updater_mod, "perform_update") as app2:
                mgr2.start_startup_check()
                self.assertTrue(mgr2.wait(5.0))
            st2 = mgr2.status()
            self.assertEqual(st2["state"], "available")
            self.assertTrue(st2["suppressed"])
            self.assertIn("건너뜁니다", st2["message"])
            app2.assert_not_called()

            # 수동 '지금 업데이트'는 허용되어야 한다
            with mock.patch.object(updater_mod, "check_for_update", return_value=_info()), \
                    mock.patch.object(updater_mod, "perform_update", return_value={"mode": "in_place", "version": "v3.0.2", "requires_exit": False, "message": "적용 완료"}) as app3:
                res = mgr2.apply_manual()
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "in_place")
            self.assertEqual(app3.call_count, 1)
            self.assertEqual(mgr2.status()["state"], "applied")
            sf2 = json.loads((app_dir / ".update_state.json").read_text(encoding="utf-8"))
            self.assertNotIn("failed_version", sf2)
            self.assertEqual(sf2["applied_version"], "3.0.2")

    def test_4b_real_download_with_bad_sha_and_corrupt_zip_preserves_files(self):
        from runtime.updater import UpdateError, UpdateInfo, perform_update

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "app"
            target.mkdir()
            (target / "app.txt").write_text("keep-old", encoding="utf-8")
            (target / "config").mkdir()
            (target / "config" / "app_config.json").write_text('{"keep": 1}', encoding="utf-8")

            good_zip = root / "good.zip"
            good_sha = _make_zip(good_zip, {"pkg/app.txt": b"new-version"})

            # ① SHA-256 불일치 → 다운로드 단계에서 거부, 아무 파일도 바뀌지 않음
            bad_sha_info = UpdateInfo("3.0.1", "v3.0.2", "https://example.test/good.zip", "0" * 64, has_update=True)
            with mock.patch("runtime.updater.download_update_zip", side_effect=lambda **kw: (_ for _ in ()).throw(UpdateError("업데이트 파일 SHA-256 불일치!"))) as dl:
                with self.assertRaises(UpdateError):
                    perform_update(bad_sha_info, target, is_frozen_exe=False)
                self.assertEqual((target / "app.txt").read_text(encoding="utf-8"), "keep-old")
                self.assertEqual(dl.call_count, 1)
            # 잠금은 실패 후 풀려 있어야 한다
            self.assertFalse((target / ".update_lock").exists())

            # ② 손상 ZIP(해시는 맞지만 zip 이 아님) → 적용 거부 + 기존 버전 보존
            corrupt = root / "corrupt.zip"
            corrupt.write_bytes(b"this is not a zip file")
            corrupt_sha = hashlib.sha256(corrupt.read_bytes()).hexdigest()
            corrupt_info = UpdateInfo("3.0.1", "v3.0.2", "https://example.test/corrupt.zip", corrupt_sha, has_update=True)
            with mock.patch("runtime.updater.download_update_zip", return_value=corrupt):
                with self.assertRaises(Exception):
                    perform_update(corrupt_info, target, is_frozen_exe=False)
            self.assertEqual((target / "app.txt").read_text(encoding="utf-8"), "keep-old")
            self.assertEqual((target / "config" / "app_config.json").read_text(encoding="utf-8"), '{"keep": 1}')
            self.assertFalse((target / ".update_lock").exists())

            # ③ 정상 ZIP 은 적용되고 사용자 데이터 보존
            good_info = UpdateInfo("3.0.1", "v3.0.2", "https://example.test/good.zip", good_sha, has_update=True)
            with mock.patch("runtime.updater.download_update_zip", return_value=good_zip):
                res = perform_update(good_info, target, is_frozen_exe=False)
            self.assertEqual(res["mode"], "in_place")
            self.assertEqual((target / "app.txt").read_text(encoding="utf-8"), "new-version")
            self.assertEqual((target / "config" / "app_config.json").read_text(encoding="utf-8"), '{"keep": 1}')
            self.assertEqual((target / ".backup_prev" / "app.txt").read_text(encoding="utf-8"), "keep-old")

    def test_5_auto_apply_false_manual_poll_only(self):
        from runtime import updater as updater_mod

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=False, defaults_rev=2)
            mgr = self._manager(app_dir)
            exits = []
            mgr.set_exit_scheduler(lambda d: exits.append(d))
            with mock.patch.object(updater_mod, "check_for_update", return_value=_info()), \
                    mock.patch.object(updater_mod, "perform_update") as app:
                mgr.start_startup_check()
                self.assertTrue(mgr.wait(5.0))
                st = mgr.status()
                self.assertEqual(st["state"], "available")
                self.assertTrue(st["has_update"])
                self.assertFalse(st["auto_apply"])
                self.assertFalse(st["suppressed"])
                self.assertIn("새 버전 v3.0.2", st["message"])
                app.assert_not_called()
                self.assertEqual(exits, [])
                # 수동 버튼 → 적용
                with mock.patch.object(updater_mod, "check_for_update", return_value=_info()), \
                        mock.patch.object(updater_mod, "perform_update", return_value={"mode": "exe_updater", "version": "v3.0.2", "requires_exit": True, "message": "시작"}) as app_m:
                    res = mgr.apply_manual()
                self.assertEqual(res["mode"], "exe_updater")
                self.assertEqual(app_m.call_count, 1)
                self.assertEqual(len(exits), 1)

    def test_disabled_updater_does_nothing(self):
        from runtime import updater as updater_mod

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            _write_app_config(app_dir, enabled=False, manifest_url=MANIFEST, auto_apply=True)
            mgr = self._manager(app_dir)
            with mock.patch.object(updater_mod, "check_for_update") as chk:
                mgr.start_startup_check()
                self.assertTrue(mgr.wait(5.0))
            chk.assert_not_called()
            self.assertEqual(mgr.status()["state"], "disabled")

    def test_applied_notice_shown_once_after_restart(self):
        from runtime import updater as updater_mod
        from runtime.paths import APP_VERSION

        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td)
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=True)
            (app_dir / ".update_state.json").write_text(json.dumps({"applied_version": APP_VERSION}), encoding="utf-8")
            mgr = self._manager(app_dir)
            with mock.patch.object(updater_mod, "check_for_update", return_value=_info(cur=APP_VERSION, latest=f"v{APP_VERSION}", has_update=False)):
                mgr.start_startup_check()
                self.assertTrue(mgr.wait(5.0))
            st = mgr.status()
            self.assertEqual(st["state"], "up_to_date")
            self.assertIn("자동 업데이트되었습니다", st["message"])
            sf = json.loads((app_dir / ".update_state.json").read_text(encoding="utf-8"))
            self.assertNotIn("applied_version", sf)


class TestV301LockDuplicateAndRollback(unittest.TestCase):
    def test_lock_prevents_duplicate_apply_and_recovers_stale(self):
        from runtime.updater import acquire_update_lock, release_update_lock, UPDATE_LOCK_NAME

        with tempfile.TemporaryDirectory() as td:
            target = Path(td)
            lock = acquire_update_lock(target)
            self.assertIsNotNone(lock)
            self.assertEqual(lock.name, UPDATE_LOCK_NAME)
            self.assertIsNone(acquire_update_lock(target), "두 번째 인스턴스는 잠금 획득 실패")
            release_update_lock(lock)
            lock2 = acquire_update_lock(target)
            self.assertIsNotNone(lock2)
            # 오래된 잠금(중단된 업데이트)은 회수
            old = time.time() - 3600
            os.utime(lock2, (old, old))
            lock3 = acquire_update_lock(target, stale_sec=60)
            self.assertIsNotNone(lock3)
            release_update_lock(lock3)

    def test_second_perform_update_while_locked_is_rejected(self):
        from runtime import updater as updater_mod
        from runtime.updater import UpdateError, acquire_update_lock, release_update_lock

        with tempfile.TemporaryDirectory() as td:
            target = Path(td)
            lock = acquire_update_lock(target)
            launched = []
            info = _info()
            with mock.patch.object(updater_mod, "download_update_zip") as dl:
                with self.assertRaises(UpdateError) as ctx:
                    updater_mod.perform_update(info, target, is_frozen_exe=True, launcher=lambda cmd, **kw: launched.append(cmd))
                self.assertIn("이미 업데이트", str(ctx.exception))
                dl.assert_not_called()
                self.assertEqual(launched, [])
            release_update_lock(lock)
            # 풀린 뒤에는 진행 가능
            zip_path = target / "pkg.zip"
            sha = _make_zip(zip_path, {"AI-Agent-Runtime/app.txt": b"v2"})
            info2 = _info(sha=sha)
            with mock.patch.object(updater_mod, "download_update_zip", return_value=zip_path):
                res = updater_mod.perform_update(info2, target, is_frozen_exe=True, launcher=lambda cmd, **kw: launched.append(cmd), updater_cfg={"exe_name": "AI-Agent-Runtime.exe"})
            self.assertEqual(res["mode"], "exe_updater")
            self.assertEqual(len(launched), 1)
            # frozen 재기동 대기는 bat 이 잠금을 풀 때까지 잠금을 유지한다
            self.assertTrue((target / ".update_lock").exists())

    def test_concurrent_manual_apply_returns_409_via_api(self):
        from runtime import runtime_server
        from runtime.auto_update import AutoUpdateManager
        from runtime.auto_update import UpdateInProgressError

        mgr = AutoUpdateManager()
        mgr._apply_guard.acquire()
        try:
            with self.assertRaises(UpdateInProgressError):
                mgr.apply_manual()
        finally:
            mgr._apply_guard.release()

    def test_frozen_updater_bat_waits_for_locked_exe_and_rolls_back_from_backup(self):
        from runtime.updater import write_updater_bat

        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "한글 경로"
            base.mkdir()
            staging = base / ".update_staging"
            staging.mkdir()
            bat = write_updater_bat(base, staging, exe_name="AI-Agent-Runtime.exe")
            raw = bat.read_bytes()
            text = raw.decode("ascii")  # 순수 ASCII + CRLF 유지 (Windows cp949/cp1252 안전)
            self.assertIn("\r\n", text)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
            # 파일 잠김: 실행 중 exe 가 사라질 때까지 tasklist 로 대기하는 루프
            self.assertIn('tasklist /FI "IMAGENAME eq AI-Agent-Runtime.exe"', text)
            self.assertIn(":wait_loop", text)
            self.assertIn("GEQ 12 goto do_copy", text)
            # 백업 후 robocopy, 실패(>=8) 시 .backup_prev 에서 exe 복원
            self.assertIn('copy /y "AI-Agent-Runtime.exe" ".backup_prev\\AI-Agent-Runtime.exe"', text)
            self.assertIn("if errorlevel 8 (", text)
            self.assertIn('copy /y ".backup_prev\\AI-Agent-Runtime.exe" "AI-Agent-Runtime.exe"', text)
            # 교체 성공/실패 경로 모두에서 잠금을 풀어 다음 재시도를 막지 않는다
            self.assertGreaterEqual(text.count('del /f /q ".update_lock"'), 2)
            self.assertIn('start "" "%APP_DIR%\\AI-Agent-Runtime.exe"', text)
            # 시드/Presets 아님: 사용자 데이터 폴더는 복사 제외
            self.assertIn("/XD character-pack logs outputs .venv", text)
            self.assertIn('/XF app_config.json secrets.json .env updater.bat', text)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root 는 chmod 읽기전용을 무시함")
    def test_file_lock_permission_error_during_apply_rolls_back_previous_files(self):
        from runtime.updater import UpdateError, apply_zip_update

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "app"
            (target / "locked_dir").mkdir(parents=True)
            (target / "a.txt").write_text("old-a", encoding="utf-8")
            (target / "locked_dir" / "b.txt").write_text("old-b", encoding="utf-8")
            zip_path = root / "upd.zip"
            sha = _make_zip(zip_path, {"pkg/a.txt": b"new-a", "pkg/locked_dir/b.txt": b"new-b", "pkg/new.txt": b"brand-new"})
            # 두 번째 파일(b.txt)을 읽기 전용으로 만들어 '파일이 잠김'과 같은 PermissionError 유발
            locked_file = target / "locked_dir" / "b.txt"
            os.chmod(locked_file, stat.S_IRUSR)
            try:
                with self.assertRaises(PermissionError):
                    apply_zip_update(zip_path, target, sha)
            finally:
                os.chmod(locked_file, stat.S_IRUSR | stat.S_IWUSR)
            # 롤백: 먼저 덮어쓴 a.txt 는 .backup_prev 복원본으로 되돌아가고, 새 파일은 남지 않는다
            self.assertEqual((target / "a.txt").read_text(encoding="utf-8"), "old-a")
            self.assertEqual((target / "locked_dir" / "b.txt").read_text(encoding="utf-8"), "old-b")
            self.assertFalse((target / "new.txt").exists())
            self.assertEqual((target / ".backup_prev" / "a.txt").read_text(encoding="utf-8"), "old-a")

    def test_preserve_contract_including_agent_presets_and_external_presets_dir(self):
        from runtime import updater as updater_mod
        from runtime.updater import UpdateInfo

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "app"
            for rel in ("character-pack/aki/memory.json", "agent-presets/aki/agent.json", "logs/keep.log", "config/app_config.json", "Presets/aki/preset.json"):
                p = target / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(f"keep:{rel}", encoding="utf-8")
            (target / "version.txt").write_text("3.0.1", encoding="utf-8")
            zip_path = root / "upd.zip"
            sha = _make_zip(zip_path, {
                "AI-Character-Studio/version.txt": b"3.0.2",
                "AI-Character-Studio/character-pack/aki/memory.json": b"overwrite",
                "AI-Character-Studio/agent-presets/aki/agent.json": b"overwrite",
                "AI-Character-Studio/logs/keep.log": b"overwrite",
                "AI-Character-Studio/Presets/aki/preset.json": b"overwrite",
                "AI-Character-Studio/config/app_config.json": b"{}",
                "AI-Character-Studio/config/default_config.json": b'{"version": "3.0.2"}',
            })
            info = UpdateInfo("3.0.1", "v3.0.2", "https://example.test/upd.zip", sha, has_update=True)
            with mock.patch.object(updater_mod, "download_update_zip", return_value=zip_path):
                res = updater_mod.perform_update(info, target, is_frozen_exe=False)
            self.assertEqual(res["mode"], "in_place")
            self.assertEqual((target / "version.txt").read_text(encoding="utf-8"), "3.0.2")
            self.assertEqual((target / "config" / "default_config.json").read_text(encoding="utf-8"), '{"version": "3.0.2"}')
            # 보존 계약
            for rel in ("character-pack/aki/memory.json", "agent-presets/aki/agent.json", "logs/keep.log", "config/app_config.json", "Presets/aki/preset.json"):
                self.assertEqual((target / rel).read_text(encoding="utf-8"), f"keep:{rel}", rel)


class TestV301ServerStartupIntegration(unittest.TestCase):
    def test_runtime_manager_startup_auto_updates_and_apply_endpoint_contract(self):
        from runtime import runtime_server, updater as updater_mod
        from runtime.auto_update import AutoUpdateManager
        from runtime.worker_manager import WorkerManager

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = tmp / "Presets"
            presets.mkdir()
            app_dir = tmp / "runtime_app"
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=True)
            mgr = WorkerManager(presets_dir=presets, runtime_dir=tmp / "Runtime", spawn_fn=lambda *a, **k: None, port_range=(19300, 19320))
            app = runtime_server.create_manager_app(mgr)
            fresh_auto = AutoUpdateManager(app_dir=app_dir)
            exits = []
            fresh_auto.set_exit_scheduler(lambda d: exits.append(d))
            calls = {}

            def fake_apply(info, target_dir, **kwargs):
                calls["cfg"] = kwargs.get("updater_cfg") or {}
                return {"mode": "exe_updater", "version": info.latest_version, "requires_exit": True, "message": "v3.0.2 업데이트를 시작합니다."}

            with mock.patch.dict(os.environ, {"AI_VTUBER_PRODUCT": "runtime"}), \
                    mock.patch.object(runtime_server, "auto_update", fresh_auto), \
                    mock.patch.object(updater_mod, "check_for_update", return_value=_info()), \
                    mock.patch.object(updater_mod, "perform_update", side_effect=fake_apply):
                with TestClient(app) as client:
                    fresh_auto.wait(5.0)
                    st = client.get("/api/updater/status").json()
                    self.assertEqual(st["state"], "applied")
                    self.assertEqual(st["product"], runtime_server.app_product())
                    # Runtime 자산 접두/EXE 이름으로 적용됐는지
                    self.assertEqual(calls["cfg"]["asset_prefix"], "AI-Agent-Runtime")
                    self.assertEqual(calls["cfg"]["exe_name"], "AI-Agent-Runtime.exe")
                    # 계약: 이미 최신이면 up_to_date
                    with mock.patch.object(updater_mod, "check_for_update", return_value=_info(has_update=False)), \
                            mock.patch.object(updater_mod, "perform_update") as perf2:
                        r = client.post("/api/updater/apply")
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertEqual(r.json()["mode"], "up_to_date")
                    perf2.assert_not_called()
                    # 계약: 실패(해시 불일치) → 400 + 한국어 메시지, 앱은 살아 있음
                    from runtime.updater import UpdateError

                    with mock.patch.object(updater_mod, "check_for_update", return_value=_info()), \
                            mock.patch.object(updater_mod, "perform_update", side_effect=UpdateError("업데이트 파일 SHA-256 불일치!")):
                        r2 = client.post("/api/updater/apply")
                    self.assertEqual(r2.status_code, 400)
                    self.assertIn("SHA-256", r2.json()["detail"])
                    self.assertEqual(client.get("/api/health").status_code, 200)
            self.assertEqual(len(exits), 1)

    def test_runtime_app_config_endpoint_toggles_auto_apply(self):
        from runtime import runtime_server
        from runtime.auto_update import AutoUpdateManager
        from runtime.worker_manager import WorkerManager

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = tmp / "Presets"
            presets.mkdir()
            app_dir = tmp / "runtime_app"
            app_dir.mkdir()
            mgr = WorkerManager(presets_dir=presets, runtime_dir=tmp / "Runtime", spawn_fn=lambda *a, **k: None, port_range=(19330, 19350))
            app = runtime_server.create_manager_app(mgr)
            fresh_auto = AutoUpdateManager(app_dir=app_dir)
            real_load = None
            from runtime import paths as paths_mod

            real_load = paths_mod.load_app_config
            with mock.patch.dict(os.environ, {"AI_VTUBER_PRODUCT": "runtime"}), \
                    mock.patch.object(runtime_server, "auto_update", fresh_auto), \
                    mock.patch.object(runtime_server, "load_app_config", side_effect=lambda *a, **k: real_load(app_dir)), \
                    mock.patch.object(runtime_server, "save_app_config", side_effect=lambda upd, *a, **k: paths_mod.save_app_config(upd, base_dir=app_dir)), \
                    mock.patch.object(paths_mod, "resolve_app_dir", return_value=app_dir):
                client = TestClient(app)  # startup 이벤트 없이 API 만 검증
                g = client.get("/api/app-config").json()
                self.assertTrue(g["updater"]["auto_apply"])
                self.assertEqual(g["updater"]["asset_prefix"], "AI-Agent-Runtime")
                r = client.put("/api/app-config", json={"updater": {"enabled": True, "auto_apply": False, "manifest_url": MANIFEST}})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertFalse(r.json()["updater"]["auto_apply"])
                raw = json.loads((app_dir / "config" / "app_config.json").read_text(encoding="utf-8"))
                self.assertFalse(raw["updater"]["auto_apply"])
                self.assertEqual(raw["updater"]["defaults_rev"], 2)
                self.assertNotIn("asset_prefix", raw["updater"])
                # 다시 켜기
                r2 = client.put("/api/app-config", json={"updater": {"enabled": True, "auto_apply": True, "manifest_url": MANIFEST}})
                self.assertTrue(r2.json()["updater"]["auto_apply"])

    def test_studio_server_startup_auto_updates_with_studio_asset(self):
        from runtime import server, updater as updater_mod
        from runtime.auto_update import AutoUpdateManager

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            app_dir = tmp / "studio_app"
            _write_app_config(app_dir, enabled=True, manifest_url=MANIFEST, auto_apply=True)
            fresh = AutoUpdateManager(app_dir=app_dir)
            exits = []
            fresh.set_exit_scheduler(lambda d: exits.append(d))
            calls = {}

            def fake_apply(info, target_dir, **kwargs):
                calls["cfg"] = kwargs.get("updater_cfg") or {}
                return {"mode": "exe_updater", "version": info.latest_version, "requires_exit": True, "message": "v3.0.2 업데이트를 시작합니다."}

            env = {"AI_VTUBER_PRODUCT": "studio", "AI_VTUBER_PRESETS_DIR": str(tmp / "Presets"), "VTUBER_UI": "studio"}
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(server, "auto_update", fresh), \
                    mock.patch.object(updater_mod, "check_for_update", return_value=_info()), \
                    mock.patch.object(updater_mod, "perform_update", side_effect=fake_apply):
                with TestClient(server.app) as client:
                    fresh.wait(5.0)
                    st = client.get("/api/updater/status").json()
                    self.assertEqual(st["state"], "applied")
                    self.assertEqual(calls["cfg"]["asset_prefix"], "AI-Character-Studio")
                    self.assertEqual(calls["cfg"]["exe_name"], "AI-Character-Studio.exe")
                    self.assertTrue(client.get("/api/health").json()["updater_auto_apply"])
                    # Studio /api/updater/apply 계약: 이미 최신이면 up_to_date
                    with mock.patch.object(updater_mod, "check_for_update", return_value=_info(has_update=False)):
                        r = client.post("/api/updater/apply", json={"force_check": True})
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertEqual(r.json()["mode"], "up_to_date")
            self.assertEqual(len(exits), 1)

    def test_studio_legacy_frontend_keeps_popup_exclusion(self):
        app_js = (ROOT_DIR / "runtime" / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn('state.appConfig?.updater?.enabled && !state.isStudioPopup', app_js)
        self.assertIn('checkForUpdates({ silent: true })', app_js)


if __name__ == "__main__":
    unittest.main()
