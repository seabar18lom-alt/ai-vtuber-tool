"""AI 버튜버 제작 툴 v2.4.0 — 공용 경로·버전·앱 설정·파일 로깅 유틸리티.

설계 원칙:
- PyInstaller 단일 `.exe`(`sys.frozen`)와 일반 Python 소스 실행에서 외부 데이터 폴더(`character-pack/`, `logs/`, `config/app_config.json`)를 일관되게 해석한다.
- Windows 무콘솔 모드에서 서브프로세스 실행 시 CMD 창 깜빡임을 막는 `CREATE_NO_WINDOW` 헬퍼를 제공한다.
- 사용자 앱 설정(`config/app_config.json`)은 기본값(`config/default_config.json`)과 안전하게 병합하며 원자적으로 저장한다.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict

APP_VERSION = "3.0.2"
# v3.0.1: updater 기본값(auto_apply=true)을 1회 승계하기 위한 설정 개정 번호.
# 예전 app_config.json 에는 이 키가 없고(=rev 1), auto_apply=false 가 '기본값'으로 저장돼 있다.
UPDATER_DEFAULTS_REV = 2
APP_PRODUCTS = ("suite", "studio", "runtime")
DEFAULT_ASSET_PREFIXES = {
    "suite": "ai-vtuber-tool",
    "studio": "AI-Character-Studio",
    "runtime": "AI-Agent-Runtime",
}
DEFAULT_EXE_NAMES = {
    "suite": "AI-VTuber-Tool.exe",
    "studio": "AI-Character-Studio.exe",
    "runtime": "AI-Agent-Runtime.exe",
}
CREATE_NO_WINDOW = 0x08000000
DEFAULT_UPDATER_MANIFEST_URL = "https://api.github.com/repos/seabar18lom-alt/ai-vtuber-tool/releases/latest"
DEFAULT_UPDATER_TOKEN_ENV = "VTUBER_GITHUB_TOKEN"


def app_product() -> str:
    """현재 프로세스가 어느 제품군(진입점)인지 반환한다: suite(레거시) / studio / runtime."""
    val = os.environ.get("AI_VTUBER_PRODUCT", "suite").strip().lower()
    return val if val in APP_PRODUCTS else "suite"


def resolve_packs_root(app_dir: Path | None = None) -> Path:
    """캐릭터 팩 루트 해석: 환경변수 AI_VTUBER_PACKS_ROOT(Studio 작업 사본 등) > <app_dir>/character-pack.

    Studio 는 이 환경변수를 `Presets/.studio-work` 로 설정해 기존 파이프라인 함수들이
    작업 사본을 팩으로 취급하게 한다. Runtime/레거시에서는 환경변수가 없어 항상 기존 경로를 쓴다.
    """
    env = os.environ.get("AI_VTUBER_PACKS_ROOT", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    base = Path(app_dir).resolve() if app_dir else resolve_app_dir()
    return (base / "character-pack").resolve()


def resolve_app_dir() -> Path:
    """외부 쓰기 가능 데이터(character-pack/, logs/, config/app_config.json) 기준 폴더를 반환한다."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if exe_dir.name.lower() == "dist" and (
            (exe_dir.parent / "character-pack").exists() or (exe_dir.parent / "config").exists()
        ):
            return exe_dir.parent
        return exe_dir
    return Path(__file__).resolve().parent.parent


