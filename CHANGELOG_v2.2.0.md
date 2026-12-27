# CHANGELOG — AI 버튜버 제작 툴 v2.2.0 (2026-12-27)

기준 버전: `v2.1.0`

## 주요 변경 내역

1. **홈 런처 & 생성/실행 공간 분리 + 별도 팝업 스튜디오 (`runtime/frontend/`, `launch_gui.pyw`)**
   - 앱 실행 첫 화면을 **`🎨 생성 공간`** / **`▶️ 실행 공간`** 2개 대형 카드 + **`⚙️ 설정`**으로 분리했습니다.
   - `생성 공간` 클릭 시 `pywebview` 멀티 윈도우(`open_studio_popup`)로 별도 팝업 창을 열며, 일반 브라우저 환경에서는 `window.open` 팝업, 팝업 차단 시 인앱 스튜디오 뷰로 자동 폴백합니다.
   - `실행 공간`에서 저장된 **에이전트 프리셋** 목록을 카드로 표시하고 `모습 없음 · 헤드리스` 또는 `버튜버 · OBS` 모드를 선택해 원클릭 실행·대화·중지할 수 있습니다.

2. **외형 스튜디오 고도화 (`runtime/frontend/avatar.js`, `runtime/frontend/studio_editor.js`, `pipeline/psd_prep.py`)**
   - **부드러운 중간 프레임·보간 애니메이션 엔진 (`avatar.js`)**:
     - 눈 깜빡임(`open`/`half`/`closed` + `easeInOutCubic` 곡선), 입 립싱크(`closed`/`half`/`open` + 모음 `a`/`i`/`u`/`e`/`o` 지수 보간), 표정 전환 크로스페이드 & 스쿼시-스트레치 탄성, 숨쉬기·머리 기울기 보간을 구현해 `.moc3`가 없을 때도 자연스럽게 동작합니다.
     - 표정 단축키(`1~6`), 실시간 테스트 슬라이더(눈 열림/입 열림/고개), 배경 전환(다크 / 초록·파랑 크로마키 / 투명 OBS), OBS 브라우저 소스 URL 복사를 지원합니다.
   - **자동 인식 & PSD 준비 파이프라인 (`pipeline/psd_prep.py`)**:
     - 필수 Live2D 레이어 11종(`face`, `hair_front`, `hair_back`, `eye_white`, `iris`, `eyelid`, `mouth_upper`, `mouth_inner`, `mouth_lower`, `body`, `expressions`) 체크리스트(`GET /api/studio/checklist`).
     - 외부 AI 분할/인페인팅 CLI 브리지 훅(`POST /api/studio/auto-segment`, `shell=False` + `CREATE_NO_WINDOW`, 미설치 시 더미 이미지 생성 없이 한국어 안내).
     - `psd2live` 투입 가능한 `rig_manifest.json` + 표준 레이어 묶음 원자 내보내기(`POST /api/studio/export-rig-pack`). 기존 `appearance/parts/`는 절대 수정·삭제하지 않습니다.
   - **내장 HTML5 Canvas 수동 드로잉·레이어·어니언 스킨 에디터 (`studio_editor.js`)**:
     - 레이어 추가/삭제/복제/이름변경/파츠 태그/보이기/잠금/투명도/순서, 도구(브러시/지우개/스포이트/이동·팬/색상/굵기/투명도/Undo/Redo/줌), 중간 프레임 슬롯(`base`, `eye_*`, `mouth_*`) 및 **어니언 스킨**(이전 프레임 반투명 겹쳐 보기)을 제공합니다.
     - PNG 시그니처·IHDR·용량 상한(10MB) 검증 및 원자 저장(`GET/PUT /api/studio/layers`, `POST /api/studio/frame/save`)과 레이어/프레임 경로 트래버설 차단을 적용했습니다.

