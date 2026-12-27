# Release Notes — ai-vtuber-tool v3.0.1

- 날짜: 2026-12-28 (KST)
- 자산: `AI-Character-Studio-Portable-v3.0.1.zip` · `AI-Agent-Runtime-Portable-v3.0.1.zip` · `AI-VTuber-Tool-Setup-v3.0.1.exe` · `AI-Agent-Runtime-Setup-v3.0.1.exe` (+ 각 `.sha256`)

## 이번 버전의 핵심
1. **실행 시 자동 업데이트 (두 프로그램 모두)**
   - AI-Character-Studio 와 AI-Agent-Runtime 은 시작할 때 새 버전을 조용히 확인하고, 있으면 다운로드 → SHA-256 검증 → 적용 → 자동 재시작까지 진행합니다. (기본 `auto_apply: true`)
   - 최신이면 아무것도 하지 않습니다. 오프라인·타임아웃·해시 불일치·손상 ZIP·파일 잠김 시에는 현재 버전으로 정상 실행되며 상단 바에 이유를 표시합니다. 같은 버전 실패는 자동으로 반복하지 않고, '지금 업데이트'로 직접 다시 시도할 수 있습니다.
   - 설정(⚙️)의 업데이트 항목에서 `시작 시 확인` / `자동 적용` 을 끄고 켤 수 있습니다. 끈 상태에서는 새 버전 알림과 '지금 업데이트' 버튼만 보입니다.
   - 예전 버전이 `app_config.json` 에 저장해 둔 `auto_apply: false` 는 새 기본값(true)으로 한 번만 승계됩니다. v3.0.1에서 끄고 저장하면 그 선택은 계속 유지됩니다.
2. **구버전 프리셋의 `voice/voice.json` 누락으로 인한 손상 자동 복구**
   - 이전에 쓰던 `%LOCALAPPDATA%\AI-VTuber-Tool\Presets\aki` 에 `voice/voice.json` 등이 없어 "손상됨"으로 열리지 않던 문제를 고쳤습니다.
   - 실행기는 읽기 전용 폴백으로 바로 열고, Studio 는 세션을 열 때·프리셋을 열 때 빠진 파일만 내장 아키 템플릿으로 보충합니다. 설치 프로그램도 기존 aki 폴더에 빠진 `voice/voice.json`·`brain/brain.json`·`brain/character.json`·`memory/memory.json` 만 `onlyifdoesntexist` 로 채워 넣습니다. 사용자의 파츠·그림·설정·기존 파일은 절대 덮지 않습니다.
3. **Studio 자동 파츠 버튼 무반응 수정**
   - 상태줄을 `✂️ 자동 분할 → 슬롯 배치` 버튼 바로 아래로 옮기고, 실패한 이유를 상단 배너에도 함께 표시합니다.
   - 프리셋이 열리지 않는 상태에서 눌러도 "분할 실패: 열린 프리셋이 없습니다…"처럼 이유가 반드시 표시됩니다. 단일 전신 이미지처럼 시트 레이아웃을 알 수 없는 경우에도 "분할 실패: …"가 상태줄에 뜹니다.
4. **프리셋 카드 썸네일 그림 제거 (사용자 요청)**
   - Runtime 의 프리셋 카드와 Studio 의 프리셋 목록에서 썸네일 그림(및 🎭 플레이스홀더)을 표시하지 않습니다. 이름·배지·버튼만으로 간결하게 보입니다.
   - `thumbnail.png` 파일과 API 의 `thumbnail_url` 은 그대로 보존합니다.

## 업데이트 방법
- v3.0.0 설치 사용자: 새 설치 파일(`AI-VTuber-Tool-Setup-v3.0.1.exe` 또는 `AI-Agent-Runtime-Setup-v3.0.1.exe`)을 실행해 덮어 설치하거나, v3.0.1을 한 번 설치한 이후부터는 실행 시 자동 업데이트가 동작합니다.
- 포터블 ZIP 사용자: 압축을 풀어 기존 폴더에 덮어쓰면 `config/app_config.json`·프리셋·로그는 보존됩니다.
- 문의·버그: 이 Release 의 댓글 또는 저장소 Issues 에 남겨 주세요.
