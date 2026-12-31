# Touka 本機小幫手：一行指令安裝（ADR-0329）
#
# 只從 GitHub 官方頁面（github.com/OtohaTouka/Touka 的 ToukaLocal/README.md）複製那一行指令。
# 這個檔由那一行的 sha256 鎖住；小幫手的檔案與 Python 由下面的 sha256 鎖住。
# 只用 Windows PowerShell 5.1 認得的語法。檔案是 UTF-8 含 BOM，5.1 才讀得懂中文。

param(
    [Parameter(Mandatory = $true)][string]$Commit,
    [Parameter(Mandatory = $true)][string]$WorkDir,
    [string]$ToukaFolder = '',
    [switch]$Autostart,
    [switch]$NoAutostart
)

if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') {
    Write-Host '沒有安裝：這台電腦的 PowerShell 在受限語言模式，請看小幫手 README 的疑難排解。'
    exit 1
}
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072
Add-Type -AssemblyName System.IO.Compression.FileSystem

# 釘住的 Python（官方安裝工具用的同一個 zip；禁令 69：上架滿 3 天才釘）
$PythonVersion = '3.14.10'
$PythonUrl = 'https://www.python.org/ftp/python/3.14.10/python-3.14.10-amd64.zip'
$PythonSha256 = 'CC28026A650970CC1570BB127312F1F9634EB67ABFE157AE6CA1ACBBC627D091'
$PythonReleased = '2026-10-25'
$PythonPinned = '2026-11-22'

$RawBase = 'https://raw.githubusercontent.com/OtohaTouka/Touka'
$MutexName = 'Local\ToukaLocalHelper'
$MaxPath = 259

