"""AI 버튜버 제작 툴 v2.0.0 — 실행 시 자동 업데이트 end-to-end 모듈.

필수 안전장치:
- 버전 비교(`parse_version`, `is_newer_version`, `effective_app_version`)로 이미 최신이면 다운로드를 건너뛴다.
- `download_update_zip()`는 스트리밍 저장 + 필수 SHA-256 검증을 수행하며, 실패 시 임시 파일을 즉시 삭제한다.
- Private 저장소는 환경 변수(`VTUBER_GITHUB_TOKEN`) 토큰으로 인증하고, Public 전환 시 무인증으로 그대로 동작한다.
- 기존 사용자 데이터(`config/app_config.json`, `character-pack/`, `logs/`, `outputs/`, `.env`, `secrets.json`)는 절대 덮어쓰지 않는다.
- 적용 전 기존 파일을 `.backup_prev`로 백업하고 실패 시 자동 롤백하며, Windows `.exe` 모드에서는 순수 ASCII+CRLF `updater.bat`으로 안전 교체·재실행한다.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict

import httpx

from runtime.paths import (
    APP_VERSION,
    CREATE_NO_WINDOW,
    DEFAULT_UPDATER_MANIFEST_URL,
    DEFAULT_UPDATER_TOKEN_ENV,
)

DEFAULT_PRESERVE_PATHS = (
    "config/app_config.json",
    "character-pack",
    "agent-presets",
    "Presets",
    "tools",
    "components.json",
    "logs",
    "outputs",
    ".env",
    "secrets.json",
    ".backup_prev",
    ".venv",
    ".update_staging",
    ".update_state.json",
    ".update_lock",
)

UPDATE_LOCK_NAME = ".update_lock"
UPDATE_LOCK_STALE_SEC = 900.0

UPDATER_USER_AGENT = "ai-vtuber-tool-updater"
GITHUB_API_HEADERS = {
    "User-Agent": UPDATER_USER_AGENT,
    "Accept": "application/vnd.github+json",
}
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA256_IN_TEXT_RE = re.compile(r"sha-?256\s*[:=]\s*`?([0-9a-fA-F]{64})`?", re.IGNORECASE)


def acquire_update_lock(target_dir: Path, *, stale_sec: float = UPDATE_LOCK_STALE_SEC) -> Path | None:
    """업데이트 교체 구간의 단일 실행 잠금(O_CREAT|O_EXCL). 이미 잠겨 있으면 None.

    같은 폴더에서 두 인스턴스(또는 수동 버튼 + 시작 자동 업데이트)가 동시에 교체·재기동하지 못하게 한다.
    너무 오래된 잠금(기본 15분)은 중단된 업데이트로 보고 회수한다.
    """
    lock_path = Path(target_dir).resolve() / UPDATE_LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for _attempt in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if now - lock_path.stat().st_mtime > float(stale_sec):
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            return None
        except OSError:
            return None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(f"pid={os.getpid()}\nat={int(now)}\n")
        except OSError:
            pass
        return lock_path
    return None


def release_update_lock(lock_path: Path | str | None) -> None:
    if not lock_path:
        return
    try:
        Path(lock_path).unlink(missing_ok=True)
    except OSError:
        pass


class UpdateError(RuntimeError):
    """업데이트 확인·다운로드·검증·적용 실패 예외."""


@dataclass(slots=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    download_url: str
    sha256: str
    release_notes: str = ""
    has_update: bool = False
    asset_api_url: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "current_version": self.current_version,
            "latest_version": self.latest_version,
            "download_url": self.download_url,
            "sha256": self.sha256,
            "release_notes": self.release_notes,
            "has_update": self.has_update,
            "asset_api_url": self.asset_api_url,
        }


def parse_version(raw: str) -> tuple[int, ...]:
    nums: list[int] = []
    cleaned = str(raw or "0").strip().lstrip("vV")
    for part in cleaned.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    return tuple(nums) or (0,)


def is_newer_version(current: str, latest: str) -> bool:
    cur = list(parse_version(current))
    lat = list(parse_version(latest))
    length = max(len(cur), len(lat))
    cur.extend([0] * (length - len(cur)))
    lat.extend([0] * (length - len(lat)))
    return tuple(lat) > tuple(cur)


def effective_app_version(cfg_version: str | None = None, package_version: str = APP_VERSION) -> str:
    """코드 버전과 설정 파일 버전 중 높은 값을 반환해 업데이트 후 무한 재감지를 방지한다."""
    pkg = str(package_version or "0.0.0").strip().lstrip("vV")
    cfg_v = str(cfg_version or "").strip().lstrip("vV")
    if not cfg_v:
        return pkg
    return cfg_v if parse_version(cfg_v) > parse_version(pkg) else pkg


def compute_file_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(file_path).open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(file_path: Path, expected_sha256: str) -> bool:
    expected = str(expected_sha256 or "").strip().lower()
    if not expected:
        raise UpdateError("업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")
    actual = compute_file_sha256(file_path)
    if actual != expected:
        raise UpdateError(f"업데이트 파일 SHA-256 불일치! (기대: {expected[:12]}..., 실제: {actual[:12]}...)")
    return True


def _is_preserved(rel_path: str, preserve_paths: tuple[str, ...]) -> bool:
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    for p in preserve_paths:
        pn = p.replace("\\", "/")
        while pn.startswith("./"):
            pn = pn[2:]
        pn = pn.strip("/")
        if norm == pn or norm.startswith(pn + "/"):
            return True
    return False


def _resolve_auth_token(updater_cfg: dict[str, Any] | None) -> tuple[str, str]:
    cfg = dict(updater_cfg or {})
    env_name = str(cfg.get("token_env") or DEFAULT_UPDATER_TOKEN_ENV).strip() or DEFAULT_UPDATER_TOKEN_ENV
    token = os.environ.get(env_name, "").strip()
    return env_name, token


def _build_api_headers(token: str = "", *, binary_asset: bool = False) -> Dict[str, str]:
    headers = {
        "User-Agent": UPDATER_USER_AGENT,
        "Accept": "application/octet-stream" if binary_asset else GITHUB_API_HEADERS["Accept"],
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _format_http_error_ko(exc: Exception, stage: str, token_env: str = DEFAULT_UPDATER_TOKEN_ENV) -> UpdateError:
    if isinstance(exc, UpdateError):
        return exc
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return UpdateError(f"업데이트 {stage} 시간 초과: 네트워크 상태를 확인한 뒤 다시 시도해 주세요.")
    if isinstance(exc, (httpx.ConnectError, ConnectionError)):
        return UpdateError(f"업데이트 서버에 연결할 수 없습니다({stage}): 인터넷 연결 또는 방화벽을 확인해 주세요.")
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code if exc.response is not None else None
        if code == 401:
            return UpdateError(
                f"업데이트 서버 인증 실패(HTTP 401). Private 저장소라면 환경 변수 {token_env} 값을 확인해 주세요."
            )
        if code == 403:
            return UpdateError(
                "업데이트 서버 접근이 제한되었습니다(HTTP 403, GitHub API 호출 한도 초과 또는 권한 부족). "
                f"잠시 후 다시 시도하거나 환경 변수 {token_env}를 설정해 주세요."
            )
        if code == 404:
            return UpdateError(
                f"업데이트 릴리즈를 찾을 수 없습니다(HTTP 404). Private 저장소라면 환경 변수 {token_env}를 설정하거나, "
                "설정된 manifest_url을 확인해 주세요."
            )
        return UpdateError(f"업데이트 서버 HTTP 오류({code or 'unknown'}, {stage}): {exc}")
    if isinstance(exc, httpx.HTTPError):
        return UpdateError(f"업데이트 네트워크 오류({stage}): {exc}")
    return UpdateError(f"업데이트 {stage} 실패: {exc}")


def _extract_valid_digest_sha(raw_digest: Any) -> str:
    digest = str(raw_digest or "").strip().lower()
    if digest.startswith("sha256:"):
        cand = digest.split("sha256:", 1)[1].strip()
        if _SHA256_HEX_RE.match(cand):
            return cand
    elif _SHA256_HEX_RE.match(digest):
        return digest
    return ""


def _parse_manifest(data: Dict[str, Any], current_version: str, asset_prefix: str = "") -> UpdateInfo:
    if "version" in data and "download_url" in data:
        latest = str(data.get("version", "")).strip()
        url = str(data.get("download_url", "")).strip()
        sha = str(data.get("sha256", "")).strip().lower()
        notes = str(data.get("notes", "") or data.get("release_notes", ""))
        return UpdateInfo(
            current_version=current_version,
            latest_version=latest,
            download_url=url,
            sha256=sha,
            release_notes=notes,
            has_update=is_newer_version(current_version, latest) if latest else False,
        )
    if "tag_name" in data:
        latest = str(data.get("tag_name", "")).strip()
        url = ""
        asset_api_url = ""
        sha = _extract_valid_digest_sha(data.get("sha256", ""))
        body = str(data.get("body", "") or "")
        zip_assets = [
            asset
            for asset in (data.get("assets") or [])
            if isinstance(asset, dict) and str(asset.get("name", "")).lower().endswith(".zip")
        ]
        prefix = str(asset_prefix or "").strip().lower()
        prefixes = (prefix,) if prefix else ("ai-vtuber-tool", "ai_vtuber_tool")
        chosen_asset = next(
            (
                a
                for a in zip_assets
                if str(a.get("name", "")).lower().startswith(prefixes)
            ),
            zip_assets[0] if zip_assets else None,
        )
        if chosen_asset is not None:
            url = str(chosen_asset.get("browser_download_url", "")).strip()
            asset_api_url = str(chosen_asset.get("url", "")).strip()
            digest_sha = _extract_valid_digest_sha(chosen_asset.get("digest", ""))
            if digest_sha:
                sha = digest_sha
        if not sha:
            m = _SHA256_IN_TEXT_RE.search(body)
            if m:
                sha = m.group(1).lower()
        return UpdateInfo(
            current_version=current_version,
            latest_version=latest,
            download_url=url,
            sha256=sha,
            release_notes=body,
            has_update=is_newer_version(current_version, latest) if latest else False,
            asset_api_url=asset_api_url,
        )
    raise UpdateError("알 수 없는 업데이트 manifest 형식입니다.")


def check_for_update(
    updater_cfg: Dict[str, Any] | None,
    current_version: str = APP_VERSION,
    http_get: Callable[..., Any] | None = None,
) -> UpdateInfo | None:
    """업데이트가 켜져 있고 manifest_url이 설정되어 있을 때만 원격 버전을 확인한다."""
    cfg = dict(updater_cfg or {})
    if not bool(cfg.get("enabled", False)):
        return None
    manifest_url = str(cfg.get("manifest_url", "") or "").strip()
    if not manifest_url:
        return None
    timeout = float(cfg.get("timeout_sec", 10.0) or 10.0)
    token_env, token = _resolve_auth_token(cfg)
    headers = _build_api_headers(token)

    try:
        if http_get is None:
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                resp = client.get(manifest_url, headers=headers)
        else:
            resp = http_get(manifest_url, timeout=timeout, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    except UpdateError:
        raise
    except ValueError as exc:
        raise UpdateError(f"업데이트 응답 JSON 파싱 실패: {exc}") from exc
    except Exception as exc:
        raise _format_http_error_ko(exc, "확인", token_env=token_env) from exc
    if not isinstance(data, dict):
        raise UpdateError("업데이트 응답이 JSON 객체가 아닙니다.")
    return _parse_manifest(data, current_version, asset_prefix=str(cfg.get("asset_prefix") or ""))


def download_update_zip(
    url: str,
    dest_dir: Path,
    expected_sha256: str,
    timeout_sec: float = 60.0,
    http_get: Callable[..., Any] | None = None,
    *,
    asset_api_url: str = "",
    updater_cfg: Dict[str, Any] | None = None,
) -> Path:
    """스트리밍으로 zip을 내려받아 SHA-256을 검증한다. 실패 시 임시 파일을 삭제한다."""
    token_env, token = _resolve_auth_token(updater_cfg)
    use_api_asset = bool(token and asset_api_url and "api.github.com" in asset_api_url)
    target_url = str(asset_api_url if use_api_asset else url or "").strip()
    if not target_url:
        raise UpdateError("업데이트 다운로드 URL이 비어 있습니다.")
    if not str(expected_sha256 or "").strip():
        raise UpdateError("업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")

    dest_dir = Path(dest_dir).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_dir / "update_download.zip.part"
    final_path = dest_dir / "update_download.zip"
    headers = _build_api_headers(token if use_api_asset else "", binary_asset=use_api_asset)

    try:
        written_bytes = 0
        if http_get is None:
            with httpx.Client(timeout=timeout_sec, follow_redirects=True) as client:
                with client.stream("GET", target_url, headers=headers) as resp:
                    resp.raise_for_status()
                    with tmp_path.open("wb") as out:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                            if chunk:
                                out.write(chunk)
                                written_bytes += len(chunk)
        else:
            resp = http_get(target_url, stream=True, timeout=timeout_sec, headers=headers)
            resp.raise_for_status()
            with tmp_path.open("wb") as out:
                iter_bytes_fn = getattr(resp, "iter_bytes", None)
                iter_content_fn = getattr(resp, "iter_content", None)
                if callable(iter_bytes_fn):
                    for chunk in iter_bytes_fn(chunk_size=1024 * 256):
                        if chunk:
                            out.write(chunk)
                            written_bytes += len(chunk)
                elif callable(iter_content_fn):
                    for chunk in iter_content_fn(chunk_size=1024 * 256):
                        if chunk:
                            out.write(chunk)
                            written_bytes += len(chunk)
                else:
                    content = getattr(resp, "content", b"")
                    if content:
                        out.write(content)
                        written_bytes = len(content)

        if written_bytes == 0:
            raise UpdateError("다운로드된 업데이트 파일이 비어 있습니다.")
        verify_sha256(tmp_path, expected_sha256)
        os.replace(str(tmp_path), str(final_path))
        return final_path
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        if isinstance(exc, UpdateError):
            raise
        raise _format_http_error_ko(exc, "다운로드", token_env=token_env) from exc


def _strip_prefix_for_members(members: list[zipfile.ZipInfo]) -> str | None:
    top_prefixes = {
        Path(m.filename).parts[0]
        for m in members
        if m.filename and not m.is_dir() and len(Path(m.filename).parts) > 1
    }
    return next(iter(top_prefixes)) if len(top_prefixes) == 1 else None


def extract_zip_to_staging(
    zip_path: Path,
    staging_dir: Path,
    expected_sha256: str,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
) -> Path:
    """검증된 zip을 임시 스테이징 폴더로 안전하게 풀어 놓는다(exe 교체용)."""
    verify_sha256(zip_path, expected_sha256)
    staging_dir = Path(staging_dir).resolve()
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise UpdateError(f"손상된 업데이트 압축 파일 항목: {bad}")
        members = zf.infolist()
        strip_prefix = _strip_prefix_for_members(members)
        for info in members:
            if info.is_dir():
                continue
            parts = list(Path(info.filename).parts)
            if strip_prefix and parts and parts[0] == strip_prefix:
                parts = parts[1:]
            if not parts:
                continue
            rel_str = "/".join(parts)
            if ".." in parts or Path(rel_str).is_absolute():
                raise UpdateError(f"위험한 압축 경로 감지(차단): {info.filename}")
            if _is_preserved(rel_str, preserve_paths):
                continue
            dest = (staging_dir / rel_str).resolve()
            if not str(dest).startswith(str(staging_dir)):
                raise UpdateError(f"스테이징 폴더 탈출 경로 감지(차단): {info.filename}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
    return staging_dir


def apply_zip_update(
    zip_path: Path,
    target_dir: Path,
    expected_sha256: str,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
    backup_dir_name: str = ".backup_prev",
) -> list[str]:
    """SHA-256 검증 -> .backup_prev 백업 -> 사용자 데이터 보존 추출 -> 실패 시 롤백."""
    target_dir = Path(target_dir).resolve()
    zip_path = Path(zip_path).resolve()
    verify_sha256(zip_path, expected_sha256)

    backup_dir = target_dir / backup_dir_name
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)

    applied: list[str] = []
    created_new: list[Path] = []
    backed_up: list[tuple[Path, Path]] = []

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise UpdateError(f"손상된 업데이트 압축 파일 항목: {bad}")
            members = zf.infolist()
            strip_prefix = _strip_prefix_for_members(members)

            for info in members:
                if info.is_dir():
                    continue
                parts = list(Path(info.filename).parts)
                if strip_prefix and parts and parts[0] == strip_prefix:
                    parts = parts[1:]
                if not parts:
                    continue
                rel_str = "/".join(parts)
                if ".." in parts or Path(rel_str).is_absolute():
                    raise UpdateError(f"위험한 압축 경로 감지(차단): {info.filename}")
                if _is_preserved(rel_str, preserve_paths):
                    continue

                dest = (target_dir / rel_str).resolve()
                if not str(dest).startswith(str(target_dir)):
                    raise UpdateError(f"대상 폴더 탈출 경로 감지(차단): {info.filename}")

                if dest.exists():
                    bkp = backup_dir / rel_str
                    bkp.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dest, bkp)
                    backed_up.append((dest, bkp))
                else:
                    created_new.append(dest)

                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, dest.open("wb") as out:
                    shutil.copyfileobj(src, out)
                applied.append(rel_str)
    except Exception:
        for new_file in created_new:
            try:
                new_file.unlink(missing_ok=True)
            except Exception:
                pass
        for dest, bkp in backed_up:
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bkp, dest)
            except Exception:
                pass
        raise

    return applied


def write_updater_bat(
    base_dir: Path,
    staging_dir: Path,
    exe_name: str = "AI-VTuber-Tool.exe",
    backup_dir_name: str = ".backup_prev",
) -> Path:
    """잠긴 Windows .exe 교체를 위한 순수 ASCII + CRLF updater.bat을 생성한다."""
    dst_path = Path(base_dir).resolve()
    src_path = Path(staging_dir).resolve()
    bat_path = dst_path / "updater.bat"
    backup_name = str(backup_dir_name or ".backup_prev").strip() or ".backup_prev"

    try:
        rel_src = src_path.relative_to(dst_path)
        src_expr = str(rel_src).replace("/", "\\")
        staging_inside = True
    except ValueError:
        src_expr = str(src_path)
        staging_inside = False

    lines = [
        "@echo off",
        "setlocal EnableExtensions",
        'set "APP_DIR=%~dp0"',
        'if "%APP_DIR:~-1%"=="\\" set "APP_DIR=%APP_DIR:~0,-1%"',
        'cd /d "%APP_DIR%"',
        "echo [ai-vtuber-tool updater] Waiting for app to exit...",
        "set /a TRIES=0",
        ":wait_loop",
        f'tasklist /FI "IMAGENAME eq {exe_name}" 2>nul | find /I "{exe_name}" >nul',
        "if errorlevel 1 goto do_copy",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 12 goto do_copy",
        "timeout /t 1 /nobreak >nul",
        "goto wait_loop",
        ":do_copy",
        "timeout /t 1 /nobreak >nul",
        f'if not exist "{backup_name}" mkdir "{backup_name}"',
        f'if exist "{exe_name}" copy /y "{exe_name}" "{backup_name}\\{exe_name}" >nul',
        f'if exist "dist\\{exe_name}" copy /y "dist\\{exe_name}" "{backup_name}\\{exe_name}" >nul',
        (
            f'robocopy "{src_expr}" "." /E /R:5 /W:2 '
            "/XF app_config.json secrets.json .env updater.bat "
            f'/XD character-pack logs outputs .venv "{backup_name}" .update_staging >nul'
        ),
        "if errorlevel 8 (",
        f"    echo [ERROR] Update copy failed. Restoring from {backup_name}.",
        f'    if exist "{backup_name}\\{exe_name}" if exist "{exe_name}" copy /y "{backup_name}\\{exe_name}" "{exe_name}" >nul',
        f'    if exist "{backup_name}\\{exe_name}" if exist "dist\\{exe_name}" copy /y "{backup_name}\\{exe_name}" "dist\\{exe_name}" >nul',
        '    if exist ".update_lock" del /f /q ".update_lock" >nul 2>&1',
        "    pause",
        "    exit /b 1",
        ")",
    ]
    if staging_inside:
        lines.append(f'if exist "{src_expr}" rmdir /s /q "{src_expr}" >nul 2>&1')
    lines.extend(
        [
            # 교체가 끝난 뒤 잠금을 풀고 새 버전을 재기동한다(실패 경로에서도 잠금을 풀어 재시도를 막지 않음).
            'if exist ".update_lock" del /f /q ".update_lock" >nul 2>&1',
            f'if exist "{exe_name}" (',
            f'    start "" "%APP_DIR%\\{exe_name}"',
            f') else if exist "dist\\{exe_name}" (',
            f'    start "" "%APP_DIR%\\dist\\{exe_name}"',
            ")",
            "echo [OK] Update completed.",
            "exit /b 0",
        ]
    )
    payload = "\r\n".join(lines) + "\r\n"
    try:
        encoded = payload.encode("ascii")
    except UnicodeEncodeError:
        encoded = ("@echo off\r\nchcp 65001 >nul\r\n" + "\r\n".join(lines[1:]) + "\r\n").encode("utf-8")
    bat_path.write_bytes(encoded)
    return bat_path


def perform_update(
    upd: UpdateInfo,
    target_dir: Path,
    *,
    is_frozen_exe: bool | None = None,
    timeout_sec: float = 60.0,
    http_get: Callable[..., Any] | None = None,
    launcher: Callable[..., Any] | None = None,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
    backup_dir_name: str = ".backup_prev",
    updater_cfg: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """원클릭 업데이트 실행: 최신 확인 -> 다운로드 -> SHA-256 검증 -> 인플레이스 적용 또는 updater.bat 실행."""
    target_dir = Path(target_dir).resolve()
    if not upd.has_update or not is_newer_version(upd.current_version, upd.latest_version):
        return {
            "mode": "up_to_date",
            "version": upd.current_version,
            "latest_version": upd.latest_version,
            "applied_count": 0,
            "requires_exit": False,
            "message": f"이미 최신 버전(v{upd.current_version})입니다.",
        }
    if not str(upd.sha256 or "").strip():
        raise UpdateError("업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")

    frozen = bool(getattr(sys, "frozen", False)) if is_frozen_exe is None else bool(is_frozen_exe)

    # 중복 기동 방지: 같은 설치 폴더에서 두 인스턴스가 동시에 교체하지 못하게 파일 잠금을 잡는다.
    # (frozen 모드에서는 updater.bat 이 교체·재기동을 마친 뒤 잠금 파일을 지운다)
    lock_path = acquire_update_lock(target_dir)
    if lock_path is None:
        raise UpdateError("다른 인스턴스가 이미 업데이트를 진행 중입니다. 잠시 후 다시 시도해 주세요.")
    keep_lock = False
    try:
        with tempfile.TemporaryDirectory(prefix="vtuber_upd_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            zip_path = download_update_zip(
                url=upd.download_url,
                dest_dir=tmp_dir,
                expected_sha256=upd.sha256,
                timeout_sec=timeout_sec,
                http_get=http_get,
                asset_api_url=upd.asset_api_url,
                updater_cfg=updater_cfg,
            )

            if frozen:
                staging = target_dir / ".update_staging"
                extract_zip_to_staging(zip_path, staging, upd.sha256, preserve_paths=preserve_paths)
                exe_name = str((updater_cfg or {}).get("exe_name") or "AI-VTuber-Tool.exe")
                bat_path = write_updater_bat(target_dir, staging, exe_name=exe_name, backup_dir_name=backup_dir_name)
                popen = launcher or subprocess.Popen
                kwargs: Dict[str, Any] = {"cwd": str(target_dir)}
                if sys.platform == "win32":
                    kwargs["creationflags"] = CREATE_NO_WINDOW
                popen(["cmd", "/c", str(bat_path)], **kwargs)
                keep_lock = True
                return {
                    "mode": "exe_updater",
                    "version": upd.latest_version,
                    "updater_bat": str(bat_path),
                    "requires_exit": True,
                    "message": f"{upd.latest_version} 업데이트를 시작합니다. 앱이 종료된 뒤 자동 교체·재실행됩니다.",
                }

            applied = apply_zip_update(
                zip_path=zip_path,
                target_dir=target_dir,
                expected_sha256=upd.sha256,
                preserve_paths=preserve_paths,
                backup_dir_name=backup_dir_name,
            )
            return {
                "mode": "in_place",
                "version": upd.latest_version,
                "applied_count": len(applied),
                "applied_files": applied,
                "requires_exit": False,
                "message": f"{upd.latest_version} 업데이트 적용 완료 ({len(applied)}개 파일). 앱을 다시 시작하면 반영됩니다.",
            }
    finally:
        if not keep_lock:
            release_update_lock(lock_path)
