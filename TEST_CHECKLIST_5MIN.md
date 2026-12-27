# 5분 테스트 체크리스트 (v3.0.0 · 2분리 Studio + Runtime · 정상 2 · 예외 3)

- **작성일**: 2026-12-27 (KST)
- **기준 PC**: Windows 11 / RTX 3060 12GB / RAM 32GB / Python 3.11.9

## 1. 자동 검증 완료 항목 (Linux Python 3.12 · unittest + smoke)
- [x] `python -m unittest discover -s tests -v` 전체 통과 (기존 v2.4.0 49개 + v3.0.0 신규 `test_v300_dual_apps.py`)
- [x] `python tests/test_smoke.py` 통과
- [x] **프리셋 계약**: aki 시드(파츠 41장·has_cut_pack=True) · 원자적 저장(스테이징→교체→.backup) · read-only 스캔 · 손상 JSON/`..`/절대경로/실행 필드/원시 시크릿 차단
- [x] **런타임 워커 매니저**: 다중 워커 독립 포트(18100~)·독립 기억 폴더(`Runtime/workers/<id>` 격리)·호출어 1개 정책 · RAM/VRAM 자원 경고(409 RESOURCE_WARNING → confirm 재요청) · stop/stop-all
- [x] **워커 API**: `/api/preset-pack`·`/api/chat`(오프라인 응답 + 워커 기억에만 기록, 프리셋 폴더 무변경)·`/preset-assets` 허용 확장자만 · 매니저 프록시
- [x] **PSD 감시**: 합성 PSD(RAW/RLE 레이어) 파싱 → 레이어 이름→슬롯 매핑 → parts/psd 원자 저장·rigging 갱신 · mtime/size 안정화 후 1회 반영 · 임시 파일 무시 · 실패 시 마지막 정상본 유지
- [x] **그리기 API**: 문서 로드(기본 파츠 PNG → 레이어) · 레이어 PNG 저장 · apply=true 시 painted/<slot>.png 매핑 갱신 + WS pack_updated 브로드캐스트
- [x] **무콘솔 로그 안전성**: `launch_runtime.pyw`·`launch_studio.pyw` 모두 `_ensure_std_streams()` 첫 문장 + `uvicorn.Config(log_config=None, access_log=False)`
- [x] **Runtime 번들 제외 계약**: `build_runtime.spec` 에 pipeline/studio/paint/studio_editor 등 없음 · `runtime.runtime_server` import 그래프에 pipeline/studio 없음
- [x] **설치 스크립트**: `setup_suite.iss`(두 프로그램·바로가기 2개·Presets 보존) · `setup_runtime.iss`(실행기 단독) · UTF-8 BOM
- [x] GitHub Actions Windows CI 실로그: 두 EXE 빌드(Runtime < Studio 크기) · 포터블 ZIP 2종(금지 파일·시드 41장 검사) · 설치 파일 2종 · 자산 3중 검증(크기·해시·파일명) · Release 자산 크기/SHA-256 확인 (아래 릴리스 보고 참고)

## 2. Windows 11 실기기에서 사용자가 확인할 5분 체크리스트

