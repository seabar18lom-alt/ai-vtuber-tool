# AI 버튜버 제작 툴 v3.2.0 — AI-Character-Studio + AI-Agent-Runtime (2분리 구조)

**만드는 프로그램(제작툴)** 과 **실행하는 프로그램(실행기)** 이 완전히 분리된 두 개의 Windows 프로그램입니다.
v2.4.0 의 기능(아키 실제 파츠 41장·자동 파츠 분할/AI 시트/ZIP 매핑·Live2D 리깅 브리지·설치 마법사·자동 업데이트·무콘솔 로깅)을
모두 이어받았습니다.

## 설치 (Windows 11)
- **`AI-VTuber-Tool-Setup-v3.2.0.exe`** (통합 설치): 두 프로그램과 기본 프리셋 `aki` 를 한 번에 설치합니다.
  - `%LOCALAPPDATA%\Programs\AI-Character-Studio\AI-Character-Studio.exe` — 모습·AI 제작용 툴
  - `%LOCALAPPDATA%\Programs\AI-Agent-Runtime\AI-Agent-Runtime.exe` — 만든 프리셋을 불러와 실행하는 초경량 실행기
  - 시작 메뉴/바탕화면 바로가기 2개 · 관리자 권한 불필요 · 제거해도 `Presets\` 와 `Runtime\workers\` 기억은 보존
- **`AI-Agent-Runtime-Setup-v3.2.0.exe`**: 실행기만 필요한 사람에게 주는 초경량 단독 설치 파일.
- 포터블 ZIP 2종(`AI-Character-Studio-Portable-v3.2.0.zip`, `AI-Agent-Runtime-Portable-v3.2.0.zip`)과 `.sha256` 도 같은 Release 에 있습니다.

## 사용 흐름
1. **AI-Character-Studio** 를 엽니다 → 기본 프리셋 `아키(Aki)` 가 열립니다(첫 실행 시 내장 파츠 41장으로 자동 시드).
2. 왼쪽 **계층(파츠)** 에서 파츠를 고르고 → **🎨 그리기 창 열기** 로 별도 최상위 **그리기 워크벤치** 창을 띄웁니다
   (컬러 휠·팔레트·브러시/에어브러시/지우개/채우기/스포이트·필압·스무딩·레이어 α잠금/클리핑/블렌드·대칭자·Undo/Redo).
   `Studio로 반영 ▶`(Ctrl+S) → Studio 뷰포트에 즉시 반영됩니다.
3. 하단 도크의 **자동 파츠·PSD**(시트 자동 분할·AI 시트 생성·ZIP 배치·체크리스트), **리깅 파이프라인**(psd2live 외부 CLI),
   **지능**(성격·기억·두뇌·목소리), **설치 마법사**로 캐릭터를 완성합니다.
4. 오른쪽 인스펙터의 **PSD 자동 감시**에 Krita/Clip Studio Paint 에서 저장할 PSD 경로를 지정하면, 저장할 때마다
   레이어 이름(`eyes_open`, `mouth_A`, `hair_front` …)을 파츠 슬롯으로 자동 매핑해 뷰포트가 즉시 리로드됩니다.
5. **💾 프리셋 저장(Ctrl+S)** → `%LOCALAPPDATA%\AI-VTuber-Tool\Presets\<id>\preset.json` 으로 **스테이징 → 원자적 교체** 저장.
6. **AI-Agent-Runtime** 을 엽니다 → 저장된 프리셋 **카드**가 보입니다 → `▶ 실행` / `⇄ 전환 실행` / 여러 카드 체크 후 `＋ 동시 실행`.
   - 워커마다 독립 포트(`18100~18199`)·독립 OBS 주소(`http://127.0.0.1:18110/obs`)·독립 기억 폴더(`Runtime/workers/<id>/`)를 씁니다.
   - 동시 실행 전 RAM/VRAM 여유를 검사해 **경고 모달**을 띄우고, 확인하면 실행합니다.
   - 호출어 활성은 기본 1개 프리셋만 유지합니다. Ollama(`11434`)·GPT-SoVITS(`9880`)는 **공유 서버 1개**로 라우팅합니다.
   - OBS 브라우저 소스에는 실행 중인 워커의 `OBS 주소`(예: `http://127.0.0.1:18100/obs`)를 넣습니다.

