<#
.SYNOPSIS
    Start the app from a release-windows.zip, freshly unpacked and as an
    update of the previous release, and check that it comes up.

.DESCRIPTION
    For a throwaway Windows machine (build_release.yml's runner). It starts
    Autona.exe and ends it, so do not run it where an Autona is in use.

    1. Fresh install: the zip unpacked into an empty folder. Autona.exe
       starts, serves /api/v1/health with the version in
       assets/versions.json, answers /web, and draws its first page
       (STARTUP phase=panel-shown in logs/autona.log).
    2. Update (with -PreviousZip): the previous release unpacked into
       another folder, then assets/apply_update.ps1 taken from the new zip,
       as src/AutonaUpdater.py UpdateProcedure does. The helper restarts the
       app itself, and the same checks run on that process. Files the new
       release no longer has must be gone from _internal/ (a leftover
       package stopped v1.5.0 from starting after an update, which a fresh
       install does not show), and a file of the user's must still be there.

    Not covered: the update dialog and the download (the runbook's step 9),
    OBS, and what the pages look like.

.PARAMETER ZipPath
    The zip to check. Defaults to release-windows.zip at the project root.

.PARAMETER PreviousZip
    The previous release's zip. Left out: only the fresh install is checked.

.PARAMETER OutDir
    Where the screenshots and logs go. Defaults to smoke-out.
#>
param(
    [string]$ZipPath = "release-windows.zip",
    [string]$PreviousZip = "",
    [string]$OutDir = "smoke-out"
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$base = "http://127.0.0.1:5107"
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$ZipPath = (Resolve-Path $ZipPath).Path
# What was checked: compare it with the digest GitHub shows for the asset.
Write-Host "Checking $ZipPath, SHA-256 $((Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLower())"
$version = (Get-Content (Join-Path $root "assets\versions.json") -Raw | ConvertFrom-Json).program
if (Get-Process -Name "Autona" -ErrorAction SilentlyContinue) {
    throw "Autona is running. This script ends the Autona it starts; close yours first."
}

New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
$OutDir = (Resolve-Path $OutDir).Path
# The two unpacked releases. Only the updater's work folder (a copy of the
# zip, and staging) goes under %TEMP%, below.
$scratch = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $root }
$work = Join-Path $scratch ("autona_smoke_" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $work | Out-Null
# The app and the helper started below meet in %TEMP%\autona_update. Their
# %TEMP% is a folder of our own under the one given, spelled as it is given:
# on GitHub's runners that is an 8.3 path (C:\Users\RUNNER~1\...), as a
# user's can be, and the update has to work there. Do not expand it.
$temp = Join-Path $env:TEMP (Split-Path $work -Leaf)
New-Item -ItemType Directory -Path $temp | Out-Null
$env:TEMP = $temp
$env:TMP = $temp

function Save-Evidence([string]$label, [string]$app) {
    try {
        $bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
        $bitmap = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        $graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
        $bitmap.Save((Join-Path $OutDir "$label.png"), [System.Drawing.Imaging.ImageFormat]::Png)
        $graphics.Dispose(); $bitmap.Dispose()
    } catch { Write-Host "no screenshot: $_" }
    foreach ($log in "logs\autona.log", "logs\tsh-error.log", "assets\update_log.txt") {
        $path = Join-Path $app $log
        if (Test-Path -LiteralPath $path) {
            Copy-Item -LiteralPath $path (Join-Path $OutDir ("$label-" + (Split-Path $log -Leaf)))
            Write-Host "::group::$label $log"
            Get-Content -LiteralPath $path -Encoding UTF8 -Tail 60 | ForEach-Object { Write-Host $_ }
            Write-Host "::endgroup::"
        }
    }
}

# A first launch asks whether other devices on the LAN may connect, and
# starts the web server only once that is answered (src/Autona.py
# _StartWebServer). Nobody is here to click: put the answer "No" where the
# dialog saves it. No BOM: Windows PowerShell's -Encoding UTF8 writes one.
function Set-LanAnswer([string]$app) {
    $settings = Join-Path $app "user_data\settings.json"
    if (Test-Path -LiteralPath $settings) { throw "the release ships $settings" }
    [System.IO.File]::WriteAllText($settings, '{"general": {"webserver_listen_lan": false}}')
}

function Stop-Autona {
    Get-Process -Name "Autona" -ErrorAction SilentlyContinue | ForEach-Object {
        $_.CloseMainWindow() | Out-Null
    }
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Process -Name "Autona" -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
    }
    if (Get-Process -Name "Autona" -ErrorAction SilentlyContinue) {
        Stop-Process -Name "Autona" -Force
        throw "Autona did not close within 30 s of being asked to"
    }
}

# The app is starting in $app: wait for the server, the version and the page.
function Test-Running([string]$label, [string]$app) {
    try {
        $health = $null
        $shown = $false
        $log = Join-Path $app "logs\autona.log"
        $deadline = (Get-Date).AddSeconds(180)
        while ((Get-Date) -lt $deadline -and -not ($health -and $shown)) {
            Start-Sleep -Seconds 1
            if (-not (Get-Process -Name "Autona" -ErrorAction SilentlyContinue)) { throw "[$label] Autona exited while starting" }
            if (-not $health) {
                try { $health = (Invoke-RestMethod "$base/api/v1/health" -TimeoutSec 5).data } catch {}
            }
            if (Test-Path -LiteralPath $log) {
                $shown = [bool](Select-String -LiteralPath $log -Pattern "STARTUP phase=panel-shown" -Quiet)
            }
        }
        if (-not $health) {
            $titles = (Get-Process | Where-Object { $_.MainWindowTitle } | ForEach-Object { "$($_.ProcessName): $($_.MainWindowTitle)" }) -join "; "
            throw "[$label] no answer from $base/api/v1/health within 180 s. Open windows: $titles"
        }
        if ($health.version -ne $version) { throw "[$label] runs version $($health.version), expected $version" }
        if (-not $shown) { throw "[$label] the first page was not drawn within 180 s" }
        $web = Invoke-WebRequest "$base/web" -UseBasicParsing -TimeoutSec 10
        if ($web.StatusCode -ne 200) { throw "[$label] GET /web answered $($web.StatusCode)" }
        Start-Sleep -Seconds 5    # past the spinner, for the screenshot
        if (-not (Get-Process -Name "Autona" -ErrorAction SilentlyContinue)) { throw "[$label] Autona exited after starting" }
        Write-Host "[$label] OK: Autona $($health.version) is up and drew its first page"
        Select-String -LiteralPath $log -Pattern "STARTUP phase=" | ForEach-Object { Write-Host "  $($_.Line)" }
    } finally {
        Save-Evidence $label $app
    }
}

# The paths under $prefix in a zip, relative to it.
function Get-ZipFiles([string]$zip, [string]$prefix) {
    $archive = [System.IO.Compression.ZipFile]::OpenRead($zip)
    try {
        $archive.Entries | Where-Object { $_.FullName.StartsWith($prefix) -and -not $_.FullName.EndsWith("/") } |
            ForEach-Object { $_.FullName.Substring($prefix.Length) }
    } finally { $archive.Dispose() }
}

try {
    # 1. Fresh install
    $fresh = Join-Path $work "fresh"
    [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $fresh)
    $app = Join-Path $fresh "Autona"
    Set-LanAnswer $app
    Start-Process -FilePath (Join-Path $app "Autona.exe") -WorkingDirectory $app
    Test-Running "fresh" $app
    Stop-Autona

    # 2. Update of the previous release
    if ($PreviousZip) {
        $PreviousZip = (Resolve-Path $PreviousZip).Path
        $installed = Join-Path $work "installed"
        [System.IO.Compression.ZipFile]::ExtractToDirectory($PreviousZip, $installed)
        $app = Join-Path $installed "Autona"
        Set-LanAnswer $app
        $mine = Join-Path $app "user_data\smoke-user-file.txt"
        Set-Content -LiteralPath $mine -Value "kept"

        # The updater's work folder (AutonaUpdater._update_workdir): main.py
        # looks for the helper's lock there.
        $updating = Join-Path $env:TEMP "autona_update"
        New-Item -ItemType Directory -Path $updating -Force | Out-Null
        Copy-Item -LiteralPath $ZipPath (Join-Path $updating "update.zip")
        Copy-Item -LiteralPath (Join-Path $fresh "Autona\assets\apply_update.ps1") $updating

        # A process that has already ended stands in for the old Autona.
        $ended = Start-Process cmd.exe -ArgumentList "/c exit" -PassThru -WindowStyle Hidden
        $ended.WaitForExit()
        $helper = Start-Process powershell.exe -PassThru -WindowStyle Hidden -WorkingDirectory $updating -ArgumentList (
            '-NoProfile -ExecutionPolicy Bypass -File "{0}" -ParentPid {1} -Zip "{2}" -InstallDir "{3}" -Staging "{4}"' -f
            (Join-Path $updating "apply_update.ps1"), $ended.Id, (Join-Path $updating "update.zip"), $app, (Join-Path $updating "staging"))
        $null = $helper.Handle    # keeps ExitCode readable once it has ended
        # A failure shows a dialog that waits for a click: read it off the log.
        $updateLog = Join-Path $app "assets\update_log.txt"
        $deadline = (Get-Date).AddMinutes(10)
        while (-not $helper.WaitForExit(1000)) {
            $failed = (Test-Path -LiteralPath $updateLog) -and
                (Select-String -LiteralPath $updateLog -Pattern "  FAILED: " -Quiet)
            if ($failed -or (Get-Date) -gt $deadline) {
                Save-Evidence "update" $app
                Stop-Process -Id $helper.Id -Force
                throw "[update] apply_update.ps1 failed or did not end within 10 minutes"
            }
        }
        if ($helper.ExitCode -ne 0) {
            Save-Evidence "update" $app
            throw "[update] apply_update.ps1 failed (exit $($helper.ExitCode))"
        }
        Test-Running "update" $app

        $expected = @(Get-ZipFiles $ZipPath "Autona/_internal/")
        $internal = (Resolve-Path (Join-Path $app "_internal")).Path
        $actual = @(Get-ChildItem -LiteralPath $internal -Recurse -File |
            ForEach-Object { $_.FullName.Substring($internal.Length + 1) -replace "\\", "/" })
        $different = @(Compare-Object $expected $actual)
        if ($different.Count -gt 0) {
            $different | Select-Object -First 20 | ForEach-Object { Write-Host "  $($_.SideIndicator) $($_.InputObject)" }
            throw "[update] _internal differs from the release in $($different.Count) files"
        }
        if (-not (Test-Path -LiteralPath $mine)) { throw "[update] the user's file is gone" }
        Write-Host "[update] OK: _internal matches the release ($($actual.Count) files), the user's file is kept"
        Stop-Autona
    }
} finally {
    Get-Process -Name "Autona" -ErrorAction SilentlyContinue | Stop-Process -Force
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    # The helper's own clean-up may be deleting in here at the same time, and
    # leftovers must not fail a check that passed.
    try { [System.IO.Directory]::Delete($temp, $true) } catch {}
}
