# WebPilot: install and open it with one command (Windows PowerShell 5.1 or 7):
#   irm https://raw.githubusercontent.com/Utsav16/AI_AGENT_BUILDER_WEB/main/get.ps1 | iex
# It puts WebPilot in %USERPROFILE%\WebPilot (set WEBPILOT_DIR to change it), makes a Python virtual
# environment there, installs WebPilot, and runs `webpilot up` (browser check, local model if Ollama is
# installed, then the Deck). Run it again at any time to update.
$ErrorActionPreference = "Stop"
$Repo = "https://github.com/Utsav16/AI_AGENT_BUILDER_WEB"
$Dir = $env:WEBPILOT_DIR
if (-not $Dir) { $Dir = Join-Path $HOME "WebPilot" }
Write-Host "WebPilot installer -> $Dir"

$Py = $null
foreach ($cand in @(@("py", "-3"), @("python"))) {
  $exe = Get-Command $cand[0] -ErrorAction SilentlyContinue
  if ($exe) {
    $args0 = @(); if ($cand.Length -gt 1) { $args0 = $cand[1..($cand.Length - 1)] }
    $ver = & $cand[0] @args0 -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($ver -and ([version]$ver -ge [version]"3.11")) { $Py = $cand; break }
  }
}
if (-not $Py) { Write-Host "Python 3.11 or newer is needed: https://www.python.org/downloads/ (tick 'Add python.exe to PATH')"; return }

if (Get-Command git -ErrorAction SilentlyContinue) {
  if (Test-Path (Join-Path $Dir ".git")) { git -C $Dir pull --ff-only --quiet }
  else { git clone --depth 1 --quiet $Repo $Dir }
} else {
  $zip = Join-Path $env:TEMP "webpilot-main.zip"
  Invoke-WebRequest "$Repo/archive/refs/heads/main.zip" -OutFile $zip -UseBasicParsing
  $tmp = Join-Path $env:TEMP "webpilot-main"
  if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
  Expand-Archive $zip -DestinationPath $tmp
  New-Item -ItemType Directory -Force -Path $Dir | Out-Null
  Copy-Item -Path (Join-Path $tmp "AI_AGENT_BUILDER_WEB-main\*") -Destination $Dir -Recurse -Force
}

Set-Location $Dir
$pyArgs = @(); if ($Py.Length -gt 1) { $pyArgs = $Py[1..($Py.Length - 1)] }
if (-not (Test-Path ".venv\Scripts\python.exe")) { & $Py[0] @pyArgs -m venv .venv }
Write-Host "Installing (the first time takes a few minutes)..."
& .\.venv\Scripts\python.exe -m pip install --upgrade pip --quiet --disable-pip-version-check
& .\.venv\Scripts\python.exe -m pip install -e ".[all]" --quiet --disable-pip-version-check
$upArgs = @(); if ($env:WEBPILOT_UP_ARGS) { $upArgs = $env:WEBPILOT_UP_ARGS -split ' ' }
& .\.venv\Scripts\webpilot.exe up @upArgs
Write-Host ""
Write-Host "Next time, open it with:  $Dir\.venv\Scripts\webpilot up    (or double-click $Dir\WebPilot-Deck.cmd)"
