# CHANGELOG — AI 버튜버 툴 v1.1 (감사 지적 10건 + C6/C7/C8/C10 + 단일 `.exe` 패키징 구조)

- **작성일**: 2026-12-22 (KST)
- **기준 버전**: `ai-vtuber-tool-v1.0.zip` (Drive ID `1oNzuwjpzyxnfxnQoPNxmwaNEj7PJ7iQY`)
- **감사 근거**: `ai-vtuber-tool-v1.0-AUDIT_REPORT.md` (ID `1QZUp8i_ICv2tu8hEqF_F5kGyLS4tOZQC`)

## 1. 필수 치명적 버그 수정 5건
1. **`requirements.txt:9`** — `edge-tts==7.0.0` → **`edge-tts==7.4.2`** 업그레이드 (Bing WebSocket 403 차단 해소).
2. **`runtime/tts_engine.py:21-68` + `runtime/frontend/app.js:35-58`** — TTS 0바이트 캐시 영구 무음 버그 수정: `.part` 임시 파일에 먼저 저장 → `st_size > 0` 검증 → `os.replace()` atomic rename, 예외/0바이트 시 즉시 삭제, 캐시 적중 시에도 크기 > 0 재확인, 프론트엔드 오디오 오류 시 브라우저 음성 폴백 보장.
3. **`runtime/server.py:121-130` + `check_env.py:239-247`** — `/api/check-env`에서 실행 중인 자기 서버 포트(`request.url.port` / `VTUBER_PORT`)를 `ignore_port_in_use=True`로 제외해 `FAIL` 오판 제거, `starlette.concurrency.run_in_threadpool`로 논블로킹 실행.
4. **`README.md` + `runtime/brain_router.py:165-182` + `check_env.py:280-303`** — README에 Ollama 설치 및 `ollama pull qwen2.5:7b`(약 4.7GB) 안내 명시, `brain_router.py`에서 HTTP 404(모델 미설치)와 서버 미연결 오류 분리 안내, `check_env.py`에서 대상 모델 설치 여부 확인 추가.
5. **`install.bat:12-43`** — `where python` 단독 확인 제거 → `py -3.11 --version` 우선 → `py -3.10` → 실제 `python -c` 버전 검증(Win11 Microsoft Store 스텁 차단) 후 `%PY_CMD%`로 실행, 실패 시 한국어 안내(순수 ASCII PowerShell UTF-8 출력) + `pause`.

## 2. 추가 품질·보안 수정 5건 + C6/C7/C8/C10
6. **`runtime/lipsync.py:24-75` + `runtime/frontend/avatar.js:76-143` + `runtime/frontend/app.js:35-58` + `runtime/frontend/obs.html`** — 실제 `<audio>`의 `duration`/`currentTime` 기준으로 비젬 타임라인을 스케일링·동기화(폴백 기본 속도도 음절당 180ms로 보정)하고 OBS에도 실제 `duration_ms` 브로드캐스트.
7. **`runtime/pack_loader.py:141-155` + `runtime/frontend/app.js:244-272`** — "두뇌 & 기억 저장" 전 최신 팩을 재조회하고, 서버 `save_pack_section`에서도 기존 `history`·`daily_usage`·마스킹된 `api_key`를 보존해 덮어쓰기 방지.
8. **`runtime/server.py:92-111, 255-263` + `runtime/pack_loader.py:45-53`** — `/pack-assets`를 전용 라우트로 교체해 `appearance/` 외(`brain.json` 등) 접근을 **403 Forbidden** 차단, `/api/packs/{id}`에서 `api_key`를 `***SET***`으로 마스킹, `/ws`에서 로컬 외 Origin 연결 차단(`1008`).
9. **`runtime/pack_loader.py:56-75` + `character-pack/aki/appearance/parts/.gitkeep`** — `aki-live2d-parts-cut-all.zip`(`aki-live2d-parts-cut/`)과 `common.zip`(`aki-live2d-parts-cut-common/`) 중첩 폴더 모두 자동 인식, `_preview/` PNG 집계 제외, 빈 `parts/.gitkeep` 동봉.
10. **`character-pack/aki/character.json:36` + `check_env.py:160, 175`** — `forbidden` 플레이스홀더(`"욕설예시"`, `"비속어예시"`) 제거(`[]`), `check_env.py`의 raw string 정리로 Python 3.12+ `SyntaxWarning` 0건.
- **추가 반영 (C6, C7, C8, C10)**:
  - **C6 (`runtime/run_helper.py:114-121`)**: `Ctrl+C`/종료 시 `finally`에서 자식 `uvicorn`을 `terminate()`/`wait()`/`kill()`로 정리.
  - **C7 (`runtime/run_helper.py:25-36`)**: 고정 1.5초 대기 대신 `/api/health` 200 폴링 후 브라우저 오픈.
  - **C8 (`check_env.py:165-169`)**: `core_required`에 `edge-tts`, `python-multipart`, `psutil` 포함.
  - **C10 (`run.bat:18-19`, `runtime/run_helper.py:67-68`, `runtime/setup_helper.py:27-28`)**: 자식 프로세스 `PYTHONIOENCODING=utf-8`, `PYTHONUTF8=1` 강제.

