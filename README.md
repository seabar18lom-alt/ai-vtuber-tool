# AI 버튜버 제작 툴 v2.4.0 (0단계 실행 패키지 + 단일 `.exe` 패키징 구조)

일러스트 파츠·목소리·성격·두뇌 방식을 캐릭터 팩(`character-pack/`)으로 분리해 갈아끼울 수 있는 **범용 AI 버튜버 제작 툴 & 실행 에이전트**입니다.

## v2.4.0 — 자동 파츠 생성 · 자동 배치
- **아키 실제 파츠 기본 번들**: `character-pack/aki/appearance/parts/aki-live2d-parts-cut-common/` 41장이 기본 포함되어 실행 공간·외형 스튜디오에서 바로 실제 아키 파츠로 렌더됩니다.
- **생성 공간 > 외형 스튜디오 > 0) ✨ 자동 파츠 생성 · 자동 배치** 카드:
  1. 파츠 시트 이미지(PNG/JPG) 자동 분할 → 슬롯 배치 (로컬·무료)
  2. 캐릭터 설명 → AI 파츠 시트 생성(환경변수 `VTUBER_IMAGE_API_KEY` 또는 `GEMINI_API_KEY`) → 자동 배치
  3. 잘라 둔 파츠 ZIP 자동 인식 배치
- 실패(키 없음·할당량 초과·컷 수 불일치)는 숨기지 않고 그대로 표시하며 가짜 파츠는 만들지 않습니다. 자세한 내용은 `CHANGELOG_v2.4.0.md` · `TEST_CHECKLIST_5MIN.md`.

## 빠른 실행법 (Windows 11)
1. **`install.bat`** 더블클릭 → Python 3.11(`py -3.11` 우선) 확인, `.venv` 생성, 고정 패키지(`edge-tts==7.4.2` 포함) 설치
2. **(무료 로컬 AI 대화용 · 최초 1회)** [Ollama](https://ollama.com) 설치 후 터미널에서 모델 다운로드(약 4.7GB):
   ```bat
   ollama pull qwen2.5:7b
   ```
   *(Ollama가 없어도 오프라인 테스트 모드로 즉시 실행됩니다.)*
3. **`run.bat`** 더블클릭 → 환경 점검 통과 후 자동으로 **`http://127.0.0.1:8765`** 오픈 (OBS 브라우저 소스: `http://127.0.0.1:8765/obs?pack=aki`)

## 검은 CMD 창 없이 단일 `.exe`로 실행하기
- `packaging/README_EXE_BUILD.md`, `launch_gui.pyw`, `build_exe.spec`, `.github/workflows/build-windows-exe.yml` 참고 (`pywebview` + PyInstaller `--noconsole`).

## 로그 위치
- 설치 로그: `logs/setup_YYYYMMDD_HHMM.log`
- 실행 로그: `logs/run_YYYYMMDD_HHMM.log`
