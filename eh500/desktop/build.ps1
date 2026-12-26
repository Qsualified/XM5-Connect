param([switch]$LauncherOnly)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $PSScriptRoot
$fx="$env:windir\Microsoft.NET\Framework64\v4.0.30319"
$sdk=Get-ChildItem -LiteralPath "${env:ProgramFiles(x86)}\Windows Kits\10\UnionMetadata" -Directory |
    Where-Object { $_.Name -match '^\d+\.\d+\.\d+\.\d+$' -and (Test-Path -LiteralPath (Join-Path $_.FullName 'Windows.winmd')) } |
    Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
if (-not $sdk) { throw 'Windows SDK required' }
$refs=@("/reference:$($sdk.FullName)\Windows.winmd","/reference:$fx\System.Runtime.WindowsRuntime.dll")
foreach($name in 'System.Runtime','System.Runtime.InteropServices.WindowsRuntime','System.Threading.Tasks') {
    $refs+="/reference:$env:windir\Microsoft.NET\assembly\GAC_MSIL\$name\v4.0_4.0.0.0__b03f5f7f11d50a3a\$name.dll"
}
$python=(Get-Command pythonw.exe -CommandType Application | Select-Object -First 1).Source
$node=(Get-Command node.exe -CommandType Application | Select-Object -First 1).Source
if ((Get-Item -LiteralPath $node).VersionInfo.FileMajorPart -lt 24) { throw 'Node.js 24+ required for the RCSP helper' }
$rcsp=Join-Path $root 'vendor\jl-rcsp\jl_rcsp_2.2.0_ota.js'
if ((Get-FileHash -LiteralPath $rcsp -Algorithm SHA256).Hash -ne '479574A737023157D6087C4C959E8164B869F46D6989835633C3175214880466') { throw 'RCSP SDK mismatch' }
$runtime=Join-Path $PSScriptRoot 'native\BuildRuntime.g.cs'
Push-Location -LiteralPath $root
try {
    Set-Content -LiteralPath $runtime -Value ('static class BuildRuntime { internal const string Interpreter=@"'+$python+'"; internal const string Project=@"'+$root+'"; internal const string Node=@"'+$node+'"; }') -Encoding UTF8
    if (-not $LauncherOnly) {
    & "$fx\csc.exe" /nologo /codepage:65001 /define:EH500_DESKTOP /main:Bridge /out:desktop\EH500.Bridge.exe @refs research\InspectGatt.cs research\VerifyEh500.cs research\Eh500Controls.cs research\Eh500Audio.cs desktop\native\Bridge.cs desktop\native\Discovery.cs desktop\native\Modern.cs $runtime
    if ($LASTEXITCODE) { throw "BLE build $LASTEXITCODE" }
    & "$fx\csc.exe" /nologo /codepage:65001 /out:desktop\EH500.Media.exe @refs desktop\native\Media.cs
    if ($LASTEXITCODE) { throw "Media build $LASTEXITCODE" }
    }
    & "$fx\csc.exe" /nologo /codepage:65001 /target:winexe /reference:System.Windows.Forms.dll /win32icon:desktop\assets\pixel.ico '/out:EH500 Connect.exe' desktop\native\Launcher.cs $runtime
    if ($LASTEXITCODE) { throw "Launcher build $LASTEXITCODE" }
    Write-Output "Built EH500 Connect, SDK $($sdk.Name), $python"
} finally {
    Pop-Location
}
