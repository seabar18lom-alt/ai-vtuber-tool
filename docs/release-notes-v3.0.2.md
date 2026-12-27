# Release Notes — ai-vtuber-tool v3.0.2

- 날짜: 2026-12-28 (KST)
- 자산: `AI-Character-Studio-Portable-v3.0.2.zip` · `AI-Agent-Runtime-Portable-v3.0.2.zip` · `AI-VTuber-Tool-Setup-v3.0.2.exe` · `AI-Agent-Runtime-Setup-v3.0.2.exe` (+ 각 `.sha256`)

## 이번 버전의 핵심
1. **구버전 `Presets\aki` 의 파츠 누락(0장 대체 그림) 근본 수정**
   - v3.0.1 은 구버전 프리셋에서 빠진 `voice/voice.json` 등 참조 파일만 복구했고, `appearance/`(파츠 PNG 41장·`rigging.json`·`appearance.json`)는 복구하지 않아 덮어 설치 후에도 아키가 대체 그림으로 떴습니다.
   - 이제 `repair_preset_folder()` 가 기본 프리셋 `aki` 의 시드 `appearance/` 중 **대상 프리셋에 없는 파일만** 복사해 보충합니다. 이미 있는 사용자 파츠·`rigging.json`·`appearance.json` 설정은 절대 덮지 않고(멱등), 복구 결과는 `appearance:41` 형식으로 기록되며 `manifest["files"]` 해시 목록도 갱신됩니다.
   - Runtime 은 계속 읽기 전용 계약(`allow_write=False`)으로 아무것도 쓰지 않습니다. 시드가 없거나 쓰기 불가여도 조용히 건너뛰고 프리셋은 정상 열립니다.
2. **Studio 작업 사본까지 최신화**
   - Studio 세션·열기에서 저장본을 복구한 뒤, 이전 버전에서 이미 열어 둔 빈 작업 사본(`.studio-work/aki`)이 남아 있으면 복구된 저장본에서 다시 엽니다. 저장하지 않은 변경이 있는 작업 사본은 편집을 보존한 채 빠진 appearance 파일만 보충합니다.
   - 세션 카드와 열기 응답의 파츠 경고·목록(`parts_status`)이 복구 직후 상태(41장·`has_cut_pack=True`·경고 없음)로 갱신되어 상단의 "파츠 PNG가 없습니다 (PNG 0장)" 경고가 사라지고 정상 파츠 아키가 렌더됩니다.
3. **설치 프로그램 2종에도 appearance 보충 추가**
   - 통합 설치(`AI-VTuber-Tool-Setup-v3.0.2.exe`)와 Runtime 단독 설치(`AI-Agent-Runtime-Setup-v3.0.2.exe`) 모두 기존 `Presets\aki` 폴더가 있어도 빠진 `seed\aki\appearance\*` 파일만 `onlyifdoesntexist` 로 보충합니다. 사용자 수정 파일은 덮지 않으며 제거 시 `Presets\` 는 보존됩니다.
   - **커스텀 `presets_dir` 사용자**: `settings.json` 의 `presets_dir` 가 기본 `%LOCALAPPDATA%\AI-VTuber-Tool\Presets` 가 아니라 `%LOCALAPPDATA%\Programs\AI-VTuber-Tool\agent-presets` 처럼 바꿔 둔 폴더여도, Studio 를 열기만 하면 그 폴더의 `aki\appearance` 가 자동 복구됩니다. 설치 프로그램도 `settings.json` 의 `presets_dir` 를 읽어 그 폴더의 `aki` 에 설치된 시드 중 빠진 파일만 복사해 보충합니다.
4. **나머지는 v3.0.1 과 동일**
   - 실행 시 자동 업데이트(Studio·Runtime), 구버전 참조 파일 자동 복구, Studio 자동 파츠 상태줄 수정, 프리셋 카드/목록 썸네일 그림 제거, 2분리(Studio + Runtime) 구조와 그리기 워크벤치·PSD 감시·Live2D 파이프라인을 그대로 유지합니다.

## 업데이트 방법
- v3.0.1 설치 사용자: v3.0.1 의 실행 시 자동 업데이트로 v3.0.2 가 자동 적용되거나, 새 설치 파일(`AI-VTuber-Tool-Setup-v3.0.2.exe` 또는 `AI-Agent-Runtime-Setup-v3.0.2.exe`)을 실행해 덮어 설치하면 됩니다. 덮어 설치 후 Studio 또는 Runtime 을 여는 것만으로 기존 `Presets\aki` 의 빠진 파츠가 자동 복구됩니다.
- 포터블 ZIP 사용자: 압축을 풀어 기존 폴더에 덮어쓰면 `config/app_config.json`·프리셋·로그는 보존됩니다.
- 문의·버그: 이 Release 의 댓글 또는 저장소 Issues 에 남겨 주세요.
