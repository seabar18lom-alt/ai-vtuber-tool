# 5분 테스트 체크리스트 (v3.0.1 · 실행 시 자동 업데이트 + 구버전 프리셋 복구 + UI 정리 · 정상 2 · 예외 3)

- **작성일**: 2026-12-28 (KST)
- **기준 PC**: Windows 11 / RTX 3060 12GB / RAM 32GB / Python 3.11.9

## 1. 자동 검증 완료 항목 (Linux Python 3.12 · unittest + smoke)
- [x] `python -m unittest discover -s tests -v` 전체 통과 (기존 73개 + v3.0.1 신규 `test_v301_updater.py` 22개 · `test_v301_presets_ui.py` 15개)
- [x] `python tests/test_smoke.py` 통과
- [x] **자동 업데이트**: 시작 시 새 버전 자동 적용(요청 종료 예약) · 최신이면 무동작 · 오프라인/타임아웃 상태만 남김 · SHA-256 불일치/손상 ZIP 거부·이전 버전 보존 · 같은 버전 자동 재시도 안 함(수동 재시도 가능) · `auto_apply:false` 배너+수동 버튼만
- [x] **설정 마이그레이션**: 구버전 `app_config.json` 의 `auto_apply:false` 1회 승계(`defaults_rev:2`) · 이후 명시적 끄기 유지 · 파생 키(`asset_prefix`/`exe_name`) 미저장 · 제품별 자산 접두(studio/runtime) 분리
- [x] **안전장치**: `.update_lock` 중복 적용 차단·오래된 잠금 회수 · `updater.bat` tasklist 대기·`.backup_prev` 복원·잠금 삭제 · 파일 잠김(PermissionError) 시 롤백 · `Presets`·`agent-presets`·`character-pack`·`logs`·`config/app_config.json` 보존
- [x] **프리셋 자동 복구**: `voice/voice.json` 없는 구버전 aki 가 손상이 아닌 정상 카드 · 실행기 읽기 전용 폴백(파일 쓰지 않음) · Studio 세션/열기/시드가 빠진 파일만 보충 · 사용자 파일·파츠·설정 보존·멱등 · 썸네일 참조만 정리 · 설치 스크립트 `onlyifdoesntexist` 보충 항목
- [x] **UI**: Runtime 카드·Studio 프리셋 목록 렌더 HTML 에 `<img>`·`rt-thumb`·`🎭` 없음(quickjs 렌더 검사) · 상태줄을 자동 분할 버튼 아래 배치 · 손상 상태/단일 이미지에서 `분할 실패: …` 상태줄·배너 표시 · 업데이트 바/설정 토글
- [x] GitHub Actions Windows CI: 두 EXE 빌드 → 포터블 ZIP 2종 → 설치 파일 2종 → 자산 4중 검증(Release API digest = CI 해시 = `.sha256` = 로컬 다운로드 해시, 크기·파일 내용) → Release 자산 업로드

## 2. Windows 11 실기기에서 사용자가 확인할 5분 체크리스트

| 구분 | 시나리오 | 기대 결과 | 확인 |
|---|---|---|---|
| 정상 1 | v3.0.0 설치 위에 `AI-VTuber-Tool-Setup-v3.0.1.exe` 덮어 설치 → `AI-Agent-Runtime` 실행 (인터넷 연결) | 카드에 **아키 (Aki)** 가 **썸네일 그림 없이** 이름·태그·엔진만 깔끔하게 표시 · 상단에 새 버전 알림 바(또는 최신이면 조용히 사라짐) · 다음 버전이 나오면 시작만으로 다운로드·SHA-256 검증·재기동 | ☐ |
| 정상 2 | `AI-Character-Studio` 실행 → 구버전 `Presets\aki` 가 있던 PC → 상단 배너 오류 없이 아키가 열림 → 하단 자동 파츠에서 단일 전신 이미지 선택 → `✂️ 자동 분할 → 슬롯 배치` | Studio 세션 조회 시 빠진 `voice/voice.json`·`brain/character.json` 이 자동 보충되어 "손상됨"이 사라지고 아키 뷰포트가 정상 표시 · 버튼 **바로 아래 상태줄**에 "업로드 중..." → "분할 실패: …(시트 레이아웃 미인식 안내)" 가 보이고 상단 배너에도 표시 · 프리셋 목록에 썸네일 그림 없음 | ☐ |
| 예외 1 | 인터넷을 끊고 Studio/Runtime 실행 | 앱은 현재 버전으로 정상 실행 · 상단 바에 "업데이트 확인 실패: … — 현재 버전으로 계속 실행합니다." 만 표시 · 자동 재시도 폭주 없음 | ☐ |
| 예외 2 | Studio 설정 → 업데이트 → `새 버전이 있으면 자동으로…` 체크 해제 후 저장 → 재실행 | `app_config.json` 에 `auto_apply:false`, `defaults_rev:2` 저장 · 시작 시 새 버전이 있어도 자동 적용하지 않고 상단 바 + '지금 업데이트' 버튼만 표시 · 다시 켜면 자동 적용 | ☐ |
| 예외 3 | `Presets\aki\preset.json` 을 메모장으로 반쯤 지워 손상시키거나 `engine.params` 를 `../secret.json` 으로 바꾼 뒤 실행기 새로고침 / Studio 실행 | 해당 카드가 **손상됨** 배지 + `CORRUPT_JSON`/`INVALID_PATH` 로 표시되고 실행 차단(자동 복구 대상 아님) · Studio 는 "프리셋이 손상되었습니다 — …" 배너를 띄우고, 그 상태에서 자동 분할을 눌러도 "분할 실패: 열린 프리셋이 없습니다…" 가 반드시 표시 | ☐ |
| 회귀 | v3.0.0 기능 회귀: 그리기 창 반영·저장, 워커 전환/동시 실행·자원 경고 모달, PSD 감시, 지능·설치 마법사 | v3.0.0 동작 그대로 | ☐ |

## 3. 5줄 요약
1. 두 프로그램 모두 켜면 새 버전을 조용히 확인하고, 있으면 다운로드·SHA-256 검증·적용·재시작까지 자동으로 한다(설정에서 끄고 켤 수 있음).
2. 예전에 저장된 `auto_apply:false` 는 한 번만 새 기본값(true)으로 옮기고, 이후 사용자가 끈 선택은 유지한다.
3. 구버전 프리셋의 `voice/voice.json` 누락은 더 이상 "손상됨"이 아니다 — 실행기는 읽기 전용 폴백, Studio·설치 프로그램은 빠진 파일만 시드 템플릿으로 보충한다.
4. Studio 자동 분할 버튼의 상태줄을 버튼 바로 아래로 옮겨 실패 이유(열린 프리셋 없음·시트 미인식 등)가 항상 보이게 고쳤다.
5. 프리셋 카드 썸네일 그림(🎭 포함)은 사용자 요청으로 UI에서 제거했다(파일·API 필드는 보존).
