"""AI 버튜버 제작 툴 v2.1.0 — 런타임 서버 + 앱 설정 + 자동 업데이트 + 파이프라인 리깅 실행기/환경 진단 API."""
from __future__ import annotations

import json
import logging
import os
import threading
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from check_env import run_checks
from pipeline.live2d_bridge import (
    cancel_rigging_job,
    check_rigging_tools,
    get_latest_rigging_job,
    get_rigging_job_status,
    inspect_pipeline_readiness,
    save_pipeline_config,
    start_rigging_job,
    validate_pack_id,
)
from runtime.brain_router import check_ollama, generate_reply
from runtime.lipsync import text_to_visemes
from runtime.pack_loader import (
    PACKS_DIR,
    create_pack,
    export_pack_zip,
    get_pack,
    list_packs,
    safe_pack_id,
    sanitize_pack_for_client,
    save_pack_section,
)
from runtime.paths import (
    APP_VERSION,
    load_app_config,
    read_recent_logs,
    resolve_app_dir,
    resolve_bundle_dir,
    save_app_config,
    setup_file_logging,
)
from runtime.tts_engine import AUDIO_CACHE, synthesize_speech
from runtime.updater import (
    UpdateError,
    check_for_update,
    effective_app_version,
    perform_update,
)

FRONTEND_DIR = resolve_bundle_dir() / "runtime" / "frontend"
if not FRONTEND_DIR.exists():
    FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
SERVER_LOG_FILE = setup_file_logging("server")
logger = logging.getLogger("vtuber.server")

app = FastAPI(title=f"AI 버튜버 제작 툴 v{APP_VERSION}", version=APP_VERSION)
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

ALLOWED_ASSET_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".moc3", ".json"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

_shutdown_callback: Optional[Callable[[], None]] = None
_update_lock = threading.Lock()
_update_in_progress = False


def set_shutdown_callback(cb: Optional[Callable[[], None]]) -> None:
    """GUI 런처가 업데이트 교체 종료 시 창과 서버를 안전 종료할 수 있도록 콜백을 등록한다."""
    global _shutdown_callback
    _shutdown_callback = cb


def _schedule_app_exit(delay_sec: float = 0.8) -> None:
    cb = _shutdown_callback
    if cb is None:
        return

    def _delayed() -> None:
        try:
            cb()
        except Exception:
            logger.exception("업데이트 종료 콜백 실행 중 오류")

    timer = threading.Timer(delay_sec, _delayed)
    timer.daemon = True
    timer.start()


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("처리되지 않은 서버 오류 (%s %s): %s\n%s", request.method, request.url.path, exc, traceback.format_exc())
    return JSONResponse(
        status_code=500,
        content={
            "detail": f"서버 처리 중 오류가 발생했습니다({exc.__class__.__name__}: {exc}). 로그 파일을 확인해 주세요.",
            "log_file": str(os.environ.get("VTUBER_LOG_FILE", SERVER_LOG_FILE)),
        },
    )


class ConnectionManager:
    def __init__(self) -> None:
        self.active: List[WebSocket] = []

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket) -> None:
        if ws in self.active:
            self.active.remove(ws)

    async def broadcast(self, message: Dict[str, Any]) -> None:
        payload = json.dumps(message, ensure_ascii=False)
        dead: List[WebSocket] = []
        for ws in self.active:
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


ws_manager = ConnectionManager()


class ChatRequest(BaseModel):
    pack_id: str = "aki"
    text: str
    no_api: bool = False


class CreatePackRequest(BaseModel):
    pack_id: str
    display_name: str
    clone_from: str = "aki"


class EmotionRequest(BaseModel):
    pack_id: str = "aki"
    emotion: str


class SpeakTestRequest(BaseModel):
    pack_id: str = "aki"
    text: str
    emotion: str = "happy"


class AppConfigUpdateRequest(BaseModel):
    default_pack: Optional[str] = None
    port: Optional[int] = None
    open_browser: Optional[bool] = None
    updater: Optional[Dict[str, Any]] = None


class UpdaterApplyRequest(BaseModel):
    force_check: bool = True


