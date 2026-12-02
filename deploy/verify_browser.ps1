# Runs the browser-level acceptance suite on this Windows machine and saves the
# results to output\browser-verification.txt. Uses an isolated temporary state
# directory; your real .codeimpact database is never touched.
#
#   powershell -ExecutionPolicy Bypass -File deploy\verify_browser.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$python = ".venv\Scripts\python.exe"
& $python -m pip install --quiet playwright
& $python -m playwright install chromium
New-Item -ItemType Directory -Force output | Out-Null
$log = "output\browser-verification.txt"
"Started: $(Get-Date -Format o)" | Out-File $log -Encoding utf8
& $python -m pytest -q -rs -s tests\test_browser_responsive.py 2>&1 | Tee-Object -FilePath $log -Append
"Exit code: $LASTEXITCODE" | Out-File $log -Append -Encoding utf8
"Finished: $(Get-Date -Format o)" | Out-File $log -Append -Encoding utf8
