; AI 버튜버 제작 툴 v3.0.2 — 통합(2프로그램) Inno Setup 6 인스톨러
; - 한 설치 파일로 완전히 별개인 두 프로그램을 각각 설치한다:
;     ① AI-Character-Studio.exe  → %LOCALAPPDATA%\Programs\AI-Character-Studio\
;     ② AI-Agent-Runtime.exe     → %LOCALAPPDATA%\Programs\AI-Agent-Runtime\
; - 관리자 권한 불필요 (PrivilegesRequired=lowest)
; - 시작 메뉴/바탕화면 바로가기 2개(프로그램별 폴더 분리)
; - 기본 프리셋 aki(실제 파츠 41장)를 %LOCALAPPDATA%\AI-VTuber-Tool\Presets\aki 에 안전 시드
;   (이미 있으면 덮어쓰지 않음 · uninsneveruninstall)
; - 제거 시 사용자 프리셋 폴더 Presets\ 는 절대 삭제하지 않고 보존한다.

#ifndef AppVersion
  #define AppVersion "3.0.2"
#endif

#ifndef StudioStageDir
  #define StudioStageDir "..\release_stage\studio"
#endif

#ifndef RuntimeStageDir
  #define RuntimeStageDir "..\release_stage\runtime"
#endif

#define MyAppName "AI 버튜버 제작 툴 v3 Suite"
#define StudioAppName "AI-Character-Studio"
#define RuntimeAppName "AI-Agent-Runtime"
#define MyAppPublisher "seabar18lom-alt"
#define MyAppURL "https://github.com/seabar18lom-alt/ai-vtuber-tool"
#define StudioDir "{localappdata}\Programs\AI-Character-Studio"
#define RuntimeDir "{localappdata}\Programs\AI-Agent-Runtime"
#define PresetsRoot "{localappdata}\AI-VTuber-Tool\Presets"

[Setup]
AppId={{B4A1E7F2-9D6C-4C8A-8F3B-2E91C5D7A302}
AppName={#MyAppName}
AppVersion={#AppVersion}
AppVerName={#MyAppName} v{#AppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={#StudioDir}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputBaseFilename=AI-VTuber-Tool-Setup-v{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={#StudioDir}\AI-Character-Studio.exe
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 AI-Character-Studio / AI-Agent-Runtime 바로가기 2개 만들기"; GroupDescription: "추가 바로가기:"

[Files]
Source: "{#StudioStageDir}\*"; DestDir: "{#StudioDir}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#RuntimeStageDir}\*"; DestDir: "{#RuntimeDir}"; Flags: ignoreversion recursesubdirs createallsubdirs
; 기본 프리셋 aki 안전 시드 — 사용자가 이미 만든/편집한 프리셋은 절대 덮어쓰지 않는다(onlyifdoesntexist, 제거 시에도 보존)
Source: "{#RuntimeStageDir}\seed\aki\*"; DestDir: "{#PresetsRoot}\aki"; Flags: onlyifdoesntexist uninsneveruninstall ignoreversion recursesubdirs createallsubdirs; Check: IsAkiPresetMissing
; v3.0.1: 기존 aki 프리셋에 빠진 파일만 보충(사용자 수정 파일은 onlyifdoesntexist 로 절대 덮지 않음)
Source: "{#RuntimeStageDir}\seed\aki\voice\voice.json"; DestDir: "{#PresetsRoot}\aki\voice"; Flags: onlyifdoesntexist uninsneveruninstall ignoreversion
Source: "{#RuntimeStageDir}\seed\aki\brain\brain.json"; DestDir: "{#PresetsRoot}\aki\brain"; Flags: onlyifdoesntexist uninsneveruninstall ignoreversion
Source: "{#RuntimeStageDir}\seed\aki\brain\character.json"; DestDir: "{#PresetsRoot}\aki\brain"; Flags: onlyifdoesntexist uninsneveruninstall ignoreversion
Source: "{#RuntimeStageDir}\seed\aki\memory\memory.json"; DestDir: "{#PresetsRoot}\aki\memory"; Flags: onlyifdoesntexist uninsneveruninstall ignoreversion
; v3.0.2: 기존 aki 프리셋에 있어도 빠진 appearance 자산(파츠 PNG 41장·rigging.json·appearance.json 등)만 보충
Source: "{#RuntimeStageDir}\seed\aki\appearance\*"; DestDir: "{#PresetsRoot}\aki\appearance"; Flags: onlyifdoesntexist uninsneveruninstall ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\AI-Character-Studio\AI-Character-Studio"; Filename: "{#StudioDir}\AI-Character-Studio.exe"; Comment: "모습·AI 제작용 툴 (도킹형 제작툴 + 그리기 워크벤치)"
Name: "{autoprograms}\AI-Agent-Runtime\AI-Agent-Runtime"; Filename: "{#RuntimeDir}\AI-Agent-Runtime.exe"; Comment: "만든 프리셋을 불러와 실행하는 초경량 실행기"
Name: "{autoprograms}\AI 버튜버 제작 툴 v3 제거"; Filename: "{uninstallexe}"
Name: "{autodesktop}\AI-Character-Studio"; Filename: "{#StudioDir}\AI-Character-Studio.exe"; Tasks: desktopicon
Name: "{autodesktop}\AI-Agent-Runtime"; Filename: "{#RuntimeDir}\AI-Agent-Runtime.exe"; Tasks: desktopicon

[Run]
Filename: "{#StudioDir}\AI-Character-Studio.exe"; Description: "AI-Character-Studio 지금 실행 (제작툴)"; Flags: nowait postinstall skipifsilent
Filename: "{#RuntimeDir}\AI-Agent-Runtime.exe"; Description: "AI-Agent-Runtime 지금 실행 (실행기)"; Flags: nowait postinstall skipifsilent unchecked

[UninstallDelete]
Type: files; Name: "{#StudioDir}\components.json"
Type: files; Name: "{#RuntimeDir}\components.json"
Type: filesandordirs; Name: "{#StudioDir}\logs"
Type: filesandordirs; Name: "{#RuntimeDir}\logs"
; 주의: %LOCALAPPDATA%\AI-VTuber-Tool\Presets 와 Runtime\workers(기억) 는 나열하지 않는다 → 제거 후에도 보존.

[Code]
function IsAkiPresetMissing(): Boolean;
begin
  Result := not FileExists(ExpandConstant('{#PresetsRoot}\aki\preset.json'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  StudioJson, RuntimeJson: String;
begin
  if CurStep = ssPostInstall then
  begin
    ForceDirectories(ExpandConstant('{#PresetsRoot}'));
    StudioJson :=
      '{' + #13#10 +
      '  "version": "{#AppVersion}",' + #13#10 +
      '  "product": "studio",' + #13#10 +
      '  "runtime": false,' + #13#10 +
      '  "studio": true' + #13#10 +
      '}' + #13#10;
    RuntimeJson :=
      '{' + #13#10 +
      '  "version": "{#AppVersion}",' + #13#10 +
      '  "product": "runtime",' + #13#10 +
      '  "runtime": true,' + #13#10 +
      '  "studio": false' + #13#10 +
      '}' + #13#10;
    SaveStringToFile(ExpandConstant('{#StudioDir}\components.json'), StudioJson, False);
    SaveStringToFile(ExpandConstant('{#RuntimeDir}\components.json'), RuntimeJson, False);
  end;
end;
