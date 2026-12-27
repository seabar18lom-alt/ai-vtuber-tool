# CHANGELOG — AI 버튜버 제작 툴 v2.1.0 (2026-12-27)

기준 버전: `v2.0.1`

## 주요 변경 내역

1. **Live2D 외부 CLI 자동 리깅 실행기 & 원자적 배포 브리지 (`pipeline/live2d_bridge.py`, `config/live2d_pipeline.json`)**
   - **도구 설정 로드/저장 및 환경 진단 통합**: `psd2live_cmd`, `live2d_from_image_dir`, `live2d_from_image_cmd`, 명령 인자 템플릿(`psd2live_args_template`, `live2d_from_image_args_template`), `output_dir`, `timeout_sec`를 기본 `config/live2d_pipeline.json`과 사용자 `config/app_config.json`에 안전하게 병합·저장하고 `node`/`pnpm`/`uv`/`java`/`psd2live`/`live2d-from-image` 준비 상태를 함께 점검합니다.
   - **비동기 리깅 작업 실행기**: `start_rigging_job(pack_id, source_path, mode, options)`, `get_rigging_job_status(job_id)`, `cancel_rigging_job(job_id)`, `get_latest_rigging_job(pack_id)`를 구현했습니다.
   - **지원 입력 & 경로/명령 보안 차단**:
     - 이미지(`.png`/`.jpg`), 2D 파츠 폴더, `.psd` 파일 존재 여부와 확장자를 검증합니다.
     - `pack_id` 및 `source_path` / `output_dir`의 경로 트래버설(`..`), 위험한 셸 실행 파일(`cmd`, `powershell`, `bash`, `sh`, `rm` 등), 셸 메타문자(`;`, `|`, `&&`, `` ` ``, `$(`), API 키/토큰 저장을 차단합니다.
     - 모든 외부 프로세스 실행에 `shell=False`와 Windows `CREATE_NO_WINDOW` 플래그를 적용합니다.
   - **실시간 UTF-8 로그 버퍼 & 단계 추적**: 최근 200줄 UTF-8 실시간 로그와 진행 단계(`validating` → `running` → `verifying` → `deploying` → `done`/`failed`/`canceled`)를 제공합니다.
   - **결과물 무결성 검증 & 원자적 배포/자동 롤백**:
     - 출력 폴더에 비어 있지 않은 `.moc3`, JSON 파싱 가능한 `model3.json`, `FileReferences`가 참조하는 모든 텍스처 파일 존재를 확인합니다.
     - 검증 통과 시 임시 스테이징 후 `os.replace`로 `character-pack/<pack_id>/appearance/live2d/`에 원자 교체합니다.
     - 기존 `appearance/parts/` 폴더는 절대 삭제·수정하지 않고 보존하며, 기존 `appearance/live2d/`가 있으면 `appearance/.backup_prev`에 백업하고 배포·재검증 실패 시 자동 롤백합니다.

2. **런타임 서버 파이프라인 API 확장 (`runtime/server.py`)**
   - `GET /api/pipeline/status` 확장 (외부 도구 실행 경로·설정·최근 리깅 작업 상태 포함, `.backup_prev` 내 `.moc3` 오탐 제외)
   - `POST /api/pipeline/config` (도구 경로·타임아웃 저장, 위험 명령 및 시크릿 차단)
   - `POST /api/pipeline/rig/start`
   - `GET /api/pipeline/rig/status/{job_id}`
   - `POST /api/pipeline/rig/cancel/{job_id}`
   - `GET /api/pipeline/rig/latest`

3. **GUI `외형 작업실` 자동 리깅 UI 연동 (`runtime/frontend/index.html`, `runtime/frontend/app.js`, `runtime/frontend/styles.css`)**
   - 원본 종류(PSD / 2D 파츠 폴더 / 단일 이미지) 및 모드(`psd2live` / `live2d-from-image + psd2live`) 선택 UI 추가.
   - 외부 도구(`Node`/`pnpm`/`uv`/`Java`/`psd2live`/`live2d-from-image`) 준비 상태 배지와 경로·타임아웃 설정 패널 추가.
   - `리깅 시작` / `취소` 버튼, 5단계 진행 표시줄, XSS 방지(`textContent`) 실시간 로그 영역 추가.
   - 리깅 완료 시 `inspect_pipeline_readiness()` 자동 새로고침으로 `live2d_moc3` 전환 상태를 즉시 표시하고, 미설치·실패·롤백 시 한국어 원인을 안내합니다.

4. **버전 동기화 & 자동화 테스트 (`runtime/paths.py`, `config/default_config.json`, `tests/test_v210_live2d.py`)**
   - `APP_VERSION = "2.1.0"` 갱신.
   - Mock subprocess 기반 결정론적 테스트 `tests/test_v210_live2d.py` 추가(정상 변환·검증·원자 배포·`live2d_moc3` 전환, 2단계 이미지 파이프라인, 도구 미설치, 비정상 종료/타임아웃, 작업 취소, `.moc3` 누락/깨진 `model3.json` 차단 및 `.backup_prev` 롤백, 트래버설·위험 명령·시크릿 차단, `shell=False`/`CREATE_NO_WINDOW`, API 엔드포인트 & XSS 방지).

---

## 실제 외부 CLI 설치가 필요한 항목 (솔직한 안내)

- 본 릴리즈의 단일 `AI-VTuber-Tool.exe`는 경량 유지를 위해 **PyTorch, CUDA, Node.js, pnpm, uv, Java, `psd2live`, `live2d-from-image`를 번들에 포함하지 않습니다.**
- **더미 `.moc3` 생성이나 확인되지 않은 가짜 CLI 플래그를 성공처럼 처리하지 않습니다.** 실제 `.moc3` 변환을 수행하려면 아래 외부 도구를 별도로 설치하고 `외형 작업실 > 외부 도구 경로 및 타임아웃 설정`에 실제 경로와 CLI 인자 템플릿을 지정해야 합니다:
  - `psd2live` 모드: Node.js / pnpm 및 [`psd2live`](https://github.com/tsunehimatoi/psd2live) 설치 후 `psd2live_cmd`(필요 시 `psd2live_args_template`) 설정
  - `live2d-from-image + psd2live` 모드: `uv` 및 [`live2d-from-image`](https://github.com/shino369/live2d-from-image) 로컬 설치 후 `live2d_from_image_dir`, 실행 명령/인자 템플릿(`live2d_from_image_args_template`) 설정
- 외부 도구가 설치되어 있지 않은 경우 0단계 기능(대화 + 음성 + 모음 립싱크 + 2D 파츠/벡터 렌더링)은 영향 없이 정상 동작하며, 리깅 실행 시 한국어로 누락된 도구와 설정 방법을 안내합니다.

## Windows 11 실기기 미확인 항목

- 본 릴리즈의 단위 테스트(Mock subprocess 포함) 및 스모크 테스트는 원격 Linux 환경과 GitHub Actions `windows-latest` CI에서 검증되었고, 단일 무콘솔 `.exe` 빌드는 `windows-latest`에서 검증되었습니다.
- 다음 항목은 **Windows 11 실기기에서의 직접 확인이 필요합니다**:
  - 실제 설치된 외부 `psd2live` / `live2d-from-image` 바이너리·스크립트의 버전별 CLI 인자 호환성 및 실변환 품질
  - Windows 11 `pywebview`(Edge WebView2) 네이티브 창에서의 리깅 UI 레이아웃·실시간 로그 스크롤·폴링 반응성
  - Windows 11 실기기에서 `CREATE_NO_WINDOW` 적용 시 외부 Node/Python CLI 콘솔 창 비표시 여부 및 `os.replace` 잠금 파일 경합 여부
  - `AI-VTuber-Tool.exe` 실행 중 v2.0.1 → v2.1.0 자동 업데이트(`updater.bat`) 실교체 및 재실행
