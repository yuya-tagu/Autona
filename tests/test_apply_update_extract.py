"""The external update helper (assets/apply_update.ps1) run on a small zip.

Its ZIP slip guard compares each entry's path with the staging path, and the
two have to be spelled alike. %TEMP% can be an 8.3 path
(``C:\\Users\\RUNNER~1\\...``): the guard used to take the staging path as
given (Resolve-Path) and the entry's from GetFullPath, which expands the short
name. Every entry was rejected and the update failed with "staging has no
Autona.exe" (the Build Release run of 2026-12-25). Now the helper expands -Zip
and -Staging before it uses them, $Staging again once it has made that folder
(a path that did not exist yet came back unexpanded), and builds both sides
from that $Staging.

The helper itself runs here, in Windows PowerShell, on folders under tmp_path
given as a long path and as an 8.3 one: a full download, a diff download, and
a zip that cannot be installed. robocopy is real. The wrapper below
replaces two commands by functions of the same name, which PowerShell prefers
to cmdlets: Add-Type refuses the window's assemblies (the helper then goes on
without a window, and a failure without its dialog), and Start-Process records
what it was to start: the app, and the process that deletes the work folder.
"""
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HELPER = PROJECT_ROOT / "assets" / "apply_update.ps1"
# Not Autona.exe: the helper waits for processes of this name to end.
EXE_NAME = "autona_update_test.exe"
LOG = Path("assets", "update_log.txt")

OLD = {EXE_NAME: "old", "_internal/base.dll": "old",
       "_internal/gone/stale.pyd": "old", "assets/versions.json": "old",
       "user_data/mine.txt": "mine"}
NEW = {EXE_NAME: "the new exe", "_internal/base.dll": "the new dll",
       "_internal/pkg/new.txt": "new", "assets/versions.json": "{}"}

windows_only = pytest.mark.skipif(sys.platform != "win32",
                                  reason="Windows PowerShell")

_WRAPPER = r"""
param([string]$Helper, [int]$ParentPid, [string]$Zip, [string]$InstallDir,
      [string]$Staging, [string]$ExeName, [string]$LaunchRecord)
$ErrorActionPreference = "Stop"
function Add-Type {
    param([string]$AssemblyName)
    if ($AssemblyName -in "System.Windows.Forms", "System.Drawing") {
        throw "no window in this test"
    }
    Microsoft.PowerShell.Utility\Add-Type -AssemblyName $AssemblyName
}
function Start-Process {
    param([string]$FilePath, [string]$WorkingDirectory, [string]$WindowStyle,
          [string[]]$ArgumentList)
    [System.IO.File]::AppendAllText($LaunchRecord, "$FilePath`n")
}
& $Helper -ParentPid $ParentPid -Zip $Zip -InstallDir $InstallDir -Staging $Staging -ExeName $ExeName
exit $LASTEXITCODE
"""


def _short_path(path: Path) -> str:
    """The 8.3 spelling of an existing path (Windows)."""
    import ctypes
    from ctypes import wintypes
    get_short = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
    get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    get_short.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    if not get_short(str(path), buffer, len(buffer)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value


def _make_workdir(root: Path, spelling: str) -> tuple[Path, str]:
    """The updater's work folder with the helper in it, and how to give its
    path to the helper."""
    workdir = root / "autona update workdir"
    workdir.mkdir()
    (workdir / HELPER.name).write_bytes(HELPER.read_bytes())
    if spelling == "long":
        return workdir, str(workdir)
    given = _short_path(workdir)
    if "~" not in given:
        reason = f"the volume makes no 8.3 names: {given}"
        # CI must not lose these cases without anyone noticing.
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail(reason)
        pytest.skip(reason)
    return workdir, given


def _write_files(folder: Path, files: dict) -> None:
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _write_zip(workdir: Path, files: dict) -> None:
    with zipfile.ZipFile(workdir / "update.zip", "w") as archive:
        for name, content in files.items():
            archive.writestr(f"Autona/{name}", content)


def _run_helper(workdir: Path, given: str, install: Path):
    """Run the helper as _LaunchHelper (src/AutonaUpdater.py) does, through
    the wrapper. Returns the exit code, update_log.txt, the commands it was to
    start, and everything it printed (for assertion messages)."""
    root = workdir.parent
    wrapper = root / "wrapper.ps1"
    wrapper.write_text(_WRAPPER, encoding="utf-8")
    launch_record = root / "launches.txt"
    launch_record.touch()
    # Stands in for the old Autona. `ended` stays referenced: while its handle
    # is open, Windows gives the pid to no other process.
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait(timeout=60)
    # PowerShell 7 (the shell of CI's steps) puts its own modules in
    # PSModulePath; without the variable, 5.1 looks up its own.
    env = {key: value for key, value in os.environ.items()
           if key.upper() != "PSMODULEPATH"}
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(wrapper),
         "-Helper", os.path.join(given, HELPER.name),
         "-ParentPid", str(ended.pid),
         "-Zip", os.path.join(given, "update.zip"),
         "-InstallDir", str(install),
         "-Staging", os.path.join(given, "staging"),
         "-ExeName", EXE_NAME,
         "-LaunchRecord", str(launch_record)],
        cwd=workdir, env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, errors="replace", timeout=180)
    log_path = install / LOG
    log = log_path.read_text(encoding="utf-8-sig") if log_path.exists() else ""
    launches = launch_record.read_text(encoding="utf-8").splitlines()
    return result.returncode, log, launches, f"{log}\n{result.stdout}\n{result.stderr}"


