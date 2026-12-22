"""외형·리깅 파이프라인 브리지 (0단계 이후 Live2D .moc3 변환용)."""
import argparse
import json
import shutil
import sys


def check_rigging_tools() -> dict:
    return {
        "node": shutil.which("node") or "",
        "pnpm": shutil.which("pnpm") or "",
        "uv": shutil.which("uv") or "",
        "java": shutil.which("java") or "",
        "note": (
            "0단계(대화+음성+모음 입싱크+2D 파츠 렌더링)에는 위 도구가 필요하지 않습니다. "
            "추후 Cubism 5 .moc3 리깅을 진행할 때 Node 24+, pnpm 12, uv, PSD2Live v4.0.0을 설치하세요."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Live2D 리깅 파이프라인 도구 점검")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    status = check_rigging_tools()
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print("=== Live2D 리깅 파이프라인 (후속 단계) 도구 점검 ===")
        for k in ("node", "pnpm", "uv", "java"):
            print(f"  {k:6s}: {status[k] or '미설치'}")
        print("  안내  :", status["note"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
