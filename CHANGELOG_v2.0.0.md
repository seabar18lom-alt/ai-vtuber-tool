# CHANGELOG — AI 버튜버 제작 툴 v2.0.0 (2026-12-26)

기준 버전: `v1.1`

## 주요 마감 내역

1. **런타임·파이프라인·GUI 전수 점검 및 안정화 (`runtime/paths.py`, `launch_gui.pyw`, `runtime/server.py`, `runtime/tts_engine.py`, `runtime/brain_router.py`, `pipeline/live2d_bridge.py`)**
   - **단일 경로·버전·설정·로깅 계층 (`runtime/paths.py`)**:
     - `APP_VERSION = "2.0.0"` 단일 기준화, PyInstaller 단일 `.exe`(`sys.frozen`, `dist/` 포함)와 소스 실행 모두에서 외부 `character-pack/`·`logs/`·`config/app_config.json` 및 번들 정적 자산을 일관되게 해석.
     - 사용자 설정(`config/app_config.json`) 원자 저장(`.tmp` → `os.replace`) 및 원시 API 키/토큰 저장 차단 가드 추가.
     - 실행·서버·GUI 오류를 `logs/{gui|server}_YYYYMMDD.log`에 UTF-8로 기록하고, 무콘솔 `.exe` 치명 오류 시 한국어 원인 안내 팝업(`MessageBoxW`)과 로그 경로 제공.
   - **Windows 콘솔 깜빡임 제거 (`CREATE_NO_WINDOW`)**:
     - `check_env.py`의 `nvidia-smi`·PowerShell 마이크 점검, `pipeline/live2d_bridge.py`의 리깅 도구 버전 점검, `runtime/updater.py`의 `updater.bat` 실행에 모두 `CREATE_NO_WINDOW` 플래그 적용.
   - **외형·Live2D 파이프라인 브리지 실연결 (`pipeline/live2d_bridge.py`, `GET /api/pipeline/status`)**:
     - `config/live2d_pipeline.json` 로드 + `node`/`pnpm`/`uv`/`java` 버전 점검 + 캐릭터 팩 2D 파츠 PNG/`.moc3`/`rigging.json` 준비 상태를 GUI `외형 작업실`에 실시간 표시.
   - **음성·두뇌 예외 보완**:
     - `runtime/tts_engine.py`: 로컬 `gptsovits` 요청 시 `ref_audio_path` 기반 GPT-SoVITS v2/v5 페이로드 지원, 캐시 키에 `rate` 반영, JSON 오류/빈 응답 차단 후 브라우저 음성 안전 폴백.
     - `runtime/brain_router.py`: Ollama/외부 API 타임아웃(`TimeoutException`)과 HTTP 오류를 명확한 한국어 안내로 구분.
     - `runtime/server.py`: 전역 예외 핸들러, `/api/speak-test` 404 가드, `/api/app-config`, `/api/logs/recent` 추가.
     - `runtime/frontend/app.js`: 모든 저장/테스트 버튼에 `try/catch` 한국어 오류 표시 및 HTML 이스케이프 적용.

