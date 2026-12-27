# CHANGELOG v3.1.0 — 원본 좌표 보존 비파괴 자동 파츠 분리 + Studio 레이어 수동 편집(드래그·크기·숨김·순서·원본 복원)

- 작성일: 2026-12-28 (KST)
- 기준: v3.0.3 (`6e18f1d`) → v3.1.0

## 한눈에 보기 (5줄)
1. **자동 파츠 분리는 이제 "원본 위치 보존 레이어"를 만든다**: 시트 이미지 한 장을 자동 분할하면 각 파츠를 **원본 캔버스 좌표 그대로**(`rect {x,y,w,h}` = 잘라 낸 원본 위치·크기) 레이어로 저장하고 `rigging.json` 의 `layout`(canvas=원본 시트 크기, `coordinate_space:"source"`)에 기록한다. 그 rect 대로 겹쳐 그리면 원본 그림과 픽셀 단위로 같게 재조립된다(검증 테스트 99.9% 이상 일치).
2. **비파괴(보수적 분리)**: 원본 시트 픽셀을 하나도 잃지 않도록 **숨겨진 원본 레이어**(`original_source`, `appearance/parts/auto/<종류>/_original/source.png`, z=0, `locked`)를 항상 함께 저장한다. 자동 분리가 머리카락·어깨·입 등을 잘못 잘라도 Studio 에서 **원본 레이어를 원클릭으로 되살리기**(분리 레이어 숨김)가 가능하다. 셀 경계는 자르지 않고 감지된 연결요소 + 패딩(16px)을 통째로 떼어 내며, 컷 수가 맞지 않으면 아무 파일도 쓰지 않고 실패한다.
3. **미리 나눈 레이어 PNG 가져오기**: ZIP/폴더 안 PNG 들이 **모두 같은 캔버스 크기**면 원본 캔버스 레이어로 인식해 투명 여백만 잘라내고 `rect`(원본 좌표)를 보존해 layout 을 만든다. 크기가 제각각인 낱개 컷 파츠는 원본 위치 정보가 없으므로 **좌표를 지어내지 않는다**(매핑만 갱신 + 안내 메시지).
4. **Studio 레이어 수동 편집 UI**: 외형 스튜디오 캔버스에서 레이어를 **드래그해 이동**, 선택 레이어의 오른쪽 아래 모서리를 끌어 **크기 조절**, 인스펙터에서 X/Y/W/H·Z(순서)·투명도·표시(숨김) 편집, ▲/▼ 순서 이동, ↺ 원래 자리로(`origin_rect`), 🖼 원본 이미지 레이어 복원/되돌리기, "이 레이어를 필수 슬롯으로 지정"(참고 체크리스트). 편집은 `layout` 으로 저장되어 Studio 미리보기와 실행기 팝업이 같은 결과를 그린다.
5. **안전한 저장**: 저장 API 가 layout 을 서버에서 검증한다(캔버스 16~8192, rect 유한값·클램프, 레이어 200개 이하, id 중복 금지, 파일은 `appearance/parts/` 안의 실제 PNG 만 허용 — 경로 이탈·없는 파일·비수치는 400 거부). 아키처럼 캘리브레이션된 `coordinate_space:"canvas"` layout 은 자동 분할이 덮지 않는다.

## 상세 변경

### 1) 자동 분할 (`pipeline/auto_parts.py`)
- 신규 `slot_group(slot)`·`write_layout(appearance_dir, canvas=..., layers=..., coordinate_space="source", source=..., force=False)`.
  - 기존 `rigging.json` 의 다른 키(cut_parts_mapping·eyeSize·사용자 키)를 보존하며 `layout`·`layout_version` 만 원자적으로 기록.
  - 이미 `coordinate_space:"canvas"` layout(아키 1024 캘리브레이션)이 있으면 덮지 않고 `{"written": false, "reason": "calibrated_layout_present"}` 반환.
- `split_sheet_to_pack()`:
  - 분할 결과 각 슬롯: `rect = {x0, y0, w, h}`(패딩 포함 crop 상자 = 저장 PNG 크기), `origin_rect` 동일, `z = 10+순번`, `visible: true`, `group` = slot_group.
  - **원본 레이어**: `parts/auto/<시트종류>/_original/source.png` 에 원본 픽셀 그대로 저장(투명 PNG 는 RGBA 그대로, 흰 배경은 RGB 그대로 흰 배경 포함), `id:"original_source"`, `group:"original"`, `visible:false`, `locked:true`, `z:0`, `rect = 전체 캔버스`. 결과 dict 에 `layout`, `layout_written`, `original_layer`, `layout_note` 추가.
  - 각 assigned 에 `x`,`y`,`origin_rect` 추가.
- `import_parts_source()`: 모든 배치 PNG 가 같은 (w,h)(32~4096) 이면 알파 bbox 로만 여백을 잘라 `origin_rect`·`rect`(원본 좌표) 로 layout 기록. 크기가 다르면 layout 미작성 + "원본 위치를 알 수 없어 좌표를 만들지 않았습니다" 안내.

