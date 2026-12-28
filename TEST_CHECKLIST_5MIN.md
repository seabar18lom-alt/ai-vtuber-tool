# 5분 테스트 체크리스트 (v3.2.0 · 아키 머리카락 붙임 재보정 · 고개 돌리기 yaw · 정상 2 · 예외 3)

- **작성일**: 2026-12-28 (KST)
- **기준 PC**: Windows 11 / RTX 3060 12GB / RAM 32GB / Python 3.11.9

## 0. v3.2.0 자동 검증 완료
- [x] `python -m unittest discover -s tests -v` 151개 전원 통과 (기존 143 + `test_v320_headturn.py` 8)
- [x] 머리카락 재보정: 옆머리 끝 y 505~530(기준 ~516~524), 왼쪽 가장자리 ≈288·오른쪽 ≈734, 옆머리 균일 스케일, 정수리 중심 511.5, 앞머리 끝 378, `origin_rect == rect`
- [x] 기준 일러스트 실루엣 대비(1024 캔버스 실측): 가장자리 평균 오차 14.4px → 8.9px, 행 IoU 0.962 → 0.976
- [x] 고개 돌리기(yaw ±20): 코 28.5px > 눈썹 19.8 > 눈 18.6 > 입 16.5 > 앞머리 9.0 > 옆머리 4.8 > 정수리 1.8 > 뒷머리 0.9, 머리통 0 · 먼 쪽 눈 반쪽 0.78배 · cos20° 가로 축소 · 몸통 회전(rot) = 0
- [x] 예외: yaw 극값(±20·±999) 파츠 캔버스 이탈 없음(999→20 클램프) / layout 없는 구 프리셋은 옛 좌표·기울기(rotate) 유지·headTurn 무시 / 슬라이더 0 에서 rect·단일 draw 기준값 보존
- [x] 자동 승격: 순정 v3.1.0 `layout` → v3.2.0(`layout_version: 2`) + 사용자 설정 보존 + 멱등 / 사용자가 편집한 layout 은 덮지 않음 / Studio 저장 시 `layout_user_edited: true`
- [x] 검증 이미지: `work/ai-vtuber-tool-v3.2.0-verify/` (`before_after_studio_540x720.png`·`before_after_ref_compare.png`·`before_tilt_vs_after_yaw.png`·`yaw_sheet_after.png`)

## 0-1. v3.2.0 Windows 11 실기 체크리스트

| 구분 | 시나리오 | 기대 결과 | 확인 |
|---|---|---|---|
| 정상 1 | 이전 버전 위에 `AI-VTuber-Tool-Setup-v3.2.0.exe` 덮어 설치 → Studio 에서 아키 열기 | 머리카락이 턱선 높이에서 끝나 얼굴에 붙어 보이고, 이전처럼 길게 떠 있지 않다 · 경고 없음 · 레이어를 직접 편집한 적이 있다면 그 배치가 유지된다 | ☐ |
| 정상 2 | 뷰포트 아래 `고개 돌리기 (좌↔우)` 슬라이더를 −20 → +20 으로 움직이기 | 그림 전체가 기울지 않고 얼굴이 좌우로 돌아간다(코·눈·입이 좌우로 이동, 먼 쪽 눈이 작아짐, 몸통·어깨는 수직 유지). `고개 기울기`(오른쪽 인스펙터)는 기존처럼 머리를 갸웃한다 | ☐ |
| 예외 1 | 슬라이더를 ±20 끝까지 밀기 | 어떤 파츠도 캔버스 밖으로 나가거나 어긋나지 않는다 | ☐ |
| 예외 2 | 슬라이더를 0 으로 되돌리기(또는 `자동 애니메이션으로 복귀`) | 정면 기준 배치·크기 그대로 돌아온다 | ☐ |
| 예외 3 | v3.0.3~v3.1.0 순정 아키에서 Studio 첫 열기 / Studio 에서 레이어를 옮겨 저장한 뒤 다시 열기 | 순정은 새 머리카락 배치로 자동 승격 · 편집본은 그대로 보존 | ☐ |
| 회귀 | v3.1.0 레이어 드래그·원래 자리로·원본 복원, v3.0.3 아호게 없음, v3.0.2 파츠 자동 복구 | 이전과 동일 | ☐ |