2. **실행 시 자동 업데이트 & GitHub Release 자동 배포 파이프라인 (`runtime/updater.py`, `runtime/frontend/`, `.github/workflows/build-windows-exe.yml`)**
   - **안전한 업데이터 (`runtime/updater.py`)**:
     - 버전 비교(`effective_app_version`), 스트리밍 다운로드 + **필수 SHA-256 검증**(자산 `digest` 우선, 누락/무효 시 Release 본문 `sha256: <HEX>` 폴백, 불일치/빈 해시 즉시 차단 및 임시 파일 삭제).
     - 기본 `manifest_url`: `https://api.github.com/repos/seabar18lom-alt/ai-vtuber-tool/releases/latest`.
     - **Private / Public 양립**: 환경 변수(`VTUBER_GITHUB_TOKEN`, 이름 변경 가능)가 설정되어 있으면 Bearer 인증 + Private Release 자산 API 스트리밍을 사용하고, 비어 있으면 Public 무인증 모드로 동작.
     - **사용자 데이터 보존 & 롤백**: `config/app_config.json`, `character-pack/`, `logs/`, `outputs/`, `.env`, `secrets.json` 절대 미덮어쓰기 + `.backup_prev` 백업 및 실패 시 자동 롤백.
     - **잠긴 `.exe` 교체 (`updater.bat`)**: 한글 경로에서도 순수 ASCII + CRLF를 유지하는 `%~dp0` 기반 배치 스크립트, `tasklist` 종료 대기 루프, `robocopy /E /R:5 /W:2`, 실패 시 `.backup_prev` 복원, `AI-VTuber-Tool.exe` 자동 재실행 및 `launch_gui.pyw` 안전 종료 콜백 연동.
   - **GUI 통합**: 상단 `업데이트 확인` 버튼, 시작 시 자동 확인 배너, `6. 환경 점검 & 업데이트` 탭의 `enabled` / `manifest_url` / `auto_apply` / `token_env` 설정 저장·즉시 확인·적용 UI 추가.
   - **GitHub Actions 자동 릴리즈 (`.github/workflows/build-windows-exe.yml`)**: `v*` 태그 푸시 시 전체 단위 테스트 + 스모크 테스트 → 단일 무콘솔 `AI-VTuber-Tool.exe` 빌드 → `ai-vtuber-tool-<ver>.zip` + `.sha256` 패키징 → GitHub Release 자동 발행(본문 `sha256: <HEX>` + `CHANGELOG_v<ver>.md` 포함).

3. **통합 환경 점검 (`check_env.py`, `GET /api/check-env`)**
   - Python · GPU/CUDA(선택, 드라이버·VRAM·선택 torch 여부) · 필수 패키지 · FFmpeg · 디스크 · 포트 · 마이크 · 캐릭터 팩 · Ollama · **업데이트 채널 상태**를 한국어로 한 번에 진단하고 GUI `환경 다시 점검` 버튼 및 최근 로그 보기와 연결.

## 임시 처리 / 선택 의존성 / Windows 실기기 미확인 항목 (솔직한 안내)

- **Windows 11 실기기 육안 검증 미실시**: 본 릴리즈의 단위 테스트·스모크 테스트는 원격 Linux와 GitHub Actions `windows-latest` CI에서 검증되었고, 단일 `.exe` 빌드는 `windows-latest`에서 검증되었습니다. Windows 11 실기기에서의 `pywebview`(Edge WebView2) 네이티브 창 표시, 마이크 입력, Edge-TTS/브라우저 오디오 립싱크 체감, `AI-VTuber-Tool.exe` 실행 중 `updater.bat` 실제 프로세스 교체·재실행은 실기기 확인이 필요합니다.
- **선택 GPU/CUDA 의존성 (`requirements-optional-gpu.txt`)**: 기본 단일 `.exe`를 가볍게 유지하기 위해 PyTorch/CUDA 및 무거운 로컬 음성 학습/추론 패키지는 번들에 포함하지 않습니다(`build_exe.spec` `excludes`). 로컬 GPU 가속은 외부 Ollama 또는 별도 로컬 TTS 서버(MeloTTS / GPT-SoVITS)와 연동해 사용합니다.
- **Live2D Cubism `.moc3` 자동 변환**: `pipeline/live2d_bridge.py`는 현재 2D 컷팅 파츠/`.moc3` 준비 상태와 외부 리깅 도구(`node`/`pnpm`/`uv`/`java`) 진단까지 연결되어 있으며, 외부 도구 설치 및 `.moc3` 리깅 생성 자체는 후속 단계입니다.
- **Private 저장소 자동 업데이트 참고**: 저장소가 Private 상태일 때 자동 업데이트를 쓰려면 Windows 환경 변수 `VTUBER_GITHUB_TOKEN`에 읽기 권한 GitHub 토큰을 설정해야 하며, Public 전환 후에는 토큰 없이 바로 동작합니다.
