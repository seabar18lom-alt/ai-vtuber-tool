# CHANGELOG v3.0.2 — 아키 파츠 누락 자동 복구(appearance 41장) · Studio 작업 사본 동기화

- 작성일: 2026-12-28 (KST)
- 기준: v3.0.1 (`5e6ec2e`) → v3.0.2

## 한눈에 보기 (5줄)
1. **원인**: v3.0.1 자동 복구는 `voice`·`brain`·`memory`·`brain/character.json` 만 채웠고, 구버전(v2.x)에서 올라온 `Presets\aki` 에 없는 `appearance/`(파츠 PNG 41장·`rigging.json`·`appearance.json`)는 보충하지 않아 Studio·Runtime 에서 "파츠 PNG 0장" 대체 그림이 떴다.
2. **`repair_preset_folder()` appearance 복구**: 기본 프리셋 `aki` 는 시드(`resolve_seed_pack_dir`)의 `appearance/` 아래 파일 중 대상 프리셋에 **없는 파일만** 복사해 보충하고 `res["repaired"]` 에 `appearance:41` 형식으로 기록한다. 기존 사용자 파츠·`rigging.json`·`appearance.json` 은 절대 덮지 않으며(멱등), `manifest["files"]` 해시 목록을 갱신한다. Runtime 의 읽기 전용 계약(`allow_write=False`)은 아무것도 쓰지 않는다.
3. **Studio 작업 사본 동기화**: Studio 는 세션·열기에서 저장본 `Presets\aki` 를 복구한 뒤, v3.0.1 때 이미 열어 둔 빈 작업 사본(`.studio-work/aki`)이 남아 있으면 복구된 저장본에서 다시 열고, 미저장 변경이 있는 작업 사본은 편집을 보존한 채 빠진 appearance 파일만 보충한다. 세션 카드에도 최신 `parts_status`(경고·PNG 장수·렌더 가능 여부)를 실어 보낸다.
4. **설치 프로그램 2종 보강**: 통합(`setup_suite.iss`)·Runtime 단독(`setup_runtime.iss`) 모두 기존 `Presets\aki` 에도 `seed\aki\appearance\*` 를 `onlyifdoesntexist uninsneveruninstall ignoreversion recursesubdirs createallsubdirs` 로 보충한다(새 파일만 추가, 사용자 파일 덮지 않음, 제거 시 Presets 보존). 또 `settings.json` 의 `presets_dir` 가 기본값이 아닌 커스텀 폴더(예: `%LOCALAPPDATA%\Programs\AI-VTuber-Tool\agent-presets`)면 설치 시 그 폴더의 `aki` 에도 설치된 시드의 빠진 파일만 복사해 보충한다([Code] `BackfillCustomPresetsDir`).
5. **회귀 없음**: 기존 110개 테스트 + v3.0.2 신규 테스트 전원 통과, CI Windows 빌드·자산 4중 검증·Release 발행 흐름은 v3.0.1 과 동일하다.

## 상세 변경

### 1) appearance 자동 복구 (`shared/preset_store.py`)
- 신규 `copy_missing_appearance_files(source_preset_dir, target_preset_dir)`: `source/appearance` 아래 파일 중 대상에 없는 파일만 원자적으로 복사한다.
  - `appearance/parts/**/*.png` 41장 전부, `appearance/rigging.json`, 시드에 있으면 `appearance/appearance.json`, `appearance/README_PARTS.md`, `parts/README_컷팅목록.md` 등 시드에 있는 파일을 모두 대상으로 한다.
  - 숨김 파일(`.gitkeep` 등)·`__pycache__`·`_preview`·프리셋 폴더 밖을 가리키는 심볼릭 링크는 건너뛴다. 이미 있는 파일은 크기·내용과 무관하게 절대 덮어쓰지 않는다.
  - 반환값 `{"pngs": n, "meta": n, "total": n}`.
