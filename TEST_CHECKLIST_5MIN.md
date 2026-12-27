# 5분 테스트 체크리스트 (v3.0.2 · 아키 파츠 누락 자동 복구 · Studio 작업 사본 동기화 · 정상 2 · 예외 3)

- **작성일**: 2026-12-28 (KST)
- **기준 PC**: Windows 11 / RTX 3060 12GB / RAM 32GB / Python 3.11.9

## 1. 자동 검증 완료 항목 (Linux Python 3.12 · unittest + smoke)
- [x] `python -m unittest discover -s tests -v` 전체 통과 (기존 110개 + v3.0.2 신규 `test_v302_appearance_repair.py` 9개 = 119개)
- [x] `python tests/test_smoke.py` 통과
- [x] **appearance 자동 복구**: appearance 없는 구버전 `aki`(voice/brain/memory 만 있음) → 파츠 PNG 41장·`rigging.json` 복구 · `inspect_preset_parts` `total_pngs==41`·`has_cut_pack=True`·`warning==""` · `manifest["files"]` 해시 갱신 · `verify_files=True` 통과
- [x] **사용자 파일 보존·멱등**: 수정한 파츠 1장·`rigging.json`·`appearance.json` 은 덮지 않고 빠진 40장만 복구 · 2회 실행 시 `repaired==[]`·`changed=False`
- [x] **Runtime 읽기 전용**: `allow_write=False` 면 파일·매니페스트·백업 아무것도 쓰지 않고 읽기 전용 폴백으로 정상 열림 · 시드 없음·쓰기 불가(등록 지점이 일반 파일)에서도 예외 없이 `ok=True`
- [x] **Studio 세션/열기 갱신**: 세션에서 저장본 복구 후 빈 작업 사본(`.studio-work/aki`)이 복구된 저장본으로 다시 열려 `parts_status` 41장·`has_cut_pack=True`·`warning==""` · 미저장 변경이 있는 작업 사본은 편집 보존 + 빠진 파츠만 보충
- [x] **설치 스크립트**: 통합·Runtime 단독 모두 `seed\aki\appearance\*` → `Presets\aki\appearance` 보충 항목(`onlyifdoesntexist uninsneveruninstall ignoreversion recursesubdirs createallsubdirs`), 기존 전체 시드의 `Check: IsAkiPresetMissing` 유지 · `settings.json` 커스텀 `presets_dir` [Code] `BackfillCustomPresetsDir`(빠진 파일만 `FileCopy`) 포함
- [x] **커스텀 presets_dir**: `settings.json` 의 `presets_dir` 가 `Programs\AI-VTuber-Tool\agent-presets` 같은 사용자 지정 폴더여도 `repair_preset_folder("aki")`·Studio 세션·열기가 그 폴더의 `aki\appearance` 를 복구하며 기본 `Presets\aki` 는 건드리지 않음
- [x] **회귀**: v3.0.1 자동 업데이트·설정 마이그레이션·구버전 voice/brain/memory 복구·썸네일 제거·자동 파츠 상태줄·UI 계약 전원 유지
- [x] GitHub Actions Windows CI: 두 EXE 빌드 → 포터블 ZIP 2종(ZIP 내부 `seed/aki/appearance/parts` 41 PNG 확인) → 설치 파일 2종 → 자산 4중 검증(Release API digest = CI 해시 = `.sha256` = 로컬 다운로드 해시) → Release 자산 업로드

## 2. Windows 11 실기기에서 사용자가 확인할 5분 체크리스트

