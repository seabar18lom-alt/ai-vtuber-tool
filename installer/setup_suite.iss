; AI 버튜버 제작 툴 v3.0.3 — 통합(2프로그램) Inno Setup 6 인스톨러
; - 한 설치 파일로 완전히 별개인 두 프로그램을 각각 설치한다:
;     ① AI-Character-Studio.exe  → %LOCALAPPDATA%\Programs\AI-Character-Studio\
;     ② AI-Agent-Runtime.exe     → %LOCALAPPDATA%\Programs\AI-Agent-Runtime\
; - 관리자 권한 불필요 (PrivilegesRequired=lowest)
; - 시작 메뉴/바탕화면 바로가기 2개(프로그램별 폴더 분리)
; - 기본 프리셋 aki(실제 파츠 41장)를 %LOCALAPPDATA%\AI-VTuber-Tool\Presets\aki 에 안전 시드
;   (이미 있으면 덮어쓰지 않음 · uninsneveruninstall)
; - v3.0.2: settings.json 에 커스텀 presets_dir 가 있으면 그 폴더의 aki 에도 빠진 시드 파일만 보충
; - 제거 시 사용자 프리셋 폴더 Presets\ 는 절대 삭제하지 않고 보존한다.

#ifndef AppVersion
  #define AppVersion "3.0.3"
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

// v3.0.2: settings.json 의 커스텀 presets_dir(예: Programs\AI-VTuber-Tool\agent-presets)에도
// 시드의 빠진 파일만 보충한다(사용자 파일·설정 덮지 않음). JSON 파싱은 presets_dir 문자열 추출만 한다.
function IsJsonWs(C: Char): Boolean;
begin
  Result := (C = ' ') or (C = #9) or (C = #13) or (C = #10);
end;

function UnescapeJsonPath(const S: String): String;
var
  I: Integer;
  C: Char;
begin
  Result := '';
  I := 1;
  while I <= Length(S) do
  begin
    C := S[I];
    if (C = '\') and (I < Length(S)) then
    begin
      Inc(I);
      C := S[I];
      if C = 'n' then Result := Result + #10
      else if C = 'r' then Result := Result + #13
      else if C = 't' then Result := Result + #9
      else Result := Result + C;
    end
    else
      Result := Result + C;
    Inc(I);
  end;
end;

function Utf8ToUnicode(const S: AnsiString): String;
var
  I, N, Code: Integer;
  B: Byte;
begin
  Result := '';
  N := Length(S);
  I := 1;
  while I <= N do
  begin
    B := Ord(S[I]);
    if B < $80 then
    begin
      Result := Result + Chr(B);
      I := I + 1;
    end
    else if (B and $E0) = $C0 then
    begin
      if I + 1 > N then Exit;
      Code := ((B and $1F) shl 6) or (Ord(S[I + 1]) and $3F);
      Result := Result + Chr(Code);
      I := I + 2;
    end
    else if (B and $F0) = $E0 then
    begin
      if I + 2 > N then Exit;
      Code := ((B and $0F) shl 12) or ((Ord(S[I + 1]) and $3F) shl 6) or (Ord(S[I + 2]) and $3F);
      Result := Result + Chr(Code);
      I := I + 3;
    end
    else if (B and $F8) = $F0 then
    begin
      if I + 3 > N then Exit;
      Code := ((B and $07) shl 18) or ((Ord(S[I + 1]) and $3F) shl 12) or ((Ord(S[I + 2]) and $3F) shl 6) or (Ord(S[I + 3]) and $3F);
      Code := Code - $10000;
      Result := Result + Chr($D800 + (Code shr 10)) + Chr($DC00 + (Code and $3FF));
      I := I + 4;
    end
    else
    begin
      Result := Result + Chr(B);
      I := I + 1;
    end;
  end;
end;

function ReadCustomPresetsDir(): String;
var
  SettingsPath, Text, Key: String;
  Raw: AnsiString;
  P, Q: Integer;
begin
  Result := '';
  SettingsPath := ExpandConstant('{localappdata}\AI-VTuber-Tool\settings.json');
  if not FileExists(SettingsPath) then Exit;
  if not LoadStringFromFile(SettingsPath, Raw) then Exit;
  Text := Utf8ToUnicode(Raw);
  Key := '"presets_dir"';
  P := Pos(Key, Text);
  if P <= 0 then Exit;
  P := P + Length(Key);
  while (P <= Length(Text)) and IsJsonWs(Text[P]) do Inc(P);
  if (P > Length(Text)) or (Text[P] <> ':') then Exit;
  Inc(P);
  while (P <= Length(Text)) and IsJsonWs(Text[P]) do Inc(P);
  if (P > Length(Text)) or (Text[P] <> '"') then Exit;
  Inc(P);
  Q := P;
  while Q <= Length(Text) do
  begin
    if Text[Q] = '"' then Break;
    if (Text[Q] = '\') and (Q < Length(Text)) then Inc(Q);
    Inc(Q);
  end;
  if (Q > Length(Text)) or (Text[Q] <> '"') then Exit;
  Result := Trim(UnescapeJsonPath(Copy(Text, P, Q - P)));
end;

procedure CopyMissingTree(const SrcDir, DstDir: String);
var
  FindRec: TFindRec;
  SrcPath, DstPath: String;
begin
  if not DirExists(SrcDir) then Exit;
  if not ForceDirectories(DstDir) then Exit;
  if FindFirst(AddBackslash(SrcDir) + '*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
        begin
          SrcPath := AddBackslash(SrcDir) + FindRec.Name;
          DstPath := AddBackslash(DstDir) + FindRec.Name;
          if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
          begin
            if FindRec.Name <> '_preview' then
              CopyMissingTree(SrcPath, DstPath);
          end
          else if not FileExists(DstPath) then
            FileCopy(SrcPath, DstPath, False);
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

procedure BackfillCustomPresetsDir();
var
  CustomDir, SeedAki, DefaultRoot: String;
begin
  CustomDir := ReadCustomPresetsDir();
  if CustomDir = '' then Exit;
  CustomDir := RemoveBackslashUnlessRoot(CustomDir);
  DefaultRoot := ExpandConstant('{#PresetsRoot}');
  if Lowercase(CustomDir) = Lowercase(DefaultRoot) then Exit;
  SeedAki := ExpandConstant('{#RuntimeDir}\seed\aki');
  if not DirExists(SeedAki) then Exit;
  CopyMissingTree(SeedAki, AddBackslash(CustomDir) + 'aki');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  StudioJson, RuntimeJson: String;
begin
  if CurStep = ssPostInstall then
  begin
    ForceDirectories(ExpandConstant('{#PresetsRoot}'));
    BackfillCustomPresetsDir();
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
