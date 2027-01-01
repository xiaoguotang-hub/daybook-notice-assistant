param(
    [string]$DistRoot = "",
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$python = if ($Python) { $Python } else { Join-Path $root ".venv\Scripts\python.exe" }
if (-not (Test-Path -LiteralPath $python)) {
    throw "Python not found: $python. Create .venv and install requirements.txt first."
}
$version = (& $python -c "import notice_app; print(notice_app.__version__)").Trim()
$build = Join-Path $root ".runtime\exe-build"
New-Item -ItemType Directory -Force -Path $build | Out-Null
$web = Join-Path $root "notice_app\web"
$fixtures = Join-Path $root "notice_app\planner\fixtures"
& $python -m PyInstaller --noconfirm --clean --onedir --windowed --hidden-import pystray._win32 --name Daybook `
    --distpath (Join-Path $build "onedir") `
    --workpath (Join-Path $build "work-dir") `
    --specpath (Join-Path $build "spec-dir") `
    --manifest "$root\scripts\daybook.manifest" `
    --icon "$root\notice_app\web\assets\daybook.ico" `
    --add-data "$root\notice_app\rec.onnx;notice_app" `
    --add-data "$root\notice_app\OCR_*;notice_app" `
    --add-data "$root\scripts\*autostart.ps1;scripts" `
    --add-data "$web;notice_app/web" `
    --add-data "$fixtures;notice_app/planner/fixtures" `
    (Join-Path $root "scripts\daybook_exe.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed: $LASTEXITCODE" }
if (-not $DistRoot) { $DistRoot = Join-Path $root "dist" }
$stage = Join-Path $DistRoot "daybook-$version-win-x64"
if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null
Copy-Item (Join-Path $build "onedir\Daybook\*") $stage -Recurse -Force
Copy-Item (Join-Path $root ".env.example") (Join-Path $stage ".env.example")
Copy-Item (Join-Path $root "config\profile.example.json") (Join-Path $stage "profile.example.json")
Copy-Item (Join-Path $root "README.md") (Join-Path $stage "README.md")
Copy-Item (Join-Path $root "scripts\EXE_FIRST_USE.txt") (Join-Path $stage "FIRST_USE.txt")
Copy-Item (Join-Path $root "THIRD_PARTY_NOTICES.md") $stage
$notes = Join-Path $root "RELEASE_NOTES_$version.md"
if (Test-Path -LiteralPath $notes) { Copy-Item $notes (Join-Path $stage "RELEASE_NOTES.md") }
Write-Output "STAGED $stage"