class RigStartRequest(BaseModel):
    pack_id: str = "aki"
    source_path: str
    mode: str = "psd2live"
    options: Optional[Dict[str, Any]] = None


@app.get("/")
async def index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/obs")
async def obs_view():
    return FileResponse(str(FRONTEND_DIR / "obs.html"))


@app.get("/pack-assets/{pack_id}/{asset_path:path}")
async def serve_pack_asset(pack_id: str, asset_path: str):
    """Bug #8: appearance/ 하위 시각 자산만 서빙하고 brain.json·memory 등 민감 파일 노출을 403으로 차단합니다."""
    pid = safe_pack_id(pack_id)
    rel = Path(asset_path)
    if rel.is_absolute() or ".." in rel.parts:
        raise HTTPException(status_code=403, detail="허용되지 않은 경로입니다.")
    if not rel.parts or rel.parts[0] != "appearance":
        raise HTTPException(status_code=403, detail="appearance 폴더 외부 파일에는 접근할 수 없습니다.")
    if rel.name.lower() in {"brain.json", "character.json", "memory.json"}:
        raise HTTPException(status_code=403, detail="설정 파일은 정적 접근이 차단되어 있습니다.")
    if rel.suffix.lower() not in ALLOWED_ASSET_EXTS:
        raise HTTPException(status_code=403, detail="허용되지 않은 파일 형식입니다.")

    base_dir = (PACKS_DIR / pid / "appearance").resolve()
    target = (PACKS_DIR / pid / rel).resolve()
    if base_dir not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="파츠 파일을 찾을 수 없습니다.")
    return FileResponse(str(target))


@app.get("/api/health")
async def api_health():
    cfg = load_app_config()
    upd = cfg.get("updater") or {}
    return {
        "status": "ok",
        "version": APP_VERSION,
        "port": int(os.environ.get("VTUBER_PORT", str(cfg.get("port", 8765)))),
        "default_pack": os.environ.get("VTUBER_DEFAULT_PACK", str(cfg.get("default_pack", "aki"))),
        "text_only": os.environ.get("VTUBER_TEXT_ONLY") == "1",
        "no_api": os.environ.get("VTUBER_NO_API") == "1",
        "log_file": os.environ.get("VTUBER_LOG_FILE", str(SERVER_LOG_FILE)),
        "updater_enabled": bool(upd.get("enabled", True)),
        "updater_auto_apply": bool(upd.get("auto_apply", False)),
    }


@app.get("/api/app-config")
async def api_get_app_config():
    cfg = load_app_config()
    return cfg


@app.put("/api/app-config")
async def api_save_app_config(req: AppConfigUpdateRequest):
    updates: Dict[str, Any] = {}
    if req.default_pack is not None:
        updates["default_pack"] = safe_pack_id(req.default_pack)
    if req.port is not None:
        if not (1024 <= int(req.port) <= 65535):
            raise HTTPException(status_code=400, detail="포트 번호는 1024~65535 범위여야 합니다.")
        updates["port"] = int(req.port)
    if req.open_browser is not None:
        updates["open_browser"] = bool(req.open_browser)
    if req.updater is not None:
        updates["updater"] = dict(req.updater)
    try:
        saved = save_app_config(updates)
        logger.info("앱 설정 저장 완료 (updater.enabled=%s)", (saved.get("updater") or {}).get("enabled"))
        return saved
    except Exception as exc:
        logger.exception("앱 설정 저장 실패")
        raise HTTPException(status_code=500, detail=f"앱 설정 저장 실패: {exc}")


@app.get("/api/check-env")
async def api_check_env(request: Request, pack: str = "aki", check_remote: bool = True):
    """현재 서버 포트를 전달해 자기 포트 오판(FAIL)을 방지하고, run_in_threadpool로 논블로킹 실행합니다."""
    current_port = request.url.port or int(os.environ.get("VTUBER_PORT", "8765"))
    return await run_in_threadpool(
        run_checks,
        pack_id=pack,
        port=current_port,
        strict_packages=False,
        ignore_port_in_use=True,
        check_remote_updater=check_remote,
    )