## (이전) v3.1.0 기록

# 5분 테스트 체크리스트 (v3.1.0 · 원본 좌표 보존 자동 분리 · Studio 레이어 편집 · 정상 2 · 예외 3)

- **작성일**: 2026-12-28 (KST)
- **기준 PC**: Windows 11 / RTX 3060 12GB / RAM 32GB / Python 3.11.9

## 0. v3.1.0 자동 검증 완료
- [x] `python -m unittest discover -s tests -v` 143개 전원 통과 (+ `test_v310_layers.py` 11개)
- [x] 시트 자동 분할: `layout`(canvas=원본 시트, `coordinate_space:"source"`), 각 레이어 rect=원본 좌표·`origin_rect`, 숨겨진 `original_source` 원본 레이어 픽셀 = 원본 시트와 100% 동일, rect 합성 재현율 ≥99.9%
- [x] 캘리브레이션된 canvas layout(아키)은 자동 분할이 덮지 않음 / 분할 실패 시 파일·원본 변화 없음
- [x] 같은 캔버스 레이어 PNG 가져오기 → 여백만 잘라 rect 보존 / 크기 제각각이면 좌표 미생성 안내
- [x] Studio 저장: rect·z·visible·opacity·checklist_key 저장·재열기 유지, 경로 이탈·없는 파일·id 중복은 400 거부
- [x] 렌더러(quickjs 실제 실행): 원본 레이어 복원 상태(원본만 표시)에서 `original_source` 만 캔버스 전체 크기로 그림
- [x] UI 계약: `bindCanvasLayerEditing`·`wireLayerInspector`·`restoreOriginalLayer`·`stepLayerZ`·`collectAppearanceEdit` 의 layout 포함

## 0-1. v3.1.0 Windows 11 실기 체크리스트

| 구분 | 시나리오 | 기대 결과 | 확인 |
|---|---|---|---|
| 정상 1 | 새 프리셋에서 시트 이미지 `자동 분할 → 슬롯 배치` | 캔버스에 분리된 레이어들이 시트 원본과 같은 위치에 격자처럼 놓이고, 상태 로그에 원본 좌표 보존 안내가 뜬다 | ☐ |
| 정상 2 | 캔버스에서 레이어 드래그 이동 · 모서리 드래그 크기 조절 · 인스펙터 X/Y/W/H·표시·▲▼·`외형 설정 저장` → 다시 열기 | 저장한 배치가 그대로 복원되고 실행기 팝업도 같은 배치로 그린다 | ☐ |
| 예외 1 | 자동 분할 후 인스펙터의 `🖼 원본 이미지 레이어 복원/되돌리기` 클릭 | 원본 시트 그림 그대로 표시(분리 레이어 숨김) → 다시 클릭하면 분리 레이어로 복귀 | ☐ |
| 예외 2 | 컷 수가 맞지 않는 시트로 자동 분할 | 오류 메시지만 표시되고 기존 파츠·원본·layout 은 변하지 않는다 | ☐ |
| 예외 3 | 아키 프리셋에서 자동 분할 실행 | 아키의 기준 일러스트 layout 은 유지되고 "캘리브레이션된 layout 이 있어 덮지 않았습니다" 안내 · 아키 레이어 드래그 편집·원래 자리로 되돌리기는 동작 | ☐ |
| 회귀 | v3.0.3 아키 렌더(아호게 없음·기준 일러스트 배치), v3.0.2 파츠 자동 복구 | 이전과 동일 | ☐ |

## (이전) v3.0.3 기록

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
