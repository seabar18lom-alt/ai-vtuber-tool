# CHANGELOG — AI 버튜버 제작 툴 v2.3.1 (2026-12-27)

기준 버전: `v2.3.0` (긴급 핫픽스)

## 수정 내역

1. **Windows 무콘솔(`--noconsole`) exe 시작 크래시 수정 (`launch_gui.pyw`)**
   - 증상: v2.3.0 실행 직후 `실행 중 오류가 발생했습니다(ValueError: Unable to configure formatter 'default').` 팝업이 뜨고 앱이 열리지 않음.
   - 원인: PyInstaller `console=False` 빌드에서는 `sys.stdout`/`sys.stderr`가 `None`인데, uvicorn 기본 `LOGGING_CONFIG`의 `DefaultFormatter`가 `sys.stderr.isatty()`를 호출하면서 `AttributeError`가 `ValueError`로 감싸져 표시되었습니다.
   - 수정 1: `main()` 시작 시 `_ensure_std_streams()`를 호출해 `sys.stdout`/`sys.stderr`가 `None`이면 `os.devnull`(UTF-8) 스트림으로 안전하게 보정합니다(서드파티 라이브러리 방어).
   - 수정 2: `uvicorn.Config(..., log_config=None, access_log=False)`로 기본 포매터를 더 이상 구성하지 않고, `setup_file_logging("gui")`가 연결한 루트 파일 로거를 그대로 사용합니다.
   - 기능 변경은 없으며 v2.3.0의 모든 기능(사양 추천, 원클릭 설치 마법사, Inno Setup 인스톨러)은 동일합니다.

2. **버전 표기 갱신**
   - `runtime/paths.py` `APP_VERSION = "2.3.1"`, `config/default_config.json`, `installer/setup.iss` `AppVersion "2.3.1"`, 프론트엔드 타이틀/버전 배지.

3. **회귀 테스트 추가 (`tests/test_v231_noconsole_logging.py`)**
   - `sys.stdout = None`, `sys.stderr = None` 상태에서 `uvicorn.Config(..., log_config=None, access_log=False)` 생성이 예외 없이 통과하는지 검증.
   - `launch_gui.pyw`가 `log_config=None`을 전달하고 `_ensure_std_streams()`를 정의·호출(로깅 설정 이전)하는지 소스/AST 검증.
   - `_ensure_std_streams()`가 `None` 스트림을 devnull 스트림으로 보정하는지 동작 검증.

## 배포 파일

- `ai-vtuber-tool-2.3.1.zip` (+ `.sha256`) — 포터블
- `AI-VTuber-Tool-Setup.exe` (+ `.sha256`) — Windows 인스톨러
