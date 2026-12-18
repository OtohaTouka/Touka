"""靈魂寫的指令：哪些收、怎麼送進籠子、在籠子裡怎麼開始（ADR-0353 PR 4c-1、4c-2）。

看不見的字元會讓人或審查員看到的和真的執行的不一樣，所以一律不收，不是挑出來標記。哪些算看不見
和檔名用同一個判斷（``paths.is_hidden_character``）。規則只有這一份：籠子裡用長度與雜湊核對收到的
就是小幫手查過的那一串位元組，不再照規則查一次。

指令從標準輸入進去，不寫在命令列：不用管引號怎麼跳脫，也不會出現在別的程式看得到的地方。
"""

from __future__ import annotations

import hashlib
from typing import Final

from touka_local.errors import Refused
from touka_local.paths import is_hidden_character

MAX_COMMAND_BYTES: Final = 16 * 1024
_LAYOUT: Final = "\n\t"
# 沒有點的點字：不在「看不見」的表裡，看起來就是一個空白
_EMPTY_BRAILLE: Final = "\u2800"


def check_command(text: str) -> None:
    """長度（算 UTF-8 的位元組）與字元；單獨的代理字元寫不成 UTF-8，也不收。"""
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise Refused("run_command_text") from exc
    if not text.strip() or size > MAX_COMMAND_BYTES:
        raise Refused("run_command_size")
    # ``\r`` 只能接著 ``\n``
    for character in text.replace("\r\n", "\n"):
        if character in _LAYOUT:
            continue
        if is_hidden_character(character) or character == _EMPTY_BRAILLE:
            raise Refused("run_command_text")


def framed(text: str) -> bytes:
    """送進標準輸入的內容：一行長度與雜湊，接著剛好那麼多位元組。"""
    data = text.encode("utf-8")
    return b"TOUKA1 %d %s\n" % (len(data), hashlib.sha256(data).hexdigest().encode()) + data


def boot_script() -> str:
    """籠子裡的 PowerShell 先跑的固定內容。不含雙引號，才能整段放進命令列。"""
    return _BOOT.replace("<<PATCH>>", _PYTHON_PATCH.strip())


