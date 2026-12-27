# 5분 테스트 체크리스트 (v3.0.3 · 아키 파츠 배치 정상화(layout) · 아호게 제거 · 정상 2 · 예외 3)

- **작성일**: 2026-12-28 (KST)
- **기준 PC**: Windows 11 / RTX 3060 12GB / RAM 32GB / Python 3.11.9

## 1. 자동 검증 완료 항목 (Linux Python 3.12 · unittest + smoke)
- [x] `python -m unittest discover -s tests -v` 전체 통과 (기존 119개 + v3.0.3 신규 `test_v303_layout.py` 13개 = 132개)
- [x] `python tests/test_smoke.py` 통과
- [x] **layout 스키마**: 아키 `rigging.json` `layout.version=1`·`canvas 1024×1024`·layers 33개·rect 수치·z 정렬·파일 존재·핵심 슬롯 전부, `hair_top` → `common-hair/01_04_noahoge.png`
- [x] **아호게 제거**: `01_04_noahoge.png` 알파 최상단 y≥95(아호게 영역 제거), 원본 `01_04.png` 는 그대로 보존
- [x] **정렬 불변식**: eyes_open/half/closed/wide/smile·iris 중심 x≈511.5, iris 중심 y≈376.3, mouth_X 중심 (511, 458), 입 variant 모두 같은 윗선(451), hair_ornament 오른쪽·hair_top 중앙
- [x] **avatar.js 실제 실행 교차검증(quickjs)**: neutral draw 13개 순서·좌표가 `fit` 공식과 0.05px 이내 일치, happy→mouth_happy+sparkle, closed→eyes_closed(iris 없음), shy→blush_shy+brow_calm, surprised/open A→eyes_wide+mouth_A, visible=false 미표시
- [x] **폴백 호환**: layout 없는 옛 팩은 하드코딩 좌표( hair_top 폭 235·head_base 폭 365)로 그대로 렌더
- [x] **layout 자동 병합**: 구버전 aki rigging(layout 없음·hair_top 01_04.png·사용자 eyeSize 1.21·커스텀 키) → repair 가 `appearance:1`(noahoge) + `appearance-layout` 복구, 사용자 값 보존, 매니페스트 해시 갱신, 2회차 멱등 · 사용자가 옮긴 layout rect 는 덮지 않음 · Runtime allow_write=False 는 아무것도 쓰지 않음 · Studio 번들이 작업 사본 rigging 에도 layout 병합
- [x] **참고 체크리스트**: `advisory=True`·`blocking=False`, 부족 슬롯이 있어도 `export_rig_pack(allow_incomplete=False)` 성공, UI 문구 “참고 체크리스트(작업을 막지 않음)”
- [x] **시드 빌드**: `build_preset_from_pack` 결과에 layout·42 PNG(41+noahoge) 포함
- [x] GitHub Actions Windows CI: 두 EXE 빌드 → 시드(파츠 42 PNG) → 포터블 ZIP 2종 → 설치 파일 2종 → 자산 4중 검증 → Release 자산 업로드

## 2. Windows 11 실기기에서 사용자가 확인할 5분 체크리스트

| 구분 | 시나리오 | 기대 결과 | 확인 |
|---|---|---|---|
| 정상 1 | v3.0.2 설치 위에 `AI-VTuber-Tool-Setup-v3.0.3.exe` 덮어 설치 → `AI-Character-Studio` 실행 → 아키 프리셋 열기 | 아키 얼굴·눈·홍채·눈썹·입·머리·장식이 기준 일러스트처럼 조립되고 머리 위 **아호게(골뱅이)가 없다**. 상태바 파츠 42장 · 경고 없음 | ☐ |
| 정상 2 | 같은 PC 에서 `AI-Agent-Runtime` 실행 → 아키 `▶ 실행` → OBS 팝업 확인 | Studio 미리보기와 **같은 layout** 으로 아키가 표시(어긋난 파츠 없음) · Runtime 은 Presets 에 쓰지 않음 | ☐ |
| 예외 1 | `Presets\\aki\\appearance\\rigging.json` 에서 `layout` 키를 지우고(또는 v3.0.2 상태로 되돌리고) Studio 실행 | 열 때 시드 layout 이 자동 병합되고 `eyeSize` 등 사용자 값은 그대로 · `.backup\\repair-aki\\preset.json` 백업 갱신 · 두 번째 열기부터는 `repaired` 없음 | ☐ |
| 예외 2 | Studio 에서 표정 버튼 1~6(기본·기쁨·부끄·놀람·슬픔·화남)과 입 모양을 바꿔 보기 | eyes_closed/smile/wide·brow_angry/sad/calm·blush_shy·mouth_happy/surprised/sad/angry·sparkle/tear/anger_mark 가 모두 얼굴 위 정위치에 뜬다 | ☐ |
| 예외 3 | `layout` 이 없는 커스텀 프리셋(또는 layout 을 지운 채 repair 없이 옛 렌더 경로)으로 열기 | 예전 하드코딩 좌표 폴백으로 렌더되어 앱이 깨지지 않는다(옛 모습 그대로) | ☐ |
| 회귀 | v3.0.2 파츠 누락 자동 복구·커스텀 presets_dir·자동 업데이트·썸네일 미표시 | 이전 동작 그대로 | ☐ |

## 3. 5줄 요약
1. 아키 파츠 조립 좌표를 렌더러 하드코딩에서 `appearance/rigging.json` 의 `layout`(원본 1024 캔버스 좌표 `rect`)으로 옮겼다.
2. `avatar.js` 가 layout 을 그대로 그리고(표정·눈·입·시선·흔들림 유지), layout 이 없는 팩은 옛 폴백을 쓴다.
3. 아키 33개 레이어를 기준 일러스트(`work/aki-profile-outfitB-final.png`)에 맞춰 캘리브레이션하고, 아호게를 잘라 낸 `01_04_noahoge.png` 를 새로 쓴다(원본 보존).
4. 기존 `Presets\\aki` 에도 Studio 열기 시 layout 이 자동 병합되고(사용자 설정 보존·멱등), 체크리스트는 참고용으로만 표시된다.
5. 검증 이미지는 `work/aki-v303-verify/` (전/후·기준 일러스트 비교·540×720 뷰포트), 기존 119개 + 신규 13개 = 132개 테스트 통과.
