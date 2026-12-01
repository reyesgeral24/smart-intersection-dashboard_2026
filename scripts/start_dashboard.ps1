$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:PYTHONPATH = "$pwd\src;$pwd"

if (!(Get-Command py.exe -ErrorAction SilentlyContinue)) {
    throw "Install 64-bit CPython 3.12 with the Windows py launcher."
}
$environment = ".venv-dashboard"
$python = Join-Path $pwd "$environment\Scripts\python.exe"
$checkPython = "import struct, sys; sys.exit(not ((3, 10) <= sys.version_info[:2] <= (3, 13) and struct.calcsize('P') == 8 and sys.implementation.name == 'cpython'))"

if (!(Test-Path $python)) {
    $selected = $null
    foreach ($version in @("3.12", "3.13", "3.11", "3.10")) {
        & py.exe "-$version" -c $checkPython
        if ($LASTEXITCODE -eq 0) {
            $selected = $version
            break
        }
    }
    if (!$selected) {
        throw "Install 64-bit CPython 3.12, then reopen Start-Dashboard.cmd. Use py -0p to list installed versions."
    }
    & py.exe "-$selected" -m venv $environment
    if ($LASTEXITCODE -ne 0) { throw "Could not create $environment with Python $selected." }
}
& $python -c $checkPython
if ($LASTEXITCODE -ne 0) {
    throw "The dashboard environment uses an unsupported Python. Rename .venv-dashboard and relaunch."
}
$stamp = "$environment\dashboard-requirements.sha256"
$hash = (Get-FileHash requirements.txt -Algorithm SHA256).Hash
if (!(Test-Path $stamp) -or (Get-Content $stamp -Raw).Trim() -ne $hash) {
    & $python -m pip install --only-binary=:all: -r requirements.txt
    if ($LASTEXITCODE -ne 0) {
        throw "Dashboard dependency installation failed. See the pip error above. The launcher requires prebuilt wheels and does not compile pydantic-core."
    }
    Set-Content -Path $stamp -Value $hash
}
foreach ($name in 'robots', 'local') {
    if (!(Test-Path "config/$name.json")) {
        Copy-Item "config/$name.example.json" "config/$name.json"
    }
}
try {
    $existing = Invoke-RestMethod http://127.0.0.1:8000/api/health -TimeoutSec 2
    if ($existing.ok -and $null -ne $existing.automatic_movement) {
        Start-Process  "http://127.0.0.1:8000/?
        v=$([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds())"
        exit 0
    }
} catch {
    # Start the local server if the dashboard is not already listening.
}
$browser = Start-Job -ScriptBlock {
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $health = Invoke-RestMethod http://127.0.0.1:8000/api/health -TimeoutSec 1
            if ($health.ok -and $null -ne $health.automatic_movement) {
                Start-Process "http://127.0.0.1:8000/?
                v=$([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds())"
                break
            }
        } catch { Start-Sleep -Milliseconds 500 }
    }
}
try {
    & $python -m uvicorn smart_intersection.app:app --host 127.0.0.1 --port 8000
    if ($LASTEXITCODE -ne 0) { throw "Dashboard startup failed. See the server output." }
} finally {
    Stop-Job $browser -ErrorAction SilentlyContinue
    Remove-Job $browser -Force -ErrorAction SilentlyContinue
}