@app.get("/api/pipeline/status")
async def api_pipeline_status(pack: str = "aki"):
    try:
        pid = validate_pack_id(pack)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return await run_in_threadpool(inspect_pipeline_readiness, pid, resolve_app_dir())


@app.post("/api/pipeline/config")
async def api_pipeline_save_config(payload: Dict[str, Any]):
    try:
        app_dir = resolve_app_dir()
        saved = await run_in_threadpool(save_pipeline_config, payload, app_dir)
        tools = await run_in_threadpool(check_rigging_tools, app_dir)
        logger.info(
            "리깅 파이프라인 도구 설정 저장 완료 (psd2live=%s, timeout=%s)",
            bool(tools.get("psd2live")),
            saved.get("timeout_sec"),
        )
        return {"ok": True, "config": tools.get("config", saved), "tools": tools}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("파이프라인 설정 저장 실패")
        raise HTTPException(status_code=500, detail=f"파이프라인 설정 저장 실패: {exc}")


@app.post("/api/pipeline/rig/start")
async def api_pipeline_rig_start(req: RigStartRequest):
    try:
        job = await run_in_threadpool(
            start_rigging_job,
            req.pack_id,
            req.source_path,
            req.mode,
            req.options,
            base_dir=resolve_app_dir(),
        )
        logger.info("리깅 작업 시작 job_id=%s pack=%s mode=%s", job["job_id"], job["pack_id"], job["mode"])
        return {"ok": True, "job": job}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        logger.exception("리깅 작업 시작 실패")
        raise HTTPException(status_code=500, detail=f"리깅 작업 시작 실패: {exc}")


@app.get("/api/pipeline/rig/status/{job_id}")
async def api_pipeline_rig_status(job_id: str):
    job = get_rigging_job_status(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"리깅 작업을 찾을 수 없습니다: {job_id}")
    return {"ok": True, "job": job}


@app.post("/api/pipeline/rig/cancel/{job_id}")
async def api_pipeline_rig_cancel(job_id: str):
    job = await run_in_threadpool(cancel_rigging_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"리깅 작업을 찾을 수 없습니다: {job_id}")
    logger.info("리깅 작업 취소 요청 job_id=%s status=%s", job_id, job.get("status"))
    return {"ok": True, "job": job}


@app.get("/api/pipeline/rig/latest")
async def api_pipeline_rig_latest(pack: Optional[str] = None):
    try:
        pid = validate_pack_id(pack) if pack else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    job = get_latest_rigging_job(pid)
    return {"ok": True, "job": job}


@app.get("/api/logs/recent")
async def api_recent_logs(lines: int = 80):
    bounded = max(1, min(500, int(lines)))
    return await run_in_threadpool(read_recent_logs, None, bounded)


@app.get("/api/updater/check")
async def api_updater_check():
    cfg = load_app_config()
    upd_cfg = dict(cfg.get("updater") or {})
    cur_ver = effective_app_version(cfg.get("version"), APP_VERSION)
    if not bool(upd_cfg.get("enabled", False)):
        return {
            "ok": True,
            "status": "disabled",
            "has_update": False,
            "current_version": cur_ver,
            "latest_version": cur_ver,
            "message": "자동 업데이트가 비활성화되어 있습니다. 설정에서 켜고 다시 확인해 주세요.",
        }
    if not str(upd_cfg.get("manifest_url") or "").strip():
        return {
            "ok": False,
            "status": "missing_url",
            "has_update": False,
            "current_version": cur_ver,
            "latest_version": cur_ver,
            "message": "업데이트 manifest_url이 비어 있습니다. 설정에서 URL을 입력해 주세요.",
        }
    try:
        info = await run_in_threadpool(check_for_update, upd_cfg, cur_ver)
    except UpdateError as exc:
        logger.warning("업데이트 확인 실패: %s", exc)
        return {
            "ok": False,
            "status": "error",
            "has_update": False,
            "current_version": cur_ver,
            "latest_version": "",
            "message": str(exc),
        }
    except Exception as exc:
        logger.exception("업데이트 확인 중 예기치 않은 오류")
        return {
            "ok": False,
            "status": "error",
            "has_update": False,
            "current_version": cur_ver,
            "latest_version": "",
            "message": f"업데이트 확인 중 오류가 발생했습니다: {exc}",
        }

    if info is None:
        return {
            "ok": True,
            "status": "disabled",
            "has_update": False,
            "current_version": cur_ver,
            "latest_version": cur_ver,
            "message": "업데이트 채널이 꺼져 있습니다.",
        }
    if info.has_update:
        return {
            "ok": True,
            "status": "update_available",
            "has_update": True,
            "current_version": cur_ver,
            "latest_version": info.latest_version,
            "has_sha256": bool(info.sha256),
            "info": info.to_dict(),
            "message": f"새 버전 {info.latest_version}을(를) 사용할 수 있습니다 (현재 v{cur_ver}).",
        }
    return {
        "ok": True,
        "status": "up_to_date",
        "has_update": False,
        "current_version": cur_ver,
        "latest_version": info.latest_version,
        "info": info.to_dict(),
        "message": f"현재 최신 버전(v{cur_ver})입니다.",
    }