- `repair_preset_folder()`: `DEFAULT_PRESET_ID == "aki"` 이고 `allow_write=True` 일 때만 시드의 appearance 중 빠진 파일을 보충한다.
  - `res["repaired"]` 에 PNG 복구 수(`"appearance:41"`)와 PNG 외 파일 수(`"appearance-meta:3"` 등)를 추가하고, 생성된 상대경로는 `res["files"]` 에도 들어간다.
  - 기존 `manifest["files"]` 해시 목록 갱신·`.backup/repair-aki/preset.json` 백업은 복구 파일이 생기면 자동으로 함께 처리된다.
  - 시드 없음(`resolve_seed_pack_dir` → None)·쓰기 불가(디렉터리 생성/파일 복사 실패)에도 예외 없이 조용히 건너뛰고 프리셋은 정상 열린다.
  - `allow_write=False`(Runtime 읽기 전용 계약)이면 appearance 복구를 아예 시도하지 않는다(파일·매니페스트·백업 어느 것도 쓰지 않음).
- `build_preset_from_pack()` 기본 `created_by` 를 `AI-Character-Studio 3.0.2` 로 갱신.

### 2) Studio 세션·열기 갱신 (`studio/studio_api.py`)
- `_list_cards()` → `_card_with_state()`: 복구 후 `inspect_preset_parts` 로 다시 확인한 파츠 상태(`parts_status`: `has_cut_pack`, `total_pngs`, `warning`)를 세션 응답 카드에 포함한다.
- `_sync_work_copy_after_repair(pid)`: 저장본(`Presets/<id>`)의 파츠가 작업 사본(`.studio-work/<id>`)보다 많은/렌더 가능한 상태이면
  - 미저장 변경이 없는 작업 사본은 `open_work_copy(pid, reload=True)` 로 복구된 저장본에서 다시 연다.
  - 미저장 변경이 있는 작업 사본은 사용자 편집을 보존한 채 `copy_missing_appearance_files()` 로 빠진 appearance 파일만 보충한다.
- `_bundle()` 이 프리셋을 읽기 전에 위 동기화를 수행하므로 `/api/studio/presets/open` 과 `/api/studio/presets/{id}/bundle` 응답의 `parts_status`·`pack` 이 복구 직후 상태(41장·`has_cut_pack=True`·`warning=""`)로 갱신된다.
- `api_studio_bundle()` GET 에서도 저장본 복구를 조용히 먼저 시도한다(직접 번들 조회 시에도 동일 계약).

### 3) 설치 프로그램 (`installer/setup_suite.iss` · `installer/setup_runtime.iss`)
- 기존 전체 시드 항목(`Source: {#RuntimeStageDir}\seed\aki\*`, `Check: IsAkiPresetMissing`)은 그대로 유지한다.
- 기존 `Presets\aki` 가 있어도 빠진 appearance 자산만 보충하는 항목 추가:
  `Source: "{#RuntimeStageDir}\seed\aki\appearance\*"; DestDir: "{#PresetsRoot}\aki\appearance"; Flags: onlyifdoesntexist uninsneveruninstall ignoreversion recursesubdirs createallsubdirs`
- 커스텀 `presets_dir` 사용자 보강: `%LOCALAPPDATA%\AI-VTuber-Tool\settings.json` 의 `presets_dir` 문자열을 읽어 기본 `Presets` 경로와 다르면, 설치된 `seed\aki` 에서 그 폴더의 `aki` 로 **없는 파일만** 재귀 복사한다(`ReadCustomPresetsDir`·`CopyMissingTree`·`BackfillCustomPresetsDir`, `OnlyIfDoesntExist` 와 동일한 `FileExists` 가드). JSON 이 없거나 경로가 비어 있거나 복사 실패해도 설치·제거는 정상 진행.
- 두 스크립트의 버전을 `3.0.2` 로 갱신.

