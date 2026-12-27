# THIRD PARTY NOTICES — ai-vtuber-tool v3.1.0

이 저장소는 아래 오픈소스 생태계의 아이디어·규격·도구를 참고하거나 선택적 외부 프로세스로 연동한다.
`ai-vtuber-tool` 자체의 소스 코드에는 제3자 프로젝트의 코드를 직접 복사한 부분이 없다(설계·규격 참고).

## 반드시 알아 둘 사항 — Live2D Cubism Core 미번들
- 이 프로그램은 **Live2D Cubism Core(`Live2DCubismCore.dll` 등)를 포함·배포하지 않는다.**
- `.moc3` 내보내기는 선택 사항이며, `.moc3`를 재생하려면 사용자가 Live2D Inc. 와 별도로 Cubism SDK 라이선스·출판 허락(Expandable Application 조건 포함)을 직접 확인·동의해야 한다.
- 실행기(`AI-Agent-Runtime.exe`)의 기본 재생은 Live2D 와 무관한 자체 2D 파츠 렌더러(`parts2d`)이며 Live2D 약관의 적용을 받지 않는다.

## 선택적 외부 프로세스로만 연동(번들하지 않음 · 별도 라이선스)
| 프로그램 | 라이선스 | 용도 | 비고 |
|---|---|---|---|
| **psd2live** (tsunehimatoi/psd2live) | GPL-3.0 (앱) / MIT (RigIR·p2l-runtime) | Studio 의 Live2D 자동 리깅 외부 CLI 브리지 | 설치 패키지에 포함하지 않으며, 사용자가 설치·지정한 경우에만 `shell=False` 별도 프로세스로 호출한다. |
| **live2d-from-image** (shino369) | MIT | 이미지 → PSD → `.moc3` 파이프라인 외부 스킬 | 미포함. 선택 설치 항목으로만 안내. |
| **Krita** (KDE) | GPL-3.0 | 외부 그림툴 PSD 자동 감시 연동 / 'Krita로 열기' | 미포함. 감지된 설치 경로에서만 실행. |
| **Clip Studio Paint** (CELSYS) | 독점 | 외부 그림툴 PSD 자동 감시 연동 / 'Clip Studio로 열기' | 미포함. 사용자가 보유한 앱을 감지된 경우에만 실행. |
| **Ollama** | MIT | 공유 LLM 서버(11434) | 미포함. 실행기·스튜디오는 HTTP 로만 연결. |
| **GPT-SoVITS** | MIT | 공유 TTS 서버(9880) | 미포함. 선택 설치 항목. |
| **Git for Windows / Node.js / uv / Java LTS / FFmpeg** | 각 라이선스 | 설치 마법사의 화이트리스트 선택 항목 | 사용자 동의(외부 오픈소스 체크 2종) 후 winget/공식 배포처에서만 설치. |

## Python·런타임 의존 라이브러리(패키지로 설치됨, 각 라이선스 준수)
- FastAPI (MIT) · Starlette (BSD-3-Clause) · Uvicorn (BSD-3-Clause) · Pydantic (MIT) · httpx (BSD-3-Clause)
- Pillow (HPND) · psutil (BSD-3-Clause) · edge-tts (LGPL-3.0) · numpy (BSD-3-Clause, 선택 의존)
- pywebview (BSD-3-Clause) · python-multipart (Apache-2.0) · websockets (BSD-3-Clause)
- PyInstaller (GPL-2.0 with bootloader exception — 빌드 도구로만 사용, 산출물에는 bootloader 예외 적용)

## 설계·규격 참고(코드 미사용)
- Open-LLM-VTuber (MIT), AIRI (MIT), Inochi2D (BSD-2-Clause), StandRig (Apache-2.0), zeikar/iki (MIT), MangoLion/pelmentor stretchystudio (MIT), woora (MIT), See-through (Apache-2.0), miniPaint (MIT), libmypaint (ISC 계열), litliv-dev/player (Apache-2.0), VTube Studio·veadotube mini·VRoid Studio(참고만, 독점)
- 자세한 조사 근거: `work/vtuber-studio-research-2026-12-27.md` (저장소 밖 작업 문서)
