# CHANGELOG — AI 버튜버 제작 툴 v2.0.1 (2026-12-26)

기준 버전: `v2.0.0`

## 패치 내역

1. **Windows 단위 테스트 파일 잠금(`WinError 32`) 수정 (`tests/test_v200_features.py`)**
   - `test_file_logging_and_recent_log_read`에서 `setup_file_logging()`이 루트 로거에 붙인 임시 `logging.FileHandler`를 `try/finally` 블록에서 명시적으로 `removeHandler()` 및 `close()` 처리해 Windows `TemporaryDirectory` 정리 시 발생하던 `WinError 32`를 해소했습니다.

2. **GitHub Actions CI 테스트 실패 즉시 차단 강화 (`.github/workflows/build-windows-exe.yml`)**
   - PowerShell(`pwsh`) 단일 스텝에서 두 명령이 연속 실행될 때 첫 번째 명령 실패가 묻히지 않도록 `unittest discover`와 `test_smoke.py`를 별도 스텝으로 분리하고, 각 네이티브 명령 직후 `if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`를 추가해 테스트나 빌드 실패 시 Release 발행을 즉시 차단합니다.

3. **버전 동기화 (`2.0.1`)**
   - `runtime/paths.py` (`APP_VERSION = "2.0.1"`), `config/default_config.json`, `runtime/frontend/index.html` 및 관련 단위 테스트 버전 계약을 `2.0.1`로 갱신했습니다.