3. **지능 스튜디오 & 에이전트 프리셋 실행기 (`runtime/presets.py`, `runtime/brain_router.py`, `runtime/server.py`)**
   - **지능 스튜디오** 탭: 페르소나/말투 규칙, 장기 기억(저장/초기화/JSON 내보내기), 참고 지식 문서(`.txt`/`.md`), 두뇌 라우터(Ollama / 외부 API 하이브리드 / 오프라인), 목소리(Edge-TTS / 로컬 GPT-SoVITS / MeloTTS / 브라우저 폴백), 도구 권한 화이트리스트(기본 안전 제한, `raw_shell` 영구 금지).
   - **에이전트 프리셋 CRUD & 실행 API**: `GET/POST/PUT/DELETE /api/presets`, `POST /api/presets/{id}/start`, `POST /api/presets/{id}/stop`, `GET /api/presets/active`, `POST /api/presets/{id}/chat`, `GET /api/presets/{id}/memory/export`.
   - `appearance_pack_id`를 비워 두거나 `mode="headless"`로 실행하면 외형/OBS/립싱크 렌더 없이 경량 채팅/음성 에이전트로 즉시 동작합니다. 원시 API 키/토큰은 프리셋 저장 단계에서 즉시 차단됩니다.

4. **Windows PC 시작 시 자동 실행 (`runtime/autostart.py`, `launch_gui.pyw`, `runtime/server.py`)**
   - 관리자 권한이 필요 없는 Windows 사용자 영역 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 등록/해제(`GET/POST /api/autostart`).
   - 설정 UI에서 `PC 시작 시 자동 실행` ON/OFF, `자동 실행할 프리셋 선택`, `트레이/최소화 조용히 시작(--minimized)` 토글을 제공합니다.
   - `launch_gui.pyw`에서 `--preset <id> --minimized` CLI 인수를 지원하며, 비-Windows/테스트 환경에서는 예외 없이 미지원 상태를 안전하게 반환합니다.

5. **버전 동기화 & 자동화 테스트 (`runtime/paths.py`, `config/default_config.json`, `build_exe.spec`, `tests/test_v220_studio.py`)**
   - `APP_VERSION = "2.2.0"` 갱신, `agent-presets/`를 `.gitignore` 및 `runtime/updater.py` 보존 경로에 추가.
   - 결정론적 단위·API 테스트 `tests/test_v220_studio.py` 추가.

---

## 외부 도구 설치가 필요한 항목 (솔직한 안내)

- 단일 `AI-VTuber-Tool.exe` 경량 유지를 위해 **PyTorch, CUDA, 로컬 LLM/TTS 모델, Node.js, pnpm, uv, Java, `psd2live`, `live2d-from-image`, 외부 AI 분할/인페인팅 모델은 번들에 포함하지 않습니다.**
- **더미 이미지나 더미 `.moc3` 생성을 성공으로 위장하지 않습니다.**
  - 자동 파츠 분할/인페인팅: 외부 분할 CLI를 별도 설치하고 파이프라인 설정에 `segmenter_cmd` / `segmenter_args_template`을 지정해야 합니다(미설치 시 내장 HTML5 Canvas 수동 드로잉 에디터로 직접 제작 가능).
  - Live2D `.moc3` 변환: 외부 `psd2live` / `live2d-from-image` 설치 및 경로 설정이 필요합니다.
  - 로컬 AI 대화/음성: Ollama(`ollama pull qwen2.5:7b`) 또는 로컬 MeloTTS / GPT-SoVITS 서버를 별도 실행합니다(미연결 시 오프라인 응답 및 브라우저 한국어 음성 폴백으로 동작).

## Windows 11 실기기 미확인 항목

- 본 릴리즈의 단위 테스트(Mock 레지스트리/subprocess 포함)와 스모크 테스트는 원격 Linux 환경 및 GitHub Actions `windows-latest` CI에서 검증되었고, 단일 무콘솔 `.exe` 빌드는 `windows-latest`에서 검증되었습니다.
- 다음 항목은 **Windows 11 실기기에서의 직접 확인이 필요합니다**:
  - `pywebview`(Edge WebView2) 멀티 윈도우에서 `생성 공간` 별도 팝업 창 생성·포커스·종료 연동 및 HTML5 Canvas 펜/마우스 드로잉 체감
  - Windows 11 재부팅 후 `HKCU\...\Run` 등록 명령(`--preset <id> --minimized`)으로 실제 로그인 자동 실행 및 최소화/트레이 시작 동작
  - 외부 `psd2live` / `live2d-from-image` / AI 분할 CLI 실설치 환경에서의 변환 품질 및 `v2.1.0 → v2.2.0` `updater.bat` 실교체
