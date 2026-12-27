# CHANGELOG v3.0.3 — 아키 파츠 배치 정상화(원본 캔버스 좌표 layout) · 데이터 주도 렌더러 · 아호게 제거

- 작성일: 2026-12-28 (KST)
- 기준: v3.0.2 (`0322917`) → v3.0.3

## 한눈에 보기 (5줄)
1. **원인**: `AvatarRenderer._renderCutParts()` 가 파츠마다 놓을 좌표·크기를 **예전 벡터 아바타 기준으로 하드코딩**하고 있었다(`hair_top` 을 y=-172·폭 235로 그림). 아키 파츠는 시트별로 그려진 배율이 제각각이라 얼굴·눈·홍채·눈썹·입·머리·장식이 전부 어긋나고, `01_04.png` 에 포함된 아호게(사용자가 “진짜 골뱅이 싫어”라고 한 꼬부라진 머리카락)가 머리 위에 따로 떠 보였다.
2. **원본 좌표 보존 layout 스키마**: `appearance/rigging.json` 에 `layout` 을 추가했다 — `canvas {w,h}` · `fit {scale, offset_x, offset_y}` · `pivot {x,y}` · `layers[{ id, file, rect{x,y,w,h}(원본 캔버스 좌표), z, visible, group, opacity, sway }]`. 조립 좌표를 렌더러 코드가 아니라 **데이터**가 가진다.
3. **데이터 주도 렌더러(`avatar.js`)**: `rigging.layout` 이 있으면 `AvatarRenderer.resolveLayoutFrame()` 이 레이어를 골라 그 `rect` 그대로 캔버스 좌표에 그리고, fit/pivot 으로 뷰포트에 맞춘다. 표정·눈 깜빡임·입 모음·홍채 시선·머리카락 흔들림·호흡·고개 기울기는 그룹·variant 규칙으로 유지된다. `layout` 이 없는 다른 팩·사용자 커스텀 팩은 **기존 하드코딩 좌표 폴백**을 그대로 쓴다(호환).
4. **아키 정밀 캘리브레이션 + 아호게 제거**: 기준 일러스트 `work/aki-profile-outfitB-final.png`(1024×1024)의 얼굴·홍채·입·눈썹·볼·머리 실루엣 좌표에 맞춰 33개 레이어(41개 파츠 슬롯 전부)를 캘리브레이션한 `layout` 을 시드에 넣었다. `hair_top` 은 정수리 곡선을 피팅해 아호게를 잘라 낸 **새 파츠 `common-hair/01_04_noahoge.png`** 로 그리고(원본 `01_04.png` 는 보존), 매핑도 그 파일로 바꿨다.
5. **기존 설치본 자동 적용**: 구버전 `Presets\aki` 의 `rigging.json` 에 `layout` 이 없으면 Studio 가 열 때 시드 layout 을 병합하고(사용자 설정·기존 매핑·커스텀 키 보존, 멱등), 새 파일 `01_04_noahoge.png` 는 빠진 파일 자동 복구로 채워진다. 체크리스트는 **참고용**으로 바꿔 일부 슬롯이 비어도 작업·내보내기를 막지 않는다.

## 상세 변경

### 1) layout 스키마 (`character-pack/aki/appearance/rigging.json`)
- `layout.version = 1`, `coordinate_space = "canvas"`, `canvas = {w:1024, h:1024}`, `fit = {scale:1.66, offset_x:0, offset_y:-70}`, `pivot = {x:512, y:640}`.
- `layers` 33개 — `hair_back`(z10)·`head_base`(20)·`blush`(30)·`blush_shy`(31)·눈 5종(42)·`iris`(44)·눈썹 4종(50)·`nose`(55)·입 10종(60)·`hair_side_L/R`(70/71)·`hair_front`(80)·`hair_top`(90)·`hair_ornament`(100)·`sparkle/tear/anger_mark`(110). 각 레이어 `file`·`rect {x,y,w,h}`·`z`·`visible`·`group`(body/hair/face/eyes/iris/brow/mouth/blush/fx)·`opacity`(blush 0.20 등)·`sway`(머리카락 흔들림 계수).
- `cut_parts_mapping.hair_top = "common-hair/01_04_noahoge.png"`.
- `common-hair/01_04_noahoge.png` 신규: `01_04.png` 알파에서 정수리 돔 곡선(4차 피팅) 위의 아호게 픽셀만 제거(650×538 동일 크기). 원본 파일은 그대로 둔다(비파괴).