### 4) 버전·문서
- `runtime/paths.py` `APP_VERSION = "3.0.2"`, `config/default_config.json` version `3.0.2`, installer `AppVersion "3.0.2"`.
- `runtime/frontend/*.html`·`*.js` 표시 버전, `build_studio.spec`·`build_runtime.spec`, `launch_studio.pyw`·`launch_runtime.pyw`, 각 패키지 모듈 머리말, `README.md`·`TEST_CHECKLIST_5MIN.md`·`THIRD_PARTY_NOTICES.md`, `docs/release-notes-v3.0.2.md` 갱신.

### 5) 검증
- 기존 110개 테스트 전원 통과(버전 문자열 단언을 v3.0.2 로 갱신, 동작 변경으로 깨진 기존 단언 없음).
- 신규 `tests/test_v302_appearance_repair.py` (9):
  - (a) appearance 없는 구버전 aki → 41 PNG·`rigging.json` 복구, `inspect_preset_parts` `total_pngs==41`·`has_cut_pack=True`·`warning==""`, `manifest["files"]` 갱신·`verify_files=True` 통과.
  - (b) 사용자 수정 파츠 1장·`rigging.json`·`appearance.json` 보존(나머지 40장만 복구), 2회 실행 시 `repaired==[]`·`changed=False` 멱등.
  - (c) `allow_write=False` 면 파일·매니페스트·백업 아무것도 쓰지 않음, 읽기 전용 폴백 로드·팩은 정상.
  - (d) 시드 없음·쓰기 불가(등록 지점이 일반 파일)에서도 예외 없이 `ok=True`, 프리셋 정상 열림.
  - (e) Studio 세션/열기에서 빈 작업 사본이 복구된 저장본으로 갱신되어 `parts_status` 41장·렌더 가능·경고 없음, dirty 작업 사본은 미저장 편집 보존 + 빠진 파츠만 보충.
  - (f) `settings.json` 의 `presets_dir` 를 커스텀 폴더(예: `Programs\AI-VTuber-Tool\agent-presets`)로 바꾼 사용자: 인자 없는 `repair_preset_folder("aki")` 와 Studio 세션·열기가 기본 경로가 아닌 그 커스텀 폴더의 `aki\appearance` 를 복구하고, 기본 `Presets\aki` 는 새로 만들지 않음.
  - 설치 스크립트 2종의 appearance 보충 Source·Flags·버전·커스텀 `presets_dir` [Code] 보충 검증.
- CI Windows 빌드: unittest discover → smoke → EXE 2종 → 시드(`seed/aki` 41 PNG) → 포터블 ZIP 2종 → 설치 EXE 2종 → 4중 검증 → Release 발행(워크플로 파일은 v3.0.1 그대로, 수정 없음).

## 알려진 한계(정직한 보고)
- **복구 대상**: appearance 자동 복구는 기본 프리셋 `aki` 한정이다. 사용자가 새로 만든 다른 프리셋의 빈 파츠나 손상된 JSON 자체는 자동 복구하지 않는다(손상 JSON 은 계속 "손상됨" 표시).
- **`appearance.json`**: 로컬 소스의 `character-pack/aki` 시드에는 `appearance.json` 이 없어(설치본 `seed/aki` 에는 있음) 소스 실행 환경에서는 `rigging.json` 기준으로 렌더되고, 설치본/포터블에서는 `appearance.json` 도 함께 복구된다.
- **Windows 실기 덮어 설치**: Inno Setup 의 `onlyifdoesntexist` + `recursesubdirs` 보충과 [Code] 커스텀 `presets_dir` 백필은 CI 빌드 성공과 스크립트 계약 테스트로 검증했으며, 실제 기존 폴더 위 덮어 설치는 Windows 11 에서 한 번 확인이 필요하다. 커스텀 `presets_dir` 의 백필은 앱 내 자동 복구(Studio 열기만으로 복구)가 별도로 보장한다.
- **dirty 작업 사본**: 미저장 변경이 있는 작업 사본은 저장본으로 다시 열지 않고 빠진 appearance 파일만 보충한다(편집 보존 우선).