@app.post("/api/updater/apply")
async def api_updater_apply(req: UpdaterApplyRequest | None = None):
    global _update_in_progress
    with _update_lock:
        if _update_in_progress:
            raise HTTPException(status_code=409, detail="이미 업데이트가 진행 중입니다.")
        _update_in_progress = True

    try:
        cfg = load_app_config()
        upd_cfg = dict(cfg.get("updater") or {})
        cur_ver = effective_app_version(cfg.get("version"), APP_VERSION)
        if not bool(upd_cfg.get("enabled", False)) or not str(upd_cfg.get("manifest_url") or "").strip():
            raise HTTPException(status_code=400, detail="업데이트 채널이 비활성화되었거나 URL이 비어 있습니다.")

        info = await run_in_threadpool(check_for_update, upd_cfg, cur_ver)
        if info is None or not info.has_update:
            return {
                "ok": True,
                "mode": "up_to_date",
                "requires_exit": False,
                "message": f"이미 최신 버전(v{cur_ver})입니다.",
            }

        res = await run_in_threadpool(
            perform_update,
            info,
            resolve_app_dir(),
            timeout_sec=float(upd_cfg.get("timeout_sec", 60.0) or 60.0),
            backup_dir_name=str(upd_cfg.get("backup_dir") or ".backup_prev"),
            updater_cfg=upd_cfg,
        )
        logger.info("업데이트 적용 결과: mode=%s version=%s", res.get("mode"), res.get("version"))
        if res.get("requires_exit"):
            _schedule_app_exit(0.8)
        return {"ok": True, **res}
    except HTTPException:
        raise
    except UpdateError as exc:
        logger.warning("업데이트 적용 실패: %s", exc)
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("업데이트 적용 중 예기치 않은 오류")
        raise HTTPException(status_code=500, detail=f"업데이트 적용 실패: {exc}")
    finally:
        with _update_lock:
            _update_in_progress = False


@app.get("/api/ollama-check")
async def api_ollama_check(url: str = "http://127.0.0.1:11434"):
    return await check_ollama(url)


@app.get("/api/audio/{filename}")
async def api_audio(filename: str):
    safe_name = Path(filename).name
    target = AUDIO_CACHE / safe_name
    if not target.exists() or target.stat().st_size == 0:
        raise HTTPException(status_code=404, detail="오디오 파일을 찾을 수 없습니다.")
    media = "audio/mpeg" if target.suffix == ".mp3" else "audio/wav"
    return FileResponse(str(target), media_type=media)


@app.get("/api/packs")
async def api_list_packs():
    return {"packs": list_packs()}


@app.post("/api/packs")
async def api_create_pack(req: CreatePackRequest):
    try:
        return sanitize_pack_for_client(create_pack(req.pack_id, req.display_name, req.clone_from))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/packs/{pack_id}")
async def api_get_pack(pack_id: str):
    try:
        return sanitize_pack_for_client(get_pack(pack_id))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.put("/api/packs/{pack_id}/{section}")