# 收到的和開頭那行對不上就用這個結束碼，一行指令都不跑
NOT_RECEIVED: Final = 191
# 1. 讀指令、核對；2. 在籠子自己的資料夾放補丁、建快取的資料夾；3. 走到要跑的位置；4. 跑。
# 變數都在裡面那一層，指令看不到。錯誤訊息用文字印出來；結束碼是最後一個外部程式的
#
# 3 為什麼這麼長：PowerShell 的 cd 會讀每一層上層資料夾的屬性，籠子讀不到就是「存取被拒」
# （2026-12-18 實測）。所以另外掛一個以開放的資料夾為根的磁碟 touka:，並包住幾個指令：位置在裡面的
# 換成 touka: 再走（ToukaIn）；rm、mv 這幾個在 touka: 裡用相對路徑照樣會往上讀，先換成完整路徑
# （ToukaOut）。$PWD 與 Get-Location 給真的路徑，外部程式才看得懂
_BOOT: Final = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$OutputEncoding=[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false
$touka=try{& {
 $s=[Console]::OpenStandardInput();$h=''
 while(($b=$s.ReadByte()) -ne 10){if($b -lt 0 -or $h.Length -ge 80){throw 1};$h+=[char]$b}
 if($h -cnotmatch '\ATOUKA1 ([1-9][0-9]{0,4}) ([0-9a-f]{64})\z'){throw 1}
 $n=[int]$Matches[1];$w=$Matches[2];$d=New-Object byte[] $n;$at=0
 while($at -lt $n){$g=$s.Read($d,$at,$n-$at);if($g -le 0){throw 1};$at+=$g}
 if($s.ReadByte() -ne -1){throw 1}
 $m=[Security.Cryptography.SHA256]::Create().ComputeHash($d)
 if((-join($m|%{$_.ToString('x2')})) -cne $w){throw 1}
 (New-Object Text.UTF8Encoding $false,$true).GetString($d)
}}catch{exit 191}
& {
 function Put($path,$text){
  if([IO.File]::Exists($path)){return}
  $new=$path+'.'+[Guid]::NewGuid().ToString('N')
  [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
  [IO.File]::WriteAllText($new,$text)
  try{[IO.File]::Move($new,$path)}catch{[IO.File]::Delete($new)}
 }
 'home','appdata'|%{[void][IO.Directory]::CreateDirectory($env:TOUKA_HOME+'\'+$_)}
 Put ($env:TOUKA_HOME+'\python\sitecustomize.py') @'
<<PATCH>>
'@
 Put ($env:TOUKA_CACHE+'\.gitignore') '*'
}
function ToukaIn($p){
 $r=$env:TOUKA_FOLDER+'\';$q=($p -replace '/','\').TrimEnd('\')+'\'
 if($q.StartsWith($r,[StringComparison]::OrdinalIgnoreCase)){'touka:\'+$q.Substring($r.Length)}else{$p}
}
function ToukaOut($p){
 $l=Microsoft.PowerShell.Management\Get-Location
 $full=$p -match '^([^\\/]*:|[\\/]{2})' -and $p -notlike 'touka:*'
 if($full -or [string]$l.Drive -ne 'touka'){$p}
 elseif($p -match '^(touka:)?[\\/]'){$env:TOUKA_FOLDER+'\'+$p.Substring($Matches[0].Length)}
 else{$l.ProviderPath.TrimEnd('\')+'\'+($p -replace '^touka:','')}
}
function Get-Location{
 $l=Microsoft.PowerShell.Management\Get-Location @args
 if([string]$l.Drive -ne 'touka'){return $l}
 $r=$l.ProviderPath.TrimEnd('\');$o=[psobject]$r
 foreach($n in 'Path','ProviderPath'){Add-Member -InputObject $o NoteProperty $n $r}
 Add-Member -InputObject $o NoteProperty Drive $l.Drive;$o
}
& {
 [void](New-PSDrive touka FileSystem $env:TOUKA_FOLDER -Scope Global)
 $moves='Set-Location','Push-Location','Pop-Location'
 foreach($n in $moves+'Get-Item','Move-Item','Remove-Item','Rename-Item','Resolve-Path'){
  $fix=if($moves -contains $n){'ToukaIn'}else{'ToukaOut'}
  $c=New-Object Management.Automation.CommandMetadata (Get-Command $n -CommandType Cmdlet)
  $t=[Management.Automation.ProxyCommand]::Create($c)
  $t=$t.Replace('$wrappedCmd = ','foreach($k in ''Path'',''LiteralPath'',''Destination''){'+
   'if($PSBoundParameters[$k]){$PSBoundParameters[$k]=$($PSBoundParameters[$k]|%{'+
   $fix+' $_})}};$wrappedCmd = ')
  $t=$t.Replace('.Process($_)','.Process($(if($_ -is [string]){'+$fix+' $_}else{$_}))')
  if($moves -contains $n){$t=$t.Replace('line.End()','line.End();$global:PWD=Get-Location')}
  Set-Item function:global:$n ([ScriptBlock]::Create($t))
 }
}
Set-Location -LiteralPath $env:TOUKA_PLACE
[Environment]::CurrentDirectory=$env:TOUKA_PLACE
$ErrorActionPreference='Continue'
$global:LASTEXITCODE=0
try{. ([ScriptBlock]::Create($touka))}catch{$_|Out-String|Write-Output;exit 1}
exit $LASTEXITCODE
"""
# 籠子裡的 Python 有兩件事做不了，pip、venv 都會因此失敗（12/09 第 0 步）：
# 權限 0o700 的資料夾連自己都進不去；查不了檔案在哪個磁碟代號，realpath 會出錯
_PYTHON_PATCH: Final = r"""
import ntpath, os
_mkdir, _final = os.mkdir, ntpath._getfinalpathname
def mkdir(path, mode=0o777, *, dir_fd=None):
    return _mkdir(path, 0o777 if mode == 0o700 else mode, dir_fd=dir_fd)
def final(path):
    try:
        return _final(path)
    except PermissionError:
        import ctypes
        from ctypes import wintypes as w
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.CreateFileW.restype = ctypes.c_void_p
        p, n = ctypes.c_void_p, w.DWORD
        k.CreateFileW.argtypes = [w.LPCWSTR, n, n, p, n, n, p]
        k.GetFinalPathNameByHandleW.argtypes = [ctypes.c_void_p, w.LPWSTR, w.DWORD, w.DWORD]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k.CreateFileW(os.fspath(path), 0x80, 7, None, 3, 0x02000000, None)
        if h in (None, ctypes.c_void_p(-1).value):
            raise
        try:
            b = ctypes.create_unicode_buffer(32768)
            if not k.GetFinalPathNameByHandleW(h, b, 32768, 2):
                raise
        finally:
            k.CloseHandle(h)
        for pair in os.environ.get('TOUKA_DRIVES', '').split(';'):
            device, _, letter = pair.partition('=')
            if letter and (b.value + '\\').lower().startswith(device.lower() + '\\'):
                return '\\\\?\\' + letter + b.value[len(device):]
        raise
os.mkdir, ntpath._getfinalpathname = mkdir, final
"""