| 구분 | 시나리오 | 기대 결과 | 확인 |
|---|---|---|---|
| 정상 1 | `AI-VTuber-Tool-Setup-v3.0.0.exe` 설치 → 시작 메뉴에 **AI-Character-Studio** / **AI-Agent-Runtime** 두 바로가기 → `AI-Agent-Runtime` 실행 | 첫 실행 시 `Presets\aki` 자동 시드(이미 있으면 유지) → 카드에 **아키 (Aki)** 썸네일·태그·엔진 · 자원 바(RAM/VRAM/공유 서버/호출어/여유 충분) 표시 → 카드 `▶ 실행` → 상태가 `● 실행 중 :18100` 으로 바뀌고 `OBS 주소 복사`·`👁 OBS`·`🎤 대화` 가 나타남. `🎤 대화`에 "안녕 아키" 입력 → 감정 태그·오프라인/Ollama 응답·(연결 시 Edge-TTS 음성) | ☐ |
| 정상 2 | `AI-Character-Studio` 실행 → 아키 프리셋에서 파츠 선택 → **🎨 그리기 창 열기** → 별도 최상위 **그리기 워크벤치** 창이 뜸 → 브러시로 몇 획 긋고 레이어 추가(α잠금/클리핑 토글)·대칭자 켜기·Undo/Redo → `Studio로 반영 ▶` → Studio 뷰포트에 즉시 반영 → `💾 프리셋 저장(Ctrl+S)` → 실행기 `🔄 새로고침` | 그리기 창이 메인과 독립된 최상위 창으로 열리고 컬러 휠·팔레트·브러시 옵션(크기·불투명·경도·간격·스무딩·필압)·레이어 패널(가시성/α/클리핑/블렌드/불투명/순서)·대칭자·Undo/Redo 가 모두 동작. 반영 직후 Studio 캔버스가 바뀌고, 저장 후 상태바가 "저장됨" — 실행기 카드는 이미 있으므로 재시작/다음 실행부터 새 파츠 로드 | ☐ |
| 예외 1 | 실행기에서 서로 다른 프리셋 2개를 체크 → `▶ 선택 프리셋 동시 실행` (RAM 여유가 빠듯하거나 VRAM 부족한 상태) | **동시 실행 자원 확인 모달**이 뜨고 신호등(위험/주의)·가용/추가/남는 RAM·VRAM·경고 목록이 보임 → `취소` 시 아무것도 실행 안 됨 · `그래도 실행` 시에만 두 번째 워커가 다음 포트(18101)로 뜨고 호출어는 첫 워커 1개만 활성(나머지 자동 해제 안내) | ☐ |
| 예외 2 | 프리셋 폴더의 어떤 `preset.json` 을 메모장으로 반쯤 지워 손상시키거나, `engine.params` 를 `../secret.json` 으로 바꾼 뒤 실행기 `🔄 새로고침` | 해당 카드가 **손상됨** 배지 + 오류 코드(`CORRUPT_JSON`/`INVALID_PATH`)와 함께 빨간 테두리로 표시되고 실행 버튼이 사라짐(다른 정상 프리셋은 그대로 실행 가능) | ☐ |
| 예외 3 | Studio 그리기 창에서 `Studio로 반영`을 누르지 않고 창을 닫거나, 외부 PSD 감시 중 저장 중간(반쯤 쓰인 PSD)을 읽게 한 경우 / Krita 미설치 상태에서 `🖌 Krita로 열기` | 편집은 저장 전까지 반영·저장되지 않음(닫을 때 미저장 경고). PSD 가 불완전하면 **마지막 정상본을 유지**하고 PSD 상태 상자에 오류만 표시. Krita 미설치 시 "설치 경로를 감지하지 못했습니다 + 직접 PSD를 열어 저장하면 자동 감시가 반영" 안내만 표시(가짜 실행 없음) | ☐ |
| 회귀 | Studio 하단 도크 **자동 파츠·PSD** 에서 아키 시트(예: 눈 10컷) 분할 → 컷 수 안 맞는 이미지 강제 분할 → AI 시트(키 없음) → **리깅 파이프라인** 도구 상태·**지능** 저장·**설치 마법사** 사양 진단 | v2.4.0 동작 그대로: 분할 성공 시 뷰포트 즉시 반영 / 컷 수 불일치 `CELL_COUNT_MISMATCH`·아무것도 저장 안 함 / 키 없음 `NO_API_KEY` 가짜 파츠 없음 / 지능 폼 저장 후 "저장됨" / 사양 진단 카드 표시 | ☐ |

## 3. 5줄 요약
1. 한 설치 파일로 **AI-Character-Studio(제작툴)** 와 **AI-Agent-Runtime(실행기)** 두 프로그램이 각각 설치되고, 기본 프리셋 `아키` 가 자동 시드된다.
2. 제작툴은 도킹형 셸(메뉴 바·워크스페이스·도크·상태바)로 새로 세우고, 그리기는 **별도 최상위 그리기 워크벤치 창**(브러시·팔레트·레이어·대칭자·필압·Undo)으로 분리해 Studio 뷰포트에 즉시 반영한다.
3. 저장은 `Presets\<id>\preset.json` 계약으로 스테이징→원자적 교체, 실행기는 그 폴더를 읽기 전용으로만 스캔·검증한다.
4. 실행기는 카드로 프리셋을 전환·동시 실행하고, 워커별 독립 포트·OBS 주소·기억 폴더, 공유 Ollama/SoVITS 1개, RAM/VRAM 경고 모달, 호출어 1개 정책을 지킨다.
5. Krita/CSP PSD 자동 감시(순수 Python 파서)로 외부에서 그린 PSD 레이어를 슬롯 이름대로 즉시 반영해 준다.
