# CHANGELOG v3.0.1 — 실행 시 자동 업데이트 · 구버전 프리셋 자동 복구 · UI 정리

- 작성일: 2026-12-28 (KST)
- 기준: v3.0.0 (`bc737c4`) → v3.0.1

## 한눈에 보기 (5줄)
1. **프로그램을 켤 때 자동 업데이트**: AI-Character-Studio · AI-Agent-Runtime 둘 다 서버 시작 시 새 버전을 조용히 확인하고, 있으면 다운로드 → SHA-256 검증 → 적용 → 자동 재시작까지 사람이 버튼을 누르지 않아도 진행한다. 기본 `auto_apply: true`, 설정 화면에서 끄고 켤 수 있다.
2. **기존 사용자 설정 1회 승계**: v3.0.0 이하가 `app_config.json` 에 저장해 둔 `auto_apply: false` 는 "예전 기본값"으로 보고 새 기본값(true)으로 한 번만 옮긴다(`defaults_rev: 2`). v3.0.1에서 설정 화면으로 끄면 그 선택은 그대로 유지된다.
3. **구버전 프리셋 자동 복구**: 이전 버전 프리셋에서 `voice/voice.json` 등 참조 파일이 빠져 "손상됨"으로 박히던 문제를 고쳤다. 실행기는 읽기 전용 폴백으로 즉시 열고, Studio(세션·열기·시드)와 설치 프로그램은 빠진 파일만 시드 템플릿으로 보충한다(사용자 파츠·설정·기존 파일은 절대 덮지 않음).
4. **Studio 자동 파츠 무반응 수정 + 프리셋 카드 썸네일 그림 제거(사용자 요청)**: 상태줄을 `자동 분할` 버튼 바로 아래로 옮기고 실패를 배너에도 표시하며, 프리셋이 안 열린 상태에서도 이유를 반드시 보여 준다. Runtime 카드와 Studio 프리셋 목록의 썸네일 그림·🎭 플레이스홀더는 표시하지 않는다(파일·API `thumbnail_url` 은 보존).
5. **업데이트 안전장치**: `.update_lock` 으로 두 인스턴스 동시 교체를 막고, 같은 버전 자동 적용 실패는 `.update_state.json` 에 기록해 무한 재시도하지 않으며(수동 '지금 업데이트'는 허용), 오프라인·해시 불일치·손상 ZIP·파일 잠김 시에도 앱은 현재 버전으로 정상 실행된다.

## 상세 변경

### 1) 실행 시 자동 업데이트 (`runtime/auto_update.py` 신규 · `runtime/paths.py` · `runtime/updater.py`)
- `AutoUpdateManager` (Studio · Runtime 공용): FastAPI `startup` 이벤트에서 프로세스당 1회 백그라운드 스레드로 확인.
  - `updater.enabled=false` → 아무것도 안 함. 최신이면 상태 `up_to_date` 후 종료(아무 동작 없음).
  - 새 버전 + `auto_apply=true` → `perform_update()` 로 다운로드·SHA-256 검증·적용. frozen EXE 는 기존 `updater.bat` 대기·교체·재기동 방식을 그대로 사용하고, 앱은 `_schedule_app_exit`(Runtime 은 실행 중 워커 `stop_all()` 후 창·서버 종료)으로 빠져나간다.
  - `auto_apply=false` → 상태 `available` 만 남기고 상단 업데이트 바(배너)의 '지금 업데이트' 버튼으로 수동 적용.
  - 확인 실패(오프라인·타임아웃) → 상태 `error`, 앱은 정상 실행. 자동 적용 실패(해시 불일치·손상 ZIP·잠김) → `failed_version` 기록 후 같은 버전은 24시간(같은 버전 자동 시도) 재시도하지 않음. 수동 재시도는 언제든 가능.
  - 적용 성공 시 `.update_state.json` 에 `applied_version` 을 남겨, 재기동 후 첫 화면이 "v3.0.1(으)로 자동 업데이트되었습니다."를 한 번 보여 준다.
