# CHANGELOG v3.0.0 — 2분리(Studio · Runtime) 구축

- 작성일: 2026-12-27 (KST)
- 기준: v2.4.0 (`d6bdb21`) → v3.0.0. 설계 청사진: `work/vtuber-studio-research-2026-12-27.md`

## 한눈에 보기 (5줄)
1. **완전 분리된 두 프로그램**: `AI-Character-Studio.exe`(제작툴) + `AI-Agent-Runtime.exe`(초경량 실행기) — 진입점 2개(`launch_studio.pyw`, `launch_runtime.pyw`)와 PyInstaller 스펙 2개(`build_studio.spec`, `build_runtime.spec`).
2. **공용 프리셋 폴더 계약** (`shared/preset_store.py`): `%LOCALAPPDATA%\AI-VTuber-Tool\Presets\<id>\preset.json` (env `AI_VTUBER_PRESETS_DIR`·settings.json 지원). Studio 는 **스테이징 → 원자적 교체**로 저장, Runtime 은 **읽기 전용** 스캔·검증(손상 JSON·경로 트래버설·절대경로·실행 필드 차단). 첫 실행 시 내장 `aki`(실제 파츠 41장) 안전 시드.
3. **Runtime 매니저** (`runtime/worker_manager.py` + 실행기 UI): 프리셋 카드 전환/동시 실행, 워커별 독립 포트(18100~)·독립 `/obs`·독립 기억 폴더(`Runtime/workers/<id>/`), Ollama/GPT-SoVITS **공유 서버 1개 라우팅**, 동시 실행 전 RAM/VRAM 여유 검사·경고 모달(확인 후 실행), 호출어 활성은 기본 1개.
4. **Studio 도킹형 셸 + 별도 그리기 워크벤치 창**: `studio.html`(메뉴 바·워크스페이스·좌 계층/우 인스펙터/중앙 뷰포트/하단 도크/상태바) + `paint.html`·`paint.js`(컬러 휠·팔레트·브러시/에어브러시/지우개/채우기/스포이트·필압·스무딩·레이어(α잠금·클리핑·블렌드)·대칭자·Undo/Redo·PNG/레이어 저장→Studio 즉시 반영). **Krita/CSP PSD 자동 감시 리로드**(`studio/psd_watch.py`, 순수 Python PSD 레이어 추출).
5. **설치 파일 2종 + CI 3중 검증**: `AI-VTuber-Tool-Setup-v3.0.0.exe`(두 프로그램+aki 시드, 제거 시 Presets 보존) · `AI-Agent-Runtime-Setup-v3.0.0.exe`(실행기 단독) · 포터블 ZIP 2종 + `.sha256`. v2.4.0 기능(자동 파츠 41장·무콘솔 로깅·자동 업데이트) 전부 유지.

## 상세 변경

