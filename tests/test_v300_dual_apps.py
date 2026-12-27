"""AI 버튜버 제작 툴 v3.0.0 — 2분리(Studio · Runtime) 종합 테스트.

검증 범위:
- 공용 프리셋 저장소: aki 시드(파츠 41장)·원자적 저장/백업·read-only 스캔·손상 JSON/경로 트래버설/절대경로/실행 필드/시크릿 차단
- Runtime 매니저: 다중 워커 독립 포트·독립 기억 폴더 격리·호출어 1개 정책·자원 경고(RESOURCE_WARNING→confirm)·전환/중지
- Runtime 워커/매니저 API: 팩 로드·대화(워커 기억에만 기록)·프리셋 자산 허용 제한·프록시·설정
- Studio API: studio.html 셸·프리셋 열기/저장(스테이징→원자 교체)/생성·v2.4.0 자동 파츠 연동·그리기 문서/반영·PSD 감시/매핑
- PSD 파서(합성 PSD RAW/RLE)·PsdWatcher 안정화/중복 무시/오류 시 마지막 정상본 유지
- 두 진입점 무콘솔 로그 안전성(_ensure_std_streams + log_config=None) · Runtime 번들 제외 계약(spec·import 그래프)
- 설치 스크립트 계약(setup_suite.iss·setup_runtime.iss) · 프론트엔드 핵심 요소 정적 검사
"""
from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from shared import preset_store  # noqa: E402
from shared.preset_store import PresetError  # noqa: E402
from runtime.worker_manager import WorkerError, WorkerManager, evaluate_resources  # noqa: E402
from studio import psd_watch  # noqa: E402


