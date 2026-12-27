"""AI 버튜버 제작 툴 v2.2.0 올인원 스튜디오 · 프리셋 · PSD 준비 · 자동 실행 종합 테스트."""
from __future__ import annotations

import base64
import importlib.util
import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pipeline.live2d_bridge import save_pipeline_config  # noqa: E402
from pipeline.psd_prep import (  # noqa: E402
    REQUIRED_LAYER_SPECS,
    export_rig_pack,
    get_layer_checklist,
    load_studio_layers,
    run_external_auto_segment,
    save_studio_frame,
    save_studio_layers,
)
from runtime.autostart import (  # noqa: E402
    RUN_REGISTRY_SUBKEY,
    RUN_VALUE_NAME,
    build_autostart_command,
    configure_autostart,
    get_autostart_status,
)
from runtime.paths import CREATE_NO_WINDOW  # noqa: E402
from runtime.presets import (  # noqa: E402
    create_preset,
    delete_preset,
    get_active_preset,
    list_presets,
    start_preset,
    stop_preset,
)
from runtime.server import app  # noqa: E402


def _make_minimal_png(width: int = 8, height: int = 8) -> bytes:
    """표준 PNG 시그니처 + IHDR + IDAT + IEND를 갖춘 최소 유효 PNG 바이트 생성."""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw_scanlines = b"".join(b"\x00" + b"\x00\x00\x00\x00" * width for _ in range(height))
    idat = zlib.compress(raw_scanlines)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _setup_pack(root: Path, pack_id: str = "demo") -> dict[str, Path]:
    pack_dir = root / "character-pack" / pack_id
    parts_dir = pack_dir / "appearance" / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "character.json").write_text(json.dumps({"id": pack_id, "display_name": "데모"}), encoding="utf-8")
    (pack_dir / "appearance" / "rigging.json").write_text("{}", encoding="utf-8")
    orig_part = parts_dir / "existing_face_part.png"
    orig_bytes = _make_minimal_png(4, 4)
    orig_part.write_bytes(orig_bytes)
    return {
        "root": root,
        "pack_dir": pack_dir,
        "parts_dir": parts_dir,
        "orig_part": orig_part,
        "orig_bytes": orig_bytes,
    }


class _FakeWinReg:
    """Windows HKCU Run 레지스트리 동작을 결정론적으로 모의하는 인메모리 백엔드."""

    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    class _KeyCtx:
        def __init__(self, subkey: str) -> None:
            self.subkey = subkey

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def OpenKey(self, root, subkey, reserved, access):
        return self._KeyCtx(subkey)

    def CreateKey(self, root, subkey):
        return self._KeyCtx(subkey)

    def QueryValueEx(self, key, name):
        k = (key.subkey, name)
        if k not in self.store:
            raise FileNotFoundError(name)
        return self.store[k], self.REG_SZ

    def SetValueEx(self, key, name, reserved, rtype, value):
        self.store[(key.subkey, name)] = value

    def DeleteValue(self, key, name):
        k = (key.subkey, name)
        if k not in self.store:
            raise FileNotFoundError(name)
        del self.store[k]


