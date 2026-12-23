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
    'manifest.json' = 'C593C08E23A97C7C52FCAD8F51F93DEB2843F1A942A4394B3E5E2EF31E900332'
    'touka_local/__init__.py' = 'E52D5404FA11953AF15B7884C5784461EDD11611779C33361C1085DFD2543803'
    'touka_local/acl.py' = '6BADB14E0EFA04E41B39BCA6AE72335F7831DD237AAE6B07EE9D7A76FB373FBA'
    'touka_local/app.py' = 'C7C779A55DF1F0B2CAA5BE3BD6D8A4129A955E8AEB3F53AD9073188B242F1CD9'
    'touka_local/approval.py' = '59AA42D9C8EE3BDFC621A592836966AEFCD4FD0239F34C5373F90323A5EEE2A8'
    'touka_local/cage_api.py' = '9EDF41969CDAA9BE993C78A20B7EC7641C57AD773D0D87EBF637567B764C081A'
    'touka_local/cage_boot.py' = '6ECB74CF6820ADB4C8201A9C61473DA724086A8C813CB9D05F4157396FDDF2ED'
    'touka_local/cage_files.py' = '50A78BA241EFCFA9FEE6C950A758ECCF4CDBE9DECEEAB76BDBF6DEDFF08806D9'
    'touka_local/cage_folder.py' = '0B1385AAD625FDFAA3A439F744157BB5091D232FA750F2E011CACE9B5F0670C3'
    'touka_local/cage_launch.py' = '82D14EF569112CA57E7BCEF6A83974D190C660E20903C05B728197167C79A6F8'
    'touka_local/cage_launch_api.py' = 'F7C8DB927857309AF0F9A4BCA86C15D896D3D36891CA926418061CB171ABEFED'
    'touka_local/cage_sweep.py' = '199397C3AC1B4357D66F788BE6355F99EDC6F88411688D6C9AB2AE3AF46B0E95'
    'touka_local/cage_sweep_api.py' = 'B890A5E82B1E0AC3623CC1116D19159EA3AACCDFBB7BBA9DCF4ED537282576CC'
    'touka_local/cage_watch.py' = '8329C704842C79E53C53E882D12B529AF4553442BCC4347EB0162C623D3B9AC0'
    'touka_local/cages.py' = '4901BD8726437F09EC8EF771EC3BF1BD9998CB05F8D3C4CD848E9930EE793415'
    'touka_local/connection.py' = '1A3395FC2178B7B799448F6900DA12ED59C5AB8A3C574342FC8AC5A3D38B62BD'
    'touka_local/display.py' = 'E55F95AA007E89887051A36B5ED8A62A8AD37E24E2BB670D3808004A83125206'
    'touka_local/errors.py' = 'A74FC7445502B24932A724C4CD5CA37F736CD68B6D7D7D28AF1FAF618D602D0C'
    'touka_local/exec_locations.py' = '759B8A1EADDF3B20A28822E67448AB789F7223C4C6F108FE9A7D116AB5925164'
    'touka_local/exec_records.py' = '0E4F63043C190B3C0597AE53431DAE7C86D8E5233F6482923810EEDA5F951C4E'
    'touka_local/executable_scan.py' = '5C98872D55DB10C9FEE3B99BF77E5A476B4A9C2E91916CB5983BA5184D47F036'
    'touka_local/floors.py' = '2FD11280F38A1195208BF1D88AAA4976C6945920780FCD6AF48139553C72944C'
    'touka_local/folder_panel.py' = '0C47D6429712D59E21B1168399ABBD5D7645D37392973A6CC3952AE1722B3376'
    'touka_local/folder_report.py' = '031A66CFC3565E803490C092BA2F0819B514E40A75B6E859F5BECFD66CCF0356'
    'touka_local/folder_text.py' = '5C71C35E0B57424C2F3C6327A3B3AD0AC8C5E2DE826EB02B2F199CD8FC744763'
    'touka_local/fsops.py' = '8D1FE7F71A30316DB10EE807B44A5BB87B6EAA6D5B319C9015DB7EF9FAA84859'
    'touka_local/git_files.py' = 'C6CF7BEFBD8398CB6191123CE29B0250085FF717EC76BA2CCDF4AED1AA573311'
    'touka_local/grants.py' = '92132AF0BCF856CD7B15E30AB489D3BB5D78FC2C914408CAFCACA48D217918C1'
    'touka_local/lease.py' = 'AAD3FCB1D28A14F2DD66F735B480EB87FFC9774437F24975B49C1DB4FFCF7CDB'
    'touka_local/lease_panel.py' = '7406EBEBF5221921E764F4915E33F0E9FB5E5E69E4831CCEEBE821CBBB29412D'
    'touka_local/local_command.py' = '35A0938977D8A8166604334FD422A712409B93F6D6F8E3AEFD5509138C103C67'
    'touka_local/open_request.py' = 'B5CE78026F498134C6A3142E14730615C2821D44B5DA216BB9DF576D674DC0F7'
    'touka_local/operations.py' = 'BDACE03D7DA86327BDAF568BC2810488042BDF384E7201761AB4D7D28F5BB815'
    'touka_local/paths.py' = 'E8FB0C9A6B6FC08E97AEDA7C090219F224CE1D4F6DC20273199D3826513DA950'
    'touka_local/presence.py' = '69E86D02E63030A9994B16537887995BED89D14ED7CB334D37981B3A0D25182D'
    'touka_local/programs_panel.py' = '2137643671F59192563765506B11967A8473180A52575DD46E4EC7B3BADB7FE4'
    'touka_local/protocol.py' = '6E574344C6B3FF848624F29357364D8EF4A7F95A3D91D85CB40EE2231DBAB468'
    'touka_local/revoke.py' = '9A379BBA5F759C491C33AC6B3161D62FDC52F052B865D2A705515FEA699DDCAF'
    'touka_local/rollback.py' = 'C4410B00FF2A55262ECF627635ED7229433C265FF6CC502C5EF7752D5D52898B'
    'touka_local/rollback_panel.py' = '2A7208BBA51C9BE16C672D799DBA040F7CA9A6F927E219212AC636C3039314C9'
    'touka_local/rules.py' = 'F925721F9786A4A831D15B6846A7ECD2B544D01C14178F3736C764ACF059F6A2'
    'touka_local/run_jobs.py' = '3E15A9344856818D3B65718CB84D93EA8135DF26A41B7EEB3A348A0742C7A4B6'
    'touka_local/run_records.py' = 'FE29F4D7723AFFF39928EBB9560AC2FEAEA45CFB25030C5D22DD958120E308D0'
    'touka_local/run_report.py' = 'F5E22E943D2134F1044A1E760B88BB51E4B1E4EDEE7D9019E1678423FD4A0CE1'
    'touka_local/run_request.py' = 'D8E182680D23DE9FE4A205FFC09A181E90F733F2C5006E2807311813A640AC8D'
    'touka_local/run_text.py' = 'EBDEF74E1A881128286FB0893D89BE6E94061F39BD40937C5F5764C14CD8E6AF'
    'touka_local/run_until.py' = '6DA13EA124896359A894FD7BB1086E39CFB72E887CF3083130DDC88DA50D82FB'
    'touka_local/run_window.py' = '069B28F7A171B53EC83E5AA4DD8DC28C8B7A69E542A23A9D0F030EBE6DF862DD'
    'touka_local/runs.py' = 'E9679DAACD7B780FD39DC8CB8EECB55A3E164106586C3DB7626620A43C16CF76'
    'touka_local/service.py' = '6090A5D9D0034956F96D5C6C7E7FDAC05FDE68C3B1719F4EE4470DCB2DF08B9C'
    'touka_local/settings.py' = '7CB908082DD8DAA1D128F9EEFFB15F8B5888CA3266D7B4E46E94A7B23779453A'
    'touka_local/signing.py' = '34AC34F26313290997273C638C87A15206473CDAD83952E44A4A3EE26063495B'
    'touka_local/starter_python.py' = 'D02FE9D957AEEBD69A91EA05C3D868DC1A2080F4B0930131FD18677AAC82A558'
    'touka_local/touka_folder.py' = 'DB7070CD41320D5EA446FC0098D1C9170B2A63452939EA23E96483B143CDC697'
    'touka_local/tray.py' = 'C9503F0FD9603D94E4774ED13EA008613EB0977282EC0C4D3B8C989FCE7ADAC0'
    'touka_local/update_choices.py' = 'ECF95D6A777345B8E964970ED6F85BD2008AF3C0F731202F2CA28E85041E433B'
    'touka_local/update_desk.py' = '316F68F805776B325ECF1EF6901352A7EE04F43DC738403D7FDEAEF32DC0BD36'
    'touka_local/update_panel.py' = '3D9CC4180D116C224CB65D225A9BB8236F74171C7537BEB911E4C7612ADB49BA'
    'touka_local/update_text.py' = '8512CFB8855BA8ED22D25C1679D32D8085987B05F1DB6DFE026DE6CD314FD9C7'
    'touka_local/updater.py' = '79A711D52A8CA0E52097795EE2A87D4285A8E8E8C2C699F7AAD65136F2B6813B'
    'touka_local/versions.py' = '9A1A8D8CA8EE37D9E6F36FCDE5D2718DE2744E1606434395CCD016ACAB4D29DB'
    'touka_local/view.py' = '5531335F2EFAA369DC1B84D6EC316328F21CC0DD3F15A797D5DEE652B67F91A1'
    'touka_local/watch_panel.py' = 'CFF3B18082F8F4D7A6F2E9C4ED58825328D37E72239FB3A8CC30CFBC0C547A71'
    'touka_local/widgets.py' = 'C69ECAC253B736335244535CE67EADD80F8E5C6C503AD3FE02B265F0A1A69AFC'
    'touka_local/winapi.py' = '4AC342EA4C988753510174011EDEF0A496CF17B8AF00BA8A04AF9144C130C707'
    'install.py' = 'F1089468FF80086F713FC0DEBAA7B5C1FE6F09574C0BA7DF0A8761AF9690F3F1'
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
