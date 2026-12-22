# 콘솔 창 없는 단일 `.exe` 데스크톱 앱 패키징 안내

검은 명령프롬프트(CMD) 창 없이 네이티브 창으로 실행하는 구조입니다.

## 아키텍처
- **네이티브 창**: `pywebview` (Windows 11 기본 내장 Edge WebView2 사용 → Electron 대비 용량 1/5 수준, 약 30~40MB)
- **진입점**: `launch_gui.pyw` (`console=False`로 CMD 창 숨김, 창 닫으면 백그라운드 uvicorn 자동 종료)
- **외부 분리 원칙 유지**: `character-pack/`·`logs/`·Ollama 로컬 LLM(4.7GB)·음성 모델은 `.exe` 안에 넣지 않고 외부 폴더/Ollama로 분리해 캐릭터 갈아끼우기와 용량 절감을 동시에 유지합니다.

## 방법 1: Windows PC에서 직접 빌드
```bat
.venv\Scripts\python.exe -m pip install -r requirements-gui.txt
.venv\Scripts\pyinstaller.exe --clean build_exe.spec
```
생성된 `dist\AI-VTuber-Tool.exe`를 프로젝트 루트(`character-pack/` 옆)로 옮겨 더블클릭하면 CMD 창 없이 실행됩니다.

## 방법 2: GitHub Actions 자동 빌드
`.github/workflows/build-windows-exe.yml`을 GitHub 저장소에 올린 뒤 Actions 탭에서 **Run workflow**를 누르면 `AI-VTuber-Tool-Windows.zip`이 자동 생성됩니다.
