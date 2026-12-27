"""v3.0.3 — 실행 시 자동 업데이트 오케스트레이터 (AI-Character-Studio · AI-Agent-Runtime 공용).

동작 계약
- 서버 startup 이벤트에서 프로세스당 1회, 백그라운드 스레드로 조용히 확인한다.
- `updater.enabled` 가 false 면 아무것도 하지 않는다.
- 최신이면 아무것도 하지 않는다(다음 실행도 다시 확인).
- 새 버전이 있고 `updater.auto_apply` 가 true 면 다운로드 → SHA-256 검증 → 적용 → (frozen exe) updater.bat 재기동.
  `auto_apply` 가 false 면 상태만 `available` 로 남긴다(프론트 배너 + 수동 '지금 업데이트' 버튼).
- 확인 실패(오프라인·타임아웃 등)는 앱 실행을 막지 않고 상태(`error`)만 남긴다.
- 자동 적용 실패(해시 불일치·손상 ZIP·파일 잠김 등)는 상태(`error`)만 남기고 앱은 그대로 계속 실행한다.
  같은 버전에 대한 자동 시도는 `.update_state.json` 에 기록해 다음 실행에서도 반복하지 않는다
  (수동 '지금 업데이트'는 언제든 허용).
- `perform_update()` 의 파일 잠금(`.update_lock`)으로 두 인스턴스의 동시 교체를 막는다.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from runtime import updater as _updater
from runtime.paths import (
    APP_VERSION,
    app_product,
    load_app_config,
    resolve_app_dir,
    resolved_updater_config,
)

logger = logging.getLogger("vtuber.auto_update")

UPDATE_STATE_FILENAME = ".update_state.json"
# 같은 버전의 자동 적용이 실패한 뒤에는 이 시간 동안 자동으로 다시 시도하지 않는다(무한 재시도 금지).
AUTO_RETRY_COOLDOWN_SEC = 24 * 60 * 60
EXIT_DELAY_SEC = 1.2

_IDLE_STATE: Dict[str, Any] = {
    "ok": True,
    "state": "idle",
    "enabled": True,
    "auto_apply": True,
    "has_update": False,
    "current_version": APP_VERSION,
    "latest_version": "",
    "mode": "",
    "requires_exit": False,
    "suppressed": False,
    "message": "",
    "checked_at": "",
    "finished_at": "",
}


class UpdateInProgressError(RuntimeError):
    """이미 다른(또는 같은) 요청이 업데이트를 진행 중일 때."""


def _iso_now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _norm_ver(v: Any) -> str:
    return str(v or "").strip().lstrip("vV")


class AutoUpdateManager:
    def __init__(self, *, app_dir: Path | str | None = None, log: Optional[logging.Logger] = None) -> None:
        self._app_dir = Path(app_dir).resolve() if app_dir else None
        self._log = log or logger
        self._state: Dict[str, Any] = dict(_IDLE_STATE)
        self._state_lock = threading.Lock()
        self._start_guard = threading.Lock()
        self._apply_guard = threading.Lock()
        self._started = False
        self._thread: Optional[threading.Thread] = None
        self._exit_scheduler: Optional[Callable[[float], Any]] = None

    # ------------------------------------------------------------------ 설정/상태
    def set_app_dir(self, path: Path | str | None) -> None:
        self._app_dir = Path(path).resolve() if path else None

    def set_exit_scheduler(self, fn: Optional[Callable[[float], Any]]) -> None:
        """업데이트 적용 후 앱을 종료(재기동 대기)시킬 콜백을 등록한다."""
        self._exit_scheduler = fn

    def _dir(self) -> Path:
        return self._app_dir if self._app_dir is not None else resolve_app_dir()

    def _state_file(self) -> Path:
        return self._dir() / UPDATE_STATE_FILENAME

    def _read_state_file(self) -> Dict[str, Any]:
        try:
            data = json.loads(self._state_file().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_state_file(self, data: Dict[str, Any]) -> None:
        try:
            path = self._state_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(path))
        except Exception as exc:  # pragma: no cover - 상태 기록 실패는 치명적이지 않음
            self._log.warning("업데이트 상태 파일 기록 실패: %s", exc)

    def _set(self, **kwargs: Any) -> Dict[str, Any]:
        with self._state_lock:
            self._state.update(kwargs)
            return dict(self._state)

    def status(self) -> Dict[str, Any]:
        with self._state_lock:
            snap = dict(self._state)
        snap["product"] = app_product()
        return snap

    def reset_for_tests(self) -> None:
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=5.0)
        self._thread = None
        self._started = False
        self._state = dict(_IDLE_STATE)

    # ------------------------------------------------------------------ 시작 시 자동 업데이트
    def start_startup_check(self) -> bool:
        """FastAPI startup 이벤트에서 호출. 프로세스당 1회만 백그라운드 스레드로 실행한다."""
        with self._start_guard:
            if self._started:
                return False
            self._started = True
        t = threading.Thread(target=self._startup_worker, name="vtuber-auto-update", daemon=True)
        self._thread = t
        t.start()
        return True

    def wait(self, timeout: float = 10.0) -> bool:
        t = self._thread
        if t is None:
            return True
        t.join(timeout)
        return not t.is_alive()

    def _startup_worker(self) -> None:
        try:
            self._run_startup()
        except Exception:  # pragma: no cover - 어떤 경우에도 앱 실행은 유지
            self._log.exception("자동 업데이트 처리 중 예기치 않은 오류(앱은 계속 실행)")
            self._set(state="error", ok=False, message="업데이트 처리 중 예기치 않은 오류가 있었지만 현재 버전으로 계속 실행합니다.", finished_at=_iso_now())

    def _run_startup(self) -> Dict[str, Any]:
        app_dir = self._dir()
        cfg = load_app_config(app_dir)
        upd_cfg = resolved_updater_config(cfg)
        cur = _updater.effective_app_version(cfg.get("version"), APP_VERSION)
        auto = bool(upd_cfg.get("auto_apply", True))
        enabled = bool(upd_cfg.get("enabled", False))
        manifest_url = str(upd_cfg.get("manifest_url") or "").strip()

        applied_notice = self._consume_applied_notice(cur)
        self._set(
            ok=True, state="checking", enabled=enabled, auto_apply=auto, has_update=False,
            current_version=cur, latest_version="", mode="", requires_exit=False, suppressed=False,
            message="새 버전을 확인하는 중...", checked_at=_iso_now(), finished_at="",
        )
        if not enabled:
            return self._set(state="disabled", ok=True, message="자동 업데이트가 꺼져 있습니다.", finished_at=_iso_now())
        if not manifest_url:
            return self._set(state="disabled", ok=True, message="업데이트 주소가 비어 있어 업데이트를 건너뜁니다.", finished_at=_iso_now())

        try:
            info = _updater.check_for_update(upd_cfg, cur)
        except Exception as exc:
            msg = str(exc) if isinstance(exc, _updater.UpdateError) else f"업데이트 확인 중 오류: {exc}"
            self._log.warning("시작 자동 업데이트 확인 실패: %s", msg)
            prefix = f"{applied_notice} " if applied_notice else ""
            return self._set(
                state="error", ok=False, has_update=False,
                message=f"{prefix}업데이트 확인 실패: {msg} — 현재 버전(v{cur})으로 계속 실행합니다.",
                finished_at=_iso_now(),
            )
        if info is None:
            return self._set(state="disabled", ok=True, message="업데이트 채널이 꺼져 있습니다.", finished_at=_iso_now())

        if not info.has_update:
            self._clear_failed_if_resolved(cur)
            msg = f"현재 최신 버전(v{cur})입니다."
            if applied_notice:
                msg = f"{applied_notice} {msg}"
            return self._set(state="up_to_date", ok=True, has_update=False, latest_version=info.latest_version, message=msg, finished_at=_iso_now())

        self._set(
            state="available", ok=True, has_update=True, latest_version=info.latest_version,
            message=f"새 버전 {info.latest_version}을(를) 사용할 수 있습니다 (현재 v{cur}).",
        )
        if not auto:
            # 수동 모드: 배너·버튼만 제공한다.
            return self._journal()

        st = self._read_state_file()
        if self._recent_failure(st, info.latest_version):
            self._log.info("자동 업데이트 건너뜀(최근 같은 버전 실패 기록): %s", info.latest_version)
            return self._set(
                state="available", ok=True, has_update=True, suppressed=True,
                message=(
                    f"새 버전 {info.latest_version}이(가) 있지만 이전 자동 업데이트가 실패해 이번 실행에서는 건너뜁니다. "
                    "설정에서 '지금 업데이트'로 다시 시도할 수 있습니다."
                ),
                finished_at=_iso_now(),
            )

        if not self._apply_guard.acquire(blocking=False):
            return self._journal()
        try:
            return self._apply_locked(info, upd_cfg, cur, trigger="startup")
        finally:
            self._apply_guard.release()

    # ------------------------------------------------------------------ 수동 '지금 업데이트'
    def apply_manual(self) -> Dict[str, Any]:
        """수동 적용: 새로 확인한 뒤 auto_apply 와 무관하게 적용한다. 실패는 예외로 알린다."""
        app_dir = self._dir()
        cfg = load_app_config(app_dir)
        upd_cfg = resolved_updater_config(cfg)
        cur = _updater.effective_app_version(cfg.get("version"), APP_VERSION)
        enabled = bool(upd_cfg.get("enabled", False))
        manifest_url = str(upd_cfg.get("manifest_url") or "").strip()
        if not enabled or not manifest_url:
            raise _updater.UpdateError("업데이트 채널이 비활성화되었거나 URL이 비어 있습니다.")
        if not self._apply_guard.acquire(blocking=False):
            raise UpdateInProgressError("이미 업데이트가 진행 중입니다.")

        auto = bool(upd_cfg.get("auto_apply", True))
        try:
            self._set(
                ok=True, state="checking", enabled=True, auto_apply=auto, has_update=False,
                current_version=cur, latest_version="", mode="", requires_exit=False, suppressed=False,
                message="새 버전을 확인하는 중...", checked_at=_iso_now(), finished_at="",
            )
            try:
                info = _updater.check_for_update(upd_cfg, cur)
            except _updater.UpdateError as exc:
                self._set(state="error", ok=False, message=f"업데이트 확인 실패: {exc}", finished_at=_iso_now())
                raise
            if info is None or not info.has_update:
                latest = info.latest_version if info is not None else cur
                self._set(state="up_to_date", ok=True, has_update=False, latest_version=latest,
                          message=f"이미 최신 버전(v{cur})입니다.", finished_at=_iso_now())
                return {
                    "ok": True,
                    "mode": "up_to_date",
                    "state": "up_to_date",
                    "version": cur,
                    "current_version": cur,
                    "latest_version": latest,
                    "requires_exit": False,
                    "message": f"이미 최신 버전(v{cur})입니다.",
                }
            self._set(
                state="available", ok=True, has_update=True, latest_version=info.latest_version,
                message=f"새 버전 {info.latest_version}을(를) 사용할 수 있습니다 (현재 v{cur}).",
            )
            return self._apply_locked(info, upd_cfg, cur, trigger="manual")
        finally:
            self._apply_guard.release()

    # ------------------------------------------------------------------ 내부
    def _journal(self) -> Dict[str, Any]:
        with self._state_lock:
            self._state["finished_at"] = _iso_now()
            return dict(self._state)

    def _apply_locked(self, info: "_updater.UpdateInfo", upd_cfg: Dict[str, Any], cur: str, *, trigger: str) -> Dict[str, Any]:
        target_dir = self._dir()
        self._set(
            state="applying", ok=True, has_update=True, latest_version=info.latest_version,
            message=f"새 버전 {info.latest_version} 다운로드·SHA-256 검증·적용 중... (현재 v{cur})",
        )
        try:
            res = _updater.perform_update(
                info,
                target_dir,
                timeout_sec=float(upd_cfg.get("timeout_sec", 60.0) or 60.0),
                backup_dir_name=str(upd_cfg.get("backup_dir") or ".backup_prev"),
                updater_cfg=upd_cfg,
            )
        except Exception as exc:
            msg = str(exc) if isinstance(exc, _updater.UpdateError) else f"업데이트 적용 중 오류: {exc}"
            self._log.warning("업데이트 적용 실패(trigger=%s): %s", trigger, msg)
            self._record_failure(info.latest_version, msg)
            if trigger == "startup":
                self._set(
                    state="error", ok=False, has_update=True, latest_version=info.latest_version,
                    mode="", requires_exit=False,
                    message=(
                        f"자동 업데이트 실패: {msg} — 현재 버전(v{cur})으로 계속 실행합니다. "
                        "설정에서 '지금 업데이트'로 다시 시도할 수 있습니다."
                    ),
                    finished_at=_iso_now(),
                )
                return self._journal()
            self._set(
                state="error", ok=False, has_update=True, latest_version=info.latest_version,
                mode="", requires_exit=False, message=f"업데이트 실패: {msg}", finished_at=_iso_now(),
            )
            if isinstance(exc, _updater.UpdateError):
                raise
            raise _updater.UpdateError(f"업데이트 적용 실패: {exc}") from exc

        # 성공: 실패 기록 제거 + 재기동 후 표시할 완료 표시 저장
        st = self._read_state_file()
        st.pop("failed_version", None)
        st.pop("failed_at", None)
        st.pop("failed_at_iso", None)
        st.pop("failed_message", None)
        st["applied_version"] = _norm_ver(info.latest_version)
        st["applied_at"] = _iso_now()
        st["applied_mode"] = str(res.get("mode") or "")
        self._write_state_file(st)

        requires_exit = bool(res.get("requires_exit"))
        mode = str(res.get("mode") or "")
        msg = str(res.get("message") or f"{info.latest_version} 업데이트를 적용했습니다.")
        if mode == "in_place":
            msg = str(res.get("message") or msg)
        self._set(
            state="applied", ok=True, has_update=False, latest_version=info.latest_version,
            current_version=cur, mode=mode, requires_exit=requires_exit, suppressed=False,
            message=msg, finished_at=_iso_now(),
        )
        if requires_exit:
            self._request_exit()
        out = {"ok": True, **res, "state": "applied", "current_version": cur, "latest_version": info.latest_version}
        if trigger == "manual":
            out["message"] = msg
        return out

    def _request_exit(self) -> None:
        sched = self._exit_scheduler
        if sched is None:
            self._log.warning("종료 스케줄러가 없어 업데이트 재기동 대기 상태만 기록합니다.")
            return
        try:
            sched(EXIT_DELAY_SEC)
        except Exception:  # pragma: no cover
            self._log.exception("업데이트 종료 예약 중 오류")

    def _record_failure(self, latest_version: str, message: str) -> None:
        st = self._read_state_file()
        st["failed_version"] = _norm_ver(latest_version)
        st["failed_at"] = time.time()
        st["failed_at_iso"] = _iso_now()
        st["failed_message"] = str(message)[:500]
        # 적용 직전 옛 완료 표시는 의미 없으므로 제거
        st.pop("applied_version", None)
        self._write_state_file(st)

    def _recent_failure(self, st: Dict[str, Any], latest_version: str) -> bool:
        failed = _norm_ver(st.get("failed_version"))
        if not failed or failed != _norm_ver(latest_version):
            return False
        try:
            ts = float(st.get("failed_at") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts <= 0:
            return True  # 시각이 없으면 같은 버전 자동 재시도는 하지 않는다
        return (time.time() - ts) < AUTO_RETRY_COOLDOWN_SEC

    def _clear_failed_if_resolved(self, cur: str) -> None:
        st = self._read_state_file()
        failed = _norm_ver(st.get("failed_version"))
        if not failed:
            return
        if not _updater.is_newer_version(cur, failed):
            for key in ("failed_version", "failed_at", "failed_at_iso", "failed_message"):
                st.pop(key, None)
            self._write_state_file(st)

    def _consume_applied_notice(self, cur: str) -> str:
        """직전 프로세스가 적용 표시를 남겼고 지금 이 버전으로 실행 중이면 완료 메시지를 돌려준다(1회)."""
        st = self._read_state_file()
        applied = _norm_ver(st.get("applied_version"))
        if not applied:
            return ""
        try:
            same_or_older = not _updater.is_newer_version(cur, applied)  # cur >= applied
        except Exception:
            same_or_older = False
        if not same_or_older:
            return ""
        st.pop("applied_version", None)
        st.pop("applied_at", None)
        st.pop("applied_mode", None)
        self._write_state_file(st)
        if _updater.parse_version(cur) == _updater.parse_version(applied):
            return f"v{applied}(으)로 자동 업데이트되었습니다."
        return ""