- `runtime/updater.py`: `acquire_update_lock`/`release_update_lock`(`.update_lock`, O_CREAT|O_EXCL, 15분 지난 잠금 회수). `perform_update()` 가 잠금을 잡고, frozen 교체는 `updater.bat` 이 교체·복구를 마친 뒤 잠금 파일을 지운다. 보존 목록에 `Presets`, `.update_state.json`, `.update_lock` 추가.
- `runtime/paths.py`: `APP_VERSION=3.0.1`, `UPDATER_DEFAULTS_REV=2`, 기본 `auto_apply=true`·`defaults_rev=2`, `resolved_updater_config(cfg, product)` 로 `asset_prefix`/`exe_name` 을 제품(studio/runtime/suite) 기준으로 항상 파생. `save_app_config()` 는 파생 키(`asset_prefix`,`exe_name`)와 마이그레이션 표시를 `app_config.json` 에 저장하지 않는다.
- 설정 마이그레이션: 사용자 `app_config.json` 자체에 `auto_apply` 가 있고 `defaults_rev` 가 없으면(구버전 저장본) `auto_apply=true` 로 1회 승계하고 `defaults_rev=2` 를 반환. 사용자가 설정 화면에서 끄고 저장하면 `auto_apply=false` + `defaults_rev=2` 가 기록되어 이후 그대로 존중된다. 저장본이 없으면 새 기본값(true).
- `runtime/server.py` (Studio): `/api/updater/status` 추가, `/api/updater/apply` 를 `AutoUpdateManager.apply_manual()` 로 위임(409 진행 중 / 400 UpdateError / 500 기타), `/api/updater/check`·apply 모두 `resolved_updater_config` 사용. `set_shutdown_callback` 이전에 적용이 끝나는 경합은 `_pending_exit_delay` 로 이어서 종료.
- `runtime/runtime_server.py` (Runtime): 매니저 앱에 `startup` 자동 업데이트, `/api/updater/apply`(Studio 와 같은 계약), `/api/updater/status`, `GET/PUT /api/app-config`(enabled/auto_apply/manifest_url), `set_shutdown_callback` 추가. 워커 앱은 자동 업데이트를 하지 않는다.
- `launch_runtime.pyw`: `_graceful_shutdown`(실행 중 워커 정리 → 창/서버 종료)을 `set_shutdown_callback` 으로 연결.
- Studio v3 셸(`studio.html`/`studio.js`)에는 v3.0.0에서 시작 시 업데이트 확인 자체가 없었다 → 서버 startup 자동 확인 + 상단 `studioUpdateBar` + 설정 패널 `upd-autoApply`/`지금 업데이트` 로 보완. 레거시 뷰(`app.js`)의 `!state.isStudioPopup` 제외는 그대로 유지.

### 2) 구버전 프리셋 자동 복구 (`shared/preset_store.py` · `studio/studio_api.py` · `installer/*.iss`)
- 원인: 매니페스트가 가리키는 `voice/voice.json` 등이 없으면 `_load_preset_manifest` 가 `MISSING_FILE` 로 거부해, 이전 버전에서 넘어온 `Presets/aki` 가 영구히 "손상됨"이 됐다(썸네일 없음만 허용).
- `_load_preset_manifest`: `voice`·`brain`·`memory`·`thumbnail` 참조는 **안전한 상대경로인지만** 검증(경로 이탈 `../`·절대경로는 계속 `INVALID_PATH` 차단). 파일 누락은 손상으로 보지 않고 `_summary_from_manifest` 에 `missing_files`/`needs_repair` 로 표시.
- `load_preset` 읽기 전용 폴백: 빠진 voice/brain/memory/character 는 같은 id 의 시드 템플릿 → 없으면 안전 기본값(Edge-TTS·Ollama 기본)으로 읽는다. Runtime 은 쓰기 없이 그대로 재생 가능. `verify_files=True` 는 선택 참조 파일 누락만 허용.
- `repair_preset_folder()` / `repair_all_presets()`: 빠진 파일만 시드 템플릿(또는 안전 기본값)으로 생성, 썸네일처럼 만들 수 없는 참조는 매니페스트에서만 무시. 원본 매니페스트는 `Presets/.backup/repair-<id>/preset.json` 에 보관하고 `files` 해시 목록 갱신. 이미 있는 사용자 파일·파츠·설정은 변경하지 않음.
- `seed_default_preset()`: 기존 프리셋이 있으면 덮어쓰지 않는 동작은 그대로 두되, 빠진 파일만 자동 복구하고 `repaired`/`ignored_refs` 를 반환.
- `studio/studio_api.py`: 세션 목록(`_list_cards`)과 프리셋 열기(`/api/studio/presets/open`) 전에 자동 복구 호출(Studio 만 쓰기 권한, Runtime 은 읽기 전용).
- 설치 프로그램(`setup_suite.iss`·`setup_runtime.iss`): 기존 aki 폴더에 `voice/voice.json`·`brain/brain.json`·`brain/character.json`·`memory/memory.json` 이 없을 때만 보충하는 `onlyifdoesntexist` 항목 추가(사용자 수정 파일 덮지 않음, 제거 시에도 Presets 보존).