| 구분 | 시나리오 | 기대 결과 | 확인 |
|---|---|---|---|
| 정상 1 | v3.0.1 설치(구버전에서 올라온 `Presets\aki` 에 appearance 가 없는 상태) 위에 `AI-VTuber-Tool-Setup-v3.0.2.exe` 덮어 설치 → `AI-Character-Studio` 실행 | 별도 조치 없이 `Presets\aki\appearance\parts` 에 파츠 PNG 41장·`rigging.json` 이 보충되고 **정상 파츠 아키가 렌더** · 상단의 `프리셋 'aki'에 파츠 PNG가 없습니다 (appearance/parts/). (PNG 0장)` 경고가 사라짐 · 파츠 상태 상자에 `✓ 실제 2D 컷팅 파츠 연결됨 — PNG 41장 · 필수 슬롯 모두 매핑됨 (렌더 가능)` 표시 | ☐ |
| 정상 2 | 같은 PC 에서 `AI-Agent-Runtime` 실행 → 아키 카드 `▶ 실행` | 아키 워커·OBS 미리보기에 파츠 아키가 정상 표시(대체 그림 아님) · Runtime 은 `Presets` 에 추가로 쓰지 않음(읽기 전용) | ☐ |
| 예외 1 | Studio 를 닫고 `Presets\aki\appearance\parts` 의 PNG 1장을 지우거나 `Presets\aki\appearance` 폴더를 통째로 지운 뒤 Studio 실행 → 세션/열기 | 지운 파일만 시드에서 복구되고 사용자가 수정해 둔 파츠·`rigging.json`·`appearance.json` 은 바이트 그대로 보존 · 경고 없음 · 저장될 때 `.backup\repair-aki\preset.json` 백업 생성 | ☐ |
| 예외 2 | Studio 에서 열어 `.studio-work\aki` 에 저장하지 않은 편집(이름 변경 등)이 있는 상태로 창을 닫고, 저장본 `Presets\aki` 의 appearance 가 비어 있는 상황에서 다시 Studio 실행 | 작업 사본의 미저장 편집은 유지되고 빠진 appearance 파일만 보충되어 파츠 41장이 정상 렌더 · 상태바에 `미저장 변경` 표시 유지 | ☐ |
| 예외 3 | `Presets\aki\preset.json` 을 손상시키거나 `engine.params` 를 `../secret.json` 으로 바꾼 뒤 Studio/Runtime 실행 | 해당 카드가 `손상됨(CORRUPT_JSON/INVALID_PATH)` 로 표시되고 자동 복구하지 않음 · Runtime 은 어떤 파일도 쓰지 않음 | ☐ |
| 회귀 | v3.0.1 기능 회귀: 실행 시 자동 업데이트 배너·설정 토글, 프리셋 카드/목록 썸네일 없음, 자동 파츠 `분할 실패: …` 상태줄·배너, 그리기 창 반영·저장 | v3.0.1 동작 그대로 | ☐ |

## 3. 5줄 요약
1. 구버전 `Presets\aki` 에서 빠져 있던 `appearance/`(파츠 PNG 41장·`rigging.json`·`appearance.json`·README)를 시드에서 **없는 파일만** 자동 보충한다.
2. 기존 사용자 파츠·리깅·appearance 설정은 절대 덮지 않고, 2회 실행해도 결과가 같으며(멱등), Runtime 은 읽기 전용으로 아무것도 쓰지 않는다.
3. Studio 는 세션·열기에서 저장본을 복구한 뒤, 이전 버전에서 남은 빈 작업 사본(`.studio-work/aki`)도 복구된 저장본으로 다시 열어 파츠 41장·정상 렌더 상태로 갱신한다(미저장 편집이 있으면 편집 보존 + 빠진 파일만 보충).
4. 설치 프로그램 2종도 기존 `Presets\aki` 에 `seed\aki\appearance\*` 중 빠진 파일만 `onlyifdoesntexist` 로 추가한다.
5. v3.0.1 의 자동 업데이트·참조 파일 복구·UI 정리 기능은 그대로이며, 기존 110개 + 신규 9개 테스트와 CI 4중 검증을 모두 통과했다. `settings.json` 의 `presets_dir` 를 커스텀 폴더(`Programs\AI-VTuber-Tool\agent-presets` 등)로 바꿔 둔 사용자도 v3.0.2 설치 후 Studio 를 열기만 하면 그 폴더의 `aki\appearance` 가 자동 복구된다.
