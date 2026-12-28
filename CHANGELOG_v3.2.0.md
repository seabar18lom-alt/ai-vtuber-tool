# CHANGELOG v3.2.0 — 아키 머리카락 붙임 재보정 + 고개 돌리기(yaw 패럴랙스) 수정

- 작성일: 2026-12-28 (KST)
- 기준: v3.1.0 (`e4bb74c`) → v3.2.0
- 사용자 피드백(2026-12-28 18:15 음성 통화, Studio v3.1.0 스크린샷 제보): "일단은 아직도 별로야, 이거 생긴 거" → "머리카락이 너무 떠 있는 느낌이고, 고개 테스트를 하는데 고개는 안 돌아가고 그냥 전체적으로 그림이 기울어지니까"

## 한눈에 보기 (5줄)
1. **머리카락을 얼굴에 붙였다**: 아키 `layout` 의 hair 레이어 5개(`hair_back`, `hair_side_L`, `hair_side_R`, `hair_front`, `hair_top`)를 기준 일러스트(`work/aki-profile-outfitB-final.png`) 실루엣에 다시 맞췄다. 좌우 옆머리가 턱선 아래(y≈562~565)까지 늘어져 떠 보이던 것을 턱선 높이(y≈516~524)에서 끝나게 당기고, 가로세로가 찌그러진 스케일(옆머리 0.58×0.62·0.52×0.62, 앞머리 0.69×0.53)을 거의 균일한 스케일로 바꿨다. 실루엣 가장자리 평균 오차 14.4px → 8.9px, 행 IoU 0.962 → 0.976.
2. **`고개 테스트` 슬라이더가 이제 "고개 돌리기(좌↔우 yaw)"다**: 예전에는 `ctx.rotate` 로 그림 전체를 통째로 기울였는데, 이제는 이목구비가 깊이 순서대로 좌우 평행 이동한다 — 코(가장 크게) > 눈썹 > 눈·홍채 > 입 > 홍조 > 앞머리 > 옆·정수리 머리카락 > 뒷머리, 머리통(`head_base`)·몸통·어깨는 고정. **회전은 쓰지 않는다**(고개 기울기 슬라이더만 기존처럼 `rotate`).
3. **원근감**: 돌리는 방향 반대쪽(먼 쪽) 눈은 반쪽만 따로 그려 약 22% 축소하고 가까운 쪽 눈은 5% 확대, 눈·홍채·눈썹·홍조는 가로가 cos(yaw) 만큼 좁아진다. 옆머리는 5% 안쪽으로 좁아지고 먼 쪽 옆머리가 더 따라 움직인다.
4. **기존 사용자도 자동 적용**: Studio 로 아키를 열면 v3.0.3~v3.1.0 순정 `layout`(지문 일치·`layout_user_edited` 없음)만 v3.2.0 보정값(`layout_version: 2`)으로 자동 승격한다. Studio 에서 레이어를 직접 편집해 저장한 `layout` 은 절대 덮지 않는다(저장 시 `layout_user_edited: true` 기록). Runtime 은 지금처럼 읽기 전용(아무것도 쓰지 않음).
5. **검증**: 기존 143개 + 신규 `tests/test_v320_headturn.py` 8개 = 151개 전원 통과. 전/후 렌더 이미지(`work/ai-vtuber-tool-v3.2.0-verify/before_after_studio_540x720.png`, `before_after_ref_compare.png`, `before_tilt_vs_after_yaw.png`, `yaw_sheet_after.png`)를 실제로 만들어 눈으로 확인했다.

## 상세 변경