### 1) 공용 계약 (`shared/`)
- `shared/preset_store.py`: 프리셋 폴더 계약 v1 — `preset.json`(schema_version=1, id/name/engine/voice/brain/memory/thumbnail/wake_phrases/concurrency/tags/files[] sha256), `appearance/rigging.json + appearance.json + parts/**, `voice/voice.json`, `brain/brain.json + character.json`, `memory/memory.json`, `thumbnail.png`(아키 파츠 합성 512×512).
  - `validate_preset_id` `[a-z0-9][a-z0-9_-]{1,47}`, `safe_rel_path`·`resolve_inside`(절대경로·`..`·드라이브·심볼릭 탈출 차단), `assert_no_secrets`(원시 API 키/토큰 차단).
  - `open_work_copy`/`is_work_dirty`/`save_work_copy`/`discard_work_copy`(Studio 작업 사본 `.studio-work/<id>`, `.manifests/` 스냅샷 비교), `save_preset_from_dir`(스테이징 `.staging-<id>-<rand>` → `.backup/<id>` 백업 → `os.replace` 원자 교체), `seed_default_preset`(있으면 덮어쓰지 않음), `scan_presets`, `load_preset`, `build_runtime_pack`, `inspect_preset_parts`, `export_preset_zip`, `delete_preset`(`.trash/` 보관).
  - 설정: `settings.json`(`presets_dir`, `shared_servers`)·env `AI_VTUBER_PRESETS_DIR`·`AI_VTUBER_DATA_DIR`·`AI_VTUBER_RUNTIME_DIR` 우선순위.
- `shared/safety.py`: `FORBIDDEN_CONFIG_KEYS`·`FORBIDDEN_SHELL_TOKENS`·`SECRET_VALUE_PATTERNS`·`validate_pack_id`/`validate_preset_id` 를 경량 분리 → **Runtime 이 `pipeline/` 을 import 하지 않도록** `runtime/autostart.py`·`runtime/presets.py`·`pipeline/live2d_bridge.py` 가 공용 모듈을 참조.
- `runtime/paths.py`: `APP_VERSION=3.0.0`, `app_product()`(suite/studio/runtime), `resolve_packs_root()`(env `AI_VTUBER_PACKS_ROOT` > `<app_dir>/character-pack` — Studio 작업 사본을 기존 파이프라인의 팩으로 사용), 제품별 업데이트 자산 접두/EXE 이름 기본값(`AI-Character-Studio`/`AI-Agent-Runtime`).

### 2) 두 진입점 · 스펙
- `launch_runtime.pyw`: `--worker`(프리셋 1개 독립 프로세스: 자기 포트·`/obs`·`/api/chat`·`/ws`) / 기본(매니저: 18080~, pywebview 창 `AI-Agent-Runtime v3.0.0`, `--preset`·`--minimized` 자동 실행 지원, 종료 시 워커 정리). 첫 문장 `_ensure_std_streams()`, `uvicorn.Config(log_config=None, access_log=False)`.
- `launch_studio.pyw`: Studio 서버(8765~) + pywebview 창 `AI-Character-Studio v3.0.0`(studio.html). JS 브리지 `open_paint_window(preset, slot)` → **별도 최상위 그리기 워크벤치 창**(`/paint?preset=&slot=`). 무콘솔 안전 동일 적용.
- `build_runtime.spec`: `AI-Agent-Runtime.exe` — Runtime UI 5개 파일(runtime.html/js/css·obs.html·avatar.js)만 포함, `pipeline`·`studio`·`runtime.server`·`runtime.presets`·`runtime.pack_loader`·`runtime.installer`·`check_env` 및 제작툴 프론트엔드 제외.
- `build_studio.spec`: `AI-Character-Studio.exe` — 전체 프론트엔드·파이프라인·studio 패키지·aki 시드 포함. Live2D Cubism Core 미번들.

### 3) Runtime (`runtime/preset_loader.py`, `runtime/worker_manager.py`, `runtime/runtime_server.py`, `runtime/frontend/runtime.*`, `obs.html`)
- `WorkerManager`: 카드 스캔(ok/corrupt/실행중/포트/OBS URL/호출어/최근 사용/예상 RAM), `start_worker`·`stop_worker`·`stop_all`·`switch_to`·`start_many`·`set_wake_active`, 포트 18100~18199 자동 할당, 워커 폴더 `Runtime/workers/<id>/{memory,logs,cache,state}`(프리셋 폴더 쓰기 0), 워커 기억 최초 1회 시드 후 격리, `manager_state.json` 영속·재시작 시 살아있는 워커 채택, 시작 대기 `/api/health` 타임아웃·로그 꼬리 포함 오류.
- 자원 게이트 `evaluate_resources`: RAM 여유(위험 <256MB·주의 <1024MB), NVIDIA `nvidia-smi` 무료 VRAM(위험 <0·주의 <512MB) → `{level, requires_confirm, warnings, projected_free_ram_mb, ...}`. 위험/동시 실행 주의 시 `RESOURCE_WARNING`(HTTP 409, details) → UI 확인 모달 → `confirm=true` 재요청.
- 호출어 1개 정책: 새로 지정 시 이전 활성 워커 자동 해제(경고 반환).
- 공유 서버: `shared_servers(ollama_url=11434, gpt_sovits_url=9880)` 설정 + `apply_shared_overrides` 로 워커 팩의 두뇌/목소리 엔드포인트를 공유 서버 1개로 라우팅(프리셋마다 중복 기동 없음).
- 워커 앱: `/api/health`, `/api/preset-pack`, `/api/packs/{id}`(호환), `/preset-assets/<id>/…`(appearance 허용 확장자만, no-store), `/api/chat`(오프라인 폴백·Edge-TTS·비짐·TTS 캐시 `VTUBER_TTS_CACHE_DIR` 격리), `/api/emotion`, `/api/speak-test`, `/api/audio/<file>`, `/ws`(Origin 로컬 검증).
- 매니저 앱: `/`, `/api/cards`, `/api/workers/{start,switch,start-many,stop,stop-all,wake}`, `/api/workers/<id>/chat`·`speak-test` 프록시, `/api/settings`(프리셋 폴더·공유 서버), `/api/autostart`(실행기 전용, `AI-Agent-Runtime.exe`/`launch_runtime.pyw`), `/api/updater/check`(자산 접두 `AI-Agent-Runtime`), `/api/preset-assets/…`.
- 실행기 UI: 자원 바(RAM·VRAM·실행 수·공유 서버·호출어·신호등), 프리셋 카드(체크박스 동시 선택·▶ 실행·⇄ 전환 실행·＋ 동시 실행·⏹ 중지·🔑 호출어·OBS 주소 복사·👁 OBS 미리보기 iframe·🎤 대화 테스트 드로어), 자원 경고 모달, 설정 드로어(프리셋 폴더·공유 서버·자동 실행·업데이트).

### 4) Studio (`studio/studio_api.py`, `studio/psd_watch.py`, `runtime/frontend/studio.*`, `paint.*`)
- Studio API (`/api/studio/*`): `session`, `presets/{seed,open,create,save,discard,delete,bundle}`, `settings/presets-dir`, `/preset-assets/<id>/…`, `paint/doc`·`paint/save`·`paint/apply`, `psd/{status,watch,stop,reload,open-external}`, `editors`, `version`.
  - `save`: 편집 payload 를 작업 사본에 안전 병합(수치 클램프·허용 enum·주소 검증·원시 키 제거·시크릿 차단) → 썸네일 재합성 → `save_work_copy`(스테이징→원자 교체). 응답에 `card`·`presets` 포함.
  - `create`: 기존 프리셋 복제(대화 기억 초기화) 또는 기본 시드로 새 프리셋 생성.
  - `paint/doc`: 저장된 레이어 문서(`appearance/paint/<slot>.json` + PNG들) 복원, 없으면 현재 슬롯 파츠 PNG 를 기본 레이어로. 캔버스 크기는 파츠 원본 해상도.
  - `paint/save`: 레이어 PNG 검증(`decode_png_base64`, 최대 24레이어·블렌드 화이트리스트) → 문서 저장. `apply=true` 면 합성 PNG 를 `appearance/parts/painted/<slot>.png` 로 원자 저장 + `rigging.json`/`appearance.json` 매핑 갱신 + WS `pack_updated`(appearance_changed) 브로드캐스트 → Studio 뷰포트 즉시 리로드(캐시 버스트).
- PSD 감시 `studio/psd_watch.py`: 순수 Python PSD v1 파서(8/16bit RGB·Grayscale, RAW/RLE(ZIP) 채널, `luni` 유니코드 이름, `lsct` 그룹, `lspf` 잠금) → 레이어 이름/그룹 이름을 41개 파츠 슬롯으로 매핑(`@slot`·별칭 포함) → `appearance/parts/psd/<slot>.png` 원자 저장 + 매핑 갱신. `PsdWatcher` 는 mtime/size 변화 → `stable_polls` 연속 동일 + SHA-256 비교 → 반영, 임시/잠금 파일 무시, 실패 시 마지막 정상본 유지·오류 기록. `detect_external_editors`/`open_in_external_editor`: 표준 설치 경로에서만 Krita/CSP 감지후 실행, 미감지 시 설치 안내(가짜 실행 없음).
- Studio UI (`studio.html/css/js`): 상단 메뉴 바(파일·보기·파츠·리깅·지능·내보내기·창·도움말 — 모든 항목 실제 동작) + 명령 바(워크스페이스 4종: 외형·리깅·지능·내보내기 + 프리셋 선택 + 🎨 그리기 창 열기) + 좌 계층(파츠 트리·검색·프리셋 목록) + 중앙 뷰포트(표정 칩·배경·OBS 복사·파라미터 패드) + 하단 도크(자동 파츠·PSD / 리깅 파이프라인 / 지능 / 설치 마법사 / 설정·로그·업데이트 / 콘솔) + 우 인스펙터(선택 파츠·외형 리깅 슬라이더·PSD 감시·외부 툴) + 상태바. Ctrl+S 저장, 1~7 표정.
  - v2.4.0 기능 전부 유지: 자동 파츠(시트 분할·AI 시트 생성·ZIP 매핑), 필수 레이어 체크리스트·rig_manifest 내보내기·외부 AI 자동 분할, Live2D 리깅 파이프라인(도구 설정·진행 단계·로그·취소), 지능(페르소나·기억·지식 문서·두뇌 라우터·목소리 테스트·권한), 설치 마법사(사양 진단·화이트리스트 설치·외부 도구 동의 체크), 환경 점검·로그·업데이트. 기존 미니 캔버스 드로잉 에디터는 별도 그리기 워크벤치로 대체(청사진 6.7).
- 그리기 워크벤치 (`paint.html/css/js`): 별도 창 · 도구 6종(브러시/에어브러시/지우개/채우기/스포이트/손) · 크기·불투명·경도·간격·스무딩·필압(`pointerType==='pen'` → `pressure`) · 컬러 휠·HSV·HEX·팔레트 30색·최근색(localStorage) · 레이어(추가/복제/삭제/순서/병합/가시성/α잠금(`source-atop`)/클리핑 마스크(`destination-in`)/불투명/블렌드 8종) · 대칭자(세로/가로, 축 표시) · Undo/Redo 명령 스택(40단계) · 확대/팬/뷰 반전 · Slot 전환 · PNG 내보내기 · 레이어만 저장 / Studio로 반영(Ctrl+S). 단축키 B/A/E/G/I/H, `[`/`]`, Space 팬, 휠 줌, Alt/우클릭 스포이트, Tab UI 숨김.
- 기존 `runtime/server.py`: `VTUBER_UI=studio` 일 때 `/` → studio.html, `/paint` 라우트 추가, `/pack-assets` no-store + `resolve_packs_root`, studio 라우터 include, `/api/health` 에 product/ui 추가. 레거시 `index.html`은 `/legacy`로 유지(호환).

### 5) 유지·호환 변경
- `pipeline/{psd_prep,live2d_bridge}.py`·`runtime/pack_loader.py`: 팩 루트 해석을 `resolve_packs_root()` 로 통일(env 미설정 시 기존 `character-pack/` 그대로). 프리셋 레이아웃의 `brain/character.json`·`brain/brain.json` 도 `get_pack` 이 읽도록 폴백.
- `runtime/tts_engine.py`: 캐시 폴더를 `VTUBER_TTS_CACHE_DIR` 로 격리 가능(워커별 캐시).
- `runtime/autostart.py`: `exe_name`/`script_name` 인자 추가(기본값은 기존과 동일 — 기존 테스트·레거시 호환). Runtime 만 `AI-Agent-Runtime.exe`/`launch_runtime.pyw` 사용.
- `runtime/updater.py`: `updater.asset_prefix`(제품별 zip 접두)와 `updater.exe_name` 지원(기본값은 기존 `ai-vtuber-tool`/`AI-VTuber-Tool.exe` 유지). Runtime·Studio 는 각자 포터블 ZIP 을 받아 SHA-256 검증 후 교체.
- `config/default_config.json`: version 3.0.0.
- 설치 스크립트: `installer/setup_suite.iss`(통합, `AI-VTuber-Tool-Setup-v{ver}.exe`), `installer/setup_runtime.iss`(실행기 단독, `AI-Agent-Runtime-Setup-v{ver}.exe`). 기존 `installer/setup.iss`(v2.x 레거시)는 보존.
- `scripts/build_seed_preset.py`: `character-pack/aki` → `seed/aki`(preset.json 포함 완성 프리셋) 변환.
- `THIRD_PARTY_NOTICES.md` 추가(Live2D Cubism Core 미번들·선택 내보내기만·오픈소스 라이선스 고지), `CREDITS.md` 갱신.

### 6) 검증
- 기존 v2.4.0 단위 테스트 49개: 버전 어서션만 3.0.0으로 갱신, 나머지 그대로 통과.
- 신규 `tests/test_v300_dual_apps.py`: 프리셋 원자 저장·로드·시드(41장)·경로 트래버설/절대경로/손상 JSON/시크릿·실행 필드 차단, 다중 워커 포트·기억 격리·호출어 1개·자원 경고(409→confirm), PSD 파서(합성 PSD)·감시 감지·매핑, 두 진입점 무콘솔 로그 안전성(`_ensure_std_streams`+`log_config=None`), Runtime 패키지에서 studio/pipeline 제외(스펙·import 그래프), 그리기 문서/반영 API, Studio API(열기/저장/생성/삭제), 설치 스크립트 계약.
- GitHub Actions Windows CI: 두 EXE 빌드 → Runtime < Studio 크기 확인 → 포터블 ZIP 2종(금지 파일·시드 41장 검사) → 설치 파일 2종 → 자산 3중 검증(크기·해시·파일명) → Release 업로드.

## 알려진 한계(정직한 보고)
- **`.p2lrt` 컴파일러 미통합**: 청사진의 하이브리드(psd2live 별도 프로세스 + `.p2lrt`) 중 psd2live 브리지(기존 v2.1.0)는 유지했지만, `p2l-runtime`(Rust/MIT) 바인딩이 아직 실기 검증 전이므로 현재 재생 엔진은 v2.4.0의 2D 파츠 렌더러(`renderer: parts2d`)다. `.moc3`도 Cubism Core 를 번들하지 않으므로 브라우저/실행기에서 직접 재생하지 않는다.
- **PSD 추출 범위**: 순수 Python 파서로 PSD v1(8/16bit, RGB/Grayscale, RAW/RLE/ZIP) 레이어만 지원한다. PSB(v2)·CMYK·32bit·조정/텍스트 레이어는 추출하지 않는다. 레이어 이름이 슬롯 규칙과 맞지 않으면 모두 미인식으로 보고한다.
- **Krita/CSP 실행 버튼**: 표준 설치 경로 자동 감지 시에만 동작한다(레지스트리 조회·설치 프로그램 자동 다운로드는 하지 않음).
