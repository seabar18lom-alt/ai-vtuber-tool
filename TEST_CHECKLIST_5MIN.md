# 5분 테스트 체크리스트 (v1.1 · 정상 2 · 예외 3)

- **작성일**: 2026-12-22 (KST)
- **기준 PC**: Windows 11 / RTX 3060 12GB / RAM 32GB / Python 3.11.9 / FFmpeg 설치됨

## 1. 원격 샌드박스에서 검증 완료한 항목 (Linux Python 3.11)
- [x] `requirements.txt` `edge-tts==7.4.2` 업그레이드 반영
- [x] **0바이트 캐시 재현→해결**: 0바이트 `.mp3`를 강제 생성한 뒤 `synthesize_speech()` 호출 → 오염 파일 삭제 + `.part` atomic rename + 실패 시 `fallback_browser=True` 확인
- [x] **`/api/check-env` 자기 포트 제외**: 실행 중인 자기 포트를 `FAIL`이 아닌 `OK(현재 실행 중인 서버 포트)`로 반환 확인
- [x] **Ollama 404 vs 미연결 구분**: HTTP 404 응답 시 `ollama pull qwen2.5:7b` 안내, 연결 실패 시 서버 미연결 안내 구분 확인
- [x] **보안 차단**: `/pack-assets/aki/brain.json` → **403 Forbidden**, `/api/packs/aki`에서 `api_key` 마스킹(`***SET***`), 외부 Origin WS 연결 차단 확인
- [x] **Stale 덮어쓰기 방지**: 대화 후 `PUT /api/packs/aki/memory`·`brain` 호출 시 기존 `history` 및 `daily_usage` 보존 확인
- [x] **파츠 중첩 폴더 2종**: `aki-live2d-parts-cut-common/`과 `aki-live2d-parts-cut/` 모두 자동 인식 + `_preview` 제외 확인
- [x] **SyntaxWarning 0건**: `python3 -W error::SyntaxWarning` 컴파일 통과

## 2. Windows 11 실기기에서 사용자가 확인할 5분 체크리스트

| 구분 | 시나리오 | 기대 결과 | 확인 |
|---|---|---|---|
| 준비 | `C:\ai-vtuber-tool`에 압축 해제 → `install.bat` 더블클릭 | `py -3.11` 인식 → `[성공]` 출력, 창 닫히지 않음 | ☐ |
| 준비 2 | (선택) Ollama 설치 + `ollama pull qwen2.5:7b` | `check_env.py`에서 `대상 모델 'qwen2.5:7b' 설치 확인` 표시 | ☐ |
| 정상 1 | `run.bat` → 브라우저에서 **"안녕 아키"** 입력 | Edge-TTS 7.4.2 아키 목소리 출력 + 실제 오디오 길이에 맞춰 입이 끝까지 움직임 | ☐ |
| 정상 2 | **🎤 말하기** 버튼으로 마이크 인사 (없으면 `run.bat --text`) | 음성 인식 후 응답·입 싱크 동작 | ☐ |
| 예외 1 | API 키 없이 `run.bat --no-api` 실행 | 로컬 Ollama(또는 오프라인)만으로 정상 응답 | ☐ |
| 예외 2 | 앱 내 **6. 환경 점검** 탭 열기 | 자기 서버 포트가 `[OK]`로 표시되고 앱이 멈추지 않음 | ☐ |
| 예외 3 | `parts/` 비운 상태 vs `aki-live2d-parts-cut-common.zip`(또는 `all.zip`) 해제 후 새로고침 | 비었을 때 경고 배너 + 벡터 폴백, 해제 후 실제 아키 파츠 자동 조립 | ☐ |