### 3) Studio 자동 파츠 무반응 · 프리셋 카드 썸네일 제거 (사용자 요청)
- `runtime/frontend/studio.html`/`studio.js`: `#autoPartsStatus`(role=status)를 `✂️ 자동 분할 → 슬롯 배치` 버튼 바로 아래로 이동(기존에는 카드 맨 아래라 ②③ 섹션에 가려 화면 밖에 있었다). `runSplit`/`runImport`/`runGenerate` 는 프리셋이 열려 있지 않으면 "열린 프리셋이 없습니다. 먼저 왼쪽 프리셋 목록에서 정상 프리셋을 열어 주세요."를 상태줄과 상단 배너에 표시. `init` 은 손상 프리셋만 있을 때 "프리셋이 손상되었습니다 — …"를 배너로 알린다.
- 프리셋 카드 썸네일 그림 제거(사용자 요청): `runtime.js` `renderCards` 와 `studio.js` `renderPresetList` 에서 `<img class="rt-thumb">` 및 🎭 플레이스홀더를 삭제(CSS `.rt-thumb`, `.preset-item img/.pi-ph` 제거). API 의 `thumbnail_url`·`thumbnail.png` 파일·생성 함수는 그대로 둔다.
- Studio 설정 패널에 "새 버전이 있으면 자동으로 다운로드·검증·적용·재시작" 체크박스와 '지금 업데이트' 버튼 추가. Runtime 설정 모달에도 `시작 시 업데이트 확인`·자동 적용 체크박스·저장·`지금 업데이트`·상단 `updateBar` 추가.

### 4) 검증
- 기존 73개 단위 테스트 전원 통과(버전 문자열·MISSING_FILE 기대값은 v3.0.1 계약으로 갱신).
- 신규 `tests/test_v301_updater.py` (22): 설정 기본값/마이그레이션, 시작 시 자동 적용, 최신이면 무동작, 오프라인·타임아웃, SHA-256 불일치·손상 ZIP(거부·이전 버전 보존·무한 재시도 금지·수동 재시도), `auto_apply:false` 수동 폴, 잠금(중복 적용 차단·오래된 잠금 회수), frozen `updater.bat`(tasklist 대기·`.backup_prev` 복원·잠금 삭제·시작 명령), 파일 잠김 PermissionError 시 롤백, `Presets`·`agent-presets`·`character-pack`·`logs`·`app_config.json` 보존, Runtime/Studio startup 통합(TestClient lifespan)과 `/api/updater/apply` 계약, `/api/app-config` 토글.
- 신규 `tests/test_v301_presets_ui.py` (15): 읽기 전용 폴백·읽기 전용 스캔, 빠진 파일만 복구·사용자 파일 보존·멱등, 일반 프리셋 기본값 복구, 썸네일 참조 정리, `seed_default_preset` 복구, Studio 세션·열기 자동 복구, 설치 스크립트 보충 항목. quickjs 가 있으면 실제 `runtime.js`/`studio.js` 를 DOM 스텁+실서버(TestClient)로 실행해 카드 렌더 HTML 에 `<img>`·`rt-thumb`·`🎭` 이 없음, 구버전 aki 가 자동 복구되어 정상 목록으로 열림, 손상 상태·단일 전신 이미지에서도 `분할 실패: …` 가 상태줄에 표시됨, 업데이트 바 표시를 검증(quickjs 없는 CI 에서는 정적 계약 검사가 상시 실행).

## 알려진 한계(정직한 보고)
- **Windows 실기 자동 교체 검증은 CI 밖**: `updater.bat` 의 `tasklist` 대기·robocopy·`.backup_prev` 복원은 Linux 에서 배치 실행이 불가해 bat 내용 계약과 `apply_zip_update` 롤백(PermissionError 포함)으로 검증했다. 실제 EXE 잠금·재기동은 Windows 실기에서 한 번 확인이 필요하다.
- **같은 버전 자동 재시도 쿨다운 24시간**: 실패 기록(`failed_version`)이 남으면 24시간 동안 또는 더 새 버전이 나올 때까지 자동 적용을 건너뛴다(수동 '지금 업데이트'는 즉시 가능). 기록 파일을 지우면 다시 자동 시도한다.
- **자동 복구 범위**: `voice/brain/memory/thumbnail` 참조와 aki 의 `brain/character.json` 만 보충한다. 파츠(`appearance/parts`)·사용자 그림·손상 JSON 자체는 자동 복구하지 않는다(손상 JSON 은 계속 "손상됨" 표시).
