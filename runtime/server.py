"""AI 버튜버 제작 툴 v1.1 — 0단계 런타임 서버 (Bugs #3, #7, #8 fixed)."""
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from check_env import run_checks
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
from runtime.tts_engine import AUDIO_CACHE, synthesize_speech

FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("vtuber.server")

app = FastAPI(title="AI 버튜버 제작 툴 v1.1")
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

ALLOWED_ASSET_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".moc3", ".json"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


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
    return {
        "status": "ok",
        "version": "1.1.0-stage0",
        "port": int(os.environ.get("VTUBER_PORT", "8765")),
        "default_pack": os.environ.get("VTUBER_DEFAULT_PACK", "aki"),
        "text_only": os.environ.get("VTUBER_TEXT_ONLY") == "1",
        "no_api": os.environ.get("VTUBER_NO_API") == "1",
        "log_file": os.environ.get("VTUBER_LOG_FILE", ""),
    }


@app.get("/api/check-env")
async def api_check_env(request: Request, pack: str = "aki"):
    """Bug #3: 현재 서버 포트를 전달해 자기 포트 오판(FAIL)을 방지하고, run_in_threadpool로 논블로킹 실행합니다."""
    current_port = request.url.port or int(os.environ.get("VTUBER_PORT", "8765"))
    return await run_in_threadpool(
        run_checks,
        pack_id=pack,
        port=current_port,
        strict_packages=False,
        ignore_port_in_use=True,
    )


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
    pack = get_pack(req.pack_id)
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
