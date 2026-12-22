# AI 버튜버 제작 툴 v1.1 (0단계 실행 패키지 + 단일 `.exe` 패키징 구조)

일러스트 파츠·목소리·성격·두뇌 방식을 캐릭터 팩(`character-pack/`)으로 분리해 갈아끼울 수 있는 **범용 AI 버튜버 제작 툴 & 실행 에이전트**입니다.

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
