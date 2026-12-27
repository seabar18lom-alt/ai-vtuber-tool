# CHANGELOG — AI 버튜버 제작 툴 v2.4.0 (2026-12-27)

기준 버전: `v2.3.1`

## 새 기능 — 자동 파츠 생성 · 자동 배치 (`pipeline/auto_parts.py` · 외형 스튜디오 0번 카드)

1. **아키 실제 파츠 기본 번들**
   - `character-pack/aki/appearance/parts/aki-live2d-parts-cut-common/` 에 아키 공통 컷 파츠 41장(5.8MB, 2026-12-22 컷팅본)을 기본 탑재 → 기본 프리셋(`aki`)이 임시 도형(벡터 폴백)이 아니라 실제 아키 일러스트로 바로 조립·렌더됩니다.
   - `runtime/pack_loader.py` `inspect_appearance_parts()`: 중첩 컷 폴더(`aki-live2d-parts-cut-common`/`aki-live2d-parts-cut`)와 `parts/auto/...`·`parts/imported/...` 를 함께 수집하고, `rigging.json` `cut_parts_mapping` 의 핵심 슬롯(`head_base`, `eyes_open`, `eyes_closed`, `mouth_X`, `hair_front`, `hair_back`)이 모두 존재할 때 `has_cut_pack=True` 로 판정하도록 일반화(다른 캐릭터 팩의 자동 파츠도 렌더 가능).

2. **파츠 시트 이미지 자동 분할 → 슬롯 배치** (`POST /api/parts/auto/split`)
   - 흰 배경(외곽 연결 흰색만 투명 처리 — 눈 흰자·흰 옷은 보존) 또는 투명 PNG/JPG 시트 한 장을 받아 연결요소 분리 → 격자(gutter) 추정 → 읽기순(왼→오·위→아래) 정렬 → 시트 종류별 슬롯에 자동 배치.
   - 시트 종류 자동 감지: 얼굴 2컷 / 눈·홍채·눈썹 10컷 / 입 10컷 / 표정·볼 13컷 / 머리 6컷(직접 선택도 가능).
   - 결과는 `appearance/parts/auto/<sheet_type>/<slot>.png` 로 원자 저장하고 `rigging.json` `cut_parts_mapping` 을 갱신 → 미리보기·OBS 에 즉시 반영(`pack_updated` 브로드캐스트).
   - 컷 수가 템플릿과 다르면 **아무 파일도 저장하지 않고** 감지 수를 그대로 오류로 알립니다.

3. **캐릭터 설명 → AI 파츠 시트 생성 → 자동 배치** (`POST /api/parts/auto/generate`)
   - 제미나이 이미지 모델(기본 `gemini-2.5-flash-image`, `VTUBER_IMAGE_MODEL` 로 변경)로 시트별 프롬프트를 보내 파츠 시트를 생성하고 같은 분할기로 배치합니다.
   - API 키는 환경변수 `VTUBER_IMAGE_API_KEY` → `GEMINI_API_KEY` → `VTUBER_API_KEY` 순으로만 읽으며 파일·로그에 저장하지 않습니다.
   - 키 없음(`NO_API_KEY`), 할당량 초과(`OUT_OF_QUOTA`, HTTP 429), 인증 오류(`AUTH_ERROR`), 네트워크 오류(`NETWORK_ERROR`)는 숨기지 않고 코드·문구 그대로 반환하며 **가짜·플레이스홀더 파츠는 생성하지 않습니다**.

4. **잘라 둔 파츠 ZIP 자동 인식 배치** (`POST /api/parts/auto/import`)
   - 아키 컷 세트 구조(`common-face-eyes/01_01.png`~) 또는 슬롯 이름 파일명(`eyes_open.png`, `01_hair_front.png` 등)을 자동 매핑해 `appearance/parts/imported/<batch>/<slot>.png` 로 배치합니다.
   - ZIP 경로 조작(`..`/절대경로) 항목·`_preview`·비이미지 항목은 건너뛰고 용량·개수 상한을 적용합니다.

5. **파일 선택 업로드** (`POST /api/parts/auto/upload`, 최대 40MB — PNG/JPG/ZIP)
   - 브라우저 파일 선택창으로 시트 이미지나 ZIP을 바로 올릴 수 있습니다.

## UX 개선 (PC 화면 피드백)

- **마이크 오류 코드 구분 표시**: `SpeechRecognition.onerror` 의 `not-allowed`(Windows/브라우저 마이크 권한), `service-not-allowed`·`network`(데스크톱 WebView2 제한 → Chrome/Edge에서 `http://127.0.0.1:8765` 안내), `no-speech`, `audio-capture`, `aborted` 를 한국어 안내로 구분 표시.
- **채팅 입력 버튼 줄바꿈 방지**: `.chat-input-row button { white-space: nowrap; flex-shrink: 0; }` 로 `🎤 말하기` / `보내기` 가 데스크톱 창 너비에서 두 줄로 쪼개지지 않게 수정.
- **프리셋 실행 중 모드 표시**: 실행 중인 프리셋 카드의 모드 드롭다운이 실제 실행 모드(headless/vtuber)를 보여 주도록 보정.

## 테스트

- `tests/test_v240_auto_parts.py` 추가: 시트 분할(5종 템플릿 자동 감지·배치·매핑·컷 수 불일치 무저장), ZIP 자동 매핑, 업로드 검증, AI 생성(키 없음/429/성공 모의 응답), 아키 기본 번들 확인, API 엔드포인트·경로 조작 차단.
- `tests/test_smoke.py` Bug #9(중첩 파츠 폴더 인식)는 아키 기본 번들 도입에 맞춰 임시 팩에서 동일 검증하도록 보정.
- 전체 `unittest discover` + `test_smoke.py` 통과.

## 배포 파일

- `ai-vtuber-tool-2.4.0.zip` (+ `.sha256`) — 포터블
- `AI-VTuber-Tool-Setup.exe` (+ `.sha256`) — Windows 인스톨러