def _make_png(width: int = 8, height: int = 8, color=(120, 80, 200, 255), transparent: bool = False) -> bytes:
    im = Image.new("RGBA", (width, height), (0, 0, 0, 0) if transparent else color)
    if transparent:
        ImageDraw.Draw(im).ellipse([1, 1, max(2, width - 2), max(2, height - 2)], fill=color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_png_b64(width: int = 16, height: int = 16, color=(200, 60, 90, 255)) -> str:
    return base64.b64encode(_make_png(width, height, color)).decode("ascii")


def _make_eyes_sheet_png() -> bytes:
    """5×2 눈 시트(10컷) — v2.4.0 자동 분할 테스트와 같은 템플릿."""
    img = Image.new("RGB", (5 * 200, 2 * 140), (255, 255, 255))
    d = ImageDraw.Draw(img)
    for r in range(2):
        for c in range(5):
            cx, cy = c * 200 + 100, r * 140 + 70
            h = 14 if r == 0 else 10
            for dx in (-28, 28):
                d.ellipse([cx + dx - 22, cy - h // 2, cx + dx + 22, cy + h // 2], fill=(30, 60, 200), outline=(20, 20, 30), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _seed_presets(tmp_dir: Path) -> Path:
    """임시 프리셋 폴더에 aki(내장 시드)와 mint(복제)를 준비한다."""
    presets = tmp_dir / "Presets"
    res = preset_store.seed_default_preset(presets)
    assert res["seeded"], res
    # mint: aki 를 복제해 별도 id/이름으로 원자 저장
    staging = tmp_dir / "mint_src"
    src = ROOT_DIR / "character-pack" / "aki"
    preset_store.build_preset_from_pack(src, "mint", out_dir=staging, name="민트")
    preset_store.save_preset_from_dir("mint", staging, presets)
    # 통신/네트워크 없이 테스트되도록 voice=silent, brain=offline 로 저장
    for pid in ("aki", "mint"):
        root = presets / pid
        voice = json.loads((root / "voice" / "voice.json").read_text(encoding="utf-8"))
        voice["provider"] = "silent"
        (root / "voice" / "voice.json").write_text(json.dumps(voice, ensure_ascii=False), encoding="utf-8")
        brain = json.loads((root / "brain" / "brain.json").read_text(encoding="utf-8"))
        brain["provider"] = "offline"
        (root / "brain" / "brain.json").write_text(json.dumps(brain, ensure_ascii=False), encoding="utf-8")
        # 매니페스트 해시 갱신(저장 후 직접 수정했으므로)
        mf_path = root / "preset.json"
        mf = json.loads(mf_path.read_text(encoding="utf-8"))
        mf["files"] = preset_store.compute_file_manifest(root, exclude={"preset.json"})
        mf_path.write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
    return presets


def _dir_digest(path: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_file() and p.name != "preset.json" or (p.is_file() and p.name == "preset.json"):
            rel = p.relative_to(path).as_posix()
            if "preset.json" == p.name:
                d = json.loads(p.read_text(encoding="utf-8"))
                d.pop("updated_at", None)
                d.pop("files", None)
                h.update((rel + json.dumps(d, sort_keys=True, ensure_ascii=False)).encode("utf-8"))
            else:
                h.update(rel.encode("utf-8"))
                h.update(p.read_bytes())
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 합성 PSD 생성 (테스트용 RAW/RLE 레이어)
# ---------------------------------------------------------------------------


def build_test_psd(layers: list[dict], width: int = 32, height: int = 24, *, rle: bool = False) -> bytes:
    """layers: [{"name": str, "rgba": (w,h,bytes w*h*4), "group": str?}] — 최소 PSD v1."""
    def packbits_encode(row: bytes) -> bytes:
        out = bytearray()
        i = 0
        n = len(row)
        while i < n:
            run = 1
            while i + run < n and run < 128 and row[i + run] == row[i]:
                run += 1
            if run >= 3:
                out.append(257 - run)
                out.append(row[i])
                i += run
            else:
                start = i
                i += 1
                while i < n and i - start < 128:
                    if i + 2 < n and row[i] == row[i + 1] == row[i + 2]:
                        break
                    i += 1
                lit = row[start:i]
                out.append(len(lit) - 1)
                out.extend(lit)
        return bytes(out)

    records = bytearray()
    channel_blob = bytearray()

    def add_layer(name: str, top: int, left: int, bottom: int, right: int, planes: dict[int, bytes], opacity=255, clipping=0, flags=0, section=0):
        chans = list(planes.keys())
        records.extend(struct.pack(">iiii", top, left, bottom, right))
        records.extend(struct.pack(">H", len(chans)))
        ch_payloads = []
        w, h = right - left, bottom - top
        for cid in chans:
            plane = planes[cid]
            if rle and w > 0 and h > 0:
                rows = [plane[r * w:(r + 1) * w] for r in range(h)]
                enc_rows = [packbits_encode(row) for row in rows]
                body = struct.pack(">H", 1) + b"".join(struct.pack(">H", len(e)) for e in enc_rows) + b"".join(enc_rows)
            else:
                body = struct.pack(">H", 0) + plane
            ch_payloads.append(body)
            records.extend(struct.pack(">hI", cid, len(body)))
        records.extend(b"8BIM" + b"norm")
        records.extend(struct.pack(">BBBB", opacity, clipping, flags, 0))
        extra = bytearray()
        extra.extend(struct.pack(">I", 0))  # mask
        extra.extend(struct.pack(">I", 0))  # blending ranges
        nm = name.encode("latin-1", errors="replace")[:255]
        pascal = bytes([len(nm)]) + nm
        pad = (4 - (len(pascal) % 4)) % 4
        extra.extend(pascal + b"\x00" * pad)
        if section:
            blk = struct.pack(">I", section)
            extra.extend(b"8BIM" + b"lsct" + struct.pack(">I", len(blk)) + blk)
        # unicode name (luni)
        u = name.encode("utf-16-be")
        luni = struct.pack(">I", len(name)) + u
        if len(luni) % 2:
            luni += b"\x00"
        extra.extend(b"8BIM" + b"luni" + struct.pack(">I", len(luni)) + luni)
        records.extend(struct.pack(">I", len(extra)))
        records.extend(extra)
        for p in ch_payloads:
            channel_blob.extend(p)

    for lay in layers:
        w, h = lay.get("w", width), lay.get("h", height)
        if lay.get("divider"):
            add_layer(lay["name"], 0, 0, 0, 0, {cid: b"" for cid in (0, 1, 2, -1)}, section=lay["divider"])
            continue
        rgba = lay["rgba"]
        if len(rgba) != w * h * 4:
            raise ValueError("rgba size mismatch")
        planes = {0: rgba[0::4], 1: rgba[1::4], 2: rgba[2::4], -1: rgba[3::4]}
        add_layer(lay["name"], 0, 0, h, w, planes, opacity=lay.get("opacity", 255), clipping=lay.get("clipping", 0), flags=lay.get("flags", 0))

    layer_info = struct.pack(">h", len(layers)) + bytes(records) + bytes(channel_blob)
    if len(layer_info) % 2:
        layer_info += b"\x00"
    lm = struct.pack(">I", len(layer_info)) + layer_info + struct.pack(">I", 0)
    header = b"8BPS" + struct.pack(">H", 1) + b"\x00" * 6 + struct.pack(">HIIHH", 4, height, width, 8, 3)
    return header + struct.pack(">I", 0) + struct.pack(">I", 0) + struct.pack(">I", len(lm)) + lm + struct.pack(">H", 0)


def _solid_rgba(w: int, h: int, color=(200, 60, 90, 255)) -> bytes:
    return bytes(color) * (w * h)


# ---------------------------------------------------------------------------
# 1) 프리셋 저장소
# ---------------------------------------------------------------------------


class TestV300PresetStore(unittest.TestCase):
    def test_seed_aki_has_41_real_parts_thumbnail_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            presets = Path(td) / "Presets"
            res = preset_store.seed_default_preset(presets)
            self.assertTrue(res["seeded"])
            self.assertEqual(res["preset_id"], "aki")
            self.assertGreaterEqual(res["parts_pngs"], 41)
            loaded = preset_store.load_preset("aki", presets, verify_files=True)
            self.assertEqual(loaded["manifest"]["schema_version"], 1)
            self.assertEqual(loaded["manifest"]["wake_phrases"], ["아키야", "아키아", "아기야"])
            self.assertIn("cut_parts_mapping", loaded["appearance"])
            self.assertTrue((presets / "aki" / "thumbnail.png").is_file())
            self.assertTrue((presets / "aki" / "appearance" / "appearance.json").is_file())
            parts = preset_store.inspect_preset_parts("aki", presets)
            self.assertTrue(parts["has_cut_pack"], parts["warning"])
            self.assertEqual(parts["missing"], [])
            self.assertGreaterEqual(parts["total_pngs"], 41)
            # 남은 임시 스테이징 없음
            self.assertEqual(list(presets.glob(".staging-*")), [])
            # 내성이 있는 카드
            cards = preset_store.scan_presets(presets)
            self.assertEqual(len(cards), 1)
            self.assertEqual(cards[0]["status"], "ok")
            self.assertTrue(cards[0]["has_thumbnail"])
            self.assertEqual(cards[0]["engine"]["renderer"], "parts2d")

            # 다시 시드해도 덮어쓰지 않음
            mf_path = presets / "aki" / "preset.json"
            mf = json.loads(mf_path.read_text(encoding="utf-8"))
            mf["name"] = "사용자 수정 이름"
            mf_path.write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
            res2 = preset_store.seed_default_preset(presets)
            self.assertFalse(res2["seeded"])
            self.assertEqual(res2["reason"], "exists")
            self.assertEqual(json.loads(mf_path.read_text(encoding="utf-8"))["name"], "사용자 수정 이름")
            self.assertEqual(list(presets.glob(".staging-*")), [])

    def test_work_copy_dirty_tracking_and_atomic_save_with_backup(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_presets(Path(td))
            mf_before = json.loads((presets / "aki" / "preset.json").read_text(encoding="utf-8"))
            work = preset_store.open_work_copy("aki", presets)
            self.assertEqual(work, (presets / ".studio-work" / "aki").resolve())
            self.assertFalse(preset_store.is_work_dirty("aki", presets))
            self.assertEqual(preset_store.scan_presets(presets)[0]["id"], "aki")
            self.assertEqual(len(preset_store.scan_presets(presets)), 2)  # .studio-work/.backup 은 카드 아님

            # 작업 사본 수정 → dirty
            rig_path = work / "appearance" / "rigging.json"
            rig = json.loads(rig_path.read_text(encoding="utf-8"))
            rig["eyeSize"] = 1.25
            rig_path.write_text(json.dumps(rig, ensure_ascii=False), encoding="utf-8")
            self.assertTrue(preset_store.is_work_dirty("aki", presets))
            # 저장 전에는 Presets/aki 무변경
            self.assertEqual(json.loads((presets / "aki" / "appearance" / "rigging.json").read_text(encoding="utf-8"))["eyeSize"], 1.0)

            res = preset_store.save_work_copy("aki", presets)
            self.assertTrue(res["ok"])
            self.assertFalse(preset_store.is_work_dirty("aki", presets))
            self.assertEqual(json.loads((presets / "aki" / "appearance" / "rigging.json").read_text(encoding="utf-8"))["eyeSize"], 1.25)
            self.assertTrue((presets / ".backup" / "aki" / "preset.json").is_file())
            self.assertEqual(json.loads((presets / ".backup" / "aki" / "preset.json").read_text(encoding="utf-8"))["files"], mf_before["files"])
            self.assertEqual(list(presets.glob(".staging-*")), [])
            # 저장본 해시 검증 통과
            preset_store.load_preset("aki", presets, verify_files=True)

            # 작업 사본 내용은 실제 프리셋을 직접 덮어쓰기로 저장 불가
            with self.assertRaises(PresetError) as ctx:
                preset_store.save_preset_from_dir("aki", presets / "aki", presets)
            self.assertEqual(ctx.exception.code, "INVALID_PATH")

    def test_corrupt_json_schema_and_path_traversal_are_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            presets = Path(td) / "Presets"
            (presets / "broken").mkdir(parents=True)
            (presets / "broken" / "preset.json").write_text("{not json", encoding="utf-8")
            (presets / "badver").mkdir()
            (presets / "badver" / "preset.json").write_text(json.dumps({"schema_version": 99, "id": "badver", "name": "x", "engine": {"renderer": "parts2d"}}), encoding="utf-8")
            (presets / "missingfile").mkdir()
            (presets / "missingfile" / "preset.json").write_text(json.dumps({"schema_version": 1, "id": "missingfile", "name": "x", "engine": {"renderer": "parts2d", "params": "appearance/appearance.json"}, "voice": "voice/voice.json"}), encoding="utf-8")
            # v3.0.1: 참조 파일 누락은 손상이 아니라 폴백/복구 대상 — 경로 이탈은 계속 손상으로 차단
            (presets / "evilref").mkdir()
            (presets / "evilref" / "preset.json").write_text(json.dumps({"schema_version": 1, "id": "evilref", "name": "x", "engine": {"renderer": "parts2d"}, "voice": "../evil.json"}), encoding="utf-8")
            (presets / "escape").mkdir()
            (presets / "escape" / "preset.json").write_text(json.dumps({"schema_version": 1, "id": "escape", "name": "x", "engine": {"renderer": "parts2d", "params": "../evil.json"}}), encoding="utf-8")
            (presets / "abs").mkdir()
            (presets / "abs" / "preset.json").write_text(json.dumps({"schema_version": 1, "id": "abs", "name": "x", "engine": {"renderer": "parts2d", "params": "C:/Windows/win.ini"}}), encoding="utf-8")
            (presets / "scripted").mkdir()
            (presets / "scripted" / "preset.json").write_text(json.dumps({"schema_version": 1, "id": "scripted", "name": "x", "engine": {"renderer": "parts2d"}, "script": "evil.py"}), encoding="utf-8")
            (presets / ".staging-hidden").mkdir()
            (presets / ".staging-hidden" / "preset.json").write_text("{}", encoding="utf-8")

            cards = {c["id"]: c for c in preset_store.scan_presets(presets)}
            self.assertEqual(cards["broken"]["status"], "corrupt")
            self.assertEqual(cards["broken"]["error_code"], "CORRUPT_JSON")
            self.assertEqual(cards["badver"]["error_code"], "SCHEMA_VERSION_MISMATCH")
            # v3.0.1: 빠진 voice 참조는 더 이상 MISSING_FILE 손상이 아니다(템플릿 폴백으로 열림)
            self.assertEqual(cards["missingfile"]["status"], "ok")
            self.assertIn("voice", cards["missingfile"]["missing_files"])
            self.assertEqual(cards["evilref"]["error_code"], "INVALID_PATH")
            self.assertEqual(cards["escape"]["error_code"], "INVALID_PATH")
            self.assertEqual(cards["abs"]["error_code"], "INVALID_PATH")
            self.assertEqual(cards["scripted"]["error_code"], "FORBIDDEN_FIELD")
            self.assertNotIn(".staging-hidden", cards)  # 점 폴더는 카드에 뜨지 않음

            for pid, code in (("broken", "CORRUPT_JSON"), ("evilref", "INVALID_PATH"), ("escape", "INVALID_PATH"), ("abs", "INVALID_PATH"), ("scripted", "FORBIDDEN_FIELD")):
                with self.assertRaises(PresetError) as ctx:
                    preset_store.load_preset(pid, presets)
                self.assertEqual(ctx.exception.code, code, pid)

            # ID 검증
            for bad in ("../evil", "a/b", "a\\b", "", "x", "UPPER SPACE", "aki.preset", "-dash"):
                with self.assertRaises(PresetError):
                    preset_store.validate_preset_id(bad)
            # 경로 헬퍼
            for bad_rel in ("../a", "/etc/passwd", "C:\\x", "~/x", "a/../../b", "", "a\x00b"):
                with self.assertRaises(PresetError):
                    preset_store.safe_rel_path(bad_rel)
            self.assertEqual(preset_store.safe_rel_path("appearance\\parts\\x.png"), "appearance/parts/x.png")

    def test_secret_value_is_blocked_on_save_edits(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_presets(Path(td))
            # 원시 API 키 필드
            with self.assertRaises(PresetError) as ctx:
                preset_store.assert_no_secrets({"brain": {"api_key": "abc"}})
            self.assertEqual(ctx.exception.code, "SECRET_BLOCKED")
            with self.assertRaises(PresetError):
                preset_store.assert_no_secrets({"persona": "my token sk-abcdefghijklmnopqrstuvwx"})
            preset_store.assert_no_secrets({"brain": {"api_key_env": "VTUBER_API_KEY", "api_key": ""}})

    def test_env_var_and_settings_presets_dir_resolution(self):
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "data"
            target = Path(td) / "MyPresets"
            with mock.patch.dict(os.environ, {"AI_VTUBER_PRESETS_DIR": "", "AI_VTUBER_DATA_DIR": str(data_root)}):
                self.assertEqual(preset_store.resolve_presets_dir(), (data_root / "Presets").resolve())
                self.assertEqual(preset_store.presets_dir_source(), "default")
                preset_store.set_presets_dir(str(target), data_root)
                self.assertEqual(preset_store.resolve_presets_dir(data_root=data_root), target.resolve())
                env_dir = Path(td) / "EnvPresets"
                with mock.patch.dict(os.environ, {"AI_VTUBER_PRESETS_DIR": str(env_dir)}):
                    self.assertEqual(preset_store.resolve_presets_dir(data_root=data_root), env_dir.resolve())
                    self.assertEqual(preset_store.presets_dir_source(data_root), "env")

    def test_export_zip_and_delete_moves_to_trash(self):
        with tempfile.TemporaryDirectory() as td:
            presets = _seed_presets(Path(td))
            data = preset_store.export_preset_zip("aki", presets)
            import zipfile
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = zf.namelist()
            self.assertIn("aki/preset.json", names)
            self.assertTrue(any(n.startswith("aki/appearance/parts/") and n.endswith(".png") for n in names))
            self.assertFalse(any(".studio-work" in n or ".backup" in n for n in names))
            res = preset_store.delete_preset("mint", presets)
            self.assertTrue(res["ok"])
            self.assertFalse((presets / "mint").exists())
            self.assertTrue(Path(res["trash_path"]).is_dir())


# ---------------------------------------------------------------------------
# 2) Runtime 워커 매니저
# ---------------------------------------------------------------------------


class _FakeProc:
    def __init__(self, pid: int):
        self.pid = pid
        self.terminated = False
        self.killed = False
        self.waited = 0
        self._exit = None

    def poll(self):
        return self._exit

    def terminate(self):
        self.terminated = True
        self._exit = 0

    def wait(self, timeout=None):
        self.waited += 1
        return 0

    def kill(self):
        self.killed = True
        self._exit = -9


class TestV300WorkerManager(unittest.TestCase):
    def _manager(self, presets: Path, rt: Path, snapshot: dict, spawned: list | None = None, **kw):
        spawned = spawned if spawned is not None else []
        pid_counter = [70000]

        def fake_spawn(pid, port, worker_dir, wake_active, env):
            proc = _FakeProc(pid_counter[0] + len(spawned))
            spawned.append({"preset_id": pid, "port": port, "worker_dir": str(worker_dir), "wake_active": wake_active, "env": env, "proc": proc})
            return proc
        return WorkerManager(
            presets_dir=presets,
            runtime_dir=rt,
            port_range=(18920, 18990),
            spawn_fn=fake_spawn,
            health_check_fn=lambda port, timeout: True,
            resource_probe_fn=lambda: dict(snapshot),
            shared_server_check_fn=lambda url: True,
            ready_timeout_sec=1.0,
            stop_timeout_sec=0.5,
            poll_interval_sec=0.01,
            **kw,
        ), spawned

    def test_evaluate_resources_signal_lights(self):
        plenty = {"total_ram_mb": 32000, "available_ram_mb": 20000, "vram_detected": True, "vram_total_mb": 12288, "vram_free_mb": 9000}
        ev = evaluate_resources(plenty, [{"estimated_ram_mb": 380}], [{"estimated_ram_mb": 380, "estimated_vram_mb": 128}])
        self.assertEqual(ev["level"], "ok")
        self.assertFalse(ev["requires_confirm"])
        self.assertEqual(ev["total_after"], 2)

        tight = {"total_ram_mb": 8000, "available_ram_mb": 700, "vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None}
        ev2 = evaluate_resources(tight, [{"estimated_ram_mb": 380}], [{"estimated_ram_mb": 380}])
        self.assertEqual(ev2["level"], "caution")
        self.assertTrue(ev2["requires_confirm"])  # 동시 실행 + 주의 → 확인 필요
        self.assertEqual(ev2["projected_free_ram_mb"], 320)
        # 단독 실행 주의는 확인 불필요
        ev_single = evaluate_resources(tight, [], [{"estimated_ram_mb": 380}])
        self.assertFalse(ev_single["requires_confirm"])

        danger = {"total_ram_mb": 8000, "available_ram_mb": 300, "vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None}
        ev3 = evaluate_resources(danger, [], [{"estimated_ram_mb": 380}])
        self.assertEqual(ev3["level"], "danger")
        self.assertTrue(ev3["requires_confirm"])
        self.assertTrue(any("RAM" in w for w in ev3["warnings"]))

        vram_low = {"total_ram_mb": 32000, "available_ram_mb": 20000, "vram_detected": True, "vram_total_mb": 8192, "vram_free_mb": 100}
        ev4 = evaluate_resources(vram_low, [{"estimated_ram_mb": 380}], [{"estimated_ram_mb": 380, "estimated_vram_mb": 128}])
        self.assertEqual(ev4["level"], "danger")

    def test_multi_worker_ports_memory_isolation_wake_policy_and_resource_gate(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = _seed_presets(tmp)
            rt = tmp / "Runtime"
            before_aki = _dir_digest(presets / "aki")
            before_mint = _dir_digest(presets / "mint")
            # 두 번째 워커까지는 주의(caution)로 확인 필요하게 만드는 여유 RAM
            snapshot = {"total_ram_mb": 8000, "available_ram_mb": 700, "vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None}
            mgr, spawned = self._manager(presets, rt, snapshot)

            r1 = mgr.start_worker("aki")
            self.assertTrue(r1["ok"])
            w1 = r1["worker"]
            self.assertEqual(w1["port"], 18920)
            self.assertEqual(w1["obs_url"], "http://127.0.0.1:18920/obs")
            self.assertTrue(w1["wake_active"])
            d1 = rt / "workers" / "aki"
            self.assertTrue((d1 / "memory" / "memory.json").is_file())
            self.assertTrue((d1 / "logs").is_dir() and (d1 / "state").is_dir() and (d1 / "cache").is_dir())
            env1 = spawned[0]["env"]
            self.assertEqual(env1["VTUBER_WORKER_PORT"], "18920")
            self.assertEqual(env1["VTUBER_TTS_CACHE_DIR"], str((d1 / "cache" / "tts").resolve()))
            self.assertIn("VTUBER_SHARED_OLLAMA_URL", env1)

            # 두 번째 워커: 자원 경고(409 상당) → confirm 없이는 차단
            with self.assertRaises(WorkerError) as ctx:
                mgr.start_worker("mint")
            self.assertEqual(ctx.exception.code, "RESOURCE_WARNING")
            det = ctx.exception.details
            self.assertTrue(det["requires_confirm"])
            self.assertEqual(det["total_after"], 2)
            self.assertTrue(any("호출어" in w for w in det["warnings"]))
            self.assertEqual([s["preset_id"] for s in spawned], ["aki"])

            r2 = mgr.start_worker("mint", confirm=True)
            self.assertTrue(r2["ok"])
            w2 = r2["worker"]
            self.assertEqual(w2["port"], 18921)  # 독립 포트
            self.assertEqual(w2["obs_url"], "http://127.0.0.1:18921/obs")
            self.assertFalse(w2["wake_active"])  # 호출어는 기본 1개만
            d2 = rt / "workers" / "mint"
            self.assertTrue((d2 / "memory" / "memory.json").is_file())
            self.assertNotEqual(d1, d2)

            # 호출어 재지정 → 기존 해제
            wake = mgr.set_wake_active("mint")
            self.assertEqual(wake["wake_active"], "mint")
            flags = {r["preset_id"]: r["wake_active"] for r in wake["running"]}
            self.assertEqual(flags, {"aki": False, "mint": True})
            with self.assertRaises(WorkerError):
                mgr.set_wake_active("not-running")

            # 상태/카드
            st = mgr.get_status(probe_shared=True)
            self.assertEqual(len([r for r in st["running"] if r["preset_id"] in {"aki", "mint"}]), 2)
            cards = {c["id"]: c for c in st["presets"]}
            self.assertTrue(cards["aki"]["running"] and cards["mint"]["running"])
            self.assertEqual(cards["mint"]["port"], 18921)
            self.assertTrue(st["shared_servers"]["ollama_reachable"])
            self.assertEqual(st["shared_servers"]["ollama_url"], "http://127.0.0.1:11434")

            # 정지 + 파일 무변경(프리셋 폴더 읽기 전용)
            s = mgr.stop_worker("aki")
            self.assertTrue(s["stopped"])
            self.assertTrue(spawned[0]["proc"].terminated)
            self.assertFalse(mgr.get_status()["presets"][0]["running"] and any(r["preset_id"] == "aki" for r in mgr.get_status()["running"]))
            sa = mgr.stop_all()
            self.assertEqual(sa["stopped"], ["mint"])
            self.assertTrue(spawned[1]["proc"].terminated)
            self.assertEqual(_dir_digest(presets / "aki"), before_aki)
            self.assertEqual(_dir_digest(presets / "mint"), before_mint)

            # 두 번째 매니저 인스턴스에서도 상태 파일이 남아 있지만 정리된 워커는 재채택하지 않음
            mgr2, _ = self._manager(presets, rt, snapshot)
            self.assertEqual(len(mgr2.get_status()["running"]), 0)

    def test_switch_and_start_many_with_danger_confirmation(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = _seed_presets(tmp)
            rt = tmp / "Runtime"
            danger = {"total_ram_mb": 8000, "available_ram_mb": 250, "vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None}
            mgr, spawned = self._manager(presets, rt, danger)
            # 위험 상태에서는 단독 실행도 confirm 필요
            with self.assertRaises(WorkerError) as ctx:
                mgr.start_worker("aki")
            self.assertEqual(ctx.exception.code, "RESOURCE_WARNING")
            self.assertEqual(ctx.exception.details["level"], "danger")
            # confirm=True 로 시작
            r = mgr.start_worker("aki", confirm=True)
            self.assertTrue(r["ok"])
            # 전환 실행: aki 정지 → mint 시작(호출어 활성)
            sw = mgr.switch_to("mint", confirm=True)
            self.assertTrue(sw["ok"])
            self.assertEqual(sw["stopped_others"], ["aki"])
            self.assertTrue(spawned[0]["proc"].terminated)
            self.assertTrue(sw["worker"]["wake_active"])
            self.assertEqual([x["preset_id"] for x in mgr.get_status()["running"]], ["mint"])
            mgr.stop_all()

            # 동시 실행(start_many): confirm 없이 차단 → confirm 시 둘 다 독립 포트
            with self.assertRaises(WorkerError) as ctx2:
                mgr.start_many(["aki", "mint"])
            self.assertEqual(ctx2.exception.code, "RESOURCE_WARNING")
            res = mgr.start_many(["aki", "mint"], confirm=True)
            self.assertTrue(res["ok"], res)
            ports = sorted(x["port"] for x in mgr.get_status()["running"])
            self.assertEqual(ports, [18920, 18921])
            wakes = [r for r in mgr.get_status()["running"] if r["wake_active"]]
            self.assertEqual(len(wakes), 1)
            mgr.stop_all()

    def test_corrupt_preset_cannot_start(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = tmp / "Presets"
            (presets / "broken").mkdir(parents=True)
            (presets / "broken" / "preset.json").write_text("{bad", encoding="utf-8")
            mgr, spawned = self._manager(presets, tmp / "Runtime", {"available_ram_mb": 5000, "total_ram_mb": 8000})
            with self.assertRaises(PresetError):
                mgr.start_worker("broken")
            self.assertEqual(spawned, [])
            with self.assertRaises(PresetError):
                mgr.start_worker("../evil")

    def test_shared_overrides_route_all_presets_to_one_server(self):
        from runtime.worker_manager import apply_shared_overrides
        packs = [{
            "brain": {"provider": "ollama", "ollama_url": "http://127.0.0.1:11434"},
            "voice": {"provider": "gptsovits", "local_endpoint": "http://127.0.0.1:9880"},
        }, {
            "brain": {"provider": "ollama", "ollama_url": "http://127.0.0.1:9999"},
            "voice": {"provider": "gptsovits", "local_endpoint": "http://127.0.0.1:9881"},
        }]
        out = [apply_shared_overrides(p, {"ollama_url": "http://127.0.0.1:11434", "gpt_sovits_url": "http://127.0.0.1:9880"}) for p in packs]
        self.assertEqual({p["brain"]["ollama_url"] for p in out}, {"http://127.0.0.1:11434"})
        self.assertEqual({p["voice"]["local_endpoint"] for p in out}, {"http://127.0.0.1:9880"})
        self.assertEqual(packs[1]["brain"]["ollama_url"], "http://127.0.0.1:9999")  # 원본 불변


# ---------------------------------------------------------------------------
# 3) Runtime 서버 (매니저·워커 앱) API
# ---------------------------------------------------------------------------


class TestV300RuntimeServer(unittest.TestCase):
    def test_manager_and_worker_api_end_to_end(self):
        from runtime import runtime_server

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = _seed_presets(tmp)
            rt = tmp / "Runtime"
            calls = []
            counters = [71000]

            def spawn(pid, port, worker_dir, wake_active, env):
                calls.append(pid)
                real_app = runtime_server.create_worker_app(pid, presets_dir=presets, runtime_dir=rt, worker_dir=worker_dir, wake_active=wake_active)
                # 워커 앱을 in-process TestClient 로 흉내내는 가짜 프로세스(헬스체크는 manager 가 True 반환)
                return _FakeProc(counters[0] + len(calls))

            mgr = WorkerManager(
                presets_dir=presets, runtime_dir=rt, port_range=(18930, 18980),
                spawn_fn=spawn, health_check_fn=lambda port, t: True,
                resource_probe_fn=lambda: {"total_ram_mb": 16000, "available_ram_mb": 9000, "vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None},
                shared_server_check_fn=lambda url: url.endswith("11434"),
                ready_timeout_sec=1.0, poll_interval_sec=0.01,
            )
            mgr_app = runtime_server.create_manager_app(mgr)
            mc = TestClient(mgr_app)

            self.assertEqual(mc.get("/api/health").json()["mode"], "manager")
            html = mc.get("/")
            self.assertEqual(html.status_code, 200)
            self.assertIn("AI-Agent-Runtime", html.text)
            self.assertIn("/runtime.js", html.text)
            st = mc.get("/api/cards").json()
            self.assertEqual({c["id"] for c in st["presets"]}, {"aki", "mint"})
            self.assertIn("/api/preset-assets/aki/thumbnail.png", st["presets"][0]["thumbnail_url"])
            self.assertTrue(mc.get("/api/preset-assets/aki/thumbnail.png").status_code == 200)
            self.assertEqual(mc.get("/api/preset-assets/aki/brain/brain.json").status_code, 403)
            self.assertEqual(mc.get("/api/preset-assets/aki/../mint/preset.json").status_code, 403)

            # 실행 중이 아닌 워커 프록시 → 409
            r = mc.post("/api/workers/aki/chat", json={"text": "안녕"})
            self.assertEqual(r.status_code, 409)

            # 시작 / 중지 / 전환 / 동시
            r = mc.post("/api/workers/start", json={"preset_id": "aki"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["worker"]["port"], 18930)
            r = mc.post("/api/workers/start-many", json={"preset_ids": ["aki", "mint"]})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(len(r.json()["started"]), 2)
            r = mc.post("/api/workers/wake", json={"preset_id": "mint"})
            self.assertEqual(r.json()["wake_active"], "mint")
            r = mc.post("/api/workers/stop", json={"preset_id": "aki"})
            self.assertTrue(r.json()["stopped"])
            r = mc.post("/api/workers/stop-all")
            self.assertEqual(sorted(r.json()["stopped"]), ["mint"])

            # 설정: 프리셋 폴더 변경(설정 파일 기반)
            data_root = tmp / "data"
            other = tmp / "OtherPresets"
            with mock.patch.dict(os.environ, {"AI_VTUBER_PRESETS_DIR": "", "AI_VTUBER_DATA_DIR": str(data_root)}):
                preset_store.save_settings({"presets_dir": str(presets)}, data_root)
                r = mc.put("/api/settings", json={"presets_dir": str(other), "shared_servers": {"ollama_url": "http://127.0.0.1:11434", "gpt_sovits_url": "http://127.0.0.1:9880"}})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(Path(r.json()["presets_dir"]), other.resolve())
                self.assertEqual(preset_store.load_settings(data_root)["presets_dir"], str(other.resolve()))
                mc.put("/api/settings", json={"presets_dir": str(presets)})

            # 사용자 흐름: 워커 앱 직접 호출 (같은 포트에서 도는 앱을 in-process 로)
            wdir = rt / "workers" / "aki"
            wapp = runtime_server.create_worker_app("aki", presets_dir=presets, runtime_dir=rt, worker_dir=wdir, wake_active=True)
            wc = TestClient(wapp)
            h = wc.get("/api/health").json()
            self.assertEqual(h["mode"], "worker")
            self.assertEqual(h["preset_id"], "aki")
            self.assertTrue(h["wake_active"])
            pack = wc.get("/api/preset-pack").json()
            self.assertTrue(pack["parts_status"]["has_cut_pack"])
            self.assertEqual(pack["brain"]["provider"], "offline")
            self.assertEqual(pack["brain"]["api_key"], "")
            self.assertEqual(pack["voice"]["provider"], "silent")
            self.assertEqual(pack["memory"]["history"], [])
            files = pack["parts_status"]["files"]
            self.assertTrue(all(u.startswith("/preset-assets/aki/") for u in files.values()))
            rel = next(iter(files))
            asset_url = files[rel]
            r = wc.get(asset_url)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.content[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(r.headers.get("cache-control"), "no-store, max-age=0")
            r_pack = wc.get("/api/packs/aki")
            self.assertEqual(r_pack.status_code, 200)
            self.assertEqual(r_pack.json()["id"], "aki")
            self.assertEqual(wc.get("/api/packs/mint").status_code, 404)
            self.assertEqual(wc.get("/preset-assets/mint/thumbnail.png").status_code, 403)
            self.assertEqual(wc.get("/preset-assets/aki/brain/brain.json").status_code, 403)
            self.assertEqual(wc.get("/preset-assets/aki/thumbnail.png").status_code, 200)
            self.assertEqual(wc.get("/api/audio/nope.mp3").status_code, 404)
            obs = wc.get("/obs")
            self.assertEqual(obs.status_code, 200)
            self.assertIn("AvatarRenderer", obs.text)

            before_aki = _dir_digest(presets / "aki")
            # 대화: 오프라인 응답, 기억은 워커 폴더에만 기록
            r = wc.post("/api/chat", json={"text": "안녕 아키", "no_api": True})
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()
            self.assertEqual(body["preset_id"], "aki")
            self.assertTrue(body["render_avatar"])
            self.assertTrue(body["reply"])
            self.assertIn(body["emotion"], {"neutral", "happy", "shy", "surprised", "sad", "angry", "singing"})
            self.assertTrue(isinstance(body["visemes"], list) and len(body["visemes"]) > 0)
            self.assertEqual(body["tts_provider"], "silent")
            wmem = json.loads((wdir / "memory" / "memory.json").read_text(encoding="utf-8"))
            self.assertEqual(len(wmem["history"]), 2)
            self.assertEqual(wmem["history"][0]["content"], "안녕 아키")
            self.assertTrue((wdir / "state" / "usage.json").is_file())
            self.assertTrue((wdir / "logs").is_dir())
            # 프리셋 폴더는 전혀 바뀌지 않음(읽기 전용 계약)
            self.assertEqual(_dir_digest(presets / "aki"), before_aki)
            pmem = json.loads((presets / "aki" / "memory" / "memory.json").read_text(encoding="utf-8"))
            self.assertEqual(pmem["history"], [])

            # 빈 메시지 400 · emotion/speak-test
            self.assertEqual(wc.post("/api/chat", json={"text": "   "}).status_code, 400)
            self.assertEqual(wc.post("/api/emotion", json={"emotion": "happy"}).json()["ok"], True)
            st = wc.post("/api/speak-test", json={"text": "테스트입니다", "emotion": "happy"})
            self.assertEqual(st.status_code, 200)
            self.assertEqual(st.json()["tts_provider"], "silent")


# ---------------------------------------------------------------------------
# 4) Studio API (runtime.server.app + studio 라우터)
# ---------------------------------------------------------------------------


class TestV300StudioApi(unittest.TestCase):
    def test_studio_shell_presets_paint_and_auto_parts_flow(self):
        from runtime.server import app

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = tmp / "Presets"
            data_root = tmp / "data"
            env = {
                "AI_VTUBER_PRESETS_DIR": str(presets),
                "AI_VTUBER_DATA_DIR": str(data_root),
                "AI_VTUBER_PACKS_ROOT": "",
                "VTUBER_UI": "studio",
                "AI_VTUBER_PRODUCT": "studio",
            }
            with mock.patch.dict(os.environ, env):
                client = TestClient(app)
                # 셸 · 그리기 페이지
                root = client.get("/")
                self.assertEqual(root.status_code, 200)
                for token in ("AI-Character-Studio", "s-menubar", "workspaceTabs", "studio.js", "studio.css", "openPaintBtn", "studioAvatarCanvas", "bottomDock", "s-statusbar"):
                    self.assertIn(token, root.text)
                paint_page = client.get("/paint")
                self.assertEqual(paint_page.status_code, 200)
                for token in ("colorWheel", "paletteSwatches", "layerList", "paint.js"):
                    self.assertIn(token, paint_page.text)
                self.assertIn("AI 버튜버 제작 툴", client.get("/legacy").text)

                sess = client.get("/api/studio/session").json()
                self.assertTrue(sess["ok"])
                self.assertEqual(sess["version"], "3.0.2")
                self.assertEqual(sess["product"], "studio")
                self.assertEqual(Path(sess["presets_dir"]), presets.resolve())
                self.assertIn("krita", sess["editors"])

                # 시드 → 열기
                seed = client.post("/api/studio/presets/seed", json={}).json()
                self.assertTrue(seed["seeded"])
                opened = client.post("/api/studio/presets/open", json={"preset_id": "aki"}).json()
                self.assertTrue(opened["ok"])
                self.assertEqual(opened["preset_id"], "aki")
                self.assertFalse(opened["dirty"])
                self.assertTrue(opened["parts_status"]["has_cut_pack"])
                self.assertEqual(opened["appearance"]["cut_parts_mapping"]["eyes_open"], "common-face-eyes/02_01.png")
                # 팩 이미지 URL은 /preset-assets/aki/…, 실제 서빙 확인
                files = opened["pack"]["parts_status"]["files"]
                url = files[opened["appearance"]["cut_parts_mapping"]["head_base"]]
                self.assertTrue(url.startswith("/preset-assets/aki/"))
                r = client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.content[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(client.get("/preset-assets/aki/brain/brain.json").status_code, 403)
                self.assertEqual(client.get("/preset-assets/aki/../mint/preset.json").status_code, 403)

                # 외형 수정 저장(스테이징 → 원자 교체 + 백업)
                r = client.post("/api/studio/presets/save", json={
                    "preset_id": "aki",
                    "edits": {
                        "name": "아키 (수정)",
                        "description": "v3 저장 테스트",
                        "wake_phrases": "아키야, 아키",
                        "tags": "기본, 2D, 테스트",
                        "appearance": {"eyeSize": 1.2, "mouthSize": 0.95, "headTilt": 3, "blinkRate": 4.2},
                        "character": {"display_name": "아키", "speech_style": "해요체", "persona_prompt": "테스트 성격", "safety_rules": "안전", "forbidden": "욕설, 비밀"},
                        "brain": {"provider": "ollama", "ollama_url": "http://127.0.0.1:11434", "model": "qwen2.5:7b", "api_key_env": "VTUBER_API_KEY", "daily_call_limit": 30},
                        "voice": {"provider": "edge_tts", "model": "ko-KR-SunHiNeural", "rate": 1.1, "local_endpoint": "http://127.0.0.1:9880"},
                        "memory": {"summary": "요약 갱신", "clear_history": True},
                        "knowledge_docs": [{"title": "공지.md", "content": "공지 내용"}],
                    },
                })
                self.assertEqual(r.status_code, 200, r.text)
                body = r.json()
                self.assertTrue(body["ok"])
                self.assertFalse(body["dirty"])
                saved_mf = json.loads((presets / "aki" / "preset.json").read_text(encoding="utf-8"))
                self.assertEqual(saved_mf["name"], "아키 (수정)")
                self.assertEqual(saved_mf["wake_phrases"], ["아키야", "아키"])
                self.assertEqual(saved_mf["tags"], ["기본", "2D", "테스트"])
                self.assertEqual(saved_mf["knowledge_docs"][0]["title"], "공지.md")
                saved_rig = json.loads((presets / "aki" / "appearance" / "rigging.json").read_text(encoding="utf-8"))
                self.assertAlmostEqual(saved_rig["eyeSize"], 1.2)
                self.assertAlmostEqual(saved_rig["headTilt"], 3.0)
                saved_char = json.loads((presets / "aki" / "brain" / "character.json").read_text(encoding="utf-8"))
                self.assertEqual(saved_char["forbidden"], ["욕설", "비밀"])
                self.assertTrue((presets / ".backup" / "aki" / "preset.json").is_file())
                self.assertEqual(list(presets.glob(".staging-*")), [])
                # 저장본 해시 검증 통과
                preset_store.load_preset("aki", presets, verify_files=True)
                # 원시 키 필드/시크릿은 거부
                bad = client.post("/api/studio/presets/save", json={"preset_id": "aki", "edits": {"brain": {"api_key": "sk-should-not-save"}}})
                self.assertEqual(bad.status_code, 400)

                # 새 프리셋 생성(복제) → 저장
                created = client.post("/api/studio/presets/create", json={"preset_id": "mint", "name": "민트", "clone_from": "aki"})
                self.assertEqual(created.status_code, 200, created.text)
                cb = created.json()
                self.assertTrue(cb["created"])
                self.assertEqual(cb["preset"]["name"], "민트")
                self.assertEqual(cb["memory"]["history"], [])
                r = client.post("/api/studio/presets/save", json={"preset_id": "mint", "edits": {"appearance": {"eyeSize": 1.1}}})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertTrue((presets / "mint" / "preset.json").is_file())
                self.assertEqual({c["id"] for c in client.get("/api/studio/session").json()["presets"]}, {"aki", "mint"})
                # ID 충돌/경로 조작
                self.assertEqual(client.post("/api/studio/presets/create", json={"preset_id": "mint", "name": "x"}).status_code, 400)
                self.assertEqual(client.post("/api/studio/presets/create", json={"preset_id": "../x", "name": "x"}).status_code, 400)

                # v2.4.0 자동 파츠 기능이 작업 사본을 팩으로 인식 (Studio env AI_VTUBER_PACKS_ROOT=작업 사본 루트)
                info = client.get("/api/parts/auto/info?pack=mint")
                self.assertEqual(info.status_code, 200, info.text)
                self.assertEqual(len(info.json()["sheet_types"]), 5)
                chk = client.get("/api/studio/checklist?pack=mint")
                self.assertEqual(chk.status_code, 200, chk.text)
                self.assertIn("required_layers", chk.json())
                sheet_b64 = base64.b64encode(_make_eyes_sheet_png()).decode("ascii")
                up = client.post("/api/parts/auto/upload", json={"filename": "eyes_sheet.png", "data_base64": sheet_b64})
                self.assertEqual(up.status_code, 200, up.text)
                sp_res = client.post("/api/parts/auto/split", json={"pack_id": "mint", "source_path": up.json()["path"], "sheet_type": "auto"})
                self.assertEqual(sp_res.status_code, 200, sp_res.text)
                self.assertEqual(sp_res.json()["sheet_type"], "eyes")
                self.assertEqual(len(sp_res.json()["slots_assigned"]), 10)
                self.assertTrue((presets / ".studio-work" / "mint" / "appearance" / "parts" / "auto" / "eyes" / "eyes_open.png").is_file())
                # 컷 수 불일치 → 400, 아무것도 저장 안 함
                bad_sp = client.post("/api/parts/auto/split", json={"pack_id": "mint", "source_path": up.json()["path"], "sheet_type": "hair"})
                self.assertEqual(bad_sp.status_code, 400)
                self.assertEqual(bad_sp.json()["code"], "CELL_COUNT_MISMATCH")
                # 작업 사본에 반영된 뒤 저장 → Presets/mint 로 원자 저장
                self.assertEqual(client.post("/api/studio/presets/save", json={"preset_id": "mint"}).status_code, 200)
                saved_rig_mint = json.loads((presets / "mint" / "appearance" / "rigging.json").read_text(encoding="utf-8"))
                self.assertEqual(saved_rig_mint["cut_parts_mapping"]["eyes_open"], "auto/eyes/eyes_open.png")

                # 그리기 워크벤치 문서 로드 → PNG/레이어 저장 → Studio 반영
                doc = client.get("/api/studio/paint/doc?preset=mint&slot=mouth_A")
                self.assertEqual(doc.status_code, 200, doc.text)
                dj = doc.json()
                self.assertEqual(dj["slot"], "mouth_A")
                self.assertGreater(dj["canvas"]["width"], 0)
                self.assertEqual(len(dj["layers"]), 1)
                self.assertTrue(dj["layers"][0]["url"].startswith("/preset-assets/mint/"))
                self.assertEqual(client.get(dj["layers"][0]["url"]).status_code, 200)

                comp_b64 = _make_png_b64(64, 40, (30, 120, 220, 255))
                lay1 = _make_png_b64(64, 40, (220, 60, 90, 180))
                paint_body = {
                    "preset": "mint", "slot": "mouth_A", "apply": True, "composite_png_base64": comp_b64,
                    "layers": [
                        {"id": "base", "name": "원본", "visible": True, "opacity": 1.0, "blend": "normal", "png_base64": lay1},
                        {"id": "shade", "name": "음영", "visible": True, "opacity": 0.5, "blend": "multiply", "alphaLock": True, "clipping": True, "png_base64": _make_png_b64(64, 40, (0, 0, 0, 90))},
                    ],
                }
                r = client.post("/api/studio/paint/save", json=paint_body)
                self.assertEqual(r.status_code, 200, r.text)
                pj = r.json()
                self.assertTrue(pj["applied"])
                self.assertEqual(pj["layer_count"], 2)
                self.assertTrue(pj["pack"]["parts_status"]["files"].get("painted/mouth_A.png"))
                wmint = presets / ".studio-work" / "mint"
                self.assertTrue((wmint / "appearance" / "parts" / "painted" / "mouth_A.png").is_file())
                self.assertTrue((wmint / "appearance" / "paint" / "mouth_A.json").is_file())
                self.assertEqual((wmint / "appearance" / "paint" / "mouth_A" / "shade.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
                rig_after_paint = json.loads((wmint / "appearance" / "rigging.json").read_text(encoding="utf-8"))
                self.assertEqual(rig_after_paint["cut_parts_mapping"]["mouth_A"], "painted/mouth_A.png")
                # 저장된 문서를 다시 열면 레이어 2개 복원
                doc2 = client.get("/api/studio/paint/doc?preset=mint&slot=mouth_A").json()
                self.assertTrue(doc2["doc_saved"])
                self.assertEqual([l["id"] for l in doc2["layers"]], ["base", "shade"])
                self.assertEqual(doc2["layers"][1]["blend"], "multiply")
                self.assertTrue(doc2["layers"][1]["clipping"] and doc2["layers"][1]["alphaLock"])
                # 반영된 파츠 URL 실제 서빙
                painted_url = pj["pack"]["parts_status"]["files"]["painted/mouth_A.png"].split("?")[0]
                self.assertEqual(client.get(painted_url).status_code, 200)
                # apply=false(레이어만 저장) 는 파츠 매핑을 건드리지 않음
                r2 = client.post("/api/studio/paint/save", json={**paint_body, "apply": False})
                self.assertEqual(r2.status_code, 200)
                self.assertFalse(r2.json()["applied"])
                # 잘못된 슬롯/빈 PNG
                self.assertEqual(client.post("/api/studio/paint/save", json={**paint_body, "slot": "not_a_slot"}).status_code, 400)
                self.assertEqual(client.post("/api/studio/paint/save", json={**paint_body, "layers": [{"id": "a", "png_base64": ""}]}).status_code, 400)
                self.assertEqual(client.post("/api/studio/paint/save", json={**paint_body, "layers": [{"id": "a", "png_base64": base64.b64encode(b"notpng").decode()}]}).status_code, 400)

    def test_studio_psd_watch_reload_api_and_external_editor_guidance(self):
        from runtime.server import app

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = tmp / "Presets"
            data_root = tmp / "data"
            env = {
                "AI_VTUBER_PRESETS_DIR": str(presets),
                "AI_VTUBER_DATA_DIR": str(data_root),
                "AI_VTUBER_PACKS_ROOT": "",
                "VTUBER_UI": "studio",
                "AI_VTUBER_PRODUCT": "studio",
            }
            with mock.patch.dict(os.environ, env):
                client = TestClient(app)
                preset_store.seed_default_preset(presets)
                self.assertEqual(client.post("/api/studio/presets/open", json={"preset_id": "aki"}).status_code, 200)
                psd_path = tmp / "aki_art.psd"
                w, h = 32, 24
                psd_bytes = build_test_psd([
                    {"name": "그룹끝", "divider": 3},
                    {"name": "mouth_A", "rgba": _solid_rgba(w, h, (200, 40, 60, 255))},
                    {"name": "mouth_X", "rgba": _solid_rgba(w, h, (120, 30, 50, 255))},
                    {"name": "@mouth", "divider": 1},
                    {"name": "hair_front", "rgba": _solid_rgba(w, h, (220, 220, 240, 255))},
                    {"name": "eyes_open", "rgba": _solid_rgba(w, h, (30, 60, 220, 255))},
                    {"name": "메모 레이어", "rgba": _solid_rgba(w, h, (0, 0, 0, 0))},
                ], w, h)
                psd_path.write_bytes(psd_bytes)

                st = client.get("/api/studio/psd/status?preset=aki").json()
                self.assertTrue(st["ok"])
                self.assertEqual(st["preset_id"], "aki")
                self.assertIn("krita", st["editors"])
                # 감시 등록(auto=false → 기준선만 기록)
                r = client.post("/api/studio/psd/watch", json={"preset_id": "aki", "path": str(psd_path), "auto": False})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(Path(r.json()["status"]["path"]), psd_path.resolve())
                # 지금 다시 읽기 → 레이어 매핑 반영(그룹 이름 '@mouth' 는 자식보다 무시? 자식 이름 우선)
                r = client.post("/api/studio/psd/reload", json={"preset_id": "aki"})
                self.assertEqual(r.status_code, 200, r.text)
                rj = r.json()
                self.assertEqual(sorted(rj["applied_slots"]), ["eyes_open", "hair_front", "mouth_A", "mouth_X"])
                self.assertIn("메모 레이어", rj["unmapped_layers"])
                self.assertEqual(rj["layer_count"], 5)
                work_aki = presets / ".studio-work" / "aki"
                self.assertEqual((work_aki / "appearance" / "parts" / "psd" / "mouth_A.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
                rig = json.loads((work_aki / "appearance" / "rigging.json").read_text(encoding="utf-8"))
                self.assertEqual(rig["cut_parts_mapping"]["mouth_A"], "psd/mouth_A.png")
                self.assertEqual(rig["cut_parts_mapping"]["eyes_open"], "psd/eyes_open.png")
                # PSD 로 추출된 PNG 크기 = 레이어 경계(32×24)
                with Image.open(work_aki / "appearance" / "parts" / "psd" / "mouth_A.png") as im:
                    self.assertEqual(im.size, (32, 24))
                    self.assertEqual(im.getpixel((5, 5)), (200, 40, 60, 255))
                # 팩에도 즉시 반영
                files = rj["pack"]["parts_status"]["files"]
                self.assertTrue(files.get("psd/mouth_A.png", "").startswith("/preset-assets/aki/appearance/parts/psd/mouth_A.png"))

                # 외부 그림툴: 표준 설치 경로에서 감지되지 않으면 가짜 실행 없이 안내
                with mock.patch("studio.psd_watch.detect_external_editors", return_value={"krita": {"found": False, "path": "", "download_url": "https://krita.org/en/download/"}, "csp": {"found": False, "path": "", "note": "미감지"}}):
                    oe = client.post("/api/studio/psd/open-external", json={"preset_id": "aki", "app": "krita", "path": str(psd_path)})
                    self.assertEqual(oe.status_code, 200)
                    self.assertFalse(oe.json()["ok"])
                    self.assertEqual(oe.json()["code"], "NOT_INSTALLED")
                    self.assertIn("Krita", oe.json()["message"])
                # 감지되는 상황이라면 Popen 은 shell=False 로만 실행
                with mock.patch("studio.psd_watch.detect_external_editors", return_value={"krita": {"found": True, "path": "/usr/bin/krita", "download_url": ""}, "csp": {"found": False, "path": "", "note": ""}}), \
                     mock.patch("studio.psd_watch.subprocess.Popen") as popen:
                    oe2 = client.post("/api/studio/psd/open-external", json={"preset_id": "aki", "app": "krita", "path": str(psd_path)})
                    self.assertTrue(oe2.json()["ok"])
                    args, kwargs = popen.call_args
                    self.assertEqual(args[0][0], "/usr/bin/krita")
                    self.assertEqual(args[0][1], str(psd_path))
                    self.assertIs(kwargs["shell"], False)
                # 잘못된 경로 확장자
                r_bad = client.post("/api/studio/psd/watch", json={"preset_id": "aki", "path": str(tmp / "x.txt"), "auto": True})
                self.assertEqual(r_bad.status_code, 400)
                # 중지
                self.assertEqual(client.post("/api/studio/psd/stop", json={"preset_id": "aki"}).json()["ok"], True)

            # 감시자 종료 보장
            from studio.studio_api import _WATCHERS
            for w in list(_WATCHERS.values()):
                try:
                    w.stop()
                except Exception:
                    pass
            _WATCHERS.clear()


class TestV300PsdParserAndWatcher(unittest.TestCase):
    def test_parse_psd_raw_rle_groups_and_unicode_names(self):
        w, h = 16, 12
        rgba = bytes([255, 128, 0, 255]) * (w * h)
        for rle in (False, True):
            data = build_test_psd([
                {"name": "그룹끝", "divider": 3},
                {"name": "eyes_open", "rgba": rgba},
                {"name": "그룹헤더", "divider": 1},
                {"name": "hair_front", "rgba": bytes([10, 20, 30, 128]) * (w * h), "flags": 0x04},
            ], w, h, rle=rle)
            parsed = psd_watch.parse_psd_layers(_write_tmp_bytes(self, data))
            self.assertEqual(parsed["width"], w)
            self.assertEqual(parsed["height"], h)
            pixels = [l for l in parsed["layers"] if not l["is_group"] and not l["is_group_end"]]
            self.assertEqual([p["name"] for p in pixels], ["eyes_open", "hair_front"])
            self.assertEqual(pixels[0]["group"], "그룹헤더")
            self.assertEqual(pixels[1]["group"], "")
            with Image.open(io.BytesIO(pixels[0]["png"])) as im:
                self.assertEqual(im.size, (w, h))
                self.assertEqual(im.getpixel((3, 3)), (255, 128, 0, 255))
            with Image.open(io.BytesIO(pixels[1]["png"])) as im:
                self.assertEqual(im.getpixel((3, 3)), (10, 20, 30, 128))

    def test_parse_psd_rejects_non_psd_and_bad_signature(self):
        p = _write_tmp_bytes(self, b"not a psd file at all ........................")
        with self.assertRaises(psd_watch.PsdError) as ctx:
            psd_watch.parse_psd_layers(p)
        self.assertEqual(ctx.exception.code, "INVALID_PSD")
        with self.assertRaises(psd_watch.PsdError) as ctx2:
            psd_watch.parse_psd_layers(p.with_name("missing.psd"))
        self.assertEqual(ctx2.exception.code, "NOT_FOUND")

    def test_map_layer_name_to_slot_aliases(self):
        cases = {
            "eyes_open": "eyes_open", "Eye Open": "eyes_open", "eye_open": "eyes_open", "@mouth_A": "mouth_A",
            "mouth closed": "mouth_X", "hair-front": "hair_front", "bangs": "hair_front", "face base": "head_base",
            "headBase": "head_base", "part_hair_back": "hair_back", "blush_shy": "blush_shy", "anger_mark": "anger_mark",
        }
        for raw, slot in cases.items():
            self.assertEqual(psd_watch.map_layer_name_to_slot(raw), slot, raw)
        self.assertEqual(psd_watch.map_layer_name_to_slot("메모 레이어"), "")
        self.assertEqual(psd_watch.map_layer_name_to_slot("무명", group="@hair_front"), "hair_front")

    def test_watcher_stable_poll_apply_ignore_temp_and_keep_last_good(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            presets = tmp / "Presets"
            preset_store.seed_default_preset(presets)
            work = preset_store.open_work_copy("aki", presets)
            psd_path = tmp / "aki.psd"
            w, h = 16, 12
            events = []
            watcher = psd_watch.PsdWatcher("aki", psd_path, presets_dir=str(presets / ".studio-work"), interval_sec=0.05, stable_polls=2, on_change=events.append)
            # 1) 첫 저장: 같은 mtime/size 상태가 2회 연속 확인되어야 반영
            psd_path.write_bytes(build_test_psd([{"name": "eyes_open", "rgba": _solid_rgba(w, h, (1, 2, 3, 255))}], w, h))
            self.assertIsNone(watcher.poll_once())  # 첫 폴링 → 저장 진행 중일 수 있어 보류
            ev = watcher.poll_once()                # 두 번째 동일 상태 → 반영
            self.assertIsNotNone(ev)
            self.assertEqual(ev["applied_slots"], ["eyes_open"])
            self.assertEqual(len(events), 1)
            self.assertEqual(json.loads((work / "appearance" / "rigging.json").read_text(encoding="utf-8"))["cut_parts_mapping"]["eyes_open"], "psd/eyes_open.png")
            # 변화 없으면 아무 일 없음
            self.assertIsNone(watcher.poll_once())
            self.assertIsNone(watcher.poll_once())

            # 2) 내용 변경(크기 다르게) → 다시 2회 폴링 후 반영
            psd_path.write_bytes(build_test_psd([{"name": "eyes_open", "rgba": _solid_rgba(w, h, (9, 9, 9, 255))}, {"name": "hair_top", "rgba": _solid_rgba(w, h, (7, 7, 7, 255))}], w, h))
            self.assertIsNone(watcher.poll_once())
            ev2 = watcher.poll_once()
            self.assertIsNotNone(ev2)
            self.assertEqual(sorted(ev2["applied_slots"]), ["eyes_open", "hair_top"])
            self.assertEqual(len(events), 2)

            # 3) 손상 PSD 저장 → 오류 기록, 마지막 정상본 유지(매핑 변경 없음)
            good_png = (work / "appearance" / "parts" / "psd" / "eyes_open.png").read_bytes()
            psd_path.write_bytes(b"8BPS" + b"\x00" * 10)  # 잘린 파일
            watcher.poll_once(); watcher.poll_once()
            st = watcher.status()
            self.assertIn("INVALID_PSD", st["last_error"])
            self.assertEqual((work / "appearance" / "parts" / "psd" / "eyes_open.png").read_bytes(), good_png)
            self.assertEqual(len(events), 2)

            # 4) 임시/잠금 파일명은 무시
            tmp_psd = tmp / "~$aki.psd"
            tmp_psd.write_bytes(build_test_psd([{"name": "eyes_open", "rgba": _solid_rgba(w, h)}], w, h))
            watcher.set_path(tmp_psd)
            self.assertIsNone(watcher.poll_once())
            self.assertIsNone(watcher.poll_once())

            # 5) 매핑 불가 레이어만 있는 PSD → NO_MAPPED_LAYERS 오류, 매핑 무변경
            watcher.set_path(psd_path)
            psd_path.write_bytes(build_test_psd([{"name": "그림", "rgba": _solid_rgba(w, h)}], w, h))
            watcher.poll_once(); watcher.poll_once()
            self.assertIn("NO_MAPPED_LAYERS", watcher.status()["last_error"])
            self.assertEqual(json.loads((work / "appearance" / "rigging.json").read_text(encoding="utf-8"))["cut_parts_mapping"]["eyes_open"], "psd/eyes_open.png")
            watcher.stop()


def _write_tmp_bytes(test: unittest.TestCase, data: bytes) -> Path:
    td = tempfile.mkdtemp(prefix="psdtest_")
    test.addCleanup(shutil.rmtree, td, True)
    p = Path(td) / "test.psd"
    p.write_bytes(data)
    return p


# ---------------------------------------------------------------------------
# 5) 진입점 무콘솔 안전성 · Runtime 번들 제외 계약 · 설치·프론트엔드 계약
# ---------------------------------------------------------------------------


def _load_entry_module(name: str, filename: str):
    path = ROOT_DIR / filename
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class TestV300EntryPointsAndPackaging(unittest.TestCase):
    def _ast_check_entry(self, filename: str):
        src = (ROOT_DIR / filename).read_text(encoding="utf-8")
        tree = ast.parse(src)
        ensure_fn = next((n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_ensure_std_streams"), None)
        self.assertIsNotNone(ensure_fn, f"{filename}: _ensure_std_streams 없음")
        fn_src = ast.get_source_segment(src, ensure_fn) or ""
        self.assertIn("os.devnull", fn_src)
        self.assertIn('encoding="utf-8"', fn_src)
        main_fn = next((n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "main"), None)
        self.assertIsNotNone(main_fn, f"{filename}: main 없음")
        first = main_fn.body[0]
        self.assertTrue(isinstance(first, ast.Expr) and isinstance(first.value, ast.Call) and isinstance(first.value.func, ast.Name) and first.value.func.id == "_ensure_std_streams",
                        f"{filename}: main() 첫 문장이 _ensure_std_streams() 여야 합니다")
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "Config" and isinstance(n.func.value, ast.Name) and n.func.value.id == "uvicorn"]
        self.assertTrue(calls, f"{filename}: uvicorn.Config 호출 없음")
        for call in calls:
            kw = {k.arg: k.value for k in call.keywords}
            self.assertIn("log_config", kw)
            self.assertIsInstance(kw["log_config"], ast.Constant)
            self.assertIsNone(kw["log_config"].value)
            self.assertIn("access_log", kw)
            self.assertIsInstance(kw["access_log"], ast.Constant)
            self.assertIs(kw["access_log"].value, False)

    def test_both_entry_points_noconsole_safety_and_stream_redirect(self):
        for fname in ("launch_runtime.pyw", "launch_studio.pyw"):
            self._ast_check_entry(fname)
        orig_out, orig_err = sys.stdout, sys.stderr
        orig_cwd = os.getcwd()
        created = []
        try:
            mod = _load_entry_module("launch_runtime_v300_test", "launch_runtime.pyw")
            sys.stdout = None; sys.stderr = None
            mod._ensure_std_streams()
            self.assertIsNotNone(sys.stdout); self.assertIsNotNone(sys.stderr)
            self.assertEqual(getattr(sys.stdout, "encoding", "").lower().replace("-", ""), "utf8")
            sys.stdout.write("noconsole ok\n"); sys.stderr.write("noconsole ok\n")
            created = [sys.stdout, sys.stderr]
            parsed = mod.parse_launch_args(["--preset", "aki", "--minimized", "--worker", "mint", "--port", "18123", "--wake-active"])
            self.assertEqual(parsed.preset, "aki"); self.assertTrue(parsed.minimized); self.assertEqual(parsed.worker, "mint")
            self.assertEqual(parsed.port, 18123); self.assertTrue(parsed.wake_active)
            self.assertEqual(mod.parse_launch_args(["--preset", "../evil"]).preset, "")  # 경로 조작 프리셋은 무시
        finally:
            sys.stdout, sys.stderr = orig_out, orig_err
            os.chdir(orig_cwd)
            for s in created:
                try: s.close()
                except Exception: pass
        orig_cwd = os.getcwd()
        try:
            mod2 = _load_entry_module("launch_studio_v300_test", "launch_studio.pyw")
            parsed2 = mod2.parse_launch_args(["--preset", "mint", "--port", "8777", "--paint-slot", "eyes_open"])
            self.assertEqual(parsed2.preset, "mint"); self.assertEqual(parsed2.port, 8777); self.assertEqual(parsed2.paint_slot, "eyes_open")
            self.assertEqual(mod2.parse_launch_args(["--preset", "../../x"]).preset, "")
        finally:
            os.chdir(orig_cwd)

    def test_runtime_import_graph_excludes_pipeline_and_studio(self):
        code = (
            "import sys; import runtime.runtime_server, runtime.worker_manager, runtime.autostart, runtime.updater, runtime.preset_loader, runtime.tts_engine, runtime.brain_router, runtime.lipsync, runtime.hardware, runtime.paths; "
            "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('pipeline', 'studio')); "
            "print('BAD=' + ','.join(bad)); sys.exit(1 if bad else 0)"
        )
        proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT_DIR), capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("BAD=", proc.stdout)

    def test_pyinstaller_specs_runtime_excludes_studio_and_pipeline(self):
        runtime_spec = (ROOT_DIR / "build_runtime.spec").read_text(encoding="utf-8")
        studio_spec = (ROOT_DIR / "build_studio.spec").read_text(encoding="utf-8")
        runtime_analysis = runtime_spec[runtime_spec.index("a = Analysis("):runtime_spec.index("pyz = PYZ")]
        studio_analysis = studio_spec[studio_spec.index("a = Analysis("):studio_spec.index("pyz = PYZ")]
        self.assertIn('["launch_runtime.pyw"]', runtime_analysis)
        self.assertIn('name="AI-Agent-Runtime"', runtime_spec)
        self.assertIn("console=False", runtime_spec)
        for needed in ("runtime/frontend/runtime.html", "runtime/frontend/runtime.js", "runtime/frontend/runtime.css", "runtime/frontend/obs.html", "runtime/frontend/avatar.js", "seed/aki", '"runtime.runtime_server"', '"shared.preset_store"', '"runtime.server"'):
            self.assertIn(needed, runtime_analysis)
        for forbidden in ("pipeline.auto_parts", "pipeline.psd_prep", "pipeline.live2d_bridge", "studio.studio_api", "studio.psd_watch", "studio.html", "studio.js", "paint.html", "paint.js", "studio_editor.js", "index.html", "app.js", '"launch_studio.pyw"'):
            self.assertNotIn(forbidden, runtime_analysis)
        runtime_excludes = runtime_analysis[runtime_analysis.index("excludes=["):]
        for excluded in ('"pipeline"', '"studio"', '"runtime.server"', '"runtime.pack_loader"', '"runtime.presets"', '"check_env"'):
            self.assertIn(excluded, runtime_excludes)
        self.assertIn('["launch_studio.pyw"]', studio_analysis)
        self.assertIn('name="AI-Character-Studio"', studio_spec)
        self.assertIn("console=False", studio_spec)
        for needed in ("runtime/frontend", "seed/aki", '"runtime.server"', '"studio.studio_api"', '"studio.psd_watch"', '"pipeline.auto_parts"', '"pipeline.psd_prep"', '"pipeline.live2d_bridge"'):
            self.assertIn(needed, studio_analysis)
        # Live2D Cubism Core 바이너리를 번들하지 않는다
        for spec in (runtime_spec, studio_spec):
            self.assertNotIn("Live2DCubismCore", spec)
            self.assertNotIn(".dll", spec)

    def test_installer_scripts_contract(self):
        suite = ROOT_DIR / "installer" / "setup_suite.iss"
        runtime = ROOT_DIR / "installer" / "setup_runtime.iss"
        for p in (suite, runtime):
            raw = p.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), p.name)  # UTF-8 BOM
        s = suite.read_text(encoding="utf-8-sig")
        for token in (
            "AI-VTuber-Tool-Setup-v{#AppVersion}", "AI-Character-Studio.exe", "AI-Agent-Runtime.exe",
            "PrivilegesRequired=lowest", "Programs\\AI-Character-Studio", "Programs\\AI-Agent-Runtime",
            "seed\\aki", "onlyifdoesntexist", "uninsneveruninstall", "preset.json", "[UninstallDelete]",
            "desktopicon", "components.json", "AI-VTuber-Tool\\Presets",
        ):
            self.assertIn(token, s, token)
        uninstall_block = s.split("[UninstallDelete]")[1].split("[Code]")[0]
        self.assertNotIn("Presets", uninstall_block.replace("Presets 와 Runtime", "").replace("%LOCALAPPDATA%\\AI-VTuber-Tool\\Presets 와", ""))
        # UninstallDelete 줄 자체에는 Presets 경로가 없어야 한다(보존)
        for line in uninstall_block.splitlines():
            if line.strip().startswith("Type:"):
                self.assertNotIn("Presets", line)
        r = runtime.read_text(encoding="utf-8-sig")
        for token in (
            "AI-Agent-Runtime-Setup-v{#AppVersion}", "DefaultDirName={localappdata}\\Programs\\AI-Agent-Runtime",
            "PrivilegesRequired=lowest", "seed\\aki", "onlyifdoesntexist", "uninsneveruninstall", "[UninstallDelete]", "components.json",
        ):
            self.assertIn(token, r, token)
        self.assertNotIn("AI-Character-Studio.exe", r)

    def test_v3_frontend_static_contracts(self):
        fe = ROOT_DIR / "runtime" / "frontend"
        studio_html = (fe / "studio.html").read_text(encoding="utf-8")
        studio_js = (fe / "studio.js").read_text(encoding="utf-8")
        studio_css = (fe / "studio.css").read_text(encoding="utf-8")
        for token in ("s-menubar", "s-menus", "s-commandbar", "workspaceTabs", "s-dock s-left", "s-dock s-right", "s-viewport", "bottomDock", "s-statusbar", "openPaintBtn", "studioAvatarCanvas", "autoPartsCard", "studioChecklistBox", "live2dRigCard", "psdPathInput", "psdWatchBtn", "avatar.js", "studio.js"):
            self.assertIn(token, studio_html, token)
        # v2.4.0 기능 UI 유지
        for token in ("autoPartsSheetFile", "autoPartsSplitBtn", "autoPartsGenerateBtn", "autoPartsImportBtn", "autoPartsApiStatus", "savePresetBtn", "brain-provider", "voice-provider", "wizardStartInstallBtn", "consentCheck1", "recheckEnvBtn", "checkUpdateBtn"):
            self.assertIn(token, studio_html, token)
        for token in ("open_paint_window", "window.open", "/paint?preset=", "/api/studio/presets/save", "/api/studio/presets/open", "/api/studio/psd/watch", "/api/studio/psd/reload", "/api/parts/auto/split", "/api/pipeline/rig/start", "/obs?pack=", "cacheBustPack", "AvatarRenderer"):
            self.assertIn(token, studio_js, token)
        self.assertNotIn(".innerHTML = `<b>${esc", studio_js)
        self.assertIn("esc(", studio_js)
        self.assertIn(".s-main", studio_css)

        paint_html = (fe / "paint.html").read_text(encoding="utf-8")
        paint_js = (fe / "paint.js").read_text(encoding="utf-8")
        for token in ("colorWheel", "paletteSwatches", "recentSwatches", "layerList", "layerBlend", "layerOpacity", "brushSize", "brushOpacity", "brushHardness", "brushSpacing", "brushSmoothing", "usePressure", "symVBtn", "symHBtn", "undoBtn", "redoBtn", "applyStudioBtn", "slotSelect", "addLayerBtn", "delLayerBtn", "dupLayerBtn", "mergeDownBtn"):
            self.assertIn(token, paint_html, token)
        for token in ("pointerType", "pressure", "getCoalescedEvents", "alphaLock", "clipping", "multiply", "destination-out", "source-atop", "destination-in", "createRadialGradient", "pushHistory", "undo()", "redo()", "/api/studio/paint/save", "/api/studio/paint/doc", "toDataURL(\"image/png\")", "getImageData", "putImageData"):
            self.assertIn(token, paint_js, token)
        self.assertIn("Studio로 반영", paint_html)

        rt_html = (fe / "runtime.html").read_text(encoding="utf-8")
        rt_js = (fe / "runtime.js").read_text(encoding="utf-8")
        for token in ("cardsGrid", "resourceBar", "resourceModal", "settingsModal", "chatPanel", "previewFrame", "startSelectedBtn", "stopAllBtn", "autoEnabled", "settingsPresetsDir", "settingsOllama"):
            self.assertIn(token, rt_html, token)
        for token in ("/api/cards", "/api/workers/start", "/api/workers/switch", "/api/workers/start-many", "/api/workers/stop", "/api/workers/wake", "RESOURCE_WARNING", "/api/settings", "/api/autostart", "/api/workers/${encodeURIComponent(state.chatPreset)}/chat", "OBS 미리보기"):
            self.assertIn(token, rt_js, token)
        self.assertIn("esc(", rt_js)
        self.assertNotIn("innerHTML = text", rt_js)

        # obs.html 은 v3 워커의 /api/preset-pack 을 먼저 시도
        obs = (fe / "obs.html").read_text(encoding="utf-8")
        self.assertIn("/api/preset-pack", obs)

    def test_docs_and_notices_present(self):
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.0.0.md").is_file())
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.0.1.md").is_file())
        self.assertTrue((ROOT_DIR / "CHANGELOG_v3.0.2.md").is_file())
        notices = (ROOT_DIR / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("Live2D Cubism Core", notices)
        self.assertIn("포함·배포하지 않는다", notices)
        checklist = (ROOT_DIR / "TEST_CHECKLIST_5MIN.md").read_text(encoding="utf-8")
        self.assertIn("v3.0.2", checklist)
        self.assertIn("AI-Character-Studio", checklist)
        self.assertIn("AI-Agent-Runtime", checklist)
        readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("AI-Character-Studio", readme)
        self.assertIn("AI-Agent-Runtime", readme)


if __name__ == "__main__":
    unittest.main()