### 2) Studio 저장 검증 (`studio/studio_api.py`)
- `_sanitize_layout(lay_in, work)` 추가 → `_apply_edits_to_work()` 의 appearance 저장에서 `layout` 검증·클램프 후 `rigging.json` 에 기록.
- `checklist_key` 필드는 `REQUIRED_LAYER_SPECS` 키만 의미 있게 사용(문자열 32자 제한).

### 3) 참고 체크리스트 직접 지정 (`pipeline/psd_prep.py`)
- `get_layer_checklist()` 가 layout 레이어의 `checklist_key` 를 읽어 해당 필수 슬롯의 `sources` 맨 앞에 `layout:<id> (지정)` 을 추가한다(사용자가 원본 이미지 레이어·분리 조각 중 무엇이 눈/입/얼굴인지 직접 지정). 체크리스트는 계속 참고용(`advisory: true`, `blocking: false`).

### 4) Studio 레이어 편집 UI (`runtime/frontend/studio.js`)
- 캔버스(`studioAvatarCanvas`, 540×720) 포인터 이벤트: `layoutTransform()`·`screenToCanvas()` 로 화면→원본 캔버스 좌표 변환, `layerHitTest()` 로 최상위 표시 레이어 선택 후 드래그 이동. 선택 레이어 오른쪽 아래 모서리(±12px) 드래그로 크기 조절. 드래그 중 `renderer.rigging.layout` 을 바로 갱신해 실시간 미리보기.
- 인스펙터(`renderInspector` → `wireLayerInspector`): X/Y/W/H·Z·투명도·표시 체크·▲ 위로/▼ 아래로(`stepLayerZ`)·↺ 원래 자리로(`origin_rect`)·필수 슬롯 지정 select·🖼 원본 이미지 레이어 복원/되돌리기(`restoreOriginalLayer`).
- `collectAppearanceEdit()` 가 `layout` 도 함께 전송 → `외형 설정 저장`(또는 프리셋 저장)으로 저장.
- 아키 layout 에 `origin_rect`(초기 캘리브레이션 값) 추가 → "원래 자리로" 가 기준 일러스트 캘리브레이션으로 되돌린다.

### 5) 버전·문서
- `APP_VERSION = "3.1.0"`, config·installer·html/js 머리말·README·TEST_CHECKLIST_5MIN·THIRD_PARTY_NOTICES, `docs/release-notes-v3.1.0.md`.
- 워크플로 파일은 수정하지 않음.

### 6) 검증
- 기존 132개 + 신규 `tests/test_v310_layers.py` 11개 = 143개 전원 통과.
  - 정상: 시트 자동 분할 → original 레이어 픽셀 원본과 동일·rect 대로 합성 시 원본 재현(≥99.9%)·원본만 켜면 100% 동일 / 같은 캔버스 레이어 가져오기 좌표 보존·bbox 정확 / Studio 저장으로 rect·z·visible·opacity·checklist_key 반영·다시 열어도 유지·체크리스트 지정 반영 / quickjs 실제 렌더러가 원본 레이어 복원 상태를 따름 / UI 계약 토큰.
  - 예외: 캘리브레이션된 아키 layout 은 자동 분할이 덮지 않음 / 경로 이탈·없는 파일·id 중복 편집은 400 거부 / 분할 실패(컷 수 불일치) 시 파일·원본·layout 변경 없음 / 크기가 제각각인 PNG 는 좌표 미생성.
- CI: 태그 `v3.1.0` → unittest(143) → smoke → EXE 2종 → 시드 → 포터블 ZIP 2종 → 설치 EXE 2종 → 4중 검증 → Release.

## 알려진 한계
- 자동 분리의 셀 분리는 기존 연결요소+근접 병합 방식이다(시트가 파츠를 그리드로 늘어놓은 형태이므로 시트 안의 위치는 '조립 위치'가 아니라 '시트 좌표'다 — 원본 레이어로 원본 픽셀은 보존되지만, 조립 위치로 옮기는 것은 Studio 드래그로 사용자가 한다).
- 원본 이미지 한 장에서 캐릭터 부위를 의미 단위(눈·입·머리)로 지능적으로 오려 내는 AI 분할 모델(인페인팅·depth 포함)은 이번 범위 밖이다(다음 단계 후보). 아키처럼 파츠가 이미 있으면 v3.0.3 layout 캘리브레이션을 그대로 쓰고, 새 캐릭터는 시트/레이어 PNG 가져오기로 시작한다.
- 레이어 "다른 레이어에 합치기(병합)"는 아직 없다(끄기·원본 복원·이동·크기·순서는 가능).
- Studio 드래그 편집은 실제 브라우저 마우스 동작이므로 Windows 11 실기에서 한 번 눈으로 확인이 필요하다(자동 테스트는 함수 계약·저장 경로·렌더러 결과를 검증).