## 프리셋 폴더 계약
- 기본: `%LOCALAPPDATA%\AI-VTuber-Tool\Presets\` — 환경변수 `AI_VTUBER_PRESETS_DIR` 또는 각 앱 설정에서 변경 가능.
- `<id>/preset.json`(단일 진입점) · `thumbnail.png` · `appearance/`(rigging.json·appearance.json·parts/**) · `voice/voice.json` · `brain/brain.json`·`brain/character.json` · `memory/memory.json`.
- Studio 는 `.studio-work/<id>` 작업 사본에서 편집한 뒤 스테이징 → 원자적 교체로 저장합니다. 점으로 시작하는 폴더(`.staging-*`, `.backup`, `.trash`, `.studio-work`)는 실행기 카드 목록에 나오지 않습니다.
- 실행기는 프리셋 폴더를 **읽기 전용**으로만 봅니다. 상태·기억·로그·TTS 캐시는 `%LOCALAPPDATA%\AI-VTuber-Tool\Runtime\workers\<id>\` 에만 씁니다.
- 손상 JSON·스키마 불일치·절대경로·`..` 경로·실행 필드가 있는 프리셋은 카드에 "손상됨"으로 표시하고 실행을 막습니다.
- v3.0.1: 구버전 프리셋에서 빠진 `voice/voice.json`·`brain/brain.json`·`brain/character.json`·`memory/memory.json` 은 손상으로 보지 않습니다. 실행기는 읽기 전용 폴백으로 열고, Studio(세션·열기·시드)와 설치 프로그램은 빠진 파일만 시드 템플릿으로 보충합니다(사용자 파일은 덮지 않음).
- v3.0.1: 프리셋 카드/목록의 썸네일 그림은 표시하지 않습니다(파일과 API `thumbnail_url` 은 보존).
- v3.0.2: 구버전에서 올라온 `Presets\aki` 에 없는 `appearance/` 자산(파츠 PNG 41장·`rigging.json`·`appearance.json`·`README_PARTS.md`)을 Studio(세션·열기·시드)와 설치 프로그램이 빠진 파일만 시드에서 보충합니다(사용자 파츠·설정은 덮지 않음, 멱등). Studio 는 복구 직후 이미 열려 있던 빈 작업 사본(`.studio-work/aki`)도 최신화해 "파츠 PNG 0장" 대체 그림이 뜨지 않습니다. Runtime 은 읽기 전용 계약 그대로 아무것도 쓰지 않습니다.
- v3.0.2: `settings.json` 의 `presets_dir` 를 기본값이 아닌 커스텀 폴더(예: `%LOCALAPPDATA%\Programs\AI-VTuber-Tool\agent-presets`)로 바꿔 둔 사용자도 Studio 를 열기만 하면 그 폴더의 `aki\appearance` 가 자동 복구됩니다. 설치 프로그램도 `settings.json` 의 `presets_dir` 를 읽어 그 폴더에 빠진 시드 파일만 보충합니다.
- v3.0.3: 아키 파츠 배치를 **데이터 주도**(`appearance/rigging.json` 의 `layout`: 원본 캔버스 좌표 `rect {x,y,w,h}`·`z`·`visible`·`group`)로 바꿔 기준 일러스트 모양대로 조립합니다. `avatar.js` 가 `layout` 을 그대로 그리고, 없으면 옛 하드코딩 좌표 폴백을 씁니다. `hair_top` 은 아호게를 제거한 `common-hair/01_04_noahoge.png` 로 그리며(원본 보존), 기존 `Presets\aki` 의 `rigging.json` 에도 Studio 열기 시 `layout` 이 자동 병합됩니다(사용자 설정 보존·멱등). 필수 레이어 체크리스트는 참고용으로만 표시되어 작업을 막지 않습니다.
- v3.2.0: 아키 머리카락 배치를 기준 일러스트 실루엣에 맞춰 다시 보정했습니다(옆머리가 턱선 높이에서 끝나고 거의 균일 스케일). Studio 의 `고개 테스트` 슬라이더는 **`고개 돌리기 (좌↔우)`** 로 바뀌어 그림 전체를 기울이지 않고 이목구비를 깊이 순서대로 좌우 이동(코>눈썹>눈>입>앞머리>머리, 먼 쪽 눈 축소, 머리통·몸통 고정)하는 yaw 패럴랙스로 동작합니다(`rigging.json` `headTurn`·`headTurnRange`). 순정 v3.0.3~v3.1.0 아키 `layout` 은 Studio 열기 시 v3.2.0 보정값(`layout_version: 2`)으로 자동 승격되며, Studio 에서 편집해 저장한 `layout`(`layout_user_edited: true`)은 덮지 않습니다.

## 개발·실행 (소스에서)
```bat
install.bat
:: 제작툴
.venv\Scripts\python.exe launch_studio.pyw
:: 실행기
.venv\Scripts\python.exe launch_runtime.pyw
```
- 실행 시 자동 업데이트: 두 앱 모두 시작 시 새 버전을 확인해 다운로드·SHA-256 검증·적용·재시작합니다(`auto_apply` 기본 true, 설정에서 끄기 가능. 구버전 `auto_apply:false` 저장본은 `defaults_rev:2` 로 1회 승계).
- 테스트: `python -m unittest discover -s tests -v` · `python tests/test_smoke.py`
- 시드 생성: `python scripts/build_seed_preset.py --pack aki --out seed_presets`
- Windows 빌드: `.github/workflows/build-windows-exe.yml` (태그 `v*` 푸시 시 빌드·검증·Release 발행)

## 문서
- `CHANGELOG_v3.2.0.md` — 변경 상세(v3.2.0) · `CHANGELOG_v3.1.0.md` — 변경 상세(v3.1.0) · `CHANGELOG_v3.0.3.md` — 변경 상세(v3.0.3) · `CHANGELOG_v3.0.2.md` — 변경 상세(v3.0.2) · `CHANGELOG_v3.0.1.md` — v3.0.1 변경 상세 · `CHANGELOG_v3.0.0.md` — v3.0.0 변경 상세 · `TEST_CHECKLIST_5MIN.md` — 5분 체크리스트
- `THIRD_PARTY_NOTICES.md` — 오픈소스 고지(Live2D Cubism Core 미번들 명시) · `CREDITS.md`
- 로그: 제작툴 `logs/studio_YYYYMMDD.log`, 실행기 `logs/runtime_YYYYMMDD.log`, 워커 `Runtime/workers/<id>/logs/worker_*.log`