async def api_save_section(pack_id: str, section: str, payload: Dict[str, Any]):
    try:
        updated = sanitize_pack_for_client(save_pack_section(pack_id, section, payload, internal_update=False))
        await ws_manager.broadcast({"type": "pack_updated", "pack_id": pack_id, "pack": updated})
        return updated
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/packs/{pack_id}/export")
async def api_export_pack(pack_id: str):
    try:
        data = export_pack_zip(pack_id)
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{pack_id}-pack.zip"'},
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/chat")
async def api_chat(req: ChatRequest):
    try:
        pack = get_pack(req.pack_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))

    try:
        result = await generate_reply(req.text, pack, force_no_api=req.no_api)

        brain = pack.get("brain", {})
        brain["daily_usage"] = result["daily_usage"]
        save_pack_section(req.pack_id, "brain", brain, internal_update=True)

        memory = pack.get("memory", {"summary": "", "user_notes": [], "history": []})
        history = memory.get("history", [])
        history.append({"role": "user", "content": req.text})
        history.append({"role": "assistant", "content": result["reply"], "emotion": result["emotion"]})
        memory["history"] = history[-40:]
        save_pack_section(req.pack_id, "memory", memory, internal_update=True)

        voice_cfg = pack.get("voice", {})
        speech_rate = float(voice_cfg.get("rate", 1.05))
        visemes = text_to_visemes(result["reply"], speech_rate=speech_rate)
        tts_res = await synthesize_speech(result["reply"], voice_cfg)
    except Exception as exc:
        logger.exception("대화 처리 실패 pack=%s", req.pack_id)
        raise HTTPException(
            status_code=500,
            detail=f"대화 응답 생성 중 오류가 발생했습니다({exc.__class__.__name__}: {exc}). 로그를 확인해 주세요.",
        )

    logger.info(
        "chat pack=%s engine=%s emotion=%s latency=%dms tts=%s",
        req.pack_id,
        result["engine"],
        result["emotion"],
        result["latency_ms"],
        tts_res["provider"],
    )

    payload = {
        "type": "speak",
        "pack_id": req.pack_id,
        "text": result["reply"],
        "reply": result["reply"],
        "emotion": result["emotion"],
        "visemes": visemes,
        "engine": result["engine"],
        "filtered": result["filtered"],
        "notice": " / ".join(x for x in [result["notice"], tts_res["note"]] if x),
        "daily_usage": result["daily_usage"],
        "latency_ms": result["latency_ms"],
        "audio_url": tts_res["audio_url"],
        "fallback_browser_tts": tts_res["fallback_browser"],
        "tts_provider": tts_res["provider"],
    }
    await ws_manager.broadcast(payload)
    return payload


@app.post("/api/emotion")
async def api_emotion(req: EmotionRequest):
    await ws_manager.broadcast({"type": "emotion", "pack_id": req.pack_id, "emotion": req.emotion})
    return {"ok": True}


@app.post("/api/speak-test")
async def api_speak_test(req: SpeakTestRequest):
    try:
        pack = get_pack(req.pack_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    voice_cfg = pack.get("voice", {})
    visemes = text_to_visemes(req.text, speech_rate=float(voice_cfg.get("rate", 1.05)))
    tts_res = await synthesize_speech(req.text, voice_cfg)
    payload = {
        "type": "speak",
        "pack_id": req.pack_id,
        "text": req.text,
        "reply": req.text,
        "emotion": req.emotion,
        "visemes": visemes,
        "engine": "voice-test",
        "audio_url": tts_res["audio_url"],
        "fallback_browser_tts": tts_res["fallback_browser"],
        "tts_provider": tts_res["provider"],
        "notice": tts_res["note"],
    }
    await ws_manager.broadcast(payload)
    return payload


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    """Bug #8: 로컬 Origin/Host 검증으로 외부 웹사이트의 WS 도청을 차단합니다."""
    origin = websocket.headers.get("origin")
    if origin:
        parsed = urlparse(origin)
        if parsed.hostname not in LOCAL_HOSTS:
            await websocket.close(code=1008)
            return

    await ws_manager.connect(websocket)
    try:
        while True:
            msg = await websocket.receive_text()
            try:
                data = json.loads(msg)
                if data.get("type") in {"emotion", "speak", "sync_audio_duration", "look", "pack_updated"}:
                    await ws_manager.broadcast(data)
            except Exception:
                pass
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