def resolve_bundle_dir() -> Path:
    """번들 정적 자산(runtime/frontend, config/default_config.json) 기준 폴더를 반환한다."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return resolve_app_dir()


def subprocess_no_window_kwargs() -> Dict[str, Any]:
    """Windows에서 콘솔 창 깜빡임 없이 서브프로세스를 실행하기 위한 creationflags를 반환한다."""
    if sys.platform == "win32":
        return {"creationflags": CREATE_NO_WINDOW}
    return {}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged: Dict[str, Any] = dict(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


def _read_json_safe(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def default_app_config() -> Dict[str, Any]:
    return {
        "version": APP_VERSION,
        "host": "127.0.0.1",
        "port": 8765,
        "default_pack": "aki",
        "open_browser": True,
        "log_dir": "logs",
        "autostart": {
            "enabled": False,
            "preset_id": "",
            "minimized": False,
        },
        "updater": {
            "enabled": True,
            "manifest_url": DEFAULT_UPDATER_MANIFEST_URL,
            "auto_apply": True,
            "defaults_rev": UPDATER_DEFAULTS_REV,
            "token_env": DEFAULT_UPDATER_TOKEN_ENV,
            "timeout_sec": 10,
            "backup_dir": ".backup_prev",
            "asset_prefix": DEFAULT_ASSET_PREFIXES[app_product()],
            "exe_name": DEFAULT_EXE_NAMES[app_product()],
        },
    }


def resolved_updater_config(cfg: Dict[str, Any] | None = None, product: str | None = None) -> Dict[str, Any]:
    """업데이트 설정을 현재 제품(studio/runtime/suite) 기준으로 해석한다.

    `asset_prefix`·`exe_name` 은 사용자 설정이 아니라 제품별 파생값이므로 항상 현재 제품 값으로 덮어쓴다
    (app_config.json 에 저장된 값이나 번들 default_config.json 에 남은 값에 끌려가지 않게).
    """
    base = dict(cfg or {}) if cfg is not None else load_app_config()
    upd = dict(base.get("updater") or {})
    prod = str(product or app_product() or "suite").strip().lower()
    if prod not in DEFAULT_ASSET_PREFIXES:
        prod = "suite"
    upd["asset_prefix"] = DEFAULT_ASSET_PREFIXES[prod]
    upd["exe_name"] = DEFAULT_EXE_NAMES[prod]
    return upd


def _migrate_updater_defaults(cfg: Dict[str, Any], user_cfg: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """v3.0.1 설정 마이그레이션: rev 1(구버전) 사용자 저장본의 auto_apply=false 는 '기본값(false)'이 저장된 것이므로
    새 기본값(true)으로 1회 승계한다. 이후 사용자가 설정 화면에서 끄면 rev 2 로 저장돼 그 선택을 유지한다.

    주의: 번들 default_config.json 에는 새 defaults_rev=2 가 들어 있으므로, 판단은 병합본이 아니라
    사용자 app_config.json 자체의 updater.defaults_rev 로 한다.
    """
    user_upd = (user_cfg or {}).get("updater") if isinstance(user_cfg, dict) else None
    if not isinstance(user_upd, dict) or "auto_apply" not in user_upd:
        # 사용자가 auto_apply 를 한 번도 저장한 적 없으면 새 기본값(true)을 그대로 사용
        return cfg
    try:
        rev = int(user_upd.get("defaults_rev") or 1)
    except (TypeError, ValueError):
        rev = 1
    if rev >= UPDATER_DEFAULTS_REV:
        return cfg
    upd = dict(cfg.get("updater") or {})
    was_false = not bool(user_upd.get("auto_apply"))
    upd["auto_apply"] = True
    upd["defaults_rev"] = UPDATER_DEFAULTS_REV
    if was_false:
        upd["auto_apply_migrated"] = True
    cfg = dict(cfg)
    cfg["updater"] = upd
    return cfg


def load_app_config(base_dir: Path | None = None) -> Dict[str, Any]:
    """default_config.json(외부/번들) 위에 사용자 config/app_config.json을 병합해 반환한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    bundle_dir = resolve_bundle_dir()

    cfg = default_app_config()
    for cand in (bundle_dir / "config" / "default_config.json", app_dir / "config" / "default_config.json"):
        if cand.exists():
            cfg = _deep_merge(cfg, _read_json_safe(cand))

    user_cfg_path = app_dir / "config" / "app_config.json"
    user_cfg: Dict[str, Any] = {}
    if user_cfg_path.exists():
        user_cfg = _read_json_safe(user_cfg_path)
        cfg = _deep_merge(cfg, user_cfg)
    return _migrate_updater_defaults(cfg, user_cfg)


