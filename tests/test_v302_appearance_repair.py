"""v3.0.2 — 구버전 aki 프리셋의 appearance 자산(파츠 41장·rigging.json) 자동 복구 테스트.

- (a) appearance 가 없는 구버전 aki 폴더를 repair → 41 PNG·rigging.json 복구, inspect_preset_parts 정상
- (b) 사용자 수정 파츠·rigging·appearance 설정은 절대 덮어쓰지 않음 · 멱등(2회 동일)
- (c) allow_write=False(Runtime 읽기 전용)면 아무것도 쓰지 않음
- (d) 시드 없음·쓰기 불가일 때 조용히 건너뛰고 프리셋은 정상 열림
- (e) Studio 세션/열기에서 복구 직후 파츠 경고·목록이 최신으로 갱신됨(빈 작업 사본 포함)
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
from shared import preset_store  # noqa: E402


def _seed_aki(tmp: Path) -> Path:
    presets = tmp / "Presets"
    res = preset_store.seed_default_preset(presets)
    assert res.get("seeded"), res
    return presets


def _remove_appearance(presets: Path) -> Path:
    aki = presets / "aki"
    shutil.rmtree(aki / "appearance")
    return aki


class TestV302AppearanceRepair(unittest.TestCase):
    # (a) 구버전 aki(voice/brain/memory 만 있고 appearance 없음) → 41 PNG·rigging 복구
    def test_legacy_aki_without_appearance_restores_41_pngs_and_rigging(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = _remove_appearance(presets)
            self.assertTrue((aki / "voice" / "voice.json").is_file())
            self.assertTrue((aki / "brain" / "brain.json").is_file())
            self.assertTrue((aki / "memory" / "memory.json").is_file())

            before = preset_store.inspect_preset_parts("aki", presets)
            self.assertEqual(before["total_pngs"], 0)
            self.assertFalse(before["has_cut_pack"])
            self.assertIn("파츠 PNG 가 없습니다", before["warning"])

            rep = preset_store.repair_preset_folder("aki", presets)
            self.assertTrue(rep["ok"])
            self.assertIn("appearance:42", rep["repaired"])
            self.assertTrue(rep["changed"])

            pngs = list((aki / "appearance" / "parts").rglob("*.png"))
            self.assertEqual(len(pngs), 42)
            self.assertTrue((aki / "appearance" / "rigging.json").is_file())

            after = preset_store.inspect_preset_parts("aki", presets)
            self.assertEqual(after["total_pngs"], 42)
            self.assertTrue(after["has_cut_pack"])
            self.assertEqual(after["warning"], "")

            # manifest["files"] 해시 목록이 복구 파일을 포함하도록 갱신됨
            mf = json.loads((aki / "preset.json").read_text(encoding="utf-8"))
            paths = {item["path"] for item in mf.get("files", [])}
            self.assertIn("appearance/rigging.json", paths)
            self.assertIn("appearance/parts/aki-live2d-parts-cut-common/common-hair/01_02.png", paths)
            preset_store.load_preset("aki", presets, verify_files=True)

            # 원본 매니페스트 백업
            self.assertTrue((presets / ".backup" / "repair-aki" / "preset.json").is_file())

    # (b) 사용자 수정 파츠·rigging·appearance.json 보존 + 멱등
    def test_repair_preserves_user_parts_rigging_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = presets / "aki"
            # 사용자가 수정한 파츠 1장·rigging.json·appearance.json 만 남기고 나머지 appearance 삭제
            custom_part_rel = Path("parts/aki-live2d-parts-cut-common/common-hair/01_02.png")
            custom_part_bytes = b"CUSTOM-USER-PART-BYTES"
            custom_rig = json.loads((aki / "appearance" / "rigging.json").read_text(encoding="utf-8"))
            custom_rig["eyeSize"] = 1.37
            custom_rig["cut_parts_mapping"]["hair_front"] = "common-hair/01_02.png"
            custom_rig_bytes = json.dumps(custom_rig, ensure_ascii=False).encode("utf-8")
            custom_spec_bytes = json.dumps({"renderer": "parts2d", "user_custom": True}).encode("utf-8")
            shutil.rmtree(aki / "appearance")
            (aki / "appearance" / custom_part_rel).parent.mkdir(parents=True, exist_ok=True)
            (aki / "appearance" / custom_part_rel).write_bytes(custom_part_bytes)
            (aki / "appearance" / "rigging.json").write_bytes(custom_rig_bytes)
            (aki / "appearance" / "appearance.json").write_bytes(custom_spec_bytes)

            rep = preset_store.repair_preset_folder("aki", presets)
            self.assertTrue(rep["ok"])
            # 사용자 파츠 1장은 이미 있으므로 나머지 40장만 복구
            self.assertIn("appearance:41", rep["repaired"])
            self.assertEqual((aki / "appearance" / custom_part_rel).read_bytes(), custom_part_bytes)
            self.assertEqual((aki / "appearance" / "rigging.json").read_bytes(), custom_rig_bytes)
            self.assertEqual((aki / "appearance" / "appearance.json").read_bytes(), custom_spec_bytes)
            self.assertEqual(len(list((aki / "appearance" / "parts").rglob("*.png"))), 42)
            after = preset_store.inspect_preset_parts("aki", presets)
            self.assertEqual(after["total_pngs"], 42)
            self.assertTrue(after["has_cut_pack"])

            # 2회 실행은 아무것도 바꾸지 않는다(멱등) + 사용자 파일 바이트 동일
            rep2 = preset_store.repair_preset_folder("aki", presets)
            self.assertEqual(rep2["repaired"], [])
            self.assertFalse(rep2["changed"])
            self.assertEqual(rep2["files"], [])
            self.assertEqual((aki / "appearance" / custom_part_rel).read_bytes(), custom_part_bytes)
            self.assertEqual((aki / "appearance" / "rigging.json").read_bytes(), custom_rig_bytes)
            self.assertEqual((aki / "appearance" / "appearance.json").read_bytes(), custom_spec_bytes)

    # (c) Runtime 읽기 전용 계약: allow_write=False 면 아무것도 쓰지 않음
    def test_allow_write_false_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = _remove_appearance(presets)
            (aki / "voice" / "voice.json").unlink()
            snapshot = {p.relative_to(presets).as_posix(): p.read_bytes() for p in presets.rglob("*") if p.is_file()}

            rep = preset_store.repair_preset_folder("aki", presets, allow_write=False)
            self.assertTrue(rep["ok"])
            self.assertNotIn("appearance:42", rep["repaired"])
            self.assertEqual(rep["files"], [])

            after = {p.relative_to(presets).as_posix(): p.read_bytes() for p in presets.rglob("*") if p.is_file()}
            self.assertEqual(snapshot, after, "allow_write=False 는 Presets 에 아무것도 쓰지 않는다")
            self.assertFalse((aki / "appearance").exists())
            self.assertFalse((aki / "voice" / "voice.json").exists())
            self.assertFalse((presets / ".backup" / "repair-aki").exists())

            # Runtime 은 읽기 전용 폴백으로 그대로 열린다
            loaded = preset_store.load_preset("aki", presets)
            self.assertEqual(loaded["id"], "aki")
            self.assertEqual(loaded["voice"].get("provider"), "edge_tts")
            pack = preset_store.build_runtime_pack("aki", presets)
            self.assertEqual(pack["parts_status"]["total_pngs"], 0)
            self.assertTrue(pack["parts_status"]["warning"])

    # (d) 시드 없음·쓰기 불가에도 예외 없이 진행하고 프리셋은 정상 열림
    def test_missing_seed_or_unwritable_appearance_skips_quietly(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_aki(Path(td))
            aki = _remove_appearance(presets)
            with mock.patch.object(preset_store, "resolve_seed_pack_dir", return_value=None):
                rep = preset_store.repair_preset_folder("aki", presets)
            self.assertTrue(rep["ok"])
            self.assertNotIn("appearance:42", rep["repaired"])
            self.assertFalse((aki / "appearance").exists())
            loaded = preset_store.load_preset("aki", presets)
            self.assertEqual(loaded["id"], "aki")

            # 쓰기 불가(등록 지점 자리에 일반 파일) — 예외 없이 조용히 건너뛰고 프리셋은 열림
            (aki / "appearance").write_bytes(b"not-a-directory")
            with mock.patch.object(preset_store, "resolve_seed_pack_dir", return_value=ROOT_DIR / "character-pack" / "aki"):
                rep2 = preset_store.repair_preset_folder("aki", presets)
            self.assertTrue(rep2["ok"])
            self.assertEqual(rep2["files"], [])
            self.assertEqual((aki / "appearance").read_bytes(), b"not-a-directory")
            loaded2 = preset_store.load_preset("aki", presets)
            self.assertEqual(loaded2["id"], "aki")

    # (e) Studio 세션/열기: 복구 직후 빈 작업 사본까지 최신 파츠로 갱신
    def test_studio_session_and_open_refresh_stale_work_copy_after_repair(self):
        from runtime import server

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = _seed_aki(tmp)
            aki = _remove_appearance(presets)
            env = {
                "AI_VTUBER_PRESETS_DIR": str(presets),
                "AI_VTUBER_DATA_DIR": str(tmp / "data"),
                "AI_VTUBER_PACKS_ROOT": "",
                "VTUBER_UI": "studio",
                "AI_VTUBER_PRODUCT": "studio",
            }
            with mock.patch.dict(os.environ, env):
                # v3.0.1 에서 빈 appearance 상태로 한 번 열어 둔 작업 사본이 남아 있는 상황
                preset_store.open_work_copy("aki", presets)
                self.assertEqual(preset_store.inspect_preset_parts("aki", presets / ".studio-work")["total_pngs"], 0)
                self.assertFalse(preset_store.is_work_dirty("aki", presets))

                from studio import studio_api as _studio_api
                with mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""}):
                    client = TestClient(server.app)
                    sess = client.get("/api/studio/session").json()
                    card = {c["id"]: c for c in sess["presets"]}["aki"]
                    self.assertEqual(card["status"], "ok")
                    self.assertEqual(card["missing_files"], [])
                    self.assertEqual(card["parts_status"]["total_pngs"], 42)
                    self.assertTrue(card["parts_status"]["has_cut_pack"])
                    self.assertEqual(card["parts_status"]["warning"], "")
                    self.assertTrue((aki / "appearance" / "rigging.json").is_file())
                    self.assertEqual(len(list((aki / "appearance" / "parts").rglob("*.png"))), 42)

                    # 세션에서 저장본은 복구됐지만 작업 사본은 아직 빈 상태 → 열기에서 최신화
                    r = client.post("/api/studio/presets/open", json={"preset_id": "aki"})
                    self.assertEqual(r.status_code, 200, r.text)
                    body = r.json()
                    self.assertTrue(body["ok"])
                    ps = body["parts_status"]
                    self.assertEqual(ps["total_pngs"], 42)
                    self.assertTrue(ps["has_cut_pack"])
                    self.assertEqual(ps["warning"], "")
                    self.assertIn("common-face-eyes/01_01.png", ps["files"])
                    self.assertEqual(preset_store.inspect_preset_parts("aki", presets / ".studio-work")["total_pngs"], 42)

    # (e-2) 미저장 변경이 있는 작업 사본은 편집을 보존한 채 빠진 appearance 만 보충
    def test_studio_open_keeps_dirty_work_copy_edits_and_adds_missing_parts(self):
        from runtime import server

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = _seed_aki(tmp)
            _remove_appearance(presets)
            env = {
                "AI_VTUBER_PRESETS_DIR": str(presets),
                "AI_VTUBER_DATA_DIR": str(tmp / "data"),
                "AI_VTUBER_PACKS_ROOT": "",
                "VTUBER_UI": "studio",
                "AI_VTUBER_PRODUCT": "studio",
            }
            with mock.patch.dict(os.environ, env):
                work = preset_store.open_work_copy("aki", presets)
                mf_path = work / "preset.json"
                mf = json.loads(mf_path.read_text(encoding="utf-8"))
                mf["name"] = "사용자 미저장 이름"
                mf_path.write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
                self.assertTrue(preset_store.is_work_dirty("aki", presets))

                from studio import studio_api as _studio_api
                with mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""}):
                    client = TestClient(server.app)
                    client.get("/api/studio/session")
                    r = client.post("/api/studio/presets/open", json={"preset_id": "aki"})
                    self.assertEqual(r.status_code, 200, r.text)
                    body = r.json()
                    self.assertEqual(body["parts_status"]["total_pngs"], 42)
                    self.assertTrue(body["parts_status"]["has_cut_pack"])
                    self.assertEqual(body["parts_status"]["warning"], "")
                    self.assertEqual(body["preset"]["name"], "사용자 미저장 이름")
                    self.assertTrue(body["dirty"])

    # (e-3) settings.json 의 presets_dir 를 커스텀 폴더(예: Programs\AI-VTuber-Tool\agent-presets)로 바꾼 사용자
    def test_repair_uses_custom_presets_dir_from_settings_json(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            data_root = tmp / "data"
            custom_presets = tmp / "Programs" / "AI-VTuber-Tool" / "agent-presets"
            preset_store.save_settings({"presets_dir": str(custom_presets)}, data_root=data_root)
            res = preset_store.seed_default_preset(custom_presets)
            self.assertTrue(res.get("seeded"))
            aki = _remove_appearance(custom_presets)
            self.assertFalse((data_root / "Presets").exists())
            env = {"AI_VTUBER_DATA_DIR": str(data_root), "AI_VTUBER_PRESETS_DIR": "", "AI_VTUBER_SEED_DIR": ""}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(preset_store.resolve_presets_dir().resolve(), custom_presets.resolve())
                # presets_dir 인자 없이도 settings.json 의 커스텀 폴더를 기준으로 복구해야 한다
                rep = preset_store.repair_preset_folder("aki")
                self.assertTrue(rep["ok"])
                self.assertIn("appearance:42", rep["repaired"])
                self.assertEqual(len(list((aki / "appearance" / "parts").rglob("*.png"))), 42)
                self.assertTrue((aki / "appearance" / "rigging.json").is_file())
                parts = preset_store.inspect_preset_parts("aki")
                self.assertEqual(parts["total_pngs"], 42)
                self.assertTrue(parts["has_cut_pack"])
                self.assertEqual(parts["warning"], "")
                self.assertFalse((data_root / "Presets" / "aki").exists(), "기본 경로에 새 프리셋을 만들지 않는다")

                rep2 = preset_store.repair_preset_folder("aki")
                self.assertEqual(rep2["repaired"], [])
                self.assertFalse(rep2["changed"])

    # (e-4) 커스텀 presets_dir(settings.json) 에서도 Studio 세션/열기가 실제로 repair 를 호출하고 복구한다
    def test_studio_session_and_open_repair_custom_presets_dir_from_settings(self):
        from runtime import server

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            data_root = tmp / "data"
            custom_presets = tmp / "Programs" / "AI-VTuber-Tool" / "agent-presets"
            preset_store.save_settings({"presets_dir": str(custom_presets)}, data_root=data_root)
            self.assertTrue(preset_store.seed_default_preset(custom_presets).get("seeded"))
            _remove_appearance(custom_presets)
            env = {
                "AI_VTUBER_DATA_DIR": str(data_root),
                "AI_VTUBER_PRESETS_DIR": "",
                "AI_VTUBER_PACKS_ROOT": "",
                "AI_VTUBER_SEED_DIR": "",
                "VTUBER_UI": "studio",
                "AI_VTUBER_PRODUCT": "studio",
            }
            with mock.patch.dict(os.environ, env):
                # v3.0.1 에서 커스텀 폴더의 빈 appearance 로 열어 둔 작업 사본이 남아 있는 상황
                preset_store.open_work_copy("aki", custom_presets)
                self.assertEqual(
                    preset_store.inspect_preset_parts("aki", custom_presets / ".studio-work")["total_pngs"], 0
                )
                from studio import studio_api as _studio_api
                with mock.patch.dict(_studio_api._ACTIVE_PRESET, {"id": ""}):
                    client = TestClient(server.app)
                    sess = client.get("/api/studio/session").json()
                    self.assertEqual(Path(sess["presets_dir"]).resolve(), custom_presets.resolve())
                    self.assertEqual(sess["presets_dir_source"], "settings")
                    card = {c["id"]: c for c in sess["presets"]}["aki"]
                    self.assertEqual(card["status"], "ok")
                    self.assertEqual(card["missing_files"], [])
                    self.assertEqual(card["parts_status"]["total_pngs"], 42)
                    self.assertTrue(card["parts_status"]["has_cut_pack"])
                    self.assertEqual(card["parts_status"]["warning"], "")
                    self.assertTrue((custom_presets / "aki" / "appearance" / "rigging.json").is_file())
                    self.assertEqual(
                        len(list((custom_presets / "aki" / "appearance" / "parts").rglob("*.png"))), 42
                    )
                    self.assertFalse((data_root / "Presets" / "aki").exists())

                    r = client.post("/api/studio/presets/open", json={"preset_id": "aki"})
                    self.assertEqual(r.status_code, 200, r.text)
                    body = r.json()
                    self.assertTrue(body["ok"])
                    ps = body["parts_status"]
                    self.assertEqual(ps["total_pngs"], 42)
                    self.assertTrue(ps["has_cut_pack"])
                    self.assertEqual(ps["warning"], "")
                    self.assertEqual(
                        preset_store.inspect_preset_parts("aki", custom_presets / ".studio-work")["total_pngs"],
                        42,
                    )

    def test_installers_ship_missing_aki_appearance_without_overwrite(self):
        for name in ("setup_suite.iss", "setup_runtime.iss"):
            text = (ROOT_DIR / "installer" / name).read_text(encoding="utf-8-sig")
            self.assertIn('#define AppVersion "3.0.3"', text)
            line = next(
                (ln for ln in text.splitlines() if 'Source: "{#RuntimeStageDir}\\seed\\aki\\appearance\\*"' in ln and "Source:" in ln),
                "",
            )
            self.assertTrue(line, f"{name}: appearance 보충 항목 없음")
            self.assertIn('DestDir: "{#PresetsRoot}\\aki\\appearance"', line, f"{name}: appearance DestDir")
            for flag in ("onlyifdoesntexist", "uninsneveruninstall", "ignoreversion", "recursesubdirs", "createallsubdirs"):
                self.assertIn(flag, line, f"{name}: appearance 플래그 {flag} 누락")
            self.assertNotIn("Check: IsAkiPresetMissing", line, f"{name}: appearance 보충은 기존 aki 에도 항상 적용")
            self.assertIn('Source: "{#RuntimeStageDir}\\seed\\aki\\*"', text)
            self.assertIn("Check: IsAkiPresetMissing", text)
            # 커스텀 presets_dir(settings.json)에도 빠진 시드 파일만 보충하는 [Code] 경로
            for token in ("settings.json", "ReadCustomPresetsDir", "CopyMissingTree", "BackfillCustomPresetsDir();"):
                self.assertIn(token, text, f"{name}: 커스텀 presets_dir 보충 코드 {token} 누락")
            self.assertIn("if not FileExists(DstPath) then", text)
            self.assertIn("FileCopy(SrcPath, DstPath, False)", text)


if __name__ == "__main__":
    unittest.main()
