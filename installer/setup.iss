; AI 버튜버 제작 툴 — Inno Setup 6 Windows 정식 인스톨러 스크립트 (v2.3.0)
; - 관리자 권한 불필요 (PrivilegesRequired=lowest, %LOCALAPPDATA%\Programs\AI-VTuber-Tool 기본 설치)
; - 구성 요소 선택: runtime(필수: 에이전트 실행기) / studio(선택: AI 생성 스튜디오)
; - 설치 완료 시 {app}\components.json 자동 기록

#ifndef AppVersion
  #define AppVersion "2.3.0"
#endif

#ifndef StageDir
  #define StageDir "..\release_stage\ai-vtuber-tool"
#endif

#define MyAppName "AI 버튜버 제작 툴"
#define MyAppExeName "AI-VTuber-Tool.exe"
#define MyAppPublisher "seabar18lom-alt"
#define MyAppURL "https://github.com/seabar18lom-alt/ai-vtuber-tool"

[Setup]
AppId={{B4A1E7F2-9D6C-4C8A-8F3B-2E91C5D7A301}
AppName={#MyAppName}
AppVersion={#AppVersion}
AppVerName={#MyAppName} v{#AppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={localappdata}\Programs\AI-VTuber-Tool
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputBaseFilename=AI-VTuber-Tool-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Types]
Name: "full"; Description: "전체 설치 (에이전트 실행기 + AI 생성 스튜디오)"
Name: "compact"; Description: "에이전트 실행기 전용 (경량 설치)"
Name: "custom"; Description: "사용자 지정 설치"; Flags: iscustom

[Components]
Name: "runtime"; Description: "에이전트 실행기 (기본 · 홈 런처, 헤드리스/버튜버 실행, 자동 실행)"; Types: full compact custom; Flags: fixed
Name: "studio"; Description: "AI 생성 스튜디오 (선택 · 드로잉 에디터, PSD 준비, 외부 자동 리깅/분할 연동)"; Types: full

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 바로가기 만들기"; GroupDescription: "추가 바로가기:"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Components: runtime

[Icons]
Name: "{autoprograms}\{#MyAppName}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\{#MyAppName}\{#MyAppName} 제거"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{#MyAppName} 지금 실행"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\components.json"

[Code]
procedure CurStepChanged(CurStep: TSetupStep);
var
  StudioFlag: String;
  JsonContent: String;
begin
  if CurStep = ssPostInstall then
  begin
    if WizardIsComponentSelected('studio') then
      StudioFlag := 'true'
    else
      StudioFlag := 'false';
    JsonContent :=
      '{' + #13#10 +
      '  "version": "{#AppVersion}",' + #13#10 +
      '  "runtime": true,' + #13#10 +
      '  "studio": ' + StudioFlag + #13#10 +
      '}' + #13#10;
    SaveStringToFile(ExpandConstant('{app}\components.json'), JsonContent, False);
  end;
end;