## 3. 콘솔 창 없는 단일 `.exe` 패키징 구조 포함
- `launch_gui.pyw`: `pywebview`(Windows 11 Edge WebView2) 기반 네이티브 창 진입점(창 닫으면 서버 자동 종료).
- `build_exe.spec`: PyInstaller `console=False` (`--noconsole`) 설정, `character-pack/`과 Ollama 모델은 `.exe` 외부 유지.
- `requirements-gui.txt` + `.github/workflows/build-windows-exe.yml` + `packaging/README_EXE_BUILD.md`.

## 4. 실제 테스트 결과 (원격 Linux Python 3.11)
- `python3 -W error::SyntaxWarning -m py_compile ...` → 경고/오류 0건 통과
- `tests/test_smoke.py` → 8개 회귀/보안/기능 시나리오 전부 통과 (`ALL v1.1 REGRESSION & SMOKE TESTS PASSED!`):
  - `/api/check-env` 자기 포트 제외(`OK`)
  - 0바이트 캐시 오염 파일 자동 삭제 및 폴백
  - Ollama HTTP 404(`ollama pull`) vs 서버 미연결(`ConnectError`) 구분
  - 8,688ms 오디오 길이 기준 비젬 타임라인 스케일링
  - `/pack-assets/aki/brain.json` 403 차단, `api_key` 마스킹, 외부 Origin WS 차단
  - Stale `history`/`daily_usage` 덮어쓰기 방지
  - 중첩 폴더 `aki-live2d-parts-cut/` 인식 및 `_preview/` 제외
- `install.bat`·`run.bat` 순수 ASCII + CRLF 바이트 검증 통과

## 5. Windows 11 실기기 미검증 항목
- `install.bat`의 `py -3.11` / Microsoft Store 스텁 회피 및 PowerShell UTF-8 한국어 출력 실제 실행
- `edge-tts==7.4.2` 실제 Windows 네트워크 합성 음질 및 브라우저 `<audio>` 재생·립싱크 체감
- RTX 3060 `nvidia-smi` 인식, 로컬 Ollama `qwen2.5:7b` 실대화 속도, Razer Seiren V3 마이크 입력, OBS 투명 배경
- `pyinstaller --clean build_exe.spec`으로 생성한 `AI-VTuber-Tool.exe`의 Windows 11 네이티브 창 실행

## 6. 단일 `.exe` 외부 경로 보정 (GitHub Actions 빌드 직후)
- `runtime/pack_loader.py`, `runtime/tts_engine.py`, `check_env.py` — PyInstaller 단일 파일 `.exe`로 실행하면 `__file__`이 임시 압축 해제 폴더(`_MEIPASS`)를 가리켜 외부 `character-pack/`·`logs/`를 찾지 못하던 문제를 수정. `sys.frozen`이면 `.exe`가 있는 폴더를 `ROOT_DIR`로 사용합니다(소스 실행·CI 테스트 동작은 그대로).
- `check_env.py` — 번들 `.exe` 실행 시 `.venv`·고정 패키지 점검 항목은 "단일 .exe 내장"으로 OK 표시해 환경 점검 탭이 `FAIL`로 보이지 않게 처리.
