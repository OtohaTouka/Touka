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
    'manifest.json' = 'A76064E1D77357E8ADF5D6B36F7B38B596522D3BEFADA0D323BD281D49B605FD'
    'touka_local/__init__.py' = 'DF79B819AE886C12E893CFB05E044E58E96E42BD40B7227A479CC61224C248F4'
    'touka_local/acl.py' = '6BADB14E0EFA04E41B39BCA6AE72335F7831DD237AAE6B07EE9D7A76FB373FBA'
    'touka_local/app.py' = '77193AFC30BA49796F581383364F38156A8FB7F9B42442262CE3691C6D3AB273'
    'touka_local/approval.py' = '59AA42D9C8EE3BDFC621A592836966AEFCD4FD0239F34C5373F90323A5EEE2A8'
    'touka_local/cage_api.py' = '9EDF41969CDAA9BE993C78A20B7EC7641C57AD773D0D87EBF637567B764C081A'
    'touka_local/cage_boot.py' = '6ECB74CF6820ADB4C8201A9C61473DA724086A8C813CB9D05F4157396FDDF2ED'
    'touka_local/cage_files.py' = '50A78BA241EFCFA9FEE6C950A758ECCF4CDBE9DECEEAB76BDBF6DEDFF08806D9'
    'touka_local/cage_folder.py' = '0B1385AAD625FDFAA3A439F744157BB5091D232FA750F2E011CACE9B5F0670C3'
    'touka_local/cage_launch.py' = '4C795A2E105F0CAA04EF3924E8BF274EFA63111C55BE35233EA557BFC99EFCCD'
    'touka_local/cage_launch_api.py' = 'F7C8DB927857309AF0F9A4BCA86C15D896D3D36891CA926418061CB171ABEFED'
    'touka_local/cage_sweep.py' = '199397C3AC1B4357D66F788BE6355F99EDC6F88411688D6C9AB2AE3AF46B0E95'
    'touka_local/cage_sweep_api.py' = 'B890A5E82B1E0AC3623CC1116D19159EA3AACCDFBB7BBA9DCF4ED537282576CC'
    'touka_local/cage_watch.py' = '8329C704842C79E53C53E882D12B529AF4553442BCC4347EB0162C623D3B9AC0'
    'touka_local/cages.py' = 'DEF4E3096B284BBF4C8523A3FC8C4C9DF1AACA553EAF516AE1B0C305F1634A55'
    'touka_local/connection.py' = '7AA1B387009279CEF3F03343678C23540D87445616114281DF23B635236C163D'
    'touka_local/display.py' = 'E55F95AA007E89887051A36B5ED8A62A8AD37E24E2BB670D3808004A83125206'
    'touka_local/errors.py' = 'A74FC7445502B24932A724C4CD5CA37F736CD68B6D7D7D28AF1FAF618D602D0C'
    'touka_local/exec_locations.py' = '759B8A1EADDF3B20A28822E67448AB789F7223C4C6F108FE9A7D116AB5925164'
    'touka_local/exec_records.py' = 'F874CA6475714BE630C57D273D6BD30FBA2D0AB81F0C31CFC50973EC518FAD28'
    'touka_local/executable_scan.py' = '5C98872D55DB10C9FEE3B99BF77E5A476B4A9C2E91916CB5983BA5184D47F036'
    'touka_local/floors.py' = '2FD11280F38A1195208BF1D88AAA4976C6945920780FCD6AF48139553C72944C'
    'touka_local/folder_panel.py' = 'F627B672033F5C376AD3DB2D78DFF3CEE54EFB037BF304E0CE07BE60211B05C1'
    'touka_local/folder_report.py' = '62D4B5EBFFCADCFBA696CD9B0E8F07DB443BFEAF66F85FB0504D3D42BC7E5D54'
    'touka_local/folder_text.py' = '5C71C35E0B57424C2F3C6327A3B3AD0AC8C5E2DE826EB02B2F199CD8FC744763'
    'touka_local/fsops.py' = '8D1FE7F71A30316DB10EE807B44A5BB87B6EAA6D5B319C9015DB7EF9FAA84859'
    'touka_local/git_files.py' = 'C6CF7BEFBD8398CB6191123CE29B0250085FF717EC76BA2CCDF4AED1AA573311'
    'touka_local/grants.py' = 'C9466760BCECF5B8180D7F2DF84B0737D1162A451E4FA4843F5262CFA1272C9C'
    'touka_local/lease.py' = 'AAD3FCB1D28A14F2DD66F735B480EB87FFC9774437F24975B49C1DB4FFCF7CDB'
    'touka_local/lease_panel.py' = 'C9D91DE8AD708AF69ABDD6A42D91ED839D453152A5ECF702CBCD13659E73A801'
    'touka_local/local_command.py' = '35A0938977D8A8166604334FD422A712409B93F6D6F8E3AEFD5509138C103C67'
    'touka_local/open_request.py' = '4991A9462B3CA76F377A78D2AC1ECE0CD8CD02D815B1CFE9EEA6577C6BD93448'
    'touka_local/operations.py' = 'BDACE03D7DA86327BDAF568BC2810488042BDF384E7201761AB4D7D28F5BB815'
    'touka_local/paths.py' = 'E8FB0C9A6B6FC08E97AEDA7C090219F224CE1D4F6DC20273199D3826513DA950'
    'touka_local/presence.py' = '69E86D02E63030A9994B16537887995BED89D14ED7CB334D37981B3A0D25182D'
    'touka_local/programs_panel.py' = '0F1DBED44B848AE78FD55A661C0A92BD50493AE8159F727F9A395B1E143284CE'
    'touka_local/protocol.py' = 'A99C08BF1B79AFBBE7ACBEA9A5AE28FB09885508519D24070FA6E277524016FB'
    'touka_local/revoke.py' = '3E08AC2528A3C1A3B6674839779FE135202B452A5490B31B292F406C2C677E46'
    'touka_local/rollback.py' = 'C4410B00FF2A55262ECF627635ED7229433C265FF6CC502C5EF7752D5D52898B'
    'touka_local/rollback_panel.py' = '2A7208BBA51C9BE16C672D799DBA040F7CA9A6F927E219212AC636C3039314C9'
    'touka_local/rules.py' = 'F925721F9786A4A831D15B6846A7ECD2B544D01C14178F3736C764ACF059F6A2'
    'touka_local/run_jobs.py' = '1E685195CE2494700CF2EB1D5D2E3F2AF195146D97E677F876BABDB53686667E'
    'touka_local/run_records.py' = 'F8835B06B7E5AFF059262F223CD4BCF794343C090E3E4CB7F548359E64196CDF'
    'touka_local/run_report.py' = '57873B8E33828D4CC5B6CB53333A96B34508876454E131D93BF92F7C28D37916'
    'touka_local/run_request.py' = 'A06DEED14802D31B602A9C1989F6482E0839FA3C3BF133DED42609B8110D603F'
    'touka_local/run_text.py' = '5BF8B76D46DBDC3FF071C30FF5443FB4D924D5073D37CA942037EAF865781266'
    'touka_local/run_until.py' = '6DA13EA124896359A894FD7BB1086E39CFB72E887CF3083130DDC88DA50D82FB'
    'touka_local/run_window.py' = 'A544D764B1DD3916797AE63E05C1223B807ADF7421F5EF234C54101784824E7E'
    'touka_local/runs.py' = '7B5BA879CFB809148D3363DF240B32E98B29AAA00098F1BF9994FDA13B1530AE'
    'touka_local/scan_window.py' = 'A16C46E165D315126163322092C35FB70AB6A102E340D8A19314359FE97B2811'
    'touka_local/service.py' = '0B34B8537179D95CB9BF9AC24C16161E1460742664BB8206335EF77EDF5836BF'
    'touka_local/settings.py' = 'CEE562851E4CFF6B23F38DB386B5B524B4C155CDE0E74E96B6E1554B823D19FE'
    'touka_local/signing.py' = 'CA14FBECBA86D5F29CD2CB7EE649723CE4401DC0526297C175D7ACC64318E128'
    'touka_local/starter_python.py' = 'CF23C44206F4FB2DF09740F9F7A5225E55F01A5E69ADA2DFD5C1742AD54800AD'
    'touka_local/touka_folder.py' = 'DB7070CD41320D5EA446FC0098D1C9170B2A63452939EA23E96483B143CDC697'
    'touka_local/tray.py' = 'C9503F0FD9603D94E4774ED13EA008613EB0977282EC0C4D3B8C989FCE7ADAC0'
    'touka_local/update_choices.py' = 'ECF95D6A777345B8E964970ED6F85BD2008AF3C0F731202F2CA28E85041E433B'
    'touka_local/update_desk.py' = '316F68F805776B325ECF1EF6901352A7EE04F43DC738403D7FDEAEF32DC0BD36'
    'touka_local/update_panel.py' = '3D9CC4180D116C224CB65D225A9BB8236F74171C7537BEB911E4C7612ADB49BA'
    'touka_local/update_text.py' = '8512CFB8855BA8ED22D25C1679D32D8085987B05F1DB6DFE026DE6CD314FD9C7'
    'touka_local/updater.py' = '79A711D52A8CA0E52097795EE2A87D4285A8E8E8C2C699F7AAD65136F2B6813B'
    'touka_local/versions.py' = '9A1A8D8CA8EE37D9E6F36FCDE5D2718DE2744E1606434395CCD016ACAB4D29DB'
    'touka_local/view.py' = '3FB97003DCBF22DDDA55E47A14FC7D709042CE06760F54CC220676CAF560F6C8'
    'touka_local/watch_panel.py' = 'CFF3B18082F8F4D7A6F2E9C4ED58825328D37E72239FB3A8CC30CFBC0C547A71'
    'touka_local/widgets.py' = 'DEA4480171406B8B5A02CBB0DEF21CE774D03E0F8C5E0BEFF89C324158985CBC'
    'touka_local/winapi.py' = '4AC342EA4C988753510174011EDEF0A496CF17B8AF00BA8A04AF9144C130C707'
    'touka_local/workspace.py' = 'FDEA2677D4088D06E6566DBAC3E5C7A17D6A817E19B3F8FBC70898F5D5490D3D'
    'touka_local/workspace_text.py' = '626A744BD936BDEB2C4BCEC11D3239E86B60DE3930B83C79E9C5BF12603DB321'
    'touka_local/workspace_window.py' = '5EEFC9B5C733ADBEFEC7A715622917005C4340C14878A44782ED55236734D9BD'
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