class TestV220StudioAndPresets(unittest.TestCase):
    def tearDown(self) -> None:
        stop_preset()

    def test_presets_crud_headless_and_vtuber_mode_and_security_guards(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            client = TestClient(app)

            with mock.patch("runtime.server.resolve_app_dir", return_value=ws["root"]):
                # 1) 원시 API 키 / 토큰 / raw_shell 권한 차단
                self.assertEqual(
                    client.post(
                        "/api/presets",
                        json={"id": "bad-secret", "name": "Bad", "mode": "headless", "brain_profile": {"api_key": "sk-1234567890abcdef"}},
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    client.post(
                        "/api/presets",
                        json={"id": "bad-shell", "name": "Bad", "mode": "headless", "tools_whitelist": {"raw_shell": True}},
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    client.post(
                        "/api/presets",
                        json={"id": "../evil", "name": "Traversal", "mode": "headless"},
                    ).status_code,
                    400,
                )
                # 외형팩 없이 vtuber 모드 차단
                self.assertEqual(
                    client.post(
                        "/api/presets",
                        json={"id": "no-pack-vtuber", "name": "NoPack", "mode": "vtuber", "appearance_pack_id": ""},
                    ).status_code,
                    400,
                )

                # 2) 헤드리스(모습 없음) 프리셋 생성 + 시작 + 경량 채팅 + 메모리 내보내기
                res_hl = client.post(
                    "/api/presets",
                    json={
                        "id": "assistant-hl",
                        "name": "헤드리스 비서",
                        "mode": "headless",
                        "appearance_pack_id": "",
                        "persona": {"display_name": "비서", "persona_prompt": "간결하게 답한다."},
                        "knowledge_docs": [{"title": "규칙.md", "content": "항상 한국어로 답한다."}],
                        "brain_profile": {"provider": "offline", "api_key_env": "VTUBER_API_KEY"},
                        "voice_profile": {"provider": "silent"},
                    },
                )
                self.assertEqual(res_hl.status_code, 200)
                self.assertEqual(res_hl.json()["preset"]["mode"], "headless")
                self.assertFalse(res_hl.json()["preset"]["tools_whitelist"]["raw_shell"])

                st_hl = client.post("/api/presets/assistant-hl/start", json={"mode": "headless"})
                self.assertEqual(st_hl.status_code, 200)
                self.assertFalse(st_hl.json()["active"]["render_avatar"])

                active_res = client.get("/api/presets/active")
                self.assertEqual(active_res.status_code, 200)
                self.assertEqual(active_res.json()["active"]["preset_id"], "assistant-hl")

                chat_hl = client.post("/api/presets/assistant-hl/chat", json={"text": "안녕", "no_api": True})
                self.assertEqual(chat_hl.status_code, 200)
                self.assertEqual(chat_hl.json()["mode"], "headless")
                self.assertFalse(chat_hl.json()["render_avatar"])
                self.assertEqual(chat_hl.json()["visemes"], [])
                self.assertTrue(chat_hl.json()["reply"])

                mem_exp = client.get("/api/presets/assistant-hl/memory/export")
                self.assertEqual(mem_exp.status_code, 200)
                self.assertIn("assistant-hl", mem_exp.text)

                # 3) 버튜버 모드 프리셋 생성 + 수정 + 시작 + 중지 + 삭제
                res_vt = client.post(
                    "/api/presets",
                    json={
                        "id": "aki-vtuber",
                        "name": "아키 버튜버",
                        "mode": "vtuber",
                        "appearance_pack_id": "demo",
                        "brain_profile": {"provider": "offline"},
                        "voice_profile": {"provider": "silent"},
                    },
                )
                self.assertEqual(res_vt.status_code, 200)

                upd_vt = client.put("/api/presets/aki-vtuber", json={"description": "방송용 프리셋"})
                self.assertEqual(upd_vt.status_code, 200)
                self.assertEqual(upd_vt.json()["preset"]["description"], "방송용 프리셋")

                st_vt = client.post("/api/presets/aki-vtuber/start", json={"mode": "vtuber"})
                self.assertEqual(st_vt.status_code, 200)
                self.assertTrue(st_vt.json()["active"]["render_avatar"])
                self.assertEqual(st_vt.json()["active"]["appearance_pack_id"], "demo")

                # 동일 프리셋을 헤드리스로 오버라이드 실행 가능
                st_vt_hl = client.post("/api/presets/aki-vtuber/start", json={"mode": "headless"})
                self.assertEqual(st_vt_hl.status_code, 200)
                self.assertFalse(st_vt_hl.json()["active"]["render_avatar"])

                stop_res = client.post("/api/presets/aki-vtuber/stop")
                self.assertEqual(stop_res.status_code, 200)
                self.assertIsNone(client.get("/api/presets/active").json()["active"])

                del_res = client.delete("/api/presets/aki-vtuber")
                self.assertEqual(del_res.status_code, 200)
                ids = [p["id"] for p in client.get("/api/presets").json()["presets"]]
                self.assertEqual(ids, ["assistant-hl"])

    def test_layer_checklist_manual_png_atomic_save_validation_and_parts_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            valid_png = _make_minimal_png(16, 16)
            valid_b64 = "data:image/png;base64," + base64.b64encode(valid_png).decode("ascii")
            client = TestClient(app)

            with mock.patch("runtime.server.resolve_app_dir", return_value=ws["root"]):
                # 1) 비정상 파일(PNG 시그니처 아님), 용량 초과, 경로 트래버설 차단
                bad_sig = "data:image/png;base64," + base64.b64encode(b"NOT-A-PNG-FILE-DATA-12345678").decode("ascii")
                self.assertEqual(
                    client.post(
                        "/api/studio/frame/save",
                        json={"pack_id": "demo", "layer_id": "l1", "frame_slot": "base", "png_base64": bad_sig},
                    ).status_code,
                    400,
                )
                for bad_id in ("../escape", "a/b", "layer..name"):
                    self.assertEqual(
                        client.post(
                            "/api/studio/frame/save",
                            json={"pack_id": "demo", "layer_id": bad_id, "frame_slot": "base", "png_base64": valid_b64},
                        ).status_code,
                        400,
                    )
                with self.assertRaises(ValueError):
                    save_studio_frame("demo", "layer_oversize", "base", valid_png, base_dir=ws["root"], max_bytes=16)

                # 2) 정상 중간 프레임 PNG 원자 저장 (eye_open / eye_half / eye_closed)
                for slot in ("base", "eye_open", "eye_half", "eye_closed"):
                    r = client.post(
                        "/api/studio/frame/save",
                        json={
                            "pack_id": "demo",
                            "layer_id": "layer_eyelid",
                            "frame_slot": slot,
                            "png_base64": valid_b64,
                            "layer_name": "눈꺼풀",
                            "part_tag": "eyelid",
                        },
                    )
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["width"], 16)

                # 3) 레이어 메타 저장 및 조회
                layers_doc = client.get("/api/studio/layers?pack=demo").json()
                self.assertTrue(any(l["id"] == "layer_eyelid" and "eye_half" in l["frames"] for l in layers_doc["layers"]))
                put_res = client.put(
                    "/api/studio/layers",
                    json={"pack_id": "demo", "layers": layers_doc["layers"], "canvas": {"width": 540, "height": 720}},
                )
                self.assertEqual(put_res.status_code, 200)

                # 4) 필수 레이어 11종 체크리스트 검증
                chk = client.get("/api/studio/checklist?pack=demo").json()
                self.assertEqual(chk["total_required"], 11)
                by_key = {item["key"]: item for item in chk["required_layers"]}
                self.assertTrue(by_key["eyelid"]["present"])
                self.assertTrue(by_key["face"]["present"])  # existing_face_part.png 인식

                # 기존 appearance/parts/ 파일 절대 보존 확인
                self.assertEqual(ws["orig_part"].read_bytes(), ws["orig_bytes"])

    def test_export_rig_manifest_standard_pack_and_parts_preservation(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            png = _make_minimal_png(12, 12)
            # 11개 필수 레이어 모두 수동 스튜디오 프레임으로 등록
            for spec in REQUIRED_LAYER_SPECS:
                save_studio_frame(
                    "demo",
                    f"layer_{spec['key']}",
                    "base",
                    png,
                    layer_name=spec["label"],
                    part_tag=spec["key"],
                    base_dir=ws["root"],
                )

            client = TestClient(app)
            with mock.patch("runtime.server.resolve_app_dir", return_value=ws["root"]):
                res = client.post("/api/studio/export-rig-pack", json={"pack_id": "demo", "allow_incomplete": False})
                self.assertEqual(res.status_code, 200)
                body = res.json()
                self.assertTrue(body["ready_for_psd2live"])
                self.assertEqual(body["missing_required_layers"], [])
                manifest_path = Path(body["manifest_path"])
                self.assertTrue(manifest_path.is_file())
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(manifest["format"], "ai-vtuber-tool-rig-pack")
                self.assertEqual(manifest["target_pipeline"], "psd2live")
                self.assertGreaterEqual(len(manifest["layers"]), 11)
                for layer in manifest["layers"]:
                    exported_file = manifest_path.parent / layer["file"]
                    self.assertTrue(exported_file.is_file())

            # 기존 appearance/parts/ 보존 확인
            self.assertEqual(ws["orig_part"].read_bytes(), ws["orig_bytes"])

    def test_external_auto_segment_missing_tool_korean_error_and_shell_false(self):
        with tempfile.TemporaryDirectory() as td:
            ws = _setup_pack(Path(td), "demo")
            src_img = ws["root"] / "input.png"
            src_img.write_bytes(_make_minimal_png(10, 10))

            # 1) 미설치 시 더미 생성 없이 명확한 한국어 오류
            with self.assertRaises(RuntimeError) as ctx:
                run_external_auto_segment("demo", str(src_img), base_dir=ws["root"])
            self.assertIn("설치되어 있지", str(ctx.exception))
            self.assertIn("더미", str(ctx.exception))
            studio_frames_dir = ws["pack_dir"] / "appearance" / "studio" / "frames"
            self.assertFalse(studio_frames_dir.exists())

            # 2) 외부 도구 설정 + Mock subprocess 실행 시 shell=False & Windows CREATE_NO_WINDOW 검증
            fake_seg = ws["root"] / "tools" / "fake_segmenter"
            fake_seg.parent.mkdir(parents=True, exist_ok=True)
            fake_seg.write_text("#!/bin/sh\n", encoding="utf-8")
            save_pipeline_config(
                {
                    "segmenter_cmd": str(fake_seg),
                    "segmenter_args_template": ["--in", "{input}", "--out", "{output}"],
                },
                base_dir=ws["root"],
            )

            seen_kwargs: dict = {}

            def fake_run(cmd, **kw):
                seen_kwargs.update(kw)
                out_dir = Path(cmd[cmd.index("--out") + 1])
                (out_dir / "hair_front.png").write_bytes(_make_minimal_png(8, 8))
                return mock.Mock(returncode=0, stdout="ok", stderr="")

            with mock.patch("runtime.paths.sys.platform", "win32"), mock.patch(
                "pipeline.psd_prep.subprocess.run", side_effect=fake_run
            ):
                res = run_external_auto_segment("demo", str(src_img), base_dir=ws["root"])

            self.assertTrue(res["ok"])
            self.assertEqual(res["imported_count"], 1)
            self.assertEqual(res["imported"][0]["part_tag"], "hair_front")
            self.assertIs(seen_kwargs.get("shell"), False)
            self.assertEqual(seen_kwargs.get("creationflags"), CREATE_NO_WINDOW)
            self.assertEqual(ws["orig_part"].read_bytes(), ws["orig_bytes"])

    def test_autostart_windows_registry_mock_quoting_secret_block_and_cli_args(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_reg = _FakeWinReg()

            # 1) 공백·한글 경로 인용 + --preset + --minimized 명령 생성
            cmd = build_autostart_command(
                r"C:\Program Files\한글 폴더\AI-VTuber-Tool.exe",
                preset_id="aki-live",
                minimized=True,
            )
            self.assertEqual(cmd, r'"C:\Program Files\한글 폴더\AI-VTuber-Tool.exe" --preset aki-live --minimized')

            # 2) 트래버설 / 셸 메타문자 / 시크릿 차단
            for bad_pid in ("../evil", "a;calc", "aki && whoami"):
                with self.assertRaises(ValueError):
                    build_autostart_command(r"C:\app\AI-VTuber-Tool.exe", preset_id=bad_pid)
            with self.assertRaises(ValueError):
                build_autostart_command(r"C:\app\AI-VTuber-Tool.exe; calc")
            with self.assertRaises(ValueError):
                build_autostart_command(r"C:\app\sk-secret-token-1234567890.exe")

            # 3) Windows Mock 레지스트리 등록 및 조회 및 해제
            reg_res = configure_autostart(
                True,
                preset_id="aki-live",
                minimized=True,
                base_dir=root,
                executable_path=r"C:\Program Files\AI VTuber\AI-VTuber-Tool.exe",
                platform_name="win32",
                reg_backend=fake_reg,
            )
            self.assertTrue(reg_res["supported"])
            self.assertTrue(reg_res["applied"])
            self.assertIn((RUN_REGISTRY_SUBKEY, RUN_VALUE_NAME), fake_reg.store)
            self.assertIn("--preset aki-live --minimized", fake_reg.store[(RUN_REGISTRY_SUBKEY, RUN_VALUE_NAME)])

            st_on = get_autostart_status(base_dir=root, platform_name="win32", reg_backend=fake_reg)
            self.assertTrue(st_on["registered"])
            self.assertTrue(st_on["minimized"])
            self.assertEqual(st_on["preset_id"], "aki-live")

            off_res = configure_autostart(False, base_dir=root, platform_name="win32", reg_backend=fake_reg)
            self.assertTrue(off_res["applied"])
            self.assertNotIn((RUN_REGISTRY_SUBKEY, RUN_VALUE_NAME), fake_reg.store)

            # 4) 비-Windows 환경 안전 폴백 (예외 없음)
            linux_res = configure_autostart(True, preset_id="aki-live", minimized=False, base_dir=root, platform_name="linux")
            self.assertTrue(linux_res["ok"])
            self.assertFalse(linux_res["supported"])
            self.assertFalse(linux_res["applied"])

            # 5) launch_gui.pyw CLI 인수(--preset, --minimized) 파싱 검증
            import importlib.machinery

            loader = importlib.machinery.SourceFileLoader("launch_gui_mod", str(ROOT_DIR / "launch_gui.pyw"))
            spec = importlib.util.spec_from_loader("launch_gui_mod", loader)
            assert spec is not None
            mod = importlib.util.module_from_spec(spec)
            loader.exec_module(mod)
            parsed = mod.parse_launch_args(["--preset", "aki-live", "--minimized", "--pack", "aki"])
            self.assertEqual(parsed.preset, "aki-live")
            self.assertTrue(parsed.minimized)
            self.assertEqual(parsed.pack, "aki")

    def test_frontend_v220_home_launcher_animation_shortcuts_editor_and_xss_guards(self):
        html = (ROOT_DIR / "runtime" / "frontend" / "index.html").read_text(encoding="utf-8")
        avatar_js = (ROOT_DIR / "runtime" / "frontend" / "avatar.js").read_text(encoding="utf-8")
        editor_js = (ROOT_DIR / "runtime" / "frontend" / "studio_editor.js").read_text(encoding="utf-8")
        app_js = (ROOT_DIR / "runtime" / "frontend" / "app.js").read_text(encoding="utf-8")

        # 홈 런처 / 생성 공간 / 실행 공간 / 설정 / 수동 에디터 / 자동 실행 요소 확인
        for elem_id in (
            "homeOpenStudioCard",
            "homeOpenRunCard",
            "homeOpenSettingsBtn",
            "presetCardsGrid",
            "studioAvatarCanvas",
            "studioBgMode",
            "studioChecklistBox",
            "studioEditorCanvas",
            "ed-frameSlot",
            "ed-onionSkin",
            "auto-enabled",
            "auto-presetId",
            "auto-minimized",
            "savePresetBtn",
        ):
            self.assertIn(elem_id, html)

        # 부드러운 중간 프레임·보간 애니메이션 엔진 키워드 확인
        for token in ("easeInOutCubic", "eyeFrameState", "mouthFrameState", "emotionBlend", "_computeSquash", "setBackgroundMode"):
            self.assertIn(token, avatar_js)

        # 어니언 스킨 & Undo/Redo & Zoom/Pan 확인
        for token in ("onionSkin", "_previousFrameSlot", "undo()", "redo()", "this.zoom"):
            self.assertIn(token, editor_js)

        # 표정 단축키 1~6, 팝업 창(pywebview + window.open + fallback), XSS 방지 확인
        self.assertIn("open_studio_popup", app_js)
        self.assertIn("window.open", app_js)
        self.assertIn('"1": "neutral"', app_js)
        self.assertIn('"6": "angry"', app_js)
        self.assertIn("escapeHtml(", app_js)
        self.assertIn("logBox.textContent =", app_js)
        self.assertNotIn("logBox.innerHTML", app_js)


if __name__ == "__main__":
    unittest.main()
