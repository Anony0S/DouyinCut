//! One-time bridge from the finite set of pre-signing Windows releases.
//! This catalog is compiled into the incoming verifier. Never load it from the
//! existing installation, its registry entries, or an unsigned sidecar.
use super::*;

#[derive(Deserialize)]
struct Release {
    version: String,
    files: Vec<usize>,
}

#[derive(Deserialize)]
struct Catalog {
    releases: Vec<Release>,
    files: Vec<Entry>,
}

fn catalog() -> Result<Catalog> {
    serde_json::from_str(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../packaging/windows/legacy-files.json"
    )))
    .map_err(err)
}

// Called only when both inventory files are absent and the main exe exists.
pub(super) fn prepare(root: &Path, new: &Manifest) -> Result<()> {
    identify_and_backup(root, new, &catalog()?)
}

fn identify_and_backup(root: &Path, new: &Manifest, catalog: &Catalog) -> Result<()> {
    let exe = checked_target(root, "douyincut.exe", true)?;
    let mut source = File::open(exe).map_err(err)?;
    let mut hash = Sha256::new();
    let size = io::copy(&mut source, &mut hash).map_err(err)?;
    let digest = format!("{:x}", hash.finalize());
    let release = catalog
        .releases
        .iter()
        .find(|release| {
            release.files.iter().any(|&index| {
                let f = &catalog.files[index];
                f.path == "douyincut.exe" && f.size == size && f.sha256 == digest
            })
        })
        .ok_or("无法确认 douyincut.exe 来自官方旧版，未覆盖任何文件。请保留原目录并选择空目录。")?;
    let version = &release.version;
    let owned: HashMap<_, _> = release
        .files
        .iter()
        .map(|&i| {
            let f = &catalog.files[i];
            (f.path.as_str(), f)
        })
        .collect();
    let cancel = AtomicBool::new(false);
    let mut changed = Vec::new();
    // Preflight the entire write set before creating even the backup directory.
    for f in &new.files {
        let name = f.path.to_ascii_lowercase();
        let previous = owned.get(name.as_str()).copied();
        let target = checked_target(root, &f.path, previous.is_some())?;
        if !target.try_exists().map_err(err)? {
            continue;
        }
        let previous = previous.ok_or_else(|| format!("非托管文件：{}", f.path))?;
        if !matches_file(&target, previous, &cancel) {
            return Err(format!(
                "文件与官方 v{version} 不一致或无法读取，已保留原件：{}。请先备份并移走冲突文件，或选择空目录。", f.path
            ));
        }
        if previous.sha256 != f.sha256 {
            changed.push((f, previous));
        }
    }
    if changed.is_empty() {
        return Ok(());
    }

    // The installer can fail after PrepareToInstall. Retain verified copies of
    // replaced files so recovery does not depend on the installer's temp dir.
    let backup = tempfile::Builder::new()
        .prefix(&format!(".douyincut-backup-{version}-"))
        .tempdir_in(root)
        .map_err(|e| format!("无法创建旧版程序备份：{e}"))?;
    for (f, previous) in changed {
        let source = safe(root, &f.path)?;
        let copy = backup.path().join(format!("{}.bak", f.path));
        fs::create_dir_all(copy.parent().unwrap()).map_err(err)?;
        let mut output = File::create_new(&copy).map_err(err)?;
        copy_verified(
            &mut File::open(source).map_err(err)?,
            &mut output,
            previous.size,
            &previous.sha256,
            &cancel,
            |_| {},
        )
        .map_err(|e| format!("备份 {} 失败：{e}", f.path))?;
        output.sync_all().map_err(err)?;
    }
    let _ = backup.keep();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(path: &str, bytes: &[u8]) -> Entry {
        Entry {
            path: path.to_owned(),
            size: bytes.len() as u64,
            sha256: format!("{:x}", Sha256::digest(bytes)),
        }
    }

    #[test]
    fn pinned_releases_are_unique_and_have_safe_complete_file_sets() {
        let catalog = catalog().unwrap();
        let mut versions = HashSet::new();
        let mut executables = HashSet::new();
        assert_eq!(catalog.releases.len(), 43);
        for r in &catalog.releases {
            assert!(versions.insert(r.version.as_str()));
            let mut paths = HashSet::new();
            for &i in &r.files {
                let f = &catalog.files[i];
                assert!(valid_path(&f.path) && f.path == f.path.to_ascii_lowercase());
                assert!(paths.insert(f.path.as_str()));
                assert_eq!(hex::decode(&f.sha256).unwrap().len(), 32);
                if f.path == "douyincut.exe" {
                    assert!(executables.insert(f.sha256.as_str()));
                    if r.version == "0.26.0" {
                        assert_eq!(
                            f.sha256,
                            "2f8893f848927ebcf51508760abe12aece7b90295da1b1ec44a4688e9eb56b8b"
                        );
                    }
                }
            }
            for path in [
                "douyincut.exe",
                "frontend/index.html",
                "runtime/douyincutruntime.exe",
                "media/ffmpeg.exe",
                "media/ffprobe.exe",
            ] {
                assert!(paths.contains(path), "{} {path}", r.version);
            }
        }
        assert!(versions.contains("0.26.0") && versions.contains("0.2.137"));
        assert_eq!(executables.len(), versions.len());
    }

    #[test]
    fn first_upgrade_checks_all_collisions_and_backs_up_only_replaced_files() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let old = Catalog {
            releases: vec![Release {
                version: "0.26.0".into(),
                files: vec![0, 1, 2],
            }],
            files: vec![
                entry("douyincut.exe", b"old"),
                entry("frontend/index.html", b"ok"),
                entry("media/lib.dll", b"unchanged"),
            ],
        };
        let new = Manifest {
            schema: 1,
            target: "windows-x64".into(),
            version: "0.27.1".into(),
            files: vec![
                entry("douyincut.exe", b"new"),
                entry("frontend/index.html", b"v2"),
                entry("media/lib.dll", b"unchanged"),
                entry("media/new.dll", b"additional"),
            ],
        };
        let exe = root.join("douyincut.exe");
        let html = root.join("frontend/index.html");
        let conflict = root.join("media/new.dll");
        fs::create_dir(root.join("frontend")).unwrap();
        fs::create_dir(root.join("media")).unwrap();
        fs::write(root.join("media/lib.dll"), b"unchanged").unwrap();
        fs::write(root.join("notes.txt"), b"user").unwrap();
        fs::write(&exe, b"bad").unwrap();
        assert!(identify_and_backup(root, &new, &old)
            .unwrap_err()
            .contains("douyincut.exe"));
        fs::write(&exe, b"old").unwrap();
        fs::write(&html, b"no").unwrap();
        assert!(identify_and_backup(root, &new, &old)
            .unwrap_err()
            .contains("frontend/index.html"));
        fs::write(&html, b"ok").unwrap();
        fs::write(&conflict, b"additional").unwrap();
        assert!(identify_and_backup(root, &new, &old)
            .unwrap_err()
            .contains("media/new.dll"));
        assert_eq!(fs::read(&conflict).unwrap(), b"additional");
        fs::remove_file(&conflict).unwrap();
        let backups = || {
            fs::read_dir(root)
                .unwrap()
                .flatten()
                .filter(|p| {
                    p.file_name()
                        .to_string_lossy()
                        .starts_with(".douyincut-backup-")
                })
                .map(|p| p.path())
                .collect::<Vec<_>>()
        };
        assert!(backups().is_empty());
        identify_and_backup(root, &new, &old).unwrap();
        let saved = backups();
        assert_eq!(saved.len(), 1);
        assert_eq!(
            fs::read(saved[0].join("douyincut.exe.bak")).unwrap(),
            b"old"
        );
        assert_eq!(
            fs::read(saved[0].join("frontend/index.html.bak")).unwrap(),
            b"ok"
        );
        assert!(!saved[0].join("media").exists());
        assert_eq!(fs::read(exe).unwrap(), b"old");
        assert_eq!(fs::read(root.join("notes.txt")).unwrap(), b"user");
    }

    #[test]
    fn incomplete_or_corrupt_signed_state_never_uses_legacy_recognition() {
        let key = ed25519_dalek::SigningKey::from_bytes(&[9; 32]).verifying_key();
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let target = Manifest {
            schema: 1,
            target: "windows-x64".into(),
            version: "0.27.1".into(),
            files: vec![entry("douyincut.exe", b"new")],
        };
        fs::write(root.join("douyincut.exe"), b"unknown").unwrap();
        assert!(check_full_install(root, &target, &key)
            .unwrap_err()
            .contains("官方旧版"));
        for name in [INVENTORY, SIGNATURE] {
            fs::write(root.join(name), b"invalid").unwrap();
            assert!(check_full_install(root, &target, &key)
                .unwrap_err()
                .contains("文件归属"));
            fs::remove_file(root.join(name)).unwrap();
        }
    }
}
