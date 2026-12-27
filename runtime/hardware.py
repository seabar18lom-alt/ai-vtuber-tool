"""PC 사양 자동 감지 · 등급 분류 · 최적 구성 추천 엔진 (v2.3.0).

설계 원칙:
- `nvidia-smi` 조회는 반드시 `shell=False`, Windows `CREATE_NO_WINDOW`, 짧은 타임아웃(5초)으로 실행한다.
- NVIDIA GPU가 없거나 `nvidia-smi` 실행에 실패해도 예외 없이 안전 폴백(CPU 모드)으로 처리한다.
- `components.json`을 읽어 에이전트 실행기 전용 설치인지 AI 생성 스튜디오 포함 설치인지 판별한다.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from runtime.paths import APP_VERSION, resolve_app_dir, subprocess_no_window_kwargs


def detect_gpu_info(*, timeout_sec: float = 5.0) -> Dict[str, Any]:
    """`nvidia-smi`로 NVIDIA GPU 이름과 VRAM(MB)을 안전하게 조회한다."""
    nvsmi = shutil.which("nvidia-smi")
    if not nvsmi:
        return {
            "detected": False,
            "name": "감지되지 않음 (CPU / 내장 그래픽 모드)",
            "vram_mb": 0,
            "vram_gb": 0.0,
        }
    try:
        proc = subprocess.run(
            [
                nvsmi,
                "--query-gpu=name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
            shell=False,
            **subprocess_no_window_kwargs(),
        )
        if proc.returncode != 0:
            raise RuntimeError(f"nvidia-smi exited with {proc.returncode}")

        best_name = ""
        best_mb = -1
        for raw_line in (proc.stdout or "").splitlines():
            line = raw_line.strip()
            if not line or "," not in line:
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 2:
                continue
            try:
                mb = int(float(parts[1]))
            except ValueError:
                continue
            if mb > best_mb:
                best_mb = mb
                best_name = parts[0]

        if best_mb > 0:
            return {
                "detected": True,
                "name": best_name or "NVIDIA GPU",
                "vram_mb": best_mb,
                "vram_gb": round(best_mb / 1024.0, 1),
            }
    except Exception:
        pass

    return {
        "detected": False,
        "name": "감지되지 않음 (CPU / 내장 그래픽 모드)",
        "vram_mb": 0,
        "vram_gb": 0.0,
    }


def _detect_ram_gb() -> float:
    try:
        import psutil  # type: ignore

        return round(psutil.virtual_memory().total / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        if hasattr(os, "sysconf"):
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if isinstance(pages, int) and isinstance(page_size, int) and pages > 0:
                return round((pages * page_size) / (1024 ** 3), 1)
    except Exception:
        pass
    return 0.0


def get_disk_free_gb(base_dir: Path | None = None) -> float:
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    try:
        target = app_dir if app_dir.exists() else app_dir.parent
        return round(shutil.disk_usage(target).free / (1024 ** 3), 1)
    except Exception:
        return 0.0


def load_installed_components(base_dir: Path | None = None) -> Dict[str, Any]:
    """설치 폴더의 components.json을 읽어 실행기/스튜디오 설치 여부를 반환한다.

    포터블 ZIP 또는 소스 실행(components.json 미존재)은 기본적으로 runtime=True, studio=True로 취급한다.
    """
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    comp_path = app_dir / "components.json"
    if not comp_path.is_file():
        return {
            "source": "default",
            "version": APP_VERSION,
            "runtime": True,
            "studio": True,
        }
    try:
        data = json.loads(comp_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "source": "components.json",
                "version": str(data.get("version") or APP_VERSION),
                "runtime": bool(data.get("runtime", True)),
                "studio": bool(data.get("studio", False)),
            }
    except Exception:
        pass
    return {
        "source": "fallback",
        "version": APP_VERSION,
        "runtime": True,
        "studio": True,
    }


def classify_hardware_and_recommend(
    *,
    ram_gb: float,
    gpu_detected: bool,
    vram_mb: int,
    disk_free_gb: float,
) -> Dict[str, Any]:
    """감지된 RAM/GPU/VRAM 기준으로 low/entry/mid/high 등급과 최적 구성을 추천한다."""
    if not gpu_detected or vram_mb < 4096 or ram_gb < 8.0:
        return {
            "tier": "low",
            "tier_label": "경량 / CPU 권장 (low)",
            "reason": (
                "전용 GPU가 없거나 VRAM 4GB 미만 또는 RAM 8GB 미만으로 감지되어, "
                "가벼운 외부 API/오프라인 모드와 무료 Edge-TTS 조합을 권장합니다."
            ),
            "recommended_summary": "외부 API 또는 오프라인 + Edge-TTS (로컬 모델 다운로드 불필요)",
            "recommended_items": ["edge_tts"],
            "optional_items": [],
            "recommended_model_tag": "",
            "alternative_models": [],
            "estimated_disk_gb": 0.1,
            "estimated_disk_label": "약 0.1 GB 미만 (추가 대용량 다운로드 없음)",
            "disk_warning": "",
        }

    if vram_mb < 8192:
        disk_warn = (
            f"남은 디스크({disk_free_gb}GB)가 다소 부족합니다. Ollama + 3B 모델에는 최소 4GB 이상 여유를 권장합니다."
            if disk_free_gb < 4.0
            else ""
        )
        return {
            "tier": "entry",
            "tier_label": "입문 GPU (entry · VRAM 4~7GB)",
            "reason": (
                f"VRAM {round(vram_mb / 1024.0, 1)}GB 환경에서는 빠르고 안정적인 "
                "Ollama 경량 3B 모델(qwen2.5:3b 또는 llama3.2:3b)과 Edge-TTS 조합이 가장 쾌적합니다."
            ),
            "recommended_summary": "Ollama qwen2.5:3b (또는 llama3.2:3b) + Edge-TTS (GPT-SoVITS 추론 선택)",
            "recommended_items": ["ollama", "ollama_model", "edge_tts"],
            "optional_items": ["gpt_sovits"],
            "recommended_model_tag": "qwen2.5:3b",
            "alternative_models": ["llama3.2:3b"],
            "estimated_disk_gb": 3.0,
            "estimated_disk_label": "약 3.0 GB (Ollama + qwen2.5:3b 기준)",
            "disk_warning": disk_warn,
        }

    if vram_mb < 16384:
        disk_warn = (
            f"남은 디스크({disk_free_gb}GB)가 다소 부족합니다. Ollama + 7B 모델에는 최소 7GB 이상 여유를 권장합니다."
            if disk_free_gb < 7.0
            else ""
        )
        return {
            "tier": "mid",
            "tier_label": "중급 GPU (mid · VRAM 8~15GB)",
            "reason": (
                f"VRAM {round(vram_mb / 1024.0, 1)}GB 환경에서는 한국어 품질이 우수한 "
                "Ollama qwen2.5:7b와 Edge-TTS(또는 선택적 GPT-SoVITS) 조합을 권장합니다."
            ),
            "recommended_summary": "Ollama qwen2.5:7b + Edge-TTS / GPT-SoVITS 선택",
            "recommended_items": ["ollama", "ollama_model", "edge_tts"],
            "optional_items": ["gpt_sovits", "node_lts", "uv", "git"],
            "recommended_model_tag": "qwen2.5:7b",
            "alternative_models": ["qwen2.5:3b"],
            "estimated_disk_gb": 6.0,
            "estimated_disk_label": "약 6.0 GB (Ollama + qwen2.5:7b 기준, GPT-SoVITS 추가 시 +11GB)",
            "disk_warning": disk_warn,
        }

    disk_warn = (
        f"남은 디스크({disk_free_gb}GB)가 25GB 미만입니다. 전체 파이프라인(14B + GPT-SoVITS + Live2D 도구) 설치 시 디스크 공간을 확보해 주세요."
        if disk_free_gb < 25.0
        else ""
    )
    return {
        "tier": "high",
        "tier_label": "고성능 GPU (high · VRAM 16GB+)",
        "reason": (
            f"VRAM {round(vram_mb / 1024.0, 1)}GB 고성능 환경이 감지되어 "
            "Ollama qwen2.5:14b, GPT-SoVITS 음성 추론, Live2D 외부 리깅 파이프라인 전체를 쾌적하게 실행할 수 있습니다."
        ),
        "recommended_summary": "Ollama qwen2.5:14b + GPT-SoVITS + Live2D 외부 리깅 파이프라인 전체 권장",
        "recommended_items": [
            "ollama",
            "ollama_model",
            "edge_tts",
            "node_lts",
            "uv",
            "git",
            "live2d_from_image",
            "psd2live",
            "gpt_sovits",
        ],
        "optional_items": ["java_lts"],
        "recommended_model_tag": "qwen2.5:14b",
        "alternative_models": ["qwen2.5:7b"],
        "estimated_disk_gb": 24.0,
        "estimated_disk_label": "약 24 GB+ (14B 모델 ~9GB + GPT-SoVITS ~11GB + Live2D 도구 ~4GB)",
        "disk_warning": disk_warn,
    }


def detect_hardware_profile(
    base_dir: Path | None = None,
    *,
    gpu_override: Optional[Dict[str, Any]] = None,
    ram_gb_override: Optional[float] = None,
    disk_free_gb_override: Optional[float] = None,
) -> Dict[str, Any]:
    """OS·CPU·RAM·디스크·GPU 사양과 추천 등급·components.json 정보를 종합 반환한다."""
    app_dir = Path(base_dir).resolve() if base_dir else resolve_app_dir()
    gpu = gpu_override if gpu_override is not None else detect_gpu_info()
    ram_gb = float(ram_gb_override) if ram_gb_override is not None else _detect_ram_gb()
    disk_free_gb = float(disk_free_gb_override) if disk_free_gb_override is not None else get_disk_free_gb(app_dir)

    rec = classify_hardware_and_recommend(
        ram_gb=ram_gb,
        gpu_detected=bool(gpu.get("detected")),
        vram_mb=int(gpu.get("vram_mb") or 0),
        disk_free_gb=disk_free_gb,
    )
    components = load_installed_components(app_dir)

    return {
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "platform": platform.platform(),
        },
        "cpu": {
            "cores": os.cpu_count() or 1,
            "processor": platform.processor() or "",
        },
        "ram_gb": ram_gb,
        "disk_free_gb": disk_free_gb,
        "gpu": gpu,
        "recommendation": rec,
        "components": components,
    }
