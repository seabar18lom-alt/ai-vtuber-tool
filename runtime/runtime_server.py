"""AI-Agent-Runtime.exe v3.0.3 전용 서버 — 매니저 앱 + 프리셋 워커 앱.

Runtime 번들에는 `pipeline/`·PSD 파서·그리기 에디터·Studio 프론트엔드가 전혀 들어가지 않는다.
이 모듈이 import 하는 것: fastapi/uvicorn/pydantic/httpx + runtime.{paths,preset_loader,worker_manager,
brain_router,tts_engine,lipsync,autostart,updater} + shared.preset_store.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from runtime.brain_router import generate_reply
from runtime.lipsync import text_to_visemes
from runtime.auto_update import AutoUpdateManager, UpdateInProgressError
from runtime.paths import (
    APP_VERSION,
    app_product,
    load_app_config,
    resolve_app_dir,
    resolve_bundle_dir,
    resolved_updater_config,
    save_app_config,
    setup_file_logging,
)
from runtime.tts_engine import audio_cache_dir, synthesize_speech
from runtime.worker_manager import (
    DEFAULT_MANAGER_PORT,
    WorkerError,
    WorkerManager,
    apply_shared_overrides,
)
from shared import preset_store
from shared.preset_store import PresetError

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
logger = logging.getLogger("vtuber.runtime")
_manager_singleton: Optional[WorkerManager] = None

# v3.0.1: 실행 시 자동 업데이트 · 업데이트 후 앱 종료 콜백(런처가 등록)
_shutdown_callback: Optional[Callable[[], None]] = None
_pending_exit_delay: Optional[float] = None
auto_update = AutoUpdateManager()


def set_shutdown_callback(cb: Optional[Callable[[], None]]) -> None:
    global _shutdown_callback, _pending_exit_delay
    _shutdown_callback = cb
    if cb is not None and _pending_exit_delay is not None:
        delay = _pending_exit_delay
        _pending_exit_delay = None
        _schedule_app_exit(delay)


def _schedule_app_exit(delay_sec: float = 1.2) -> bool:
    """업데이트 교체를 위해 실행 중 워커 정리 → 창/서버 종료를 예약한다."""
    global _pending_exit_delay
    cb = _shutdown_callback
    if cb is None:
        _pending_exit_delay = float(delay_sec)
        return False
    _pending_exit_delay = None

    def _delayed() -> None:
        try:
            cb()
        except Exception:
            logger.exception("업데이트 종료 콜백 실행 중 오류")

    timer = threading.Timer(delay_sec, _delayed)
    timer.daemon = True
    timer.start()
    return True


auto_update.set_exit_scheduler(_schedule_app_exit)


def frontend_dir() -> Path:
    cand = resolve_bundle_dir() / "runtime" / "frontend"
    if (cand / "runtime.html").is_file():
        return cand
    return Path(__file__).resolve().parent / "frontend"


def _static_file(name: str, media: str) -> FileResponse:
    allowed = {"runtime.html", "runtime.js", "runtime.css", "obs.html", "avatar.js"}
    if name not in allowed:
        raise HTTPException(status_code=404, detail="파일을 찾을 수 없습니다.")
    target = frontend_dir() / name
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"{name} 파일이 없습니다.")
    return FileResponse(str(target), media_type=media, headers={"Cache-Control": "no-store, max-age=0"})


def configure_manager(manager: WorkerManager) -> WorkerManager:
    global _manager_singleton
    _manager_singleton = manager
    return manager


def get_manager() -> WorkerManager:
    global _manager_singleton
    if _manager_singleton is None:
        _manager_singleton = WorkerManager()
    return _manager_singleton


# ---------------------------------------------------------------------------
# 공용 헬퍼 (프리셋 자산 읽기 전용 서빙 · 팩 빌더)
# ---------------------------------------------------------------------------


def _serve_preset_asset(presets_root: Path, preset_id: str, asset_path: str, *, url_prefix: str = "preset-assets") -> FileResponse:
    try:
        pid = preset_store.validate_preset_id(preset_id)
        rel = preset_store.safe_rel_path(asset_path, field="asset_path")
    except PresetError as exc:
        raise HTTPException(status_code=403, detail=exc.message)
    if any(part.startswith(".") for part in Path(rel).parts):
        raise HTTPException(status_code=403, detail="숨김 파일에는 접근할 수 없습니다.")
    if rel != "thumbnail.png":
        if not (rel.startswith("appearance/") and Path(rel).suffix.lower() in preset_store.ALLOWED_ASSET_EXTS):
            raise HTTPException(status_code=403, detail="appearance 폴더의 허용된 자산만 접근할 수 있습니다.")
    base = (presets_root / pid).resolve()
    try:
        target = preset_store.resolve_inside(base, rel, field="asset_path")
    except PresetError as exc:
        raise HTTPException(status_code=403, detail=exc.message)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="자산 파일을 찾을 수 없습니다.")
    return FileResponse(str(target), headers={"Cache-Control": "no-store, max-age=0"})


# ---------------------------------------------------------------------------
# 매니저 앱 (AI-Agent-Runtime.exe 기본 창)
# ---------------------------------------------------------------------------


class WorkerStartBody(BaseModel):
    preset_id: str
    wake_active: Optional[bool] = None
    confirm: bool = False


class WorkerSwitchBody(BaseModel):
    preset_id: str
    confirm: bool = False


class WorkerManyBody(BaseModel):
    preset_ids: List[str]
    confirm: bool = False


class WakeBody(BaseModel):
    preset_id: str = ""


class StopBody(BaseModel):
    preset_id: str = ""


class SettingsBody(BaseModel):
    presets_dir: Optional[str] = None
    shared_servers: Optional[Dict[str, Any]] = None


class AutostartBody(BaseModel):
    enabled: bool = False
    preset_id: str = ""
    minimized: bool = False


class ProxyChatBody(BaseModel):
    text: str
    no_api: bool = False


class ProxySpeakBody(BaseModel):
    text: str
    emotion: str = "happy"


class AppConfigUpdateBody(BaseModel):
    updater: Optional[Dict[str, Any]] = None


def create_manager_app(manager: Optional[WorkerManager] = None) -> FastAPI:
    mgr = configure_manager(manager) if manager is not None else get_manager()
    app = FastAPI(title=f"AI-Agent-Runtime v{APP_VERSION}", version=APP_VERSION)

    def _startup_auto_update() -> None:
        # v3.0.1: Runtime 매니저도 시작 시 조용히 새 버전을 확인하고 auto_apply 면 자동 적용·재시작한다.
        auto_update.start_startup_check()

    app.add_event_handler("startup", _startup_auto_update)

    @app.get("/")
    async def index():
        return _static_file("runtime.html", "text/html; charset=utf-8")

    @app.get("/runtime.js")
    async def runtime_js():
        return _static_file("runtime.js", "application/javascript; charset=utf-8")

    @app.get("/runtime.css")
    async def runtime_css():
        return _static_file("runtime.css", "text/css; charset=utf-8")

    @app.get("/api/health")
    async def api_health():
        cfg_health = load_app_config()
        return {
            "status": "ok",
            "version": APP_VERSION,
            "product": app_product(),
            "mode": "manager",
            "manager_port": int(os.environ.get("VTUBER_MANAGER_PORT", str(DEFAULT_MANAGER_PORT))),
            "updater_enabled": bool((cfg_health.get("updater") or {}).get("enabled", True)),
            "updater_auto_apply": bool((cfg_health.get("updater") or {}).get("auto_apply", True)),
        }

    @app.get("/api/cards")
    async def api_cards(probe_shared: bool = False):
        return mgr.get_status(probe_shared=probe_shared)

    @app.get("/api/status")
    async def api_status(probe_shared: bool = False):
        return mgr.get_status(probe_shared=probe_shared)

    @app.get("/api/resources")
    async def api_resources():
        snap = mgr.resource_snapshot()
        return {"ok": True, "resources": snap, "running": mgr._running_records()}

    @app.post("/api/presets/seed")
    async def api_seed():
        try:
            res = preset_store.seed_default_preset(mgr._root())
            return {"ok": True, **res, "presets": mgr.cards()}
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())

    @app.post("/api/presets/rescan")
    async def api_rescan():
        return mgr.get_status(probe_shared=False)

    @app.post("/api/workers/start")
    async def api_worker_start(body: WorkerStartBody):
        try:
            return mgr.start_worker(body.preset_id, wake_active=body.wake_active, confirm=body.confirm)
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())
        except WorkerError as exc:
            status = 409 if exc.code == "RESOURCE_WARNING" else 400
            return JSONResponse(status_code=status, content=exc.to_dict())

    @app.post("/api/workers/switch")
    async def api_worker_switch(body: WorkerSwitchBody):
        try:
            return mgr.switch_to(body.preset_id, confirm=body.confirm)
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())
        except WorkerError as exc:
            status = 409 if exc.code == "RESOURCE_WARNING" else 400
            return JSONResponse(status_code=status, content=exc.to_dict())

    @app.post("/api/workers/start-many")
    async def api_worker_start_many(body: WorkerManyBody):
        try:
            return mgr.start_many(body.preset_ids, confirm=body.confirm)
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())
        except WorkerError as exc:
            status = 409 if exc.code == "RESOURCE_WARNING" else 400
            return JSONResponse(status_code=status, content=exc.to_dict())

    @app.post("/api/workers/stop")
    async def api_worker_stop(body: StopBody):
        try:
            return mgr.stop_worker(body.preset_id)
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())

    @app.post("/api/workers/stop-all")
    async def api_worker_stop_all():
        return mgr.stop_all()

    @app.post("/api/workers/wake")
    async def api_worker_wake(body: WakeBody):
        try:
            return mgr.set_wake_active(body.preset_id)
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())
        except WorkerError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())

    @app.get("/api/preset-assets/{preset_id}/{asset_path:path}")
    async def api_preset_asset(preset_id: str, asset_path: str):
        return _serve_preset_asset(mgr._root(), preset_id, asset_path)

    @app.put("/api/settings")
    async def api_settings(body: SettingsBody):
        try:
            out: Dict[str, Any] = {"ok": True}
            if body.presets_dir is not None and str(body.presets_dir).strip():
                if preset_store.presets_dir_source() == "env":
                    out["note"] = "환경변수 AI_VTUBER_PRESETS_DIR 가 설정되어 있어 폴더 변경 대신 환경변수가 우선합니다."
                else:
                    res = preset_store.set_presets_dir(body.presets_dir)
                    mgr.presets_dir = None
                    out["presets_dir"] = res["presets_dir"]
            if body.shared_servers is not None:
                for key, val in body.shared_servers.items():
                    if key in ("ollama_url", "gpt_sovits_url"):
                        sval = str(val or "").strip()
                        if sval and not (sval.startswith("http://") or sval.startswith("https://")):
                            raise PresetError("INVALID_VALUE", f"{key} 는 http(s) 주소여야 합니다.")
                preset_store.save_settings({"shared_servers": body.shared_servers})
            out["presets_dir"] = str(mgr._root())
            out["presets_dir_source"] = preset_store.presets_dir_source()
            out["shared_servers"] = mgr.shared_servers(probe=False)
            return out
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())

    @app.get("/api/settings")
    async def api_get_settings():
        return {
            "ok": True,
            "presets_dir": str(mgr._root()),
            "presets_dir_source": preset_store.presets_dir_source(),
            "shared_servers": mgr.shared_servers(probe=False),
        }

    @app.get("/api/autostart")
    async def api_get_autostart():
        from runtime.autostart import get_autostart_status

        return get_autostart_status(resolve_app_dir())

    @app.post("/api/autostart")
    async def api_set_autostart(body: AutostartBody):
        from runtime.autostart import configure_autostart

        try:
            res = configure_autostart(
                body.enabled, body.preset_id, body.minimized,
                base_dir=resolve_app_dir(), exe_name="AI-Agent-Runtime.exe", script_name="launch_runtime.pyw",
            )
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/updater/check")
    async def api_updater_check():
        from runtime.updater import UpdateError, check_for_update, effective_app_version

        cfg = load_app_config()
        upd_cfg = resolved_updater_config(cfg, "runtime")
        cur_ver = effective_app_version(cfg.get("version"), APP_VERSION)
        if not bool(upd_cfg.get("enabled", False)):
            return {"ok": True, "status": "disabled", "has_update": False, "current_version": cur_ver, "message": "자동 업데이트가 꺼져 있습니다."}
        try:
            info = await asyncio.to_thread(check_for_update, upd_cfg, cur_ver)
        except UpdateError as exc:
            return {"ok": False, "status": "error", "has_update": False, "current_version": cur_ver, "message": str(exc)}
        if info is None:
            return {"ok": True, "status": "disabled", "has_update": False, "current_version": cur_ver, "message": "업데이트 채널이 꺼져 있습니다."}
        return {
            "ok": True,
            "status": "update_available" if info.has_update else "up_to_date",
            "has_update": bool(info.has_update),
            "current_version": cur_ver,
            "latest_version": info.latest_version,
            "auto_apply": bool(upd_cfg.get("auto_apply", True)),
            "message": (f"새 버전 {info.latest_version}을(를) 사용할 수 있습니다 (현재 v{cur_ver})." if info.has_update else f"현재 최신 버전(v{cur_ver})입니다."),
        }

    @app.get("/api/updater/status")
    async def api_updater_status():
        """v3.0.1: 시작 시 자동 업데이트 결과(배너·수동 버튼용) 스냅샷."""
        return auto_update.status()

    @app.post("/api/updater/apply")
    async def api_updater_apply():
        """v3.0.1: Studio `/api/updater/apply` 와 같은 계약 — 확인 → 다운로드 → SHA-256 검증 → 적용 → 재시작."""
        from runtime.updater import UpdateError

        try:
            res = await asyncio.to_thread(auto_update.apply_manual)
            logger.info("업데이트 적용 결과: mode=%s version=%s", res.get("mode"), res.get("version"))
            return res
        except UpdateInProgressError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except UpdateError as exc:
            logger.warning("업데이트 적용 실패: %s", exc)
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            logger.exception("업데이트 적용 중 예기치 않은 오류")
            raise HTTPException(status_code=500, detail=f"업데이트 적용 실패: {exc}")

    @app.get("/api/app-config")
    async def api_get_app_config():
        cfg = load_app_config()
        upd = resolved_updater_config(cfg, "runtime")
        # 보안: 토큰 값이 아니라 환경변수 이름만 노출된다.
        return {"ok": True, "version": cfg.get("version") or APP_VERSION, "updater": upd}

    @app.put("/api/app-config")
    async def api_save_app_config(body: AppConfigUpdateBody):
        updates: Dict[str, Any] = {}
        if body.updater is not None:
            updates["updater"] = dict(body.updater)
        try:
            saved = save_app_config(updates)
            logger.info("실행기 업데이트 설정 저장 (enabled=%s auto_apply=%s)", (saved.get("updater") or {}).get("enabled"), (saved.get("updater") or {}).get("auto_apply"))
            return {"ok": True, "updater": resolved_updater_config(saved, "runtime")}
        except Exception as exc:
            logger.exception("앱 설정 저장 실패")
            raise HTTPException(status_code=500, detail=f"앱 설정 저장 실패: {exc}")

    # --- 실행 중 워커 프록시(대화 테스트) ---
    @app.post("/api/workers/{preset_id}/chat")
    async def api_worker_chat(preset_id: str, body: ProxyChatBody):
        worker = mgr.get_worker(preset_id)
        if not worker:
            raise HTTPException(status_code=409, detail=f"프리셋 '{preset_id}'이(가) 실행 중이 아닙니다. 먼저 실행해 주세요.")
        import httpx

        try:
            async with httpx.AsyncClient(timeout=90.0) as client:
                resp = await client.post(f"http://127.0.0.1:{worker['port']}/api/chat", json={"text": body.text, "no_api": body.no_api})
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail=f"워커 응답 오류(HTTP {resp.status_code}): {resp.text[:200]}")
            data = resp.json()
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"워커 연결 실패: {exc.__class__.__name__}: {exc}")
        data["worker_port"] = worker["port"]
        data["audio_url_full"] = f"http://127.0.0.1:{worker['port']}{data.get('audio_url')}" if data.get("audio_url") else ""
        return data

    @app.post("/api/workers/{preset_id}/speak-test")
    async def api_worker_speak_test(preset_id: str, body: ProxySpeakBody):
        worker = mgr.get_worker(preset_id)
        if not worker:
            raise HTTPException(status_code=409, detail=f"프리셋 '{preset_id}'이(가) 실행 중이 아닙니다.")
        import httpx

        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(f"http://127.0.0.1:{worker['port']}/api/speak-test", json={"text": body.text, "emotion": body.emotion})
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail=f"워커 응답 오류(HTTP {resp.status_code}): {resp.text[:200]}")
            data = resp.json()
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"워커 연결 실패: {exc.__class__.__name__}: {exc}")
        data["audio_url_full"] = f"http://127.0.0.1:{worker['port']}{data.get('audio_url')}" if data.get("audio_url") else ""
        return data

    @app.get("/api/workers/{preset_id}/status")
    async def api_worker_status(preset_id: str):
        worker = mgr.get_worker(preset_id)
        if not worker:
            return {"ok": True, "running": False, "preset_id": preset_id}
        return {"ok": True, "running": True, **worker}

    return app


# ---------------------------------------------------------------------------
# 워커 앱 (프리셋 1개 = 프로세스 1개 · 독립 포트 · 독립 기억 폴더)
# ---------------------------------------------------------------------------


class ChatBody(BaseModel):
    text: str
    no_api: bool = False


class EmotionBody(BaseModel):
    emotion: str = "neutral"


class SpeakTestBody(BaseModel):
    text: str
    emotion: str = "happy"


class _WsHub:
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
        dead = []
        for ws in self.active:
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


def create_worker_app(
    preset_id: str,
    *,
    presets_dir: Path | str | None = None,
    runtime_dir: Path | str | None = None,
    worker_dir: Path | str | None = None,
    wake_active: bool = False,
) -> FastAPI:
    pid = preset_store.validate_preset_id(preset_id)
    p_root = preset_store.resolve_presets_dir(presets_dir)
    rt_root = preset_store.resolve_runtime_dir(runtime_dir)
    wdir = Path(worker_dir).expanduser().resolve() if worker_dir else preset_store.worker_dir(pid, rt_root)
    wdirs = {
        "root": wdir,
        "memory": wdir / "memory",
        "logs": wdir / "logs",
        "cache": wdir / "cache",
        "state": wdir / "state",
    }
    for d in wdirs.values():
        d.mkdir(parents=True, exist_ok=True)
    # 워커 캐시(TTS) 격리
    os.environ["VTUBER_TTS_CACHE_DIR"] = str(wdirs["cache"] / "tts")
    memory_path = wdirs["memory"] / "memory.json"
    usage_path = wdirs["state"] / "usage.json"
    worker_lock = threading.RLock()
    hub = _WsHub()
    started_at = time.time()

    def _shared_servers() -> Dict[str, Any]:
        settings = preset_store.load_settings()
        conf = {"ollama_url": "http://127.0.0.1:11434", "gpt_sovits_url": "http://127.0.0.1:9880"}
        conf.update({k: v for k, v in (settings.get("shared_servers") or {}).items() if v})
        if os.environ.get("VTUBER_SHARED_OLLAMA_URL", "").strip():
            conf["ollama_url"] = os.environ["VTUBER_SHARED_OLLAMA_URL"].strip()
        if os.environ.get("VTUBER_SHARED_SOVITS_URL", "").strip():
            conf["gpt_sovits_url"] = os.environ["VTUBER_SHARED_SOVITS_URL"].strip()
        return conf

    def _read_worker_memory() -> Dict[str, Any]:
        if memory_path.is_file():
            try:
                data = json.loads(memory_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("summary", "")
                    data.setdefault("user_notes", [])
                    data.setdefault("history", [])
                    return data
            except Exception:
                pass
        # 최초 실행 시 프리셋 기본 기억 템플릿을 워커 폴더로 복사(프리셋 폴더는 읽기만)
        try:
            loaded = preset_store.load_preset(pid, p_root)
            tmpl = dict(loaded.get("memory") or {})
            tmpl["history"] = []
        except Exception:
            tmpl = {"summary": "", "user_notes": [], "history": []}
        preset_store._write_json_atomic(memory_path, tmpl)
        return tmpl

    def _read_usage() -> Dict[str, Any]:
        if usage_path.is_file():
            try:
                data = json.loads(usage_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {"daily_usage": {"date": "", "api_calls": 0, "estimated_cost_usd": 0.0}}

    def _worker_pack() -> Dict[str, Any]:
        mem = _read_worker_memory()
        usage = _read_usage().get("daily_usage") or {}
        loaded = preset_store.load_preset(pid, p_root)
        brain = dict(loaded.get("brain") or {})
        brain["daily_usage"] = usage
        pack = preset_store.build_runtime_pack(pid, p_root, memory_override=mem, brain_override=brain)
        pack = apply_shared_overrides(pack, _shared_servers())
        # 워커 팩은 원시 api_key 를 싣지 않는다
        if isinstance(pack.get("brain"), dict):
            pack["brain"]["api_key"] = ""
        return pack

    app = FastAPI(title=f"AI-Agent-Runtime Worker · {pid}", version=APP_VERSION)

    @app.get("/")
    async def index():
        return RedirectResponse(url=f"/obs?preset={pid}")

    @app.get("/obs")
    async def obs_page():
        return _static_file("obs.html", "text/html; charset=utf-8")

    @app.get("/avatar.js")
    async def avatar_js():
        return _static_file("avatar.js", "application/javascript; charset=utf-8")

    @app.get("/static/avatar.js")
    async def static_avatar_js():
        # obs.html(v2.4.0 호환)이 /static/avatar.js 를 참조한다.
        return _static_file("avatar.js", "application/javascript; charset=utf-8")

    @app.get("/api/health")
    async def api_health():
        return {
            "status": "ok",
            "version": APP_VERSION,
            "product": app_product(),
            "mode": "worker",
            "preset_id": pid,
            "port": int(os.environ.get("VTUBER_WORKER_PORT", "0") or 0),
            "wake_active": bool(wake_active),
            "worker_dir": str(wdir),
            "started_at": started_at,
        }

    @app.get("/api/preset-pack")
    async def api_preset_pack():
        try:
            return _worker_pack()
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())

    @app.get("/api/packs/{pack_id}")
    async def api_get_pack(pack_id: str):
        # obs.html(v2.4.0) 호환: 이 워커의 프리셋만 반환
        if str(pack_id or "").strip().lower() != pid:
            raise HTTPException(status_code=404, detail="이 워커의 프리셋이 아닙니다.")
        return _worker_pack()

    @app.get("/preset-assets/{preset_id}/{asset_path:path}")
    async def api_asset(preset_id: str, asset_path: str):
        if str(preset_id or "").strip().lower() != pid:
            raise HTTPException(status_code=403, detail="다른 프리셋의 자산에는 접근할 수 없습니다.")
        return _serve_preset_asset(p_root, pid, asset_path)

    @app.get("/api/audio/{filename}")
    async def api_audio(filename: str):
        safe_name = Path(str(filename)).name
        target = audio_cache_dir() / safe_name
        if not safe_name or not target.is_file() or target.stat().st_size == 0:
            raise HTTPException(status_code=404, detail="오디오 파일을 찾을 수 없습니다.")
        media = "audio/mpeg" if target.suffix.lower() == ".mp3" else "audio/wav"
        return FileResponse(str(target), media_type=media)

    @app.get("/api/memory")
    async def api_memory():
        return {"ok": True, "preset_id": pid, "memory": _read_worker_memory()}

    @app.post("/api/chat")
    async def api_chat(body: ChatBody):
        if not str(body.text or "").strip():
            raise HTTPException(status_code=400, detail="메시지를 입력해 주세요.")
        try:
            pack = _worker_pack()
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())
        result = await generate_reply(body.text, pack, force_no_api=body.no_api)
        # 기억·사용량은 워커 전용 폴더에만 기록한다(프리셋 폴더 읽기 전용 계약)
        with worker_lock:
            mem = _read_worker_memory()
            hist = list(mem.get("history") or [])
            hist.append({"role": "user", "content": body.text})
            hist.append({"role": "assistant", "content": result["reply"], "emotion": result["emotion"]})
            mem["history"] = hist[-40:]
            preset_store._write_json_atomic(memory_path, mem)
            usage = _read_usage()
            usage["daily_usage"] = result["daily_usage"]
            usage["updated_at"] = preset_store._now_iso()
            preset_store._write_json_atomic(usage_path, usage)

        voice_cfg = pack.get("voice") or {}
        tts_res = await synthesize_speech(result["reply"], voice_cfg)
        speech_rate = float(voice_cfg.get("rate", 1.05) or 1.05)
        visemes = text_to_visemes(result["reply"], speech_rate=speech_rate)
        payload = {
            "type": "speak",
            "preset_id": pid,
            "pack_id": pid,
            "mode": "vtuber",
            "render_avatar": True,
            "text": result["reply"],
            "reply": result["reply"],
            "emotion": result["emotion"],
            "visemes": visemes,
            "engine": result["engine"],
            "filtered": result["filtered"],
            "notice": " / ".join(x for x in [result["notice"], tts_res.get("note")] if x),
            "daily_usage": result["daily_usage"],
            "latency_ms": result["latency_ms"],
            "audio_url": tts_res.get("audio_url"),
            "fallback_browser_tts": tts_res.get("fallback_browser", False),
            "tts_provider": tts_res.get("provider", ""),
        }
        await hub.broadcast(payload)
        return payload

    @app.post("/api/emotion")
    async def api_emotion(body: EmotionBody):
        await hub.broadcast({"type": "emotion", "preset_id": pid, "emotion": body.emotion})
        return {"ok": True}

    @app.post("/api/speak-test")
    async def api_speak_test(body: SpeakTestBody):
        try:
            pack = _worker_pack()
        except PresetError as exc:
            return JSONResponse(status_code=400, content=exc.to_dict())
        voice_cfg = pack.get("voice") or {}
        visemes = text_to_visemes(body.text, speech_rate=float(voice_cfg.get("rate", 1.05) or 1.05))
        tts_res = await synthesize_speech(body.text, voice_cfg)
        payload = {
            "type": "speak",
            "preset_id": pid,
            "pack_id": pid,
            "render_avatar": True,
            "text": body.text,
            "reply": body.text,
            "emotion": body.emotion,
            "visemes": visemes,
            "engine": "voice-test",
            "audio_url": tts_res.get("audio_url"),
            "fallback_browser_tts": tts_res.get("fallback_browser", False),
            "tts_provider": tts_res.get("provider", ""),
            "notice": tts_res.get("note") or "",
        }
        await hub.broadcast(payload)
        return payload

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket):
        origin = websocket.headers.get("origin")
        if origin:
            try:
                if urlparse(origin).hostname not in LOCAL_HOSTS:
                    await websocket.close(code=1008)
                    return
            except Exception:
                await websocket.close(code=1008)
                return
        await hub.connect(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            hub.disconnect(websocket)

    return app


def worker_logging(worker_dir: Path) -> Path:
    try:
        return setup_file_logging("worker", base_dir=worker_dir)
    except Exception:
        logs = worker_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        return logs / "worker.log"


def build_app_from_env() -> FastAPI:
    """`python -m runtime.runtime_server` 로 실행할 때의 진입점(개발/디버그용)."""
    preset_id = os.environ.get("VTUBER_WORKER_PRESET", "").strip()
    if preset_id:
        return create_worker_app(
            preset_id,
            presets_dir=os.environ.get("AI_VTUBER_PRESETS_DIR") or None,
            runtime_dir=os.environ.get("AI_VTUBER_RUNTIME_DIR") or None,
            worker_dir=os.environ.get("VTUBER_WORKER_DIR") or None,
            wake_active=os.environ.get("VTUBER_WAKE_ACTIVE") == "1",
        )
    return create_manager_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    port = int(os.environ.get("VTUBER_PORT", os.environ.get("VTUBER_WORKER_PORT", "18080")))
    uvicorn.run(build_app_from_env(), host="127.0.0.1", port=port, log_config=None, access_log=False, log_level="warning")
