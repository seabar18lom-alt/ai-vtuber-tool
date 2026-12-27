# 아키(Aki) 외형 파츠 연결 안내

## v2.4.0부터는 기본 번들 포함 (바로 렌더됨)
- 이 저장소의 `character-pack/aki/appearance/parts/aki-live2d-parts-cut-common/` 안에 **공통 파츠 41장**(2026-12-22 컷팅본: 얼굴·눈 12장 / 입·표정 23장 / 머리 6장)이 기본 포함되어 있습니다.
- 별도 ZIP을 풀 필요 없이 실행 공간·외형 스튜디오에서 아키가 실제 2D 파츠로 조립·애니메이션됩니다.
- `rigging.json`의 `cut_parts_mapping`이 슬롯 → PNG 경로를 규정합니다.

## 선택: 의상 4벌 포함 전체 파츠 ZIP
- **공통 파츠 ZIP (5.8MB)**: `aki-live2d-parts-cut-common.zip` (Drive ID: `1oWDLJHaVEv81kctlGzzvbvJUiU_KAiuh`) — 위 번들 원본
- **전체 파츠 ZIP (의상 4벌 포함, 19.6MB)**: `aki-live2d-parts-cut-all.zip` (Drive ID: `1breJ2szc3GTV7eporxi7TSHuuVwTGnOH`)
- 전체 ZIP을 내려받아 `character-pack/aki/appearance/parts/` 폴더에 그대로 압축을 풀면 의상 파츠(`outfit-A`~`outfit-D`)까지 함께 인식됩니다.

## v2.4.0 자동 파츠 생성·배치
- 외형 스튜디오의 **✨ 자동 파츠 생성 · 자동 배치** 카드에서
  1. 파츠 시트 이미지(PNG/JPG) 자동 분할 → 슬롯 배치,
  2. 캐릭터 설명 → AI 파츠 시트 생성(환경변수 `VTUBER_IMAGE_API_KEY` 또는 `GEMINI_API_KEY` 필요) → 자동 배치,
  3. 잘라 둔 파츠 ZIP 자동 인식 배치
  을 사용할 수 있습니다. 자동 배치 파일은 `parts/auto/...` · `parts/imported/...` 에 저장되며 기존 `common-*` 파츠는 그대로 보존됩니다.