def _installed(install: Path) -> dict:
    return {path.relative_to(install).as_posix(): path.read_text(encoding="utf-8")
            for path in install.rglob("*") if path.is_file() and path != install / LOG}


def _assert_cleaned_up(workdir: Path, output: str) -> None:
    """The helper swallows a failed delete, so it would show only here."""
    left = {path.name for path in workdir.iterdir()}
    assert not left & {"staging", "update.zip", "staging_prebuilt.marker"}, output


@windows_only
@pytest.mark.parametrize("spelling, source", [
    ("long", "zip"),
    ("short", "zip"),
    ("short", "zip, old staging"),    # left by an update that was cut short
    ("short", "diff download"),       # staging put together by the app, no zip
])
def test_the_helper_installs_the_release(tmp_path, spelling, source):
    root = tmp_path.resolve()    # on GitHub's runners %TEMP% is an 8.3 path
    workdir, given = _make_workdir(root, spelling)
    install = root / "installed"
    _write_files(install, OLD)
    escaping = "../../escaped.txt"    # from staging: next to the workdir
    if source == "diff download":
        _write_files(workdir / "staging", NEW)
        (workdir / "staging_prebuilt.marker").touch()
    else:
        _write_zip(workdir, {**NEW, escaping: "outside"})
    if source == "zip, old staging":
        _write_files(workdir / "staging",
                     {"leftover.txt": "old", "_internal/leftover.dll": "old"})

    code, log, launches, output = _run_helper(workdir, given, install)

    assert code == 0, output
    assert "FAILED" not in log, output
    assert "robocopy ok" in log, output
    assert "update complete" in log, output
    # The guard still holds: the entry that leaves staging, and only that one.
    rejected = [] if source == "diff download" else [f"Autona/{escaping}"]
    assert re.findall(r"REJECT unsafe entry (.*)", log) == rejected, output
    assert not list(root.rglob("escaped.txt"))
    # _internal/ as released, without the old release's or a leftover's files.
    assert _installed(install) == {**NEW, "user_data/mine.txt": "mine"}
    assert not (install / "_internal" / "gone").exists()
    # The app once, then the helper's own clean-up.
    assert launches == [str(install / EXE_NAME), "powershell"], output
    _assert_cleaned_up(workdir, output)


@windows_only
def test_a_zip_without_the_exe_leaves_the_old_version_running(tmp_path):
    root = tmp_path.resolve()
    workdir, given = _make_workdir(root, "short")
    install = root / "installed"
    _write_files(install, OLD)
    _write_zip(workdir, {name: content for name, content in NEW.items()
                         if name != EXE_NAME})

    code, log, launches, output = _run_helper(workdir, given, install)

    assert code == 1, output
    assert f"FAILED: staging has no {EXE_NAME}" in log, output
    assert "REJECT" not in log, output
    assert _installed(install) == OLD
    assert launches == [str(install / EXE_NAME), "powershell"], output
    _assert_cleaned_up(workdir, output)


def test_the_slip_guard_compares_paths_of_one_origin():
    """Text level, so that it runs on every OS."""
    helper = HELPER.read_bytes().decode("utf-8-sig")
    # Expanded inside the install run's try (a throw puts the old version
    # back), after the check for a second helper (which must clean up
    # nothing), and before the first use.
    expanded = [helper.index(f"${name} = [System.IO.Path]::GetFullPath(${name})")
                for name in ("Zip", "Staging")]
    assert helper.index("another update helper is already running") < min(expanded)
    assert max(expanded) < helper.index("\n    Show-InstallWindow")
    # $Staging again between making the folder and building the guard's side.
    made = helper.index("New-Item -ItemType Directory -Path $Staging ")
    again = helper.index("$Staging = [System.IO.Path]::GetFullPath($Staging)", made)
    assert again < helper.index("$stagingFull = ")
    start = helper.index("[System.IO.Compression.ZipFile]::OpenRead($Zip)")
    extraction = helper[start:helper.index("ExtractToFile(", start)]
    code = re.sub(r"(?m)^\s*#.*$", "", extraction)
    assert "$stagingFull = $Staging.TrimEnd(" in code
    assert "$dest = Join-Path $stagingFull " in code
    assert "$destFull = [System.IO.Path]::GetFullPath($dest)" in code
    assert "$destFull.StartsWith($stagingFull, " in code
    assert "Resolve-Path" not in code, (
        "Resolve-Path keeps an 8.3 name that GetFullPath expands: the guard "
        "would reject every entry where %TEMP% is an 8.3 path")
