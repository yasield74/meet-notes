<#
Builds the Windows installer: dist\MeetNotes-Setup-<version>.exe

    powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1 [-SkipInstaller]

What it does:
  1. copies uv's standalone Python 3.12 into build\windows\MeetNotes\python
  2. installs the locked dependencies (uv.lock, with CUDA PyTorch) and MeetNotes into it
  3. builds MeetNotes.exe (a small launcher) and the icon
  4. checks that the bundled Python can import the app and sees the GPU
  5. packs it all with Inno Setup (winget install JRSoftware.InnoSetup)

The app is a normal Python install, not a frozen bundle, so it behaves exactly like the dev venv.
Needs: uv (`python -m pip install --user uv`), Inno Setup 6. Takes 10-30 minutes; most of it is
compressing ~5 GB of PyTorch/CUDA libraries.
#>
param([switch]$SkipInstaller)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

function Invoke-Uv {
    if (Get-Command uv -ErrorAction SilentlyContinue) { & uv @args } else { & python -m uv @args }
    if ($LASTEXITCODE -ne 0) { throw "uv $($args -join ' ') failed ($LASTEXITCODE)" }
}
function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }

$version = (Select-String -Path pyproject.toml -Pattern '^version\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
$build = Join-Path $root "build\windows"
$app = Join-Path $build "MeetNotes"
$dist = Join-Path $root "dist"
$py = Join-Path $app "python\python.exe"
Write-Host "Building MeetNotes $version"

Step "Copying Python 3.12"
if (Test-Path $app) { Remove-Item -Recurse -Force $app }
New-Item -ItemType Directory -Force $app, $dist | Out-Null
Invoke-Uv python install 3.12
$found = (Invoke-Uv python find --managed-python --no-project 3.12 | Select-Object -Last 1).Trim()
$base = (& $found -c "import sys; print(sys.base_prefix)").Trim()   # the real folder, not uv's link
robocopy $base (Join-Path $app "python") /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }

Step "Installing dependencies (uv.lock)"
$req = Join-Path $build "requirements.txt"
Invoke-Uv export --frozen --no-dev --no-emit-project --no-hashes --format requirements-txt -o $req | Out-Null
$common = @("--python", $py, "--break-system-packages", "--link-mode", "copy", "--compile-bytecode", "--system-certs")
Invoke-Uv pip install @common --index-strategy unsafe-best-match `
    --extra-index-url https://download.pytorch.org/whl/cu128 -r $req
Invoke-Uv pip install @common --no-deps --reinstall-package meetnotes $root

Step "Trimming files only needed to compile code"
$site = Join-Path $app "python\Lib\site-packages"
foreach ($d in @("python\include", "python\libs", "python\Lib\site-packages\torch\include")) {
    $p = Join-Path $app $d
    if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
Get-ChildItem $site -Recurse -Filter *.lib -File | Remove-Item -Force
Remove-Item -Force (Join-Path $app "python\Lib\EXTERNALLY-MANAGED") -ErrorAction SilentlyContinue

Step "Icon and launcher"
& $py scripts\make_icons.py (Join-Path $build "icons")
if ($LASTEXITCODE -ne 0) { throw "make_icons failed" }
Copy-Item (Join-Path $build "icons\MeetNotes.ico") (Join-Path $app "MeetNotes.ico")
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe /optimize+ "/win32icon:$app\MeetNotes.ico" /reference:System.Windows.Forms.dll `
    "/out:$app\MeetNotes.exe" packaging\windows\launcher.cs
if ($LASTEXITCODE -ne 0) { throw "compiling the launcher failed" }

Step "Checking the bundled Python"
& $py -I -c @"
import torch, faster_whisper, pyannote.audio, ctranslate2, PySide6, meetnotes.ui.app, meetnotes.ui.main_window
print('torch', torch.__version__, '| CUDA', torch.cuda.is_available(), '| CTranslate2 GPUs', ctranslate2.get_cuda_device_count())
"@
if ($LASTEXITCODE -ne 0) { throw "the bundled Python can't import the app" }
$size = (Get-ChildItem $app -Recurse -File | Measure-Object Length -Sum).Sum / 1GB
Write-Host ("App folder: {0:N1} GB  ({1})" -f $size, $app)

if ($SkipInstaller) { Write-Host "`nSkipped the installer. Run $app\MeetNotes.exe to try it."; exit 0 }

Step "Building the installer (slow: compressing ~5 GB)"
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup not found: winget install JRSoftware.InnoSetup" }
& $iscc /Q "/DAppVersion=$version" "/DSourceDir=$app" "/DOutputDir=$dist" packaging\windows\meetnotes.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
Get-ChildItem $dist -Filter "MeetNotes-Setup-$version*.exe" | ForEach-Object {
    Write-Host ("`nDone: {0}  ({1:N1} GB)" -f $_.FullName, ($_.Length / 1GB)) -ForegroundColor Green
}