### 1) 아키 머리카락 보정 (`character-pack/aki/appearance/rigging.json`)
| 레이어 | v3.1.0 rect (x,y,w,h) | v3.2.0 rect (x,y,w,h) | 비고 |
|---|---|---|---|
| `hair_back` | 277.9, 118.0, 467.12, 443.29 | 280.0, 119.0, 465.62, 417.13 | 아래 끝 550 → 522 |
| `hair_side_L` | 288.0, 136.0, 230.84, 437.10 | 274.75, 137.2, 230.04, 394.80 | 아래 끝 562 → 516, 균일 스케일(0.578×0.560) |
| `hair_side_R` | 522.0, 136.0, 210.60, 440.20 | 517.5, 137.2, 225.99, 396.89 | 아래 끝 565 → 518, 균일 스케일(0.558×0.559) |
| `hair_front` | 328.2, 141.6, 372.68, 264.55 | 337.3, 142.2, 352.27, 244.47 | 앞머리 끝 397 → 378(눈썹 위), 중심 512 |
| `hair_top` | 306.8, 44.7, 409.50, 338.94 | 310.5, 50.0, 401.70, 332.48 | 정수리 위 113, 좌우 2% 축소 |

- 각 레이어 `origin_rect` 도 새 값으로 갱신 → Studio "원래 자리로(↺)" 가 v3.2.0 보정값으로 되돌린다.
- `rigging.json` 에 `headTurn: 0.0`, `headTurnRange: 20.0`, `layout_version: 2`, `layout.calibration: "v3.2.0-hair-fit"` 추가.

### 2) 렌더러 (`runtime/frontend/avatar.js`)
- `AvatarRenderer.headTurnWeight(layer, headTurn)` 신규(순수 함수): 레이어별 yaw 가중치. 레이어에 `yaw` 숫자가 있으면 우선, 없으면 id/그룹 기본표(코 0.95 · 홍채 0.72 · 눈 0.62 · 눈썹 0.66 · 입 0.55 · 홍조 0.60 · fx 0.66 · 앞머리 0.30 · 옆머리 먼쪽 0.16/가까운쪽 0.05 · 정수리 0.06 · 장식 0.10 · 뒷머리 0.03 · 머리통 0).
- `resolveLayoutFrame(rigging, state)`: `state.headTurn`(도)을 `headTurnRange` 로 클램프. 이동량 `dx = 30 × (cw/1024) × (headTurn/20) × weight` — **회전 없음**. 눈·홍채·눈썹·홍조 `sx = cos(yaw)`, 입은 그 절반만, 옆머리 `sx = 1 − 0.05·t`. 눈·홍채는 `split: {left:{sx}, right:{sx}}` — 먼 쪽 반쪽 `1 − 0.22·t`, 가까운 쪽 `1 + 0.05·t`.
- `_renderLayoutParts`: `testOverrides.headTurn ?? rigging.headTurn` 을 넘기고, `d.sx` 로 가로 스케일, `d.split` 이 있으면 PNG 를 가로 정중앙에서 반쪽씩(9인자 `drawImage`) 따로 그린다. yaw=0 이면 예전과 완전히 같은 단일 draw.
- `testOverrides`/`clearTestOverrides` 에 `headTurn` 추가. layout 없는 구 프리셋(하드코딩 좌표 경로)은 예전 그대로(기울기 rotate 유지, headTurn 무시).

### 3) UI (`studio.html`, `index.html`, `studio.js`, `app.js`)
- `고개 테스트` 슬라이더(id `test-headTilt`, −20~+20) 라벨을 **`고개 돌리기 (좌↔우)`** 로 바꾸고 `setTestOverrides({ headTurn })` 로 연결(Studio·레거시/런타임 프리뷰 양쪽). `고개 기울기`(id `rig-headTilt`)는 기존대로 `headTilt` 기울기.

