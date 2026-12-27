"""Windows 사용자 영역 PC 시작 시 자동 실행(비관리자 HKCU Run) 관리 모듈 (v2.2.0).

설계 원칙:
- 관리자 권한 없이 동작하는 `HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`을 사용한다.
- 비-Windows/테스트 환경에서는 예외를 발생시키지 않고 안전하게 미지원 상태와 저장된 설정을 반환한다.
- 경로 공백·한글을 안전하게 인용하며, 경로 트래버설·셸 메타문자·원시 시크릿을 차단한다.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from shared.safety import FORBIDDEN_SHELL_TOKENS, SECRET_VALUE_PATTERNS, validate_preset_id
from runtime.paths import load_app_config, resolve_app_dir, save_app_config

RUN_REGISTRY_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AIVTuberTool"


def _quote_arg(val: str) -> str:
    text = str(val or "").strip()
    if not text:
        return '""'
    cleaned = text.replace('"', "")
    return f'"{cleaned}"'


def _assert_safe_command_string(text: str, field_name: str) -> None:
    for tok in FORBIDDEN_SHELL_TOKENS:
        if tok in text:
            raise ValueError(f"보안 정책 위반: {field_name}에 허용되지 않는 문자({tok!r})가 포함되어 있습니다.")
    for pat in SECRET_VALUE_PATTERNS:
        if pat.search(text):
            raise ValueError(f"보안 정책 위반: {field_name}에 원시 시크릿/토큰을 포함할 수 없습니다.")


def resolve_launch_target(
    base_dir: Path | None = None,
    *,
    executable_path: Optional[str] = None,
    script_path: Optional[str] = None,
    exe_name: str = "AI-VTuber-Tool.exe",
    script_name: str = "launch_gui.pyw",
) -> tuple[str, Optional[str]]:
    """단일 .exe 또는 pythonw.exe + 진입 스크립트 실행 대상을 해석한다.

    Runtime(AI-Agent-Runtime.exe)은 exe_name='AI-Agent-Runtime.exe', script_name='launch_runtime.pyw'로 호출한다.
    """
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    if executable_path:
        exe = str(executable_path).strip()
        scr = str(script_path).strip() if script_path else None
        return exe, scr

    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve()), None

    exe_cand = app_dir / exe_name
    if exe_cand.is_file():
        return str(exe_cand.resolve()), None

    py_exe = Path(sys.executable).resolve()
    pythonw = py_exe.with_name("pythonw.exe")
    chosen_exe = str(pythonw if pythonw.is_file() else py_exe)
    gui_script = app_dir / script_name
    return chosen_exe, str(gui_script.resolve())


def build_autostart_command(
    executable_path: str,
    *,
    preset_id: str = "",
    minimized: bool = False,
    script_path: Optional[str] = None,
) -> str:
    """안전하게 인용된 Windows 자동 실행 명령 문자열을 생성한다."""
    exe = str(executable_path or "").strip()
    if not exe:
        raise ValueError("자동 실행 대상 실행 파일 경로가 비어 있습니다.")
    _assert_safe_command_string(exe, "executable_path")

    parts = [_quote_arg(exe)]
    if script_path:
        scr = str(script_path).strip()
        _assert_safe_command_string(scr, "script_path")
        parts.append(_quote_arg(scr))

    if preset_id and str(preset_id).strip():
        pid = validate_preset_id(preset_id)
        parts.extend(["--preset", pid])

    if minimized:
        parts.append("--minimized")

    cmd = " ".join(parts)
    _assert_safe_command_string(cmd, "autostart_command")
    return cmd


def _get_default_winreg():
    import winreg  # type: ignore

    return winreg


def _read_registry_value(reg_backend: Any) -> str:
    try:
        with reg_backend.OpenKey(reg_backend.HKEY_CURRENT_USER, RUN_REGISTRY_SUBKEY, 0, reg_backend.KEY_READ) as key:
            val, _rtype = reg_backend.QueryValueEx(key, RUN_VALUE_NAME)
            return str(val or "")
    except FileNotFoundError:
        return ""
    except OSError:
        return ""


def _write_registry_value(reg_backend: Any, command: str) -> None:
    with reg_backend.CreateKey(reg_backend.HKEY_CURRENT_USER, RUN_REGISTRY_SUBKEY) as key:
        reg_backend.SetValueEx(key, RUN_VALUE_NAME, 0, reg_backend.REG_SZ, command)


def _delete_registry_value(reg_backend: Any) -> bool:
    try:
        with reg_backend.OpenKey(
            reg_backend.HKEY_CURRENT_USER,
            RUN_REGISTRY_SUBKEY,
            0,
            reg_backend.KEY_SET_VALUE,
        ) as key:
            reg_backend.DeleteValue(key, RUN_VALUE_NAME)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def get_autostart_status(
    base_dir: Path | None = None,
    *,
    platform_name: Optional[str] = None,
    reg_backend: Any = None,
) -> Dict[str, Any]:
    """현재 자동 실행 설정과 OS 등록 상태를 조회한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    cfg = load_app_config(app_dir)
    auto = cfg.get("autostart") if isinstance(cfg.get("autostart"), dict) else {}
    enabled = bool(auto.get("enabled", False))
    preset_id = str(auto.get("preset_id") or "").strip()
    minimized = bool(auto.get("minimized", False))

    plat = platform_name or sys.platform
    supported = plat == "win32"
    registered_cmd = ""

    if supported:
        try:
            backend = reg_backend or _get_default_winreg()
            registered_cmd = _read_registry_value(backend)
        except Exception:
            registered_cmd = ""

    return {
        "supported": supported,
        "platform": plat,
        "enabled": enabled,
        "preset_id": preset_id,
        "minimized": minimized,
        "registered": bool(registered_cmd),
        "registered_command": registered_cmd,
        "registry_key": f"HKCU\\{RUN_REGISTRY_SUBKEY}",
        "value_name": RUN_VALUE_NAME,
        "message": (
            f"Windows 시작 프로그램에 등록됨 ({RUN_VALUE_NAME})"
            if (supported and registered_cmd)
            else (
                "Windows 시작 프로그램 미등록 상태입니다."
                if supported
                else "현재 비-Windows 환경입니다. 자동 실행 레지스트리 등록은 Windows PC에서 적용됩니다."
            )
        ),
    }