### 2) 렌더러 (`runtime/frontend/avatar.js`)
- `AvatarRenderer.resolveLayoutFrame(rigging, state)` 정적 순수 함수 추가(캔버스 없이 계산 → 테스트·교차검증용).
  - 상태 선택: eyes_open/eyes_half/eyes_closed/eyes_wide/eyes_smile, iris(open/half/wide 에서만), brow_neutral/angry/sad/calm, mouth_X/A/I/U/E/O/happy/surprised/sad/angry, blush/blush_shy, fx(sparkle/tear/anger_mark). `visible:false` 레이어는 그리지 않는다.
  - `group` 이 hair 인 레이어는 `sway` 만큼 좌우 흔들림, iris 는 `lookX/lookY` 시선 이동, 눈·입은 `eyeSize`/`mouthSize` 배율을 rect 중심으로 적용.
- `_renderLayoutParts(ctx, W, H, lay)`: `baseScale = min(W/cw, H/ch) * fit.scale`, `(W/2, H*0.56+breath)` 앵커, `pivot` 기준 회전, 스쿼시·표정 크로스페이드 alpha 반영.
- `_renderCutParts()` 는 `layout.layers` 가 있으면 `_renderLayoutParts()` 로 분기, 없으면 기존 하드코딩 경로 그대로(다른 팩 호환).
- `_preloadCutImages()` 가 layout 레이어의 `file` 우선으로 이미지를 로드(매핑 파일과 달라도 layout 이 이긴다).

### 3) 프리셋 복구·Studio (`shared/preset_store.py` · `studio/studio_api.py` · `pipeline/psd_prep.py`)
- 신규 `ensure_aki_layout(preset_dir)`: 대상 `appearance/rigging.json` 에 `layout` 이 없으면 시드 layout·layout_version 병합. 다른 키(eyeSize, 사용자 매핑, 커스텀 키)는 절대 수정하지 않음. 구 기본값 `hair_top: common-hair/01_04.png` 는 새 파일 `01_04_noahoge.png` 가 대상에 실제로 있을 때만 새 매핑으로 바꾼다.
- `repair_preset_folder()` 가 aki 에서 `copy_missing_appearance_files()` 뒤 `ensure_aki_layout()` 수행, 변경 시 `repaired` 에 `"appearance-layout"` 추가·매니페스트 해시 갱신. `allow_write=False`(Runtime)면 아무것도 쓰지 않는다.
- Studio `_bundle()` 과 dirty 작업 사본 동기화에서 작업 사본 `rigging.json` 에도 layout 병합.
- `get_layer_checklist()`: layout 레이어 id/파일을 체크리스트 근거에 포함, `advisory: true`·`blocking: false`·`note` 추가. `export_rig_pack()` 은 체크리스트 미충족으로 더 이상 예외를 던지지 않고 로그만 남긴다(참고 체크리스트). Studio/레거시 UI 문구도 “참고 체크리스트(작업을 막지 않음)”.

### 4) 버전·문서
- `runtime/paths.py` `APP_VERSION = "3.0.3"`, `config/default_config.json`, installer 2종 `AppVersion "3.0.3"`, 각 html/js/spec/pyw 머리말, README·TEST_CHECKLIST_5MIN·THIRD_PARTY_NOTICES, `docs/release-notes-v3.0.3.md` 갱신.

### 5) 검증
- 기존 119개 + 신규 `tests/test_v303_layout.py` 13개 전원 통과(로컬 Python 3.12).
- quickjs 로 `avatar.js` 실제 실행 교차검증: neutral 상태 draw 순서·좌표(스케일·오프셋 공식과 0.05px 이내 일치), happy/shy/surprised/closed/visible=false 분기, layout 없는 옛 팩은 하드코딩 폴백(폭 235·365) 확인.
- 검증 이미지(기준 일러스트 비교·전/후·540×720 뷰포트): `work/aki-v303-verify/` (`aki_v303_before_after_ref_compare.png`, `aki_v303_face_zoom.png`, `aki_v302_vs_v303.png`, `aki_v303_studio_540x720.png`).
- CI: 태그 `v3.0.3` → unittest → smoke → EXE 2종 → 시드(아키 파츠 42 PNG: 기존 41 + `01_04_noahoge.png`) → 포터블 ZIP 2종 → 설치 EXE 2종 → 4중 검증 → Release.

## 알려진 한계
- 아키 공통 파츠 시트에는 상반신(한복 저고리·리본)까지만 있어 기준 일러스트의 소매·치마·부채(의상 B 전체)는 포함되지 않는다(가슴 아래 잘림). 의상 파츠 ZIP(`outfit-B-cyber-maid` 등)는 별도 파일이다.
- 얼굴 파츠는 기준 일러스트와 다른 생성본이라 윤곽이 1:1 픽셀 동일하지는 않다(핵심 지점: 홍채 중심·눈 간격·입·눈썹·머리 실루엣 기준 정렬).
- 손으로 편집하는 Studio 레이어 이동/크기 조절 UI 와 자동 분리의 원본 좌표 저장은 v3.1.0 에서 진행한다.