def save_app_config(updates: Dict[str, Any], base_dir: Path | None = None) -> Dict[str, Any]:
    """사용자 설정을 config/app_config.json에 안전하게 병합·원자 저장한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    cfg_path = app_dir / "config" / "app_config.json"
    current = load_app_config(app_dir)

    sanitized = dict(updates or {})
    # 보안 가드: 원시 API 키·토큰 필드는 app_config.json에 저장하지 않는다.
    for forbidden_key in ("api_key", "token", "github_token", "secret"):
        sanitized.pop(forbidden_key, None)
    upd = sanitized.get("updater")
    if isinstance(upd, dict):
        upd = dict(upd)
        for forbidden_key in ("token", "github_token", "api_key"):
            upd.pop(forbidden_key, None)
        if "manifest_url" in upd:
            upd["manifest_url"] = str(upd.get("manifest_url") or "").strip()
        if "token_env" in upd:
            upd["token_env"] = str(upd.get("token_env") or DEFAULT_UPDATER_TOKEN_ENV).strip() or DEFAULT_UPDATER_TOKEN_ENV
        if "enabled" in upd:
            upd["enabled"] = bool(upd["enabled"])
        if "auto_apply" in upd:
            upd["auto_apply"] = bool(upd["auto_apply"])
        sanitized["updater"] = upd

    merged = _deep_merge(current, sanitized)
    # v3.0.1: 제품별 파생값(asset_prefix/exe_name)은 사용자 설정 파일에 저장하지 않는다
    # (Studio/Runtime 이 같은 폴더를 공유하거나 설정을 복사해도 다른 제품의 자산을 받지 않도록).
    merged_upd = merged.get("updater")
    if isinstance(merged_upd, dict):
        merged_upd = dict(merged_upd)
        merged_upd.pop("asset_prefix", None)
        merged_upd.pop("exe_name", None)
        merged_upd["defaults_rev"] = max(
            int(merged_upd.get("defaults_rev") or 1),
            UPDATER_DEFAULTS_REV,
        )
        # 마이그레이션 표시는 런타임 힌트일 뿐이므로 저장하지 않는다.
        merged_upd.pop("auto_apply_migrated", None)
        merged["updater"] = merged_upd
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp_path), str(cfg_path))
    return merged


def setup_file_logging(log_prefix: str = "app", base_dir: Path | None = None) -> Path:
    """logs/{log_prefix}_{YYYYMMDD}.log 파일 핸들러를 루트 로거에 연결한다(중복 추가 방지)."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    logs_dir = app_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d")
    log_path = logs_dir / f"{log_prefix}_{stamp}.log"

    root_logger = logging.getLogger()
    if root_logger.level == logging.NOTSET or root_logger.level > logging.INFO:
        root_logger.setLevel(logging.INFO)

    target_str = str(log_path.resolve())
    already = any(
        isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", "") == target_str
        for h in root_logger.handlers
    )
    if not already:
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root_logger.addHandler(fh)

    os.environ.setdefault("VTUBER_LOG_FILE", str(log_path))
    return log_path


def read_recent_logs(base_dir: Path | None = None, max_lines: int = 80) -> Dict[str, Any]:
    """가장 최근 로그 파일의 마지막 N줄을 읽어 반환한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    logs_dir = app_dir / "logs"
    if not logs_dir.exists():
        return {"log_file": "", "lines": []}
    log_files = sorted(
        (p for p in logs_dir.glob("*.log") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not log_files:
        return {"log_file": "", "lines": []}
    latest = log_files[0]
    try:
        all_lines = latest.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        all_lines = []
    return {
        "log_file": str(latest),
        "lines": all_lines[-max(1, int(max_lines)):],
    }
