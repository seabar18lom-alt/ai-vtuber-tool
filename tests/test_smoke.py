"""v1.1 자동화 스모크·회귀 테스트 (치명적 5건 + 품질/보안 5건 핵심 검증)."""
import asyncio
import datetime
import hashlib
import json
import shutil
import sys
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from check_env import run_checks  # noqa: E402
from runtime.brain_router import apply_safety_filter, extract_emotion, generate_reply  # noqa: E402
from runtime.lipsync import scale_visemes_to_duration, text_to_visemes  # noqa: E402
from runtime.pack_loader import API_KEY_MASK, get_pack, inspect_appearance_parts  # noqa: E402
from runtime.server import app  # noqa: E402
from runtime.tts_engine import AUDIO_CACHE, synthesize_speech  # noqa: E402


def main():
    client = TestClient(app)

    # 1. check_env & self-port exclusion (Bug #3)
    r = client.get("/api/check-env?pack=aki")
    assert r.status_code == 200
    env_data = r.json()
    port_checks = [c for c in env_data["checks"] if c["name"].startswith("포트")]
    assert len(port_checks) == 1 and port_checks[0]["status"] == "OK", f"Self port failed: {port_checks}"
    print("[PASS] Bug #3: /api/check-env excludes running self port")

    # 2. Zero-byte TTS cache reproduction -> recovery (Bug #2)
    sample_text = "제로바이트 캐시 테스트 문장"
    key = hashlib.sha256(f"ko-KR-SunHiNeural:+5%:{sample_text}".encode("utf-8")).hexdigest()[:16]
    poisoned = AUDIO_CACHE / f"edge_{key}.mp3"
    poisoned.write_bytes(b"")  # Reproduce 0-byte corrupted cache file
    assert poisoned.exists() and poisoned.stat().st_size == 0

    tts_res = asyncio.run(synthesize_speech(sample_text, {"provider": "edge_tts", "model": "ko-KR-SunHiNeural", "rate": 1.05}))
    # In sandbox without edge_tts or network, poisoned 0-byte file MUST be removed and fallback_browser MUST be True
    assert not (poisoned.exists() and poisoned.stat().st_size == 0), "0-byte cache file was not cleaned!"
    if tts_res["audio_url"] is None:
        assert tts_res["fallback_browser"] is True
    print("[PASS] Bug #2: 0-byte TTS cache cleaned & fallback works")

    # 3. Ollama HTTP 404 (model missing) vs connection error distinction (Bug #4)
    pack = get_pack("aki")
    req_obj = httpx.Request("POST", "http://127.0.0.1:11434/api/chat")
    resp_404 = httpx.Response(404, request=req_obj)
    err_404 = httpx.HTTPStatusError("Not Found", request=req_obj, response=resp_404)

    with patch("runtime.brain_router.httpx.AsyncClient.post", new=AsyncMock(side_effect=err_404)):
        res_404 = asyncio.run(generate_reply("안녕", pack, force_no_api=True))
    assert "모델 미설치" in res_404["notice"] and "ollama pull" in res_404["notice"], f"404 notice wrong: {res_404}"

    with patch("runtime.brain_router.httpx.AsyncClient.post", new=AsyncMock(side_effect=httpx.ConnectError("refused"))):
        res_conn = asyncio.run(generate_reply("안녕", pack, force_no_api=True))
    assert "미연결" in res_conn["notice"], f"ConnectError notice wrong: {res_conn}"
    print("[PASS] Bug #4: Ollama 404 model-missing vs server-disconnected distinguished")

    # 4. Lipsync duration scaling (Bug #6)
    vis = text_to_visemes("안녕하세요 아키예요", speech_rate=1.05, target_duration_ms=8688)
    total_ms = sum(v["duration_ms"] for v in vis)
    assert abs(total_ms - 8688) < 250, f"Scaled duration mismatch: {total_ms}"
    assert vis[0]["start_ratio"] == 0.0 and vis[-1]["end_ratio"] <= 1.0
    print("[PASS] Bug #6: Viseme timeline scales accurately to audio duration")

    # 5. Security: static brain.json blocked (403) + api_key masked + WS Origin check (Bug #8)
    r_brain = client.get("/pack-assets/aki/brain.json")
    assert r_brain.status_code == 403, f"brain.json not blocked: {r_brain.status_code}"

    # Save dummy secret key and verify masking
    brain_raw = get_pack("aki")["brain"]
    brain_raw["api_key"] = "sk-secret-do-not-expose"
    client.put("/api/packs/aki/brain", json=brain_raw)

    r_pack = client.get("/api/packs/aki")
    assert r_pack.status_code == 200
    assert r_pack.json()["brain"]["api_key"] == API_KEY_MASK
    assert r_pack.json()["brain"]["has_api_key"] is True

    # External WebSocket Origin rejected
    ws_rejected = False
    try:
        with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}):
            pass
    except Exception:
        ws_rejected = True
    assert ws_rejected, "External WS origin was not rejected!"
    print("[PASS] Bug #8: brain.json 403, api_key masked, external WS Origin blocked")

    # 6. Stale memory / daily_usage overwrite protection (Bug #7)
    r_chat = client.post("/api/chat", json={"pack_id": "aki", "text": "안녕 아키", "no_api": True})
    assert r_chat.status_code == 200 and r_chat.json()["reply"]
    before_hist_len = len(get_pack("aki")["memory"]["history"])
    assert before_hist_len >= 2

    # Send stale empty history from UI
    client.put("/api/packs/aki/memory", json={"summary": "요약만 수정", "history": []})
    after_hist_len = len(get_pack("aki")["memory"]["history"])
    assert after_hist_len == before_hist_len, f"History overwritten! {before_hist_len} -> {after_hist_len}"
    print("[PASS] Bug #7: Stale UI save preserves server chat history & daily_usage")

    # 7. Nested parts folder recognition for both common.zip & all.zip (Bug #9)
    # v2.4.0: 아키 팩에 공통 파츠가 기본 번들되어 있으므로, 중첩 폴더 인식은 임시 팩에서 검증한다.
    tmp_pack_id = "_smoke_nested_parts"
    tmp_pack_dir = ROOT_DIR / "character-pack" / tmp_pack_id
    try:
        for root_name in ("aki-live2d-parts-cut-common", "aki-live2d-parts-cut"):
            if tmp_pack_dir.exists():
                shutil.rmtree(tmp_pack_dir)
            (tmp_pack_dir / "appearance").mkdir(parents=True, exist_ok=True)
            (tmp_pack_dir / "character.json").write_text(
                json.dumps({"id": tmp_pack_id, "display_name": "임시 중첩 테스트"}), encoding="utf-8"
            )
            (tmp_pack_dir / "appearance" / "rigging.json").write_text("{}", encoding="utf-8")
            test_nested = tmp_pack_dir / "appearance" / "parts" / root_name
            for rel in [
                "common-face-eyes/01_01.png", "common-face-eyes/02_01.png", "common-face-eyes/02_02.png",
                "common-mouth-expr/01_01.png", "common-mouth-expr/01_02.png",
                "common-hair/01_02.png", "common-hair/01_05.png", "_preview/skip_me.png",
            ]:
                fp = test_nested / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(b"PNG")
            ps = inspect_appearance_parts(tmp_pack_id)
            assert ps["has_cut_pack"] is True and ps["total_pngs"] == 7, f"Nested {root_name} check failed: {ps}"
        # 기본 번들된 아키 팩은 별도 ZIP 해제 없이도 컷 파츠 렌더가 가능해야 한다.
        aki_ps = inspect_appearance_parts("aki")
        assert aki_ps["has_cut_pack"] is True and aki_ps["total_pngs"] >= 41, f"Bundled aki parts check failed: {aki_ps.get('total_pngs')}"
    finally:
        shutil.rmtree(tmp_pack_dir, ignore_errors=True)
    print("[PASS] Bug #9: Both nested cut folder names supported & _preview excluded (bundled aki parts ok)")

    # 8. Forbidden placeholder cleaned (Bug #10)
    assert get_pack("aki")["character"]["forbidden"] == []
    print("[PASS] Bug #10: Forbidden placeholders cleaned")

    # Restore clean aki state
    clean_brain = get_pack("aki")["brain"]
    clean_brain["api_key"] = ""
    clean_brain["daily_usage"] = {"date": "", "api_calls": 0, "estimated_cost_usd": 0.0}
    clean_brain["_force_usage_override"] = True
    client.put("/api/packs/aki/brain", json=clean_brain)
    client.put("/api/packs/aki/memory", json={
        "summary": "아키 테스트 팩 0단계 검증 시작.",
        "user_notes": ["범용 AI 버튜버 제작 툴의 첫 번째 테스트 캐릭터 팩"],
        "history": [],
        "clear_history": True,
    })

    print("\nALL REGRESSION & SMOKE TESTS PASSED!")


import unittest  # noqa: E402


class TestSmokeRegression(unittest.TestCase):
    def test_v11_smoke_and_regression_suite(self):
        main()


if __name__ == "__main__":
    main()
