"""외형·리깅 파이프라인 브리지 (2D 파츠 점검 + 후속 Live2D .moc3 변환 도구 진단)."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

from runtime.paths import resolve_app_dir, resolve_bundle_dir, subprocess_no_window_kwargs


def load_pipeline_config(base_dir: Path | None = None) -> Dict[str, Any]:
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    bundle_dir = resolve_bundle_dir()
    for cand in (app_dir / "config" / "live2d_pipeline.json", bundle_dir / "config" / "live2d_pipeline.json"):
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
    return {}


def _probe_tool_version(binary: str, args: list[str]) -> str:
    found = shutil.which(binary)
    if not found:
        return ""
    try:
        proc = subprocess.run(
            [found, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
            **subprocess_no_window_kwargs(),
        )
        raw = (proc.stdout or proc.stderr or "").strip().splitlines()
        return raw[0].strip() if raw else found
    except Exception:
        return found


def check_rigging_tools(base_dir: Path | None = None) -> Dict[str, Any]:
    cfg = load_pipeline_config(base_dir)
    node_path = shutil.which("node") or ""
    pnpm_path = shutil.which("pnpm") or ""
    uv_path = shutil.which("uv") or ""
    java_path = shutil.which("java") or ""
    versions = {
        "node": _probe_tool_version("node", ["-v"]) if node_path else "",
        "pnpm": _probe_tool_version("pnpm", ["-v"]) if pnpm_path else "",
        "uv": _probe_tool_version("uv", ["--version"]) if uv_path else "",
        "java": _probe_tool_version("java", ["-version"]) if java_path else "",
    }
    return {
        "node": node_path,
        "pnpm": pnpm_path,
        "uv": uv_path,
        "java": java_path,
        "versions": versions,
        "ready_for_moc3": all([node_path, pnpm_path, uv_path]),
        "recommended_rigging_path": cfg.get("recommended_rigging_path", "live2d-from-image + psd2live"),
        "alternative_pipeline": cfg.get("alternative_pipeline", "live2d-auto-pipeline (Mode D)"),
        "repos": cfg.get("repos", {}),
        "note": (
            "0단계(대화+음성+모음 입싱크+2D 파츠 렌더링)에는 위 도구가 필요하지 않습니다. "
            "추후 Cubism 5 .moc3 리깅을 진행할 때 Node 24+, pnpm 12, uv, PSD2Live v4.0.0을 설치하세요."
        ),
    }


def inspect_pipeline_readiness(pack_id: str = "aki", base_dir: Path | None = None) -> Dict[str, Any]:
    """캐릭터 팩의 2D 파츠/.moc3 준비 상태와 리깅 도구 상태를 함께 점검한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    tools = check_rigging_tools(app_dir)
    pack_dir = app_dir / "character-pack" / pack_id
    app_sub = pack_dir / "appearance"
    parts_dir = app_sub / "parts"
    rigging_file = app_sub / "rigging.json"

    png_count = 0
    if parts_dir.exists():
        png_count = sum(1 for p in parts_dir.rglob("*.png") if "_preview" not in p.parts)
    moc3_files = [str(p.relative_to(app_sub).as_posix()) for p in app_sub.rglob("*.moc3")] if app_sub.exists() else []

    if moc3_files:
        stage = "live2d_moc3"
        summary = f"Live2D .moc3 모델 감지 ({len(moc3_files)}개)"
    elif png_count > 0:
        stage = "2d_cut_parts"
        summary = f"2D 컷팅 파츠 연결됨 (PNG {png_count}장)"
    else:
        stage = "vector_fallback"
        summary = "기본 벡터 아바타 모드 (appearance/parts/에 파츠 PNG를 넣으면 2D 파츠로 자동 전환)"

    return {
        "pack_id": pack_id,
        "stage": stage,
        "summary": summary,
        "rigging_json_exists": rigging_file.exists(),
        "parts_png_count": png_count,
        "moc3_files": moc3_files,
        "tools": tools,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Live2D 리깅 파이프라인 도구 점검")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--pack", default="aki", help="점검할 캐릭터 팩 ID (기본: aki)")
    args = parser.parse_args()
    status = inspect_pipeline_readiness(pack_id=args.pack)
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print("=== Live2D / 외형 파이프라인 점검 ===")
        print(f"  팩 상태: [{status['stage']}] {status['summary']}")
        tools = status["tools"]
        for k in ("node", "pnpm", "uv", "java"):
            ver = tools["versions"].get(k) or ""
            label = f"{tools[k]} ({ver})" if tools[k] and ver and ver != tools[k] else (tools[k] or "미설치")
            print(f"  {k:6s}: {label}")
        print("  안내  :", tools["note"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
