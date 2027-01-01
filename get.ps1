# WebPilot: install and open it with one command (Windows PowerShell 5.1 or 7):
#   irm https://raw.githubusercontent.com/Utsav16/AI_AGENT_BUILDER_WEB/main/get.ps1 | iex
# It puts WebPilot in %USERPROFILE%\WebPilot (set WEBPILOT_DIR to change it), makes a Python virtual
# environment there, installs WebPilot, and runs `webpilot up` (browser check, local model if Ollama is
# installed, then the Deck). Run it again at any time to update.
# Everything runs inside the block below, so your PowerShell session is left as it was.
& {
  $ErrorActionPreference = "Stop"
  $Repo = "https://github.com/Utsav16/AI_AGENT_BUILDER_WEB"
  $Dir = $env:WEBPILOT_DIR
  if (-not $Dir) { $Dir = Join-Path $HOME "WebPilot" }
  Write-Host "WebPilot installer -> $Dir"

  # The Python version a command runs, or $null (not installed, the Microsoft Store stub, a broken install).
  function Get-PyVersion([string[]]$cmd) {
    if (-not (Get-Command $cmd[0] -ErrorAction SilentlyContinue)) { return $null }
    $rest = @(); if ($cmd.Length -gt 1) { $rest = $cmd[1..($cmd.Length - 1)] }
    try { $v = & $cmd[0] @rest -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null } catch { return $null }
    if ($LASTEXITCODE -ne 0 -or -not $v) { return $null }
    try { return [version]("$v".Trim()) } catch { return $null }
  }

  # Prefer the versions WebPilot is tested on (3.11 to 3.13: every optional part has wheels for them),
  # then any Python 3.11 or newer.
  $Tested = { param($v) $v -and $v -ge [version]"3.11" -and $v -lt [version]"3.14" }
  $Py = $null; $PyVersion = $null
  foreach ($c in @("py -3.12", "py -3.13", "py -3.11", "python", "python3")) {
    $v = Get-PyVersion ($c -split ' ')
    if (& $Tested $v) { $Py = $c -split ' '; $PyVersion = $v; break }
  }
  if (-not $Py) {
    foreach ($c in @("py -3", "python", "python3")) {
      $v = Get-PyVersion ($c -split ' ')
      if ($v -and $v -ge [version]"3.11") { $Py = $c -split ' '; $PyVersion = $v; break }
    }
  }
  if (-not $Py) {
    throw "Python 3.11 or newer is needed: https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run this again."
  }
  Write-Host "Using Python $PyVersion ($($Py -join ' '))"
  $PyRest = @(); if ($Py.Length -gt 1) { $PyRest = $Py[1..($Py.Length - 1)] }

  if (Get-Command git -ErrorAction SilentlyContinue) {
    if (Test-Path (Join-Path $Dir ".git")) {
      git -C $Dir pull --ff-only --quiet
      if ($LASTEXITCODE -ne 0) { Write-Warning "Could not update $Dir (changed files there?). Using the copy you have." }
    } else {
      git clone --depth 1 --quiet $Repo $Dir
      if ($LASTEXITCODE -ne 0) { throw "Could not download WebPilot from $Repo (git exit code $LASTEXITCODE)." }
    }
  } else {
    $zip = Join-Path $env:TEMP "webpilot-main.zip"
    Invoke-WebRequest "$Repo/archive/refs/heads/main.zip" -OutFile $zip -UseBasicParsing
    $tmp = Join-Path $env:TEMP "webpilot-main"
    if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
    Expand-Archive $zip -DestinationPath $tmp
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    Copy-Item -Path (Join-Path $tmp "AI_AGENT_BUILDER_WEB-main\*") -Destination $Dir -Recurse -Force
  }

  Push-Location $Dir
  try {
    # Reuse the environment if it works and is on a tested version; otherwise rebuild it (--clear).
    $VPy = Join-Path $Dir ".venv\Scripts\python.exe"
    $venvVersion = $null
    if (Test-Path $VPy) { $venvVersion = Get-PyVersion @($VPy) }
    if (-not (& $Tested $venvVersion) -and -not ($venvVersion -and $venvVersion -eq $PyVersion)) {
      Write-Host "Making the Python environment in $Dir\.venv"
      & $Py[0] @PyRest -m venv --clear .venv
      if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VPy)) { throw "Could not make the Python environment in $Dir\.venv" }
    }

    Write-Host "Installing (the first time takes a few minutes)..."
    $pipQuiet = @("--quiet", "--disable-pip-version-check")
    & $VPy -m pip install --upgrade pip @pipQuiet
    & $VPy -m pip install -e . @pipQuiet
    if ($LASTEXITCODE -ne 0) { throw "Installing WebPilot failed (pip exit code $LASTEXITCODE). The lines above say why." }
    # Optional parts, one at a time: if one has no build for this Python, the rest still install.
    foreach ($part in @(@("anthropic,demo,pdf", "Claude, GIF recording and PDF reading"), @("voice", "private voice input"))) {
      & $VPy -m pip install -e ".[$($part[0])]" @pipQuiet
      if ($LASTEXITCODE -ne 0) { Write-Warning "Optional part ($($part[1])) could not be installed; WebPilot works without it." }
    }

    $Wp = Join-Path $Dir ".venv\Scripts\webpilot.exe"
    if (-not (Test-Path $Wp)) { throw "The install finished but $Wp is missing." }
    Write-Host ""
    Write-Host "Next time, open it with:  $Wp up    (or double-click $Dir\WebPilot-Deck.cmd)"
    Write-Host ""
    $upArgs = @(); if ($env:WEBPILOT_UP_ARGS) { $upArgs = $env:WEBPILOT_UP_ARGS -split ' ' }
    & $Wp up @upArgs
    if ($LASTEXITCODE -ne 0) { throw "webpilot up stopped with exit code $LASTEXITCODE." }
  } finally {
    Pop-Location
  }
}
