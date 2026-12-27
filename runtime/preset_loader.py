"""Runtime(AI-Agent-Runtime.exe) 전용 읽기 전용 프리셋 로더 (v3.0.3).

모든 실제 계약은 `shared.preset_store` 에 있고, 이 모듈은 Runtime 쪽에서 쓰는 얇은 진입점이다.
- 프리셋 폴더에는 절대 쓰지 않는다(상태·기억·로그는 Runtime/workers/<id>/).
- 손상 JSON·스키마 불일치·경로 트래버설·절대경로·실행 필드는 PresetError 로 차단된다.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from shared.preset_store import (  # noqa: F401  (Runtime 공용 계약 재수출)
    PresetError,
    build_runtime_pack,
    inspect_preset_parts,
    load_preset,
    resolve_presets_dir,
    scan_presets,
    validate_preset_id,
)


def list_cards(presets_dir: Path | str | None = None) -> List[Dict[str, Any]]:
    return scan_presets(presets_dir, include_corrupt=True)


def load_for_runtime(preset_id: str, presets_dir: Path | str | None = None) -> Dict[str, Any]:
    """Runtime 이 실행에 쓸 수 있는 상태(ok)의 프리셋만 반환한다."""
    return load_preset(preset_id, presets_dir)


def runtime_pack(
    preset_id: str,
    presets_dir: Path | str | None = None,
    *,
    memory_override: Dict[str, Any] | None = None,
    brain_override: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    return build_runtime_pack(preset_id, presets_dir, memory_override=memory_override, brain_override=brain_override)
