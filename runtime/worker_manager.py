"""Runtime 워커 매니저 (v3.0.2) — 프리셋별 독립 워커 프로세스 감독 · 자원 게이트 · 호출어 1개 정책.

설계 계약:
- 프리셋 1개 = 워커 프로세스 1개. 워커마다 독립 포트(18100~18199) · 독립 `/obs` · 독립 기억 폴더
  (`Runtime/workers/<preset-id>/{memory,logs,cache,state}`) 를 배정한다. 프리셋 폴더에는 절대 쓰지 않는다.
- 무거운 LLM(Ollama 11434)·TTS(GPT-SoVITS 9880)는 프리셋마다 새로 띄우지 않고 **공유 서버 1개**로 라우팅한다.
- 여러 프리셋 동시 실행 요청 시 RAM/VRAM 여유를 검사해 `여유 충분 / 주의 / 위험` 신호등과 경고를 돌려주고,
  `confirm=True` 없이 위험·주의(동시 실행)면 `WorkerError("RESOURCE_WARNING", details=...)` 로 막는다.
- 호출어(웨이크워드) 활성 워커는 기본 1개만 허용한다(새로 지정하면 이전 활성 워커는 자동 해제).
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from runtime.paths import APP_VERSION, resolve_app_dir, subprocess_no_window_kwargs
from shared import preset_store
from shared.preset_store import PresetError

DEFAULT_MANAGER_PORT = 18080
WORKER_PORT_RANGE = (18100, 18199)
DEFAULT_ESTIMATED_RAM_MB = 380
DEFAULT_ESTIMATED_VRAM_MB = 128
MIN_FREE_RAM_MB_DANGER = 256
MIN_FREE_RAM_MB_CAUTION = 1024
MIN_FREE_VRAM_MB = 512
DEFAULT_SHARED_SERVERS = {
    "ollama_url": "http://127.0.0.1:11434",
    "gpt_sovits_url": "http://127.0.0.1:9880",
}


class WorkerError(RuntimeError):
    def __init__(self, code: str, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = str(code or "WORKER_ERROR")
        self.message = str(message or "워커 처리 오류")
        self.details = dict(details or {})

    def to_dict(self) -> Dict[str, Any]:
        out = {"ok": False, "code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------------------
# 자원 측정 · 평가 (순수 함수)
# ---------------------------------------------------------------------------


def _probe_vram_nvidia_smi(timeout_sec: float = 4.0) -> Dict[str, Any]:
    nvsmi = shutil.which("nvidia-smi")
    if not nvsmi:
        return {"vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None}
    try:
        proc = subprocess.run(
            [nvsmi, "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_sec, check=False, shell=False, **subprocess_no_window_kwargs(),
        )
        if proc.returncode != 0:
            raise RuntimeError("nvidia-smi failed")
        total, free = 0, None
        for line in (proc.stdout or "").splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 2:
                continue
            try:
                t_mb = int(float(parts[0]))
                f_mb = int(float(parts[1]))
            except ValueError:
                continue
            total += t_mb
            free = f_mb if free is None else min(free, f_mb)
        if total > 0 and free is not None:
            return {"vram_detected": True, "vram_total_mb": total, "vram_free_mb": free}
    except Exception:
        pass
    return {"vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None}


def default_resource_probe() -> Dict[str, Any]:
    """설치/가용 RAM + (가능 시) NVIDIA 무료 VRAM 을 측정한다."""
    out: Dict[str, Any] = {
        "total_ram_mb": None, "available_ram_mb": None,
        "vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None,
        "measured_at": _now_iso(),
    }
    try:
        import psutil  # type: ignore

        vm = psutil.virtual_memory()
        out["total_ram_mb"] = int(vm.total // (1024 * 1024))
        out["available_ram_mb"] = int(vm.available // (1024 * 1024))
    except Exception:
        try:
            meminfo = Path("/proc/meminfo")
            if meminfo.is_file():
                vals = {}
                for line in meminfo.read_text(encoding="utf-8").splitlines():
                    k, _, rest = line.partition(":")
                    toks = rest.strip().split()
                    if toks and toks[0].isdigit():
                        vals[k] = int(toks[0]) // 1024  # kB → MB
                out["total_ram_mb"] = vals.get("MemTotal")
                out["available_ram_mb"] = vals.get("MemAvailable")
        except Exception:
            pass
    out.update(_probe_vram_nvidia_smi())
    return out


def default_shared_server_check(url: str, timeout_sec: float = 0.5) -> bool:
    """공유 서버 포트가 열려 있는지 TCP 로 빠르게 확인한다(프리셋마다 새로 띄우지 않음)."""
    try:
        host_port = str(url or "").split("://", 1)[-1].split("/", 1)[0]
        host, _, port_s = host_port.partition(":")
        port = int(port_s or 80)
        with socket.create_connection((host or "127.0.0.1", port), timeout=timeout_sec):
            return True
    except Exception:
        return False


def estimate_for_preset(loaded_preset: Dict[str, Any]) -> Dict[str, Any]:
    manifest = loaded_preset.get("manifest") or {}
    conc = manifest.get("concurrency") if isinstance(manifest.get("concurrency"), dict) else {}
    engine = manifest.get("engine") if isinstance(manifest.get("engine"), dict) else {}
    ram = conc.get("estimated_ram_mb", DEFAULT_ESTIMATED_RAM_MB)
    vram = conc.get("estimated_vram_mb", DEFAULT_ESTIMATED_VRAM_MB)
    try:
        ram = int(ram)
    except Exception:
        ram = DEFAULT_ESTIMATED_RAM_MB
    try:
        vram = int(vram)
    except Exception:
        vram = DEFAULT_ESTIMATED_VRAM_MB
    return {
        "preset_id": loaded_preset.get("id", ""),
        "estimated_ram_mb": max(32, ram),
        "estimated_vram_mb": max(0, vram),
        "renderer": str(engine.get("renderer") or "parts2d"),
    }


def evaluate_resources(
    snapshot: Dict[str, Any],
    running_estimates: List[Dict[str, Any]],
    incoming_estimates: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """자원 여유 신호등(ok/caution/danger)과 확인 필요 여부를 계산한다(순수 함수)."""
    avail = snapshot.get("available_ram_mb")
    total = snapshot.get("total_ram_mb") or 0
    add_ram = sum(int(e.get("estimated_ram_mb") or DEFAULT_ESTIMATED_RAM_MB) for e in incoming_estimates)
    add_vram = sum(int(e.get("estimated_vram_mb") or 0) for e in incoming_estimates)
    running_count = len(running_estimates)
    incoming_count = len(incoming_estimates)
    total_after = running_count + incoming_count
    warnings: List[str] = []
    level = "ok"
    projected_free: Optional[int] = None
    vram_detected = bool(snapshot.get("vram_detected"))
    vram_free = snapshot.get("vram_free_mb") if vram_detected else None
    projected_vram_free: Optional[int] = None

    if avail is None:
        if total_after >= 2:
            level = "caution"
            warnings.append("가용 RAM을 확인하지 못했습니다. 동시 실행 전에 작업 관리자에서 메모리 여유를 확인해 주세요.")
    else:
        projected_free = int(avail) - add_ram
        if projected_free < MIN_FREE_RAM_MB_DANGER:
            level = "danger"
            warnings.append(
                f"RAM 여유가 부족합니다: 현재 여유 {int(avail)}MB, 추가 예상 {add_ram}MB → 남는 여유 약 {max(0, projected_free)}MB "
                f"(안전선 {MIN_FREE_RAM_MB_DANGER}MB). 실행 중인 프리셋을 끄거나 더 가벼운 프리셋을 쓰세요."
            )
        elif projected_free < MIN_FREE_RAM_MB_CAUTION:
            level = "caution"
            warnings.append(
                f"RAM 여유가 빠듯합니다: 현재 여유 {int(avail)}MB, 추가 예상 {add_ram}MB → 남는 여유 약 {projected_free}MB. "
                "동시 실행 중 끊김이 생길 수 있습니다."
            )
    if vram_detected and vram_free is not None:
        projected_vram_free = int(vram_free) - add_vram
        if projected_vram_free < 0:
            level = "danger"
            warnings.append(
                f"GPU VRAM 여유가 부족합니다: 무료 {int(vram_free)}MB, 추가 예상 {add_vram}MB. 무거운 모델이 있는 프리셋을 끄거나 TTS 폴백(edge-tts)을 쓰세요."
            )
        elif projected_vram_free < MIN_FREE_VRAM_MB and level == "ok" and total_after >= 2:
            level = "caution"
            warnings.append(
                f"GPU VRAM 여유가 줄어듭니다(남는 여유 약 {projected_vram_free}MB). 동시 발화 시 느려질 수 있습니다."
            )
    if total_after >= 2 and incoming_count > 0:
        warnings.append("동시 실행에서는 호출어가 기본 1개 프리셋에만 활성화됩니다(나머지는 호출어 없이 대화·OBS 출력).")
        warnings.append("Ollama·GPT-SoVITS는 프리셋마다 새로 띄우지 않고 공유 서버 1개로 라우팅합니다.")
    requires_confirm = level == "danger" or (level == "caution" and total_after >= 2)
    return {
        "level": level,
        "requires_confirm": requires_confirm,
        "warnings": warnings,
        "running_count": running_count,
        "incoming_count": incoming_count,
        "total_after": total_after,
        "total_ram_mb": total,
        "available_ram_mb": avail,
        "estimated_add_ram_mb": add_ram,
        "estimated_total_ram_mb": sum(int(e.get("estimated_ram_mb") or DEFAULT_ESTIMATED_RAM_MB) for e in running_estimates) + add_ram,
        "projected_free_ram_mb": projected_free,
        "vram_detected": vram_detected,
        "vram_total_mb": snapshot.get("vram_total_mb") or 0,
        "vram_free_mb": vram_free,
        "estimated_add_vram_mb": add_vram,
        "projected_free_vram_mb": projected_vram_free,
    }


def apply_shared_overrides(pack: Dict[str, Any], shared: Dict[str, Any]) -> Dict[str, Any]:
    """프리셋 팩의 두뇌·목소리 엔드포인트를 공유 서버 1개로 라우팅한다(원본 dict 는 복사해서 수정)."""
    out = json.loads(json.dumps(pack, ensure_ascii=False))
    shared = shared or {}
    ollama = str(shared.get("ollama_url") or "").strip()
    sovits = str(shared.get("gpt_sovits_url") or "").strip()
    brain = out.get("brain")
    if isinstance(brain, dict) and ollama and brain.get("provider") in {"ollama", "hybrid", "api", None}:
        brain["ollama_url"] = ollama
    voice = out.get("voice")
    if isinstance(voice, dict) and sovits and str(voice.get("provider") or "").lower() in {"gptsovits", "melotts"}:
        voice["local_endpoint"] = sovits
    return out


# ---------------------------------------------------------------------------
# WorkerManager
# ---------------------------------------------------------------------------


class WorkerManager:
    def __init__(
        self,
        presets_dir: Path | str | None = None,
        runtime_dir: Path | str | None = None,
        *,
        port_range: Tuple[int, int] = WORKER_PORT_RANGE,
        spawn_fn: Optional[Callable[..., Any]] = None,
        health_check_fn: Optional[Callable[[int, float], bool]] = None,
        resource_probe_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        shared_server_check_fn: Optional[Callable[[str], bool]] = None,
        ready_timeout_sec: float = 20.0,
        stop_timeout_sec: float = 4.0,
        poll_interval_sec: float = 0.15,
        launcher_path: Optional[Path | str] = None,
    ) -> None:
        self.presets_dir = Path(presets_dir).expanduser().resolve() if presets_dir else None
        self.runtime_dir = Path(runtime_dir).expanduser().resolve() if runtime_dir else None
        self.port_range = (int(port_range[0]), int(port_range[1]))
        self._spawn_fn = spawn_fn
        self._health_check_fn = health_check_fn or self._default_health_check
        self._resource_probe_fn = resource_probe_fn or default_resource_probe
        self._shared_check_fn = shared_server_check_fn or default_shared_server_check
        self.ready_timeout_sec = float(ready_timeout_sec)
        self.stop_timeout_sec = float(stop_timeout_sec)
        self.poll_interval_sec = max(0.01, float(poll_interval_sec))
        self.launcher_path = Path(launcher_path).resolve() if launcher_path else None
        self._lock = threading.RLock()
        self._workers: Dict[str, Dict[str, Any]] = {}
        self._last_used: Dict[str, str] = {}
        self._wake_active: str = ""
        self._load_state()

    # --- 경로/상태 ---
    def _root(self) -> Path:
        return preset_store.resolve_presets_dir(self.presets_dir)

    def _rt(self) -> Path:
        root = preset_store.resolve_runtime_dir(self.runtime_dir)
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _state_path(self) -> Path:
        return self._rt() / "manager_state.json"

    def _load_state(self) -> None:
        path = self._state_path()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        if isinstance(data, dict):
            if isinstance(data.get("last_used"), dict):
                self._last_used = {str(k): str(v) for k, v in data["last_used"].items()}
            # 이전 프로세스의 워커 기록은 살아 있는지 확인해 필요한 것만 반영
            prev = data.get("workers") if isinstance(data.get("workers"), dict) else {}
            for pid, rec in prev.items():
                if not isinstance(rec, dict):
                    continue
                port = rec.get("port")
                proc_pid = rec.get("pid")
                if isinstance(port, int) and proc_pid and self._pid_alive(int(proc_pid)) and self._health_check_fn(port, 0.6):
                    self._workers[str(pid)] = {
                        "preset_id": str(pid),
                        "name": str(rec.get("name") or pid),
                        "port": port,
                        "pid": int(proc_pid),
                        "proc": None,
                        "obs_url": f"http://127.0.0.1:{port}/obs",
                        "wake_active": bool(rec.get("wake_active", False)),
                        "started_at": str(rec.get("started_at") or _now_iso()),
                        "worker_dir": str(rec.get("worker_dir") or ""),
                        "log_file": str(rec.get("log_file") or ""),
                        "adopted": True,
                    }
                    if rec.get("wake_active"):
                        self._wake_active = str(pid)
            if data.get("wake_active") and str(data["wake_active"]) in self._workers:
                self._wake_active = str(data["wake_active"])

    def _save_state(self) -> None:
        workers_state = {}
        for pid, rec in self._workers.items():
            workers_state[pid] = {
                "preset_id": pid, "name": rec.get("name"), "port": rec.get("port"), "pid": rec.get("pid"),
                "wake_active": bool(rec.get("wake_active")), "started_at": rec.get("started_at"),
                "worker_dir": rec.get("worker_dir"), "log_file": rec.get("log_file"),
            }
        data = {
            "schema_version": 1,
            "updated_at": _now_iso(),
            "wake_active": self._wake_active,
            "last_used": self._last_used,
            "workers": workers_state,
        }
        preset_store._write_json_atomic(self._state_path(), data)

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False

    # --- 포트 ---
    @staticmethod
    def _port_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            return s.connect_ex(("127.0.0.1", port)) != 0

    def _alloc_port(self) -> int:
        used = {int(rec["port"]) for rec in self._workers.values() if rec.get("port")}
        for port in range(self.port_range[0], self.port_range[1] + 1):
            if port in used:
                continue
            if self._port_free(port):
                return port
        raise WorkerError("NO_FREE_PORT", f"사용 가능한 워커 포트({self.port_range[0]}~{self.port_range[1]})가 없습니다.")

    # --- 헬스체크 ---
    @staticmethod
    def _default_health_check(port: int, timeout: float = 1.0) -> bool:
        try:
            import urllib.request

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=max(0.2, timeout)) as resp:
                return resp.status == 200
        except Exception:
            return False

    # --- 공유 서버 ---
    def shared_servers(self, probe: bool = False) -> Dict[str, Any]:
        settings = preset_store.load_settings()
        conf = dict(DEFAULT_SHARED_SERVERS)
        conf.update({k: v for k, v in (settings.get("shared_servers") or {}).items() if v})
        for key, env_name in (("ollama_url", "VTUBER_SHARED_OLLAMA_URL"), ("gpt_sovits_url", "VTUBER_SHARED_SOVITS_URL")):
            if os.environ.get(env_name, "").strip():
                conf[key] = os.environ[env_name].strip()
        out: Dict[str, Any] = dict(conf)
        if probe:
            out["ollama_reachable"] = bool(self._shared_check_fn(conf["ollama_url"]))
            out["gpt_sovits_reachable"] = bool(self._shared_check_fn(conf["gpt_sovits_url"]))
        return out

    # --- 카드/현황 ---
    def cards(self) -> List[Dict[str, Any]]:
        with self._lock:
            cards = preset_store.scan_presets(self._root(), include_corrupt=True)
            out = []
            for card in cards:
                c = dict(card)
                pid = str(c.get("id") or "")
                worker = self._workers.get(pid)
                c["running"] = bool(worker)
                c["port"] = worker["port"] if worker else 0
                c["obs_url"] = worker["obs_url"] if worker else ""
                c["pid"] = worker["pid"] if worker else 0
                c["started_at"] = worker["started_at"] if worker else ""
                c["wake_active"] = bool(worker and worker.get("wake_active"))
                c["last_used_at"] = self._last_used.get(pid, "")
                c["thumbnail_url"] = (
                    f"/api/preset-assets/{pid}/{c.get('thumbnail')}" if c.get("has_thumbnail") else ""
                )
                c["estimated_ram_mb"] = int((c.get("concurrency") or {}).get("estimated_ram_mb") or DEFAULT_ESTIMATED_RAM_MB)
                out.append(c)
            return out

    def _running_records(self) -> List[Dict[str, Any]]:
        out = []
        for rec in self._workers.values():
            out.append({
                "preset_id": rec["preset_id"], "name": rec.get("name") or rec["preset_id"],
                "port": rec["port"], "pid": rec.get("pid"), "obs_url": rec["obs_url"],
                "wake_active": bool(rec.get("wake_active")), "started_at": rec.get("started_at"),
                "worker_dir": rec.get("worker_dir"), "log_file": rec.get("log_file"),
                "adopted": bool(rec.get("adopted")),
            })
        return out

    def _running_estimates(self) -> List[Dict[str, Any]]:
        est: List[Dict[str, Any]] = []
        for pid, rec in self._workers.items():
            try:
                loaded = preset_store.load_preset(pid, self._root())
                est.append(estimate_for_preset(loaded))
            except Exception:
                est.append({"preset_id": pid, "estimated_ram_mb": int(rec.get("estimated_ram_mb") or DEFAULT_ESTIMATED_RAM_MB), "estimated_vram_mb": DEFAULT_ESTIMATED_VRAM_MB})
        return est

    def resource_snapshot(self) -> Dict[str, Any]:
        try:
            snap = dict(self._resource_probe_fn() or {})
        except Exception:
            snap = {"total_ram_mb": None, "available_ram_mb": None, "vram_detected": False, "vram_total_mb": 0, "vram_free_mb": None}
        snap.setdefault("measured_at", _now_iso())
        return snap

    def get_status(self, *, probe_shared: bool = False) -> Dict[str, Any]:
        with self._lock:
            snap = self.resource_snapshot()
            evaluation = evaluate_resources(snap, self._running_estimates(), [])
            return {
                "ok": True,
                "version": APP_VERSION,
                "presets_dir": str(self._root()),
                "presets_dir_source": preset_store.presets_dir_source(),
                "runtime_dir": str(self._rt()),
                "presets": self.cards(),
                "running": self._running_records(),
                "wake_active": self._wake_active,
                "resources": snap,
                "evaluation": evaluation,
                "shared_servers": self.shared_servers(probe=probe_shared),
                "port_range": list(self.port_range),
            }

    def get_worker(self, preset_id: str) -> Optional[Dict[str, Any]]:
        pid = preset_store.validate_preset_id(preset_id)
        rec = self._workers.get(pid)
        if not rec:
            return None
        return {
            "preset_id": rec["preset_id"], "name": rec.get("name"), "port": rec["port"], "pid": rec.get("pid"),
            "obs_url": rec["obs_url"], "wake_active": bool(rec.get("wake_active")), "started_at": rec.get("started_at"),
            "worker_dir": rec.get("worker_dir"), "log_file": rec.get("log_file"),
        }

    # --- 시작/중지 ---
    def _worker_env(self, preset_id: str, port: int, wake_active: bool) -> Dict[str, str]:
        env = dict(os.environ)
        shared = self.shared_servers(probe=False)
        env.update({
            "AI_VTUBER_PRODUCT": "runtime",
            "AI_VTUBER_PRESETS_DIR": str(self._root()),
            "AI_VTUBER_RUNTIME_DIR": str(self._rt()),
            "VTUBER_WORKER_PRESET": preset_id,
            "VTUBER_WORKER_PORT": str(port),
            "VTUBER_WAKE_ACTIVE": "1" if wake_active else "0",
            "VTUBER_SHARED_OLLAMA_URL": str(shared.get("ollama_url") or ""),
            "VTUBER_SHARED_SOVITS_URL": str(shared.get("gpt_sovits_url") or ""),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        })
        return env

    def _default_spawn(self, preset_id: str, port: int, worker_dir: Path, wake_active: bool, env: Dict[str, str]) -> Any:
        args = [
            "--worker", preset_id,
            "--port", str(port),
            "--presets-dir", str(self._root()),
            "--runtime-dir", str(self._rt()),
            "--worker-dir", str(worker_dir),
            "--wake-active" if wake_active else "--no-wake",
        ]
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, *args]
            cwd = str(Path(sys.executable).resolve().parent)
        else:
            launcher = self.launcher_path or (resolve_app_dir() / "launch_runtime.pyw")
            cmd = [sys.executable, str(launcher), *args]
            cwd = str(resolve_app_dir())
        log_file = worker_dir / "logs" / "worker_stdout.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_handle = open(log_file, "a", encoding="utf-8")
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, env=env, shell=False,
                stdout=log_handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                **subprocess_no_window_kwargs(),
            )
        finally:
            try:
                log_handle.close()
            except Exception:
                pass
        return proc

    def _wait_ready(self, port: int, proc: Any) -> Tuple[bool, str]:
        deadline = time.time() + self.ready_timeout_sec
        while time.time() < deadline:
            try:
                if proc is not None and hasattr(proc, "poll") and proc.poll() is not None:
                    return False, f"워커 프로세스가 곧바로 종료되었습니다(exit={proc.poll()})."
            except Exception:
                pass
            try:
                if self._health_check_fn(port, min(1.0, max(0.2, deadline - time.time()))):
                    return True, ""
            except Exception:
                pass
            time.sleep(self.poll_interval_sec)
        return False, f"워커가 {self.ready_timeout_sec:.0f}초 안에 응답하지 않았습니다(http://127.0.0.1:{port}/api/health)."

    def _stop_proc(self, rec: Dict[str, Any]) -> None:
        proc = rec.get("proc")
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=self.stop_timeout_sec)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        else:
            # 이전 매니저가 남긴 프로세스 채택분
            pid = int(rec.get("pid") or 0)
            if pid > 0 and pid != os.getpid():
                try:
                    os.terminate(pid)
                except Exception:
                    pass

    def _log_tail(self, worker_dir: Path, max_bytes: int = 1200) -> str:
        log_file = worker_dir / "logs" / "worker_stdout.log"
        if not log_file.is_file():
            return ""
        try:
            raw = log_file.read_bytes()[-max_bytes:]
            return raw.decode("utf-8", errors="replace").strip()
        except Exception:
            return ""

    def _start_one(
        self,
        preset_id: str,
        *,
        wake_active: Optional[bool],
        snap: Dict[str, Any],
        skip_resource_check: bool,
        confirm: bool,
    ) -> Dict[str, Any]:
        loaded = preset_store.load_preset(preset_id, self._root())  # draws PresetError for corrupt presets
        pid = loaded["id"]
        if pid in self._workers:
            rec = self._workers[pid]
            return {"ok": True, "already_running": True, "worker": self.get_worker(pid), "warnings": []}
        est = estimate_for_preset(loaded)
        existing = self._running_estimates()
        evaluation = evaluate_resources(snap, existing, [est])
        if not skip_resource_check and evaluation["requires_confirm"] and not confirm:
            raise WorkerError(
                "RESOURCE_WARNING",
                "자원 여유가 부족하거나 동시 실행 확인이 필요합니다: " + " / ".join(evaluation["warnings"][:2]),
                details=evaluation,
            )
        # 호출어 정책: 동시 실행 시 기본 1개만
        if wake_active is None:
            want_wake = not any(bool(r.get("wake_active")) for r in self._workers.values())
        else:
            want_wake = bool(wake_active)
        demoted: List[str] = []
        if want_wake:
            for other_id, other in self._workers.items():
                if other.get("wake_active"):
                    other["wake_active"] = False
                    demoted.append(other_id)

        port = self._alloc_port()
        dirs = preset_store.ensure_worker_dirs(pid, self._rt())
        worker_dir = dirs["root"]
        # 워커 기억 초기화: 프리셋의 기본 기억 템플릿을 최초 1회만 복사(이후 실제 기억은 워커 폴더에만 저장)
        wmem = dirs["memory"] / "memory.json"
        if not wmem.is_file():
            tmpl = dict(loaded.get("memory") or {})
            tmpl["history"] = []
            preset_store._write_json_atomic(wmem, tmpl)
        # 프리셋 기억 템플릿이 바뀌었으면? 실행 중에는 건드리지 않는다(격리 원칙)
        env = self._worker_env(pid, port, want_wake)
        env["VTUBER_WORKER_DIR"] = str(worker_dir)
        env["VTUBER_TTS_CACHE_DIR"] = str(dirs["cache"] / "tts")
        spawn = self._spawn_fn or self._default_spawn
        try:
            proc = spawn(pid, port, worker_dir, want_wake, env)
        except Exception as exc:
            raise WorkerError("SPAWN_FAILED", f"워커 프로세스를 시작하지 못했습니다: {exc.__class__.__name__}: {exc}") from exc
        ok, err = self._wait_ready(port, proc)
        if not ok:
            try:
                if hasattr(proc, "terminate"):
                    proc.terminate()
            except Exception:
                pass
            tail = self._log_tail(worker_dir)
            detail = f"{err}" + (f" | 로그: {tail[-400:]}" if tail else "")
            raise WorkerError("WORKER_START_FAILED", f"프리셋 '{pid}' 워커 시작 실패: {detail}")
        rec = {
            "preset_id": pid,
            "name": loaded["name"],
            "port": port,
            "pid": int(getattr(proc, "pid", 0) or 0),
            "proc": proc,
            "obs_url": f"http://127.0.0.1:{port}/obs",
            "obs_url_alt": f"http://127.0.0.1:{port}/obs?preset={pid}",
            "wake_active": want_wake,
            "started_at": _now_iso(),
            "worker_dir": str(worker_dir),
            "log_file": str(worker_dir / "logs" / "worker_stdout.log"),
            "estimated_ram_mb": est["estimated_ram_mb"],
        }
        self._workers[pid] = rec
        if want_wake:
            self._wake_active = pid
        self._last_used[pid] = rec["started_at"]
        preset_store._write_json_atomic(dirs["state"] / "worker.json", {
            "preset_id": pid, "port": port, "pid": rec["pid"], "wake_active": want_wake,
            "started_at": rec["started_at"], "preset_dir": loaded["dir"],
        })
        self._save_state()
        warnings = list(evaluation["warnings"])
        if demoted:
            warnings.append(f"호출어는 1개만 활성화됩니다: '{', '.join(demoted)}'의 호출어를 해제하고 '{pid}'로 지정했습니다.")
        return {
            "ok": True,
            "already_running": False,
            "worker": self.get_worker(pid),
            "evaluation": evaluation,
            "warnings": warnings,
            "demoted_wake": demoted,
        }

    def start_worker(self, preset_id: str, *, wake_active: Optional[bool] = None, confirm: bool = False) -> Dict[str, Any]:
        with self._lock:
            pid = preset_store.validate_preset_id(preset_id)
            snap = self.resource_snapshot()
            return self._start_one(pid, wake_active=wake_active, snap=snap, skip_resource_check=False, confirm=confirm)

    def start_many(self, preset_ids: List[str], *, confirm: bool = False) -> Dict[str, Any]:
        with self._lock:
            pids: List[str] = []
            for raw in preset_ids or []:
                pid = preset_store.validate_preset_id(raw)
                if pid not in pids:
                    pids.append(pid)
            if not pids:
                raise WorkerError("EMPTY_REQUEST", "동시 실행할 프리셋을 선택해 주세요.")
            loaded_map: Dict[str, Dict[str, Any]] = {}
            incoming_est: List[Dict[str, Any]] = []
            for pid in pids:
                if pid in self._workers:
                    continue
                loaded = preset_store.load_preset(pid, self._root())
                loaded_map[pid] = loaded
                incoming_est.append(estimate_for_preset(loaded))
            snap = self.resource_snapshot()
            evaluation = evaluate_resources(snap, self._running_estimates(), incoming_est)
            if evaluation["requires_confirm"] and not confirm:
                raise WorkerError(
                    "RESOURCE_WARNING",
                    "동시 실행 전 자원 여유 확인이 필요합니다: " + " / ".join(evaluation["warnings"][:2]),
                    details=evaluation,
                )
            started: List[Dict[str, Any]] = []
            errors: List[Dict[str, Any]] = []
            for idx, pid in enumerate(pids):
                if pid in self._workers and pid not in loaded_map:
                    existing = self.get_worker(pid)
                    if existing:
                        started.append({"preset_id": pid, "already_running": True, **existing})
                    continue
                # 첫 번째만 호출어 활성(나머지는 기본 비활성)
                want_wake = (idx == 0) if not any(r.get("wake_active") for r in self._workers.values()) else False
                try:
                    res = self._start_one(pid, wake_active=want_wake, snap=snap, skip_resource_check=True, confirm=True)
                    started.append({"preset_id": pid, **res})
                except (PresetError, WorkerError) as exc:
                    errors.append({"preset_id": pid, "code": getattr(exc, "code", "ERROR"), "message": str(exc)})
            if errors and not started:
                first = errors[0]
                raise WorkerError(first["code"], first["message"])
            return {
                "ok": len(errors) == 0,
                "started": started,
                "errors": errors,
                "evaluation": evaluation,
                "warnings": list(evaluation["warnings"]),
            }

    def switch_to(self, preset_id: str, *, confirm: bool = False) -> Dict[str, Any]:
        """현재 실행 중인 프리셋을 모두 정지하고 선택한 프리셋 하나로 전환 실행한다."""
        with self._lock:
            pid = preset_store.validate_preset_id(preset_id)
            stopped = [p for p in list(self._workers.keys()) if p != pid]
            for other in stopped:
                self.stop_worker(other)
            res = self.start_worker(pid, wake_active=True, confirm=confirm)
            res["stopped_others"] = stopped
            return res

    def stop_worker(self, preset_id: str) -> Dict[str, Any]:
        with self._lock:
            pid = preset_store.validate_preset_id(preset_id)
            rec = self._workers.get(pid)
            if rec is None:
                return {"ok": True, "stopped": False, "running": self._running_records(), "wake_active": self._wake_active}
            self._stop_proc(rec)
            self._workers.pop(pid, None)
            if self._wake_active == pid:
                self._wake_active = ""
                for other in self._workers.values():
                    other["wake_active"] = False
            self._save_state()
            return {"ok": True, "stopped": True, "preset_id": pid, "running": self._running_records(), "wake_active": self._wake_active}

    def stop_all(self) -> Dict[str, Any]:
        with self._lock:
            stopped: List[str] = []
            for pid in list(self._workers.keys()):
                rec = self._workers.pop(pid)
                self._stop_proc(rec)
                stopped.append(pid)
            self._wake_active = ""
            self._save_state()
            return {"ok": True, "stopped": stopped, "running": []}

    def set_wake_active(self, preset_id: str) -> Dict[str, Any]:
        with self._lock:
            if not str(preset_id or "").strip():
                for rec in self._workers.values():
                    rec["wake_active"] = False
                self._wake_active = ""
                self._save_state()
                return {"ok": True, "wake_active": "", "running": self._running_records()}
            pid = preset_store.validate_preset_id(preset_id)
            if pid not in self._workers:
                raise WorkerError("NOT_RUNNING", f"프리셋 '{pid}'이(가) 실행 중이 아닙니다. 먼저 실행해 주세요.")
            for other_id, rec in self._workers.items():
                rec["wake_active"] = other_id == pid
            self._wake_active = pid
            self._save_state()
            return {"ok": True, "wake_active": pid, "running": self._running_records()}

    def stop_port(self, port: int) -> None:  # pragma: no cover - shutdown hook helper
        for rec in list(self._workers.values()):
            if int(rec.get("port") or 0) == int(port):
                self.stop_worker(rec["preset_id"])
                return