### 4) 저장·자동 승격 (`studio/studio_api.py`, `shared/preset_store.py`)
- Studio 레이어 저장 시 `layout_version = max(기존, 2)`, `layout_user_edited = true` 기록. `_sanitize_layout` 이 레이어 선택 필드 `yaw`(−2~2) 보존, `headTurn`/`headTurnRange` 도 숫자 검증 범위에 추가.
- `preset_store.aki_layout_fingerprint(layout)` 신규(rect·z·표시·그룹·투명도·흔들림만의 순서 무관 SHA-256).
- `ensure_aki_layout()`: layout 없음 → 시드 보충(기존). layout 있고 `layout_version < 시드(2)` 이고 `layout_user_edited` 없고 지문이 v3.0.3~v3.1.0 순정값(`7efe617e…f38da`)이면 시드 layout 으로 승격 + `headTurn`/`headTurnRange` 기본값 보충. 편집본(지문 불일치 또는 `layout_user_edited`)은 그대로 둔다.

### 5) 테스트 (`tests/test_v320_headturn.py` 8개)
- 정상 1 `test_hair_layers_fitted_to_reference_silhouette`: 옆머리 아래 끝 505~530, 왼쪽 가장자리 ≈288·오른쪽 ≈734, 옆머리 균일 스케일, `hair_top` 중심 511.5·위 113, 앞머리 끝 365~385, `origin_rect == rect`.
- 정상 2 `test_yaw_parallax_offsets_and_no_rotation`: 깊이 순서(코>눈썹>눈>입>앞머리>옆/정수리>뒷머리), 머리통 0, 먼 쪽 눈 반쪽 축소, cos(20°) 축소, ±거울 대칭, 999→20 클램프, 실제 렌더 `rot == 0`(몸통 고정)·눈 반쪽 2회 draw.
- 예외 1 `test_yaw_extremes_keep_all_parts_inside_canvas`: ±20·±999 에서 모든 파츠(반쪽 포함)가 캔버스 1024 안.
- 예외 2 `test_legacy_preset_without_layout_keeps_tilt_behavior`: layout 없는 구 프리셋은 옛 좌표(폭 235/365) + 기존 rotate 기울기 유지, headTurn 무시.
- 예외 3 `test_zero_turn_preserves_reference_values_and_ui_contract`: headTurn 0/null 에서 rect·스케일·단일 draw 그대로, UI 문구·바인딩 계약.
- 마이그레이션: 순정 v3.1.0 layout 승격·사용자 설정 보존·멱등 / 편집본 보존 / Studio 저장 시 `layout_user_edited`·`yaw` 보존.
- 버전·문서 계약(3.2.0).

## 검증 이미지 (`work/ai-vtuber-tool-v3.2.0-verify/`)
- `before_after_studio_540x720.png` — Studio 뷰포트(540×720) 전/후.
- `before_after_ref_compare.png` — 기준 일러스트 | v3.1.0 | v3.2.0.
- `before_tilt_vs_after_yaw.png` — (구) 고개 테스트 +20° = 전체 기울기 | (신) −20° / +20° yaw | 정면.
- `yaw_sheet_after.png`, `yaw_zoom_after.png` — yaw −20/−10/0/+10/+20 시트·확대.
- `render_layout.py`·`render_from_js.py`·`js_frame.py` — quickjs 로 실제 `avatar.js` `resolveLayoutFrame` 을 돌려 PIL 로 합성한 검증 도구.

## 알려진 한계
- 머리통(`head_base`)이 얼굴·목·한복을 한 PNG 로 묶고 있어 yaw 시 머리통 자체(얼굴 윤곽·귀)는 고정이다. 이목구비·앞머리·옆머리 이동과 먼 쪽 눈 축소로 회전을 표현한다. 얼굴 윤곽까지 돌리려면 `head_base` 를 얼굴/목·몸통으로 분리하는 파츠 작업이 필요하다(다음 단계 후보).
- yaw 는 테스트 슬라이더(`고개 돌리기`)에서 동작한다. 실시간 시선/머리 추적과의 자동 연동은 없다(기본 `headTurn 0`).
- layout 없는 커스텀 프리셋은 yaw 가 적용되지 않는다(옛 하드코딩 경로 유지).
