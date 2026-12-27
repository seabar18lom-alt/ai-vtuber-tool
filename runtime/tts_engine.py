"""무료 TTS 엔진 어댑터 (Bug #2 fixed: 0바이트 캐시 방지, .part 임시 파일 + atomic rename + 크기>0 검증)."""
import hashlib
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict

import httpx

from runtime.paths import resolve_app_dir

ROOT_DIR = resolve_app_dir()
AUDIO_CACHE = ROOT_DIR / "logs" / "tts_cache"
AUDIO_CACHE.mkdir(parents=True, exist_ok=True)
logger = logging.getLogger("vtuber.tts")


def audio_cache_dir() -> Path:
    """TTS 캐시 폴더. Runtime 워커는 VTUBER_TTS_CACHE_DIR 로 워커 전용 캐시를 격리한다."""
    env = os.environ.get("VTUBER_TTS_CACHE_DIR", "").strip()
    if env:
        path = Path(env).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    return AUDIO_CACHE


def _rate_to_edge_str(rate: float) -> str:
    pct = int(round((float(rate or 1.0) - 1.0) * 100))
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def _is_valid_cache_file(path: Path) -> bool:
    """캐시 적중 시에도 실제 파일 크기 > 0인지 확인하고, 0바이트 오염 파일은 즉시 삭제합니다."""
    if not path.exists():
        return False
    try:
        if path.stat().st_size > 0:
            return True
        path.unlink(missing_ok=True)
        logger.warning("0바이트 오염 캐시 파일을 삭제했습니다: %s", path.name)
    except Exception:
        pass
    return False


async def synthesize_speech(text: str, voice_cfg: Dict[str, Any]) -> Dict[str, Any]:
    cache_dir = audio_cache_dir()
    provider = (voice_cfg.get("provider") or "edge_tts").lower()
    if provider == "silent":
        return {"provider": "silent", "audio_url": None, "fallback_browser": False, "note": "무음 모드"}

    if provider == "browser":
        return {"provider": "browser", "audio_url": None, "fallback_browser": True, "note": "브라우저 한국어 음성"}

    if provider == "edge_tts":
        voice_name = voice_cfg.get("model") or "ko-KR-SunHiNeural"
        rate_str = _rate_to_edge_str(float(voice_cfg.get("rate", 1.05)))
        key = hashlib.sha256(f"{voice_name}:{rate_str}:{text}".encode("utf-8")).hexdigest()[:16]
        out_path = cache_dir / f"edge_{key}.mp3"
        tmp_path = cache_dir / f"edge_{key}.mp3.part"

        if _is_valid_cache_file(out_path):
            return {
                "provider": f"edge_tts:{voice_name}",
                "audio_url": f"/api/audio/{out_path.name}",
                "fallback_browser": False,
                "note": "",
            }

        try:
            import edge_tts  # type: ignore

            tmp_path.unlink(missing_ok=True)
            communicate = edge_tts.Communicate(text=text, voice=voice_name, rate=rate_str)
            await communicate.save(str(tmp_path))

            if not tmp_path.exists() or tmp_path.stat().st_size == 0:
                tmp_path.unlink(missing_ok=True)
                raise RuntimeError("Edge-TTS produced empty 0-byte audio")

            os.replace(str(tmp_path), str(out_path))
            return {
                "provider": f"edge_tts:{voice_name}",
                "audio_url": f"/api/audio/{out_path.name}",
                "fallback_browser": False,
                "note": "",
            }
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            if out_path.exists() and out_path.stat().st_size == 0:
                out_path.unlink(missing_ok=True)
            logger.warning("Edge-TTS 실패, 브라우저 음성으로 폴백: %s", exc)
            return {
                "provider": "browser-fallback",
                "audio_url": None,
                "fallback_browser": True,
                "note": f"Edge-TTS 미사용({exc.__class__.__name__}) → 브라우저 한국어 음성으로 재생",
            }

    if provider in {"melotts", "gptsovits"}:
        endpoint = (voice_cfg.get("local_endpoint") or "http://127.0.0.1:9880").rstrip("/")
        rate = float(voice_cfg.get("rate", 1.0))
        ref_audio = str(voice_cfg.get("ref_audio_path") or "").strip()
        key = hashlib.sha256(f"{provider}:{rate:.2f}:{ref_audio}:{text}".encode("utf-8")).hexdigest()[:16]
        out_path = cache_dir / f"{provider}_{key}.wav"
        tmp_path = cache_dir / f"{provider}_{key}.wav.part"

        if _is_valid_cache_file(out_path):
            return {
                "provider": provider,
                "audio_url": f"/api/audio/{out_path.name}",
                "fallback_browser": False,
                "note": "",
            }

        if provider == "gptsovits" and ref_audio:
            payload: Dict[str, Any] = {
                "text": text,
                "text_lang": str(voice_cfg.get("text_lang") or "ko"),
                "ref_audio_path": ref_audio,
                "prompt_text": str(voice_cfg.get("prompt_text") or ""),
                "prompt_lang": str(voice_cfg.get("prompt_lang") or "ko"),
                "text_split_method": str(voice_cfg.get("text_split_method") or "cut1"),
                "speed_factor": rate,
                "media_type": "wav",
            }
        else:
            payload = {"text": text, "language": "KR", "speed": rate}

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(f"{endpoint}/tts", json=payload)
                resp.raise_for_status()
                ctype = (resp.headers.get("content-type") or "").lower()
                if not resp.content:
                    raise RuntimeError("로컬 TTS가 빈 오디오를 반환했습니다.")
                if "json" in ctype or resp.content.lstrip()[:1] in (b"{", b"["):
                    raise RuntimeError("로컬 TTS가 오디오 대신 JSON 오류를 반환했습니다.")
                tmp_path.write_bytes(resp.content)
                os.replace(str(tmp_path), str(out_path))
                return {
                    "provider": provider,
                    "audio_url": f"/api/audio/{out_path.name}",
                    "fallback_browser": False,
                    "note": "",
                }
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            logger.warning("로컬 TTS(%s) 연결 실패, 브라우저 음성 폴백: %s", provider, exc)
            return {
                "provider": "browser-fallback",
                "audio_url": None,
                "fallback_browser": True,
                "note": f"로컬 {provider} 미연결/오류({exc.__class__.__name__}) → 브라우저 한국어 음성으로 재생",
            }

    return {"provider": "browser-fallback", "audio_url": None, "fallback_browser": True, "note": ""}
