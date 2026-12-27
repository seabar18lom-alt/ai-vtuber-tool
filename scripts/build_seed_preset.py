"""character-pack/<id> → seed_presets/<id> (preset.json 포함 '완성 프리셋 폴더') 변환 스크립트.

CI/패키징 단계에서 실행해 installer·포터블 ZIP 의 `seed/aki` 로 넣는다.
로컬 소스 실행에서는 shared.preset_store.resolve_seed_pack_dir() 가 character-pack/aki 를 직접 찾아
같은 변환을 첫 실행 시 자동으로 수행한다.

사용법:
  python scripts/build_seed_preset.py [--pack aki] [--out seed_presets]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared import preset_store  # noqa: E402


def _force_utf8_stdio() -> None:
    """Windows 콘솔(cp1252 등)에서도 한글 프리셋 이름·호출어 출력이 UnicodeEncodeError로 죽지 않게 한다."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main() -> int:
    _force_utf8_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", default="aki")
    ap.add_argument("--out", default="seed_presets")
    args = ap.parse_args()
    pid = preset_store.validate_preset_id(args.pack)
    src = ROOT / "character-pack" / pid
    if not src.is_dir():
        print(f"[ERROR] seed source not found: {src}")
        return 1
    out_dir = Path(args.out) / pid
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    manifest = preset_store.build_preset_from_pack(src, pid, out_dir=out_dir)
    parts = preset_store.inspect_preset_parts(pid, out_dir.parent)
    print(json.dumps({
        "ok": True, "out": str(out_dir), "preset_id": pid, "name": manifest.get("name"),
        "files": len(manifest.get("files") or []), "parts_pngs": parts["total_pngs"],
        "has_cut_pack": parts["has_cut_pack"], "thumbnail": manifest.get("thumbnail", ""),
        "wake_phrases": manifest.get("wake_phrases"),
    }, ensure_ascii=False, indent=2))
    return 0 if parts["has_cut_pack"] and parts["total_pngs"] >= 41 else 2


if __name__ == "__main__":
    sys.exit(main())