# 用 scripts/local_helper_pins.py 產生；測試核對它和 ToukaLocal 的檔案一致
$HelperFiles = [ordered]@{
    '__main__.py' = '25FECD371DB4C644017D37CD8BB73B88112BAC3662996F1CB9E4924AF3929CBB'
    'manifest.json' = '07737E9480FA968ABBBA0FA57F4517C596A935674FAD44FEAE61A59AA6937E2A'
    'touka_local/__init__.py' = '01E3D18656A4B83F30BF71FE3ACF956ACFB60D813D329F408C4F6BD81A2648F0'
    'touka_local/acl.py' = '6BADB14E0EFA04E41B39BCA6AE72335F7831DD237AAE6B07EE9D7A76FB373FBA'
    'touka_local/app.py' = '130C89282FFF4DD1EB0FA4EEB272C8B7E3BCC771051613E63172D6F98AA66BF4'
    'touka_local/approval.py' = '59AA42D9C8EE3BDFC621A592836966AEFCD4FD0239F34C5373F90323A5EEE2A8'
    'touka_local/cage_api.py' = '09071DBCEDD977A1CD7210BEEDA3A3A0876CF21061A6CC07E93416E6F9A70BEC'
    'touka_local/cage_boot.py' = '6ECB74CF6820ADB4C8201A9C61473DA724086A8C813CB9D05F4157396FDDF2ED'
    'touka_local/cage_files.py' = '77D0562FE7D1A553F0C0FB7EC7FA5F927253B37C758A0A58F80E26A304E3BE37'
    'touka_local/cage_folder.py' = 'B09DD20B5CF085A09A65594ACFD386AB49E8FBE98C29191D0F6997D2E6DE1A57'
    'touka_local/cage_launch.py' = '00C4F85438A6D1E855322F789E2CD011ADFA69D4606FD29A31EF132BC5408AA0'
    'touka_local/cage_launch_api.py' = 'F7C8DB927857309AF0F9A4BCA86C15D896D3D36891CA926418061CB171ABEFED'
    'touka_local/cage_sweep.py' = '199397C3AC1B4357D66F788BE6355F99EDC6F88411688D6C9AB2AE3AF46B0E95'
    'touka_local/cage_sweep_api.py' = 'B890A5E82B1E0AC3623CC1116D19159EA3AACCDFBB7BBA9DCF4ED537282576CC'
    'touka_local/cage_watch.py' = '8329C704842C79E53C53E882D12B529AF4553442BCC4347EB0162C623D3B9AC0'
    'touka_local/cages.py' = 'DCFB2236DE7F525E9932F34E3FCC583BB4958354A02E95F93E3B56B845D21A56'
    'touka_local/connection.py' = '106F68E057D7DFA39C7079B4430AF84E84C5ACE1DC734C748AEBC42AA8FE21BA'
    'touka_local/display.py' = 'E55F95AA007E89887051A36B5ED8A62A8AD37E24E2BB670D3808004A83125206'
    'touka_local/errors.py' = 'BF8E1E0DB82C2AF461B851EC1125FEE93B25C0720F3C7372B43B9128A72F7473'
    'touka_local/exec_locations.py' = '759B8A1EADDF3B20A28822E67448AB789F7223C4C6F108FE9A7D116AB5925164'
    'touka_local/exec_records.py' = 'EF234184207547264725EB68E6F1EAE7558B11617945DA6C5CD0792F5313AAC0'
    'touka_local/executable_scan.py' = '8804FF53257504E3A80D0E55C79004975193CA1CFF9A703B7CC01FC6CC9544F2'
    'touka_local/floors.py' = '2FD11280F38A1195208BF1D88AAA4976C6945920780FCD6AF48139553C72944C'
    'touka_local/folder_panel.py' = 'F627B672033F5C376AD3DB2D78DFF3CEE54EFB037BF304E0CE07BE60211B05C1'
    'touka_local/folder_report.py' = 'D845D5DC49E4743B3106C9DD13793046DDEBF981D5943119595A875A52F6955C'
    'touka_local/folder_text.py' = '5C71C35E0B57424C2F3C6327A3B3AD0AC8C5E2DE826EB02B2F199CD8FC744763'
    'touka_local/fsops.py' = '2CA83472958D128EDEA4E6AEC66A3D47302A53DF1C5BE2D93FCF78F0F2568F55'
    'touka_local/git_files.py' = 'C6CF7BEFBD8398CB6191123CE29B0250085FF717EC76BA2CCDF4AED1AA573311'
    'touka_local/grants.py' = 'DD97C7636A47FD4E003DE0038A699427DE761F9388ADEF9C067F133A239D2C69'
    'touka_local/lease.py' = 'C48571B77D40ABB9EEAAE941395CB6F35C18603066077CF7621F4CB2BE53C919'
    'touka_local/lease_offer.py' = '0B94FF73BE621343162142AFC995CD3B5A99EBCE4FF5C0A539F48743FAFE65D4'
    'touka_local/lease_panel.py' = 'C24FDFA748C15BD081CC7C6AAA6520713AC00728171F93301C8D10B06F58D1F8'
    'touka_local/local_command.py' = '35A0938977D8A8166604334FD422A712409B93F6D6F8E3AEFD5509138C103C67'
    'touka_local/open_request.py' = 'CD814CBB9F39BA3B7CDDD12C0801D57061FD38D91E6EDC62712493345FB0B746'
    'touka_local/operations.py' = 'CB3A272D846F683F8714662237CCC19B87D68B67DC12BCF77CD4521E57DDABCC'
    'touka_local/paths.py' = 'E8FB0C9A6B6FC08E97AEDA7C090219F224CE1D4F6DC20273199D3826513DA950'
    'touka_local/presence.py' = '69E86D02E63030A9994B16537887995BED89D14ED7CB334D37981B3A0D25182D'
    'touka_local/programs_panel.py' = '0F1DBED44B848AE78FD55A661C0A92BD50493AE8159F727F9A395B1E143284CE'
    'touka_local/protocol.py' = '3685102996FABC22CF6174769560AD76139DB6E0E2589A47ACE5B3BA35EA4F7D'
    'touka_local/revoke.py' = 'C3715C520F4E61D7B6AFADD0B2A04A30DD93BAC152EEA5760C80FA2F8E3E3277'
    'touka_local/rollback.py' = 'C4410B00FF2A55262ECF627635ED7229433C265FF6CC502C5EF7752D5D52898B'
    'touka_local/rollback_panel.py' = '2A7208BBA51C9BE16C672D799DBA040F7CA9A6F927E219212AC636C3039314C9'
    'touka_local/rules.py' = '8B34E8E4A579B5B3F29C7DB0C81DFBF7A46703708E094F5A59EABE525484A5E6'
    'touka_local/run_jobs.py' = '44C8243C65265CF6C201D0E852C3BF786DBE6EF9C5C2AACCB87CCDE74A59D532'
    'touka_local/run_records.py' = 'F8835B06B7E5AFF059262F223CD4BCF794343C090E3E4CB7F548359E64196CDF'
    'touka_local/run_report.py' = '54F955634F6965E6674D50BAFE3E24A5AD8ECD9F5DB5AD9C6A638B734CE646C1'
    'touka_local/run_request.py' = 'A06DEED14802D31B602A9C1989F6482E0839FA3C3BF133DED42609B8110D603F'
    'touka_local/run_text.py' = '5BF8B76D46DBDC3FF071C30FF5443FB4D924D5073D37CA942037EAF865781266'
    'touka_local/run_until.py' = '6DA13EA124896359A894FD7BB1086E39CFB72E887CF3083130DDC88DA50D82FB'
    'touka_local/run_window.py' = '2934E6C9992B2489D806EA066EEA6107FBA44ED4A5B799BF5B5B69A864919972'
    'touka_local/runs.py' = '14005222FF8338AA75E2AB5971C6E6FCA19DA00276EC1EBA53C1E9E7E679B493'
    'touka_local/scan_window.py' = '5930F1289A54036D9EDD0EA0248D956D94E0B3F87547CECFE9478B3910244B3F'
    'touka_local/service.py' = 'C45294CFE51F7D85D2470AA32DCE94F58A1A6DCA884FFE1C219CDC74E47C6512'
    'touka_local/settings.py' = 'CEE562851E4CFF6B23F38DB386B5B524B4C155CDE0E74E96B6E1554B823D19FE'
    'touka_local/signing.py' = 'A3B578E5F20DC3D58F81FED43E72865D62A93BECA75CFD633A7DBC3C313FEA5E'
    'touka_local/starter_python.py' = 'CF23C44206F4FB2DF09740F9F7A5225E55F01A5E69ADA2DFD5C1742AD54800AD'
    'touka_local/touka_folder.py' = '21981B24964C6AE187FBC8BB931BCD13D20D3C8F7E6E24CDA81A0322FE3759AC'
    'touka_local/tray.py' = 'C9503F0FD9603D94E4774ED13EA008613EB0977282EC0C4D3B8C989FCE7ADAC0'
    'touka_local/update_choices.py' = 'ECF95D6A777345B8E964970ED6F85BD2008AF3C0F731202F2CA28E85041E433B'
    'touka_local/update_desk.py' = '316F68F805776B325ECF1EF6901352A7EE04F43DC738403D7FDEAEF32DC0BD36'
    'touka_local/update_panel.py' = '3D9CC4180D116C224CB65D225A9BB8236F74171C7537BEB911E4C7612ADB49BA'
    'touka_local/update_text.py' = '8512CFB8855BA8ED22D25C1679D32D8085987B05F1DB6DFE026DE6CD314FD9C7'
    'touka_local/updater.py' = '79A711D52A8CA0E52097795EE2A87D4285A8E8E8C2C699F7AAD65136F2B6813B'
    'touka_local/versions.py' = '9A1A8D8CA8EE37D9E6F36FCDE5D2718DE2744E1606434395CCD016ACAB4D29DB'
    'touka_local/view.py' = '675AB99F0BE058E0E5D54EDA8780E13E964E968DC2AB49D7C50B6002E5842771'
    'touka_local/watch_panel.py' = 'CFF3B18082F8F4D7A6F2E9C4ED58825328D37E72239FB3A8CC30CFBC0C547A71'
    'touka_local/widgets.py' = 'DEA4480171406B8B5A02CBB0DEF21CE774D03E0F8C5E0BEFF89C324158985CBC'
    'touka_local/winapi.py' = '4AC342EA4C988753510174011EDEF0A496CF17B8AF00BA8A04AF9144C130C707'
    'touka_local/workspace.py' = '90F855D6ECC6E0E73460A7E053B1B6DF5509CE548482194591BE44F329901515'
    'touka_local/workspace_text.py' = '09D7FC70294085246D381A040A28C4F454C586C125DF2EDEDAA3FB7E16F469D4'
    'touka_local/workspace_window.py' = 'F0F1FA87F5A8A6FDCD702E674E767150673F5109ECFD139C1485100694573D79'
    'install.py' = '9E6162FBB1B7B5F93575B7CF08473844A729CB9DA0833CF61C6F62287DF6201F'
}

