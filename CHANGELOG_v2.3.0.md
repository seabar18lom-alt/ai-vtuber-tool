# CHANGELOG — AI 버튜버 제작 툴 v2.3.0 (2026-12-27)

기준 버전: `v2.2.0`

## 주요 변경 내역

1. **PC 사양 자동 감지 & 등급별 최적 구성 추천 (`runtime/hardware.py`)**
   - OS, CPU 코어, 총 RAM(GB), 남은 디스크(GB), NVIDIA GPU 이름 및 VRAM(MB)을 자동 감지합니다(`nvidia-smi`, `shell=False`, Windows `CREATE_NO_WINDOW`, 5초 타임아웃; NVIDIA 미감지 시 CPU 모드 안전 폴백).
   - 4단계 사양 등급과 예상 용량·한국어 추천 이유를 제공합니다:
     - `low` (GPU 없음 / VRAM < 4GB / RAM < 8GB): 외부 API 또는 오프라인 + 무료 `edge-tts`
     - `entry` (VRAM 4~7GB, 예: GTX 1660 6GB): Ollama `qwen2.5:3b` (또는 `llama3.2:3b`) + `edge-tts` (GPT-SoVITS 추론 선택)
     - `mid` (VRAM 8~15GB): Ollama `qwen2.5:7b` + `edge-tts` / GPT-SoVITS 선택
     - `high` (VRAM 16GB+): Ollama `qwen2.5:14b` + GPT-SoVITS + Live2D 외부 리깅 파이프라인 전체 권장
   - 설치 폴더의 `components.json`을 읽어 에이전트 실행기 전용(`studio: false`)과 전체 설치(`studio: true`)를 구분합니다.

2. **화이트리스트 기반 원클릭 자동 설치 마법사 & 백엔드 동의 강제 (`runtime/installer.py`, `runtime/server.py`, `runtime/frontend/setup_wizard.js`)**
   - **엄격한 화이트리스트 보안**:
     - 공식 `winget` ID 5종(`Ollama.Ollama`, `OpenJS.NodeJS.LTS`, `astral-sh.uv`, `EclipseAdoptium.Temurin.21.JDK`, `Git.Git`), 허용 Ollama 모델 태그 4종(`qwen2.5:3b`, `llama3.2:3b`, `qwen2.5:7b`, `qwen2.5:14b`), `edge_tts` 내장 점검, 고정된 공식 GitHub HTTPS 저장소 3종(`live2d_from_image`, `psd2live`, `gpt_sovits`)만 허용합니다.
     - 임의 명령어, 임의 URL, 셸 메타문자(`;`, `&`, `|`, `` ` ``, `$`), 원격 스크립트 파이프(`curl | sh`, `irm | iex`)는 즉시 차단(HTTP 400)합니다.
     - 모든 서브프로세스는 `shell=False` + Windows `CREATE_NO_WINDOW` + 타임아웃으로 실행합니다.
   - **동의 및 용량 백엔드 강제 검증 (`POST /api/setup/install`)**:
     - `confirmed: true` 누락 시 HTTP 400 거부.
     - 외부 오픈소스 도구 3종 포함 시 `third_party_consent: true` 누락 또는 남은 디스크 여유 15GB 미만이면 HTTP 400 거부.
     - 설치 성공 시 `tools/` 하위 폴더에 저장하고 파이프라인/TTS 설정에 경로를 자동 연결하며, 실패 시 기존 `config/`와 `character-pack/`을 보존합니다.
   - **GUI 설치 마법사 & 동의 모달**:
     - 홈 런처 상단에 `🧙 사양 진단 & 원클릭 설치` 배너/버튼 추가, `components.json`에 `studio: false`인 경우 `생성 공간`에 `추가 설치 필요` 배지 표시.
     - 외부 오픈소스 도구 선택 시 5가지 고지 사항 + 2개 필수 체크박스를 모두 체크해야 `[동의하고 설치]`가 활성화되는 동의 모달 표시.
     - 실시간 로그(`textContent` XSS 방지) 및 `[중지]` 버튼 지원.

3. **Inno Setup 기반 정식 Windows 인스톨러 (`installer/setup.iss`, `.github/workflows/build-windows-exe.yml`)**
   - 관리자 권한이 필요 없는 사용자 영역(`PrivilegesRequired=lowest`, `%LOCALAPPDATA%\Programs\AI-VTuber-Tool`) 정식 인스톨러 **`AI-VTuber-Tool-Setup.exe`** 및 `.sha256`를 추가 배포합니다.
   - 설치 마법사 구성 요소 체크박스로 `에이전트 실행기(기본/필수)`와 `AI 생성 스튜디오(선택)`를 분리 선택할 수 있으며, 설치 결과로 `{app}\components.json`을 자동 기록합니다.
   - 바탕화면 바로가기(선택), 시작메뉴 바로가기, Windows `설치된 앱` 제거(Uninstall)를 지원하며 기존 포터블 `ai-vtuber-tool-2.3.0.zip` + `.sha256`와 함께 GitHub Release에 동시 첨부됩니다.

---

## 외부 오픈소스 도구 & 라이선스 안내

- 단일 `AI-VTuber-Tool.exe`와 인스톨러 경량 유지를 위해 PyTorch/CUDA/모델/외부 바이너리는 번들에 포함하지 않습니다.
- 설치 마법사에서 선택 가능한 외부 오픈소스 3종(`live2d-from-image`, `psd2live`, `GPT-SoVITS`)은 각각 독립된 제3자 프로젝트이며, 설치 시 `tools/` 하위에 저장되고 각 원작자 저장소의 라이선스 정책을 따릅니다. 제거를 원할 경우 `tools/` 하위 해당 폴더를 삭제하면 됩니다.
- `winget`이 설치되어 있지 않은 Windows PC에서는 가짜 성공을 표시하지 않고 공식 다운로드 주소를 한국어로 안내합니다.

## Windows SmartScreen (무료 오픈소스 배포 안내)

- 본 릴리즈의 `AI-VTuber-Tool-Setup.exe` 및 `AI-VTuber-Tool.exe`는 유료 코드 서명 인증서 없이 무료 오픈소스로 배포됩니다.
- Windows에서 **"Windows의 PC 보호(SmartScreen)"** 경고 창이 나타날 경우 **`추가 정보` → `실행`**을 눌러 실행할 수 있으며, 다운로드 파일의 무결성은 함께 제공되는 `.sha256` 파일로 검증할 수 있습니다.

## Windows 11 실기기 미확인 항목

- 본 릴리즈의 단위 테스트(Mock `nvidia-smi` / `winget` / `git` / `ollama` 포함)와 스모크 테스트는 원격 Linux 환경과 GitHub Actions `windows-latest` CI에서 검증되었고, `AI-VTuber-Tool.exe` 및 Inno Setup `AI-VTuber-Tool-Setup.exe` 빌드는 `windows-latest`에서 검증되었습니다.
- 다음 항목은 **Windows 11 실기기에서의 직접 확인이 필요합니다**:
  - `AI-VTuber-Tool-Setup.exe` 실제 GUI 마법사 설치(에이전트 실행기 전용 / 전체 설치), 바로가기 생성, `설치된 앱` 제거 동작
  - 실제 Windows 11 PC에서의 `winget install` / `ollama pull` / `git clone` 실설치 소요 시간 및 권한 프롬프트 유무
  - `v2.2.0 → v2.3.0` 자동 업데이트(`updater.bat`) 실교체 및 `tools/`·`components.json` 보존 동작
