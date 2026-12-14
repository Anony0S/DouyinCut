'''Isolated Inno test for the production [Run] and setup callbacks.

The probe replaces the app and records launches. No shortcuts, uninstall
registration, network access or changes to the user's DouyinCut installation.
'''
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


PACKAGING = Path(__file__).resolve().parents[2] / "packaging/windows"
ISCC = next((path for path in (
    Path(r"C:\Program Files\Inno Setup 7\ISCC.exe"),
    Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
) if path.is_file()), None)

PROBE = r'''
#![windows_subsystem="windows"]
use std::{env,fs,io::Write,path::PathBuf};
fn main() {
    let mut args = env::args_os().skip(1);
    match args.next().as_deref().and_then(|s|s.to_str()) {
        Some("--check-install-target") => (),
        Some("--finish-install") => {
            let dir = PathBuf::from(args.next().unwrap());
            let cleanup = args.next().is_some_and(|v|v=="--retire-obsolete");
            fs::write(dir.join("verified"),if cleanup {"upgrade"}else{"fresh"}).unwrap();
            let code = fs::read_to_string(dir.join("result")).unwrap();
            std::process::exit(code.parse().unwrap());
        }
        None => {
            let exe = env::current_exe().unwrap();
            let dir = exe.parent().unwrap();
            let mut log = fs::OpenOptions::new().create(true).append(true)
                .open(dir.join("launches")).unwrap();
            writeln!(log,"{}",dir.join("verified").exists()).unwrap();
        }
        _ => std::process::exit(99),
    }
}
'''

FIXTURE = r'''
#define UpdatePrefix "installed"
#define AppName "DouyinCutProbe"
#define AppExeName "douyincut.exe"
[Setup]
AppName=DouyinCutLaunchFixture
AppVersion=1
DefaultDirName={src}\fixture
Uninstallable=no
PrivilegesRequired=lowest
DisableDirPage=yes
DirExistsWarning=no
UsePreviousAppDir=no
CloseApplications=no
OutputBaseFilename=verify
[Files]
Source: "installed.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "installed.json.sig"; DestDir: "{app}"; Flags: ignoreversion
Source: "douyincut.exe"; DestDir: "{app}"; Flags: ignoreversion
'''

# Capture the predicate used by the interactive checkbox without opening a wizard.
# For one case remove only the probe from the installer's own temporary directory.
HOOK = r'''
  if CurStep = ssDone then
    SaveStringToFile(ExpandConstant('{app}\checkbox'), IntToStr(Ord(CanLaunchInstalledApp())), False);
  if (CurStep = ssPostInstall) and FileExists(ExpandConstant('{app}\missing')) then
    DeleteFile(ExpandConstant('{tmp}\{#AppExeName}'));
'''


@unittest.skipUnless(sys.platform == "win32" and ISCC and shutil.which("rustc"),
                     "Requires Windows, Inno Setup and rustc")
class InstallerLaunchTests(unittest.TestCase):
    def test_launch_requires_successful_verification(self):
        source = (PACKAGING / "installer.iss").read_text(encoding="utf-8")
        logic = source[source.index("[Run]"):source.index("function InitializeUninstall")]
        self.assertIn("postinstall skipifsilent; Check: CanLaunchInstalledApp", logic)
        logic = logic.replace("DouyinCut-InstallerGuard", "DouyinCut-TestFixture-Guard")
        step = "  if CurStep <> ssPostInstall then Exit;"
        self.assertEqual(logic.count(step), 1)
        with tempfile.TemporaryDirectory(prefix="DouyinCut smoke ") as temporary:
            root = Path(temporary)
            (root / "check.rs").write_text(PROBE, encoding="utf-8")
            subprocess.run(["rustc", "--edition=2021", "check.rs", "-o", "douyincut.exe"],
                           cwd=root, check=True)
            for name in ("installed.json", "installed.json.sig"):
                (root / name).write_bytes(b"new")
            shutil.copy(PACKAGING / "update.iss", root)
            (root / "verify.iss").write_text(FIXTURE + logic.replace(step, HOOK + step), encoding="utf-8-sig")
            subprocess.run([ISCC, "/Q", f"/O{root}", "verify.iss"], cwd=root, check=True)
            for case, code, allowed in (
                ("failed", 1, False), ("missing", 0, False), ("unknown", 42, False),
                ("verified", 0, True), ("cleanup-warning", 20, True), ("fresh", 1, False),
                ("manual", 0, True),
            ):
                with self.subTest(case=case):
                    target = root / case
                    target.mkdir()
                    (target / "result").write_text(str(code), encoding="ascii")
                    if case != "fresh":
                        (target / "installed.json").write_bytes(b"old")
                        (target / "installed.json.sig").write_bytes(b"old")
                    if case == "missing":
                        (target / "missing").touch()
                    # A real, already exited fixture parent exercises the /UPDATEPID path.
                    with subprocess.Popen([sys.executable, "-c", "pass"]) as parent:
                        parent.wait()
                    args = [root / "verify.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES",
                            "/NORESTART", "/SP-", f"/DIR={target}", f"/LOG={target}/setup.log"]
                    if case != "manual":
                        args.append(f"/UPDATEPID={parent.pid}")
                    result = subprocess.run(args, cwd=root, timeout=30)
                    if not allowed:
                        log = (target / "setup.log").read_text(encoding="utf-8-sig")
                        self.assertIn("已阻止启动", log)
                        self.assertIn("空目录重新安装", log)
                    self.assertEqual(result.returncode, 0 if allowed else 1)
                    self.assertEqual((target / "checkbox").read_text(), "1" if allowed else "0")
                    if case == "missing":
                        self.assertFalse((target / "verified").exists())
                    else:
                        self.assertEqual((target / "verified").read_text(),
                                         "fresh" if case == "fresh" else "upgrade")
                    launches = target / "launches"
                    auto_launch = allowed and case != "manual"
                    deadline = time.monotonic() + (4 if auto_launch else 0.5)
                    while not launches.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    time.sleep(0.15)
                    self.assertEqual(launches.read_text().splitlines() if launches.exists() else [],
                                     ["true"] if auto_launch else [])