def configure_autostart(
    enabled: bool,
    preset_id: str = "",
    minimized: bool = False,
    *,
    base_dir: Path | None = None,
    executable_path: Optional[str] = None,
    script_path: Optional[str] = None,
    platform_name: Optional[str] = None,
    reg_backend: Any = None,
    exe_name: str = "AI-VTuber-Tool.exe",
    script_name: str = "launch_gui.pyw",
) -> Dict[str, Any]:
    """자동 실행 설정을 저장하고 Windows 환경에서는 HKCU Run 레지스트리에 즉시 반영한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    clean_pid = validate_preset_id(preset_id) if str(preset_id or "").strip() else ""
    flag_enabled = bool(enabled)
    flag_minimized = bool(minimized)

    exe, scr = resolve_launch_target(
        app_dir, executable_path=executable_path, script_path=script_path, exe_name=exe_name, script_name=script_name
    )
    command = build_autostart_command(exe, preset_id=clean_pid, minimized=flag_minimized, script_path=scr)

    save_app_config(
        {
            "autostart": {
                "enabled": flag_enabled,
                "preset_id": clean_pid,
                "minimized": flag_minimized,
            }
        },
        base_dir=app_dir,
    )

    plat = platform_name or sys.platform
    supported = plat == "win32"
    applied = False

    if not supported:
        return {
            "ok": True,
            "supported": False,
            "applied": False,
            "enabled": flag_enabled,
            "preset_id": clean_pid,
            "minimized": flag_minimized,
            "command": command if flag_enabled else "",
            "registry_key": f"HKCU\\{RUN_REGISTRY_SUBKEY}",
            "value_name": RUN_VALUE_NAME,
            "message": "비-Windows 환경에서는 OS 자동 실행 등록을 건너뛰었습니다(설정은 config/app_config.json에 저장됨).",
        }

    backend = reg_backend or _get_default_winreg()
    if flag_enabled:
        _write_registry_value(backend, command)
        applied = True
        msg = f"Windows PC 시작 시 자동 실행을 등록했습니다({RUN_VALUE_NAME})."
    else:
        _delete_registry_value(backend)
        applied = True
        msg = "Windows PC 시작 시 자동 실행 등록을 해제했습니다."

    return {
        "ok": True,
        "supported": True,
        "applied": applied,
        "enabled": flag_enabled,
        "preset_id": clean_pid,
        "minimized": flag_minimized,
        "command": command if flag_enabled else "",
        "registry_key": f"HKCU\\{RUN_REGISTRY_SUBKEY}",
        "value_name": RUN_VALUE_NAME,
        "message": msg,
    }