$script:Staging = ''
$script:CleanWorkDir = ''

function Get-FullPath([string]$Path) {
    return (Get-Item -LiteralPath $Path -Force).FullName.TrimEnd('\')
}

function Test-SamePath([string]$A, [string]$B) {
    return [string]::Equals($A, $B, [StringComparison]::OrdinalIgnoreCase)
}

function Test-Link($Item) {
    return [bool]($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)
}

function Remove-Folder([string]$Path, [string]$Parent) {
    # 只刪這次建的、上一層對、本身不是連結的資料夾；.NET 的遞迴刪除不跟著連結走
    if (-not $Path -or -not (Test-Path -LiteralPath $Path)) { return }
    $item = Get-Item -LiteralPath $Path -Force
    if (Test-Link $item) { return }
    if (-not (Test-SamePath (Get-FullPath $item.Parent.FullName) $Parent)) { return }
    [IO.Directory]::Delete($item.FullName, $true)
}

function Remove-Leftovers {
    if ($script:Staging) {
        try { Remove-Folder $script:Staging $script:HelperDir } catch { Write-Host "暫存資料夾刪不掉，留在 $($script:Staging)" }
    }
    if ($script:CleanWorkDir) {
        try { Remove-Folder $script:CleanWorkDir $script:Temp } catch { Write-Host "暫存資料夾刪不掉，留在 $($script:CleanWorkDir)" }
    }
}

function Stop-Install([string]$Message) {
    Write-Host "沒有安裝：$Message"
    Remove-Leftovers
    exit 1
}

function Assert-WorkDir {
    # 一行指令建的暫存資料夾：上一層是 TEMP、名稱固定、不是連結、只有這個檔
    $script:Temp = Get-FullPath $env:TEMP
    $item = Get-Item -LiteralPath $WorkDir -Force
    if (-not $item.PSIsContainer) { Stop-Install '暫存資料夾不對' }
    if (Test-Link $item) { Stop-Install '暫存資料夾不能是連結' }
    if (-not (Test-SamePath (Get-FullPath $item.Parent.FullName) $script:Temp)) { Stop-Install '暫存資料夾不在 TEMP 裡' }
    if ($item.Name -cnotmatch '^touka-helper-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') { Stop-Install '暫存資料夾的名稱不對' }
    $full = Get-FullPath $item.FullName
    if (-not (Test-SamePath (Get-FullPath $PSCommandPath) (Get-FullPath (Join-Path $full 'install.ps1')))) { Stop-Install '安裝腳本不在暫存資料夾裡' }
    $names = @(Get-ChildItem -LiteralPath $full -Force | ForEach-Object { $_.Name })
    if ($names.Count -ne 1 -or $names[0] -ne 'install.ps1') { Stop-Install '暫存資料夾裡有別的檔案' }
    $script:CleanWorkDir = $full
}

function Test-HelperRunning {
    try {
        $mutex = [Threading.Mutex]::OpenExisting($MutexName)
        $mutex.Dispose()
        return $true
    } catch [Threading.WaitHandleCannotBeOpenedException] {
        return $false
    } catch [UnauthorizedAccessException] {
        return $true
    }
}

function Get-Verified([string]$Url, [string]$Target, [string]$Sha256) {
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Target
    $actual = (Get-FileHash -LiteralPath $Target -Algorithm SHA256).Hash
    if ($actual -ne $Sha256) {
        Remove-Item -LiteralPath $Target -Force
        Stop-Install "下載的檔案和預期不符：$Url"
    }
}

if ($Commit -cnotmatch '^[0-9a-f]{40}$') { Stop-Install 'commit 的格式不對' }
Assert-WorkDir

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { Stop-Install '請用一般的 PowerShell 執行，不要用系統管理員' }
$arch = $env:PROCESSOR_ARCHITECTURE
if ($env:PROCESSOR_ARCHITEW6432) { $arch = $env:PROCESSOR_ARCHITEW6432 }
if ($arch -ne 'AMD64') { Stop-Install '小幫手目前只支援 64 位元的 x64 電腦' }
if (Test-HelperRunning) { Stop-Install '小幫手正在執行：在小幫手主視窗按「結束小幫手」（舊版直接按右上角 ×），0.7.0 起也可以在右下角的小幫手圖示按右鍵選「結束小幫手」；看不到主視窗時，從桌面或 %LOCALAPPDATA%\ToukaLocal 開 ToukaLocal.cmd 叫出來，再貼一次' }

$script:HelperDir = Join-Path $env:LOCALAPPDATA 'ToukaLocal'
New-Item -ItemType Directory -Force -Path $script:HelperDir | Out-Null
$script:HelperDir = Get-FullPath $script:HelperDir
$script:Staging = Join-Path $script:HelperDir ('staging-' + [guid]::NewGuid())
$code = 1
# finally 在 Ctrl+C 與 exit 時也會跑，暫存不會留下
try {
New-Item -ItemType Directory -Path $script:Staging | Out-Null
try {
    Write-Host "下載 Python $PythonVersion（約 33 MB）……"
    $zip = Join-Path $script:Staging 'python.zip'
    Get-Verified $PythonUrl $zip $PythonSha256
    $stagedPython = Join-Path $script:Staging 'python'
    $archive = [IO.Compression.ZipFile]::OpenRead($zip)
    try {
        $longest = ($archive.Entries | ForEach-Object { $_.FullName.Length } | Measure-Object -Maximum).Maximum
    } finally {
        $archive.Dispose()
    }
    if (($stagedPython.Length + 1 + $longest) -gt $MaxPath) { Stop-Install '使用者資料夾的路徑太長，解不開 Python' }
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $stagedPython)
    Remove-Item -LiteralPath $zip -Force
    & (Join-Path $stagedPython 'python.exe') -I -S -c "import tkinter; r = tkinter.Tk(); r.withdraw(); print('Tk', r.tk.call('info', 'patchlevel')); r.destroy()"
    if ($LASTEXITCODE -ne 0) { Stop-Install 'Python 的自我檢查沒有通過（視窗元件載入不了）' }

    Write-Host '下載小幫手……'
    $source = Join-Path $script:Staging 'src'
    foreach ($relative in $HelperFiles.Keys) {
        $target = Join-Path $source ($relative -replace '/', '\')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Get-Verified "$RawBase/$Commit/ToukaLocal/$relative" $target $HelperFiles[$relative]
    }

    $python = Join-Path $script:HelperDir "python-$PythonVersion"
    $old = "$python.old-" + [guid]::NewGuid()
    $hadOld = Test-Path -LiteralPath $python
    if ($hadOld) {
        try { Rename-Item -LiteralPath $python -NewName (Split-Path -Leaf $old) } catch { Stop-Install "舊的 Python 正在使用，換不掉：$python" }
    }
    try {
        Move-Item -LiteralPath $stagedPython -Destination $python
    } catch {
        if ($hadOld) { Rename-Item -LiteralPath $old -NewName (Split-Path -Leaf $python) }
        Stop-Install "Python 搬不進去：$python"
    }
    if ($hadOld) {
        try { Remove-Folder $old $script:HelperDir } catch { Write-Host "舊的 Python 刪不掉，留在 $old" }
    }

    # 下載花了一段時間，這中間可能有人打開小幫手
    if (Test-HelperRunning) { Stop-Install '小幫手在安裝途中被打開了：請結束它，再貼一次' }
    $arguments = @('-I', '-S', (Join-Path $source 'install.py'))
    if ($ToukaFolder) {
        $folder = $ToukaFolder
        if ($folder.Length -gt 3) { $folder = $folder.TrimEnd('\') }
        $arguments += @('--touka-folder', $folder)
    }
    if ($Autostart) { $arguments += '--autostart' } elseif ($NoAutostart) { $arguments += '--no-autostart' }
    & (Join-Path $python 'python.exe') @arguments
    $code = $LASTEXITCODE
} catch {
    Stop-Install $_.Exception.Message
}
} finally {
    Remove-Leftovers
}
exit $code
