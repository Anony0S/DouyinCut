mod legacy;

use super::*;
use ed25519_dalek::{Signature, VerifyingKey};
use std::{
    collections::{HashMap, HashSet},
    io,
    process::{Command, Stdio},
};

type Result<T> = std::result::Result<T, String>;
fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}
const MAX_MANIFEST: u64 = 8 * 1024 * 1024;
const INVENTORY: &str = "installed.json";
const SIGNATURE: &str = "installed.json.sig";

pub(super) fn key() -> Result<VerifyingKey> {
    let raw = option_env!("DOUYINCUT_UPDATE_PUBLIC_KEY").unwrap_or("");
    let bytes = hex::decode(raw).map_err(err)?;
    VerifyingKey::from_bytes(
        &bytes
            .try_into()
            .map_err(|_| "此构建未配置发布公钥，无法验证在线更新")?,
    )
    .map_err(err)
}
pub(super) fn verify(key: &VerifyingKey, data: &[u8], sig: &[u8]) -> Result<()> {
    key.verify_strict(data, &Signature::from_slice(sig).map_err(err)?)
        .map_err(|_| "发布签名验证失败".into())
}

#[derive(Deserialize, Clone, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Entry {
    path: String,
    size: u64,
    sha256: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    schema: u32,
    target: String,
    version: String,
    files: Vec<Entry>,
}
fn valid_path(path: &str) -> bool {
    if path == "douyincut.exe" {
        return true;
    }
    matches!(
        path.split_once('/'),
        Some(("frontend" | "media" | "runtime", _))
    ) && path.split('/').all(|part| {
        let stem = part
            .split('.')
            .next()
            .unwrap()
            .trim_end()
            .to_ascii_uppercase();
        !part.is_empty()
            && !part.ends_with(['.', ' '])
            && part
                .bytes()
                .all(|b| (32..127).contains(&b) && !b"\\:\"*?<>|~".contains(&b))
            && !matches!(
                stem.as_str(),
                "AUX" | "CON" | "NUL" | "PRN" | "CONIN$" | "CONOUT$"
            )
            && !(stem.len() == 4
                && (stem.starts_with("COM") || stem.starts_with("LPT"))
                && stem.as_bytes()[3].is_ascii_digit())
    })
}
fn parse(key: &VerifyingKey, body: &[u8], sig: &[u8], version: &str) -> Result<Manifest> {
    let manifest = signed_manifest(key, body, sig)?;
    if manifest.version != version {
        return Err("清单版本错误".into());
    }
    Ok(manifest)
}

fn signed_manifest(key: &VerifyingKey, body: &[u8], sig: &[u8]) -> Result<Manifest> {
    verify(key, body, sig)?;
    let manifest: Manifest = serde_json::from_slice(body).map_err(err)?;
    if manifest.schema != 1 || manifest.target != "windows-x64" {
        return Err("清单版本或平台错误".into());
    }
    let mut seen = HashSet::new();
    let mut total = 0u64;
    for f in &manifest.files {
        if !valid_path(&f.path)
            || !seen.insert(f.path.to_ascii_lowercase())
            || f.sha256.len() != 64
            || !f
                .sha256
                .bytes()
                .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
        {
            return Err("清单路径或哈希无效".into());
        }
        total = total
            .checked_add(f.size)
            .filter(|n| *n < MAX_INSTALLER_SIZE)
            .ok_or("清单超限")?;
    }
    for name in [
        "douyincut.exe",
        "frontend/index.html",
        "runtime/douyincutruntime.exe",
        "media/ffmpeg.exe",
        "media/ffprobe.exe",
    ] {
        if !seen.contains(name) {
            return Err("清单缺少程序文件".into());
        }
    }
    Ok(manifest)
}

// Reject junctions and symlinks in every existing component, including the leaf.
fn safe(root: &Path, name: &str) -> Result<PathBuf> {
    let mut path = root.to_owned();
    for component in std::iter::once("").chain(name.split('/')) {
        path.push(component);
        match path.symlink_metadata() {
            Ok(m) => {
                #[cfg(windows)]
                {
                    use std::os::windows::fs::MetadataExt;
                    if m.file_attributes() & 0x400 != 0 {
                        return Err("拒绝更新重解析点".into());
                    }
                }
                if m.is_symlink() {
                    return Err("拒绝更新链接".into());
                }
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => break,
            Err(e) => return Err(err(e)),
        }
    }
    Ok(root.join(name))
}
fn inventory(root: &Path, version: &str, key: &VerifyingKey) -> Result<Manifest> {
    let manifest = installed_manifest(root, key)?;
    if manifest.version != version {
        return Err("本地清单版本错误".into());
    }
    Ok(manifest)
}

fn installed_manifest(root: &Path, key: &VerifyingKey) -> Result<Manifest> {
    let read = |name, limit| -> Result<Vec<u8>> {
        let mut bytes = vec![];
        File::open(safe(root, name)?)
            .map_err(err)?
            .take(limit + 1)
            .read_to_end(&mut bytes)
            .map_err(err)?;
        if bytes.len() as u64 > limit {
            return Err("清单超限".into());
        }
        Ok(bytes)
    };
    signed_manifest(key, &read(INVENTORY, MAX_MANIFEST)?, &read(SIGNATURE, 64)?)
}

fn install_paths() -> Result<(PathBuf, PathBuf)> {
    let root = PathBuf::from(std::env::args_os().nth(2).ok_or("安装路径缺失")?);
    if !root.is_absolute() {
        return Err("安装路径无效".into());
    }
    let exe = std::env::current_exe().map_err(err)?;
    Ok((root, exe.parent().ok_or("无法定位安装助手")?.to_owned()))
}

pub fn check_install_target() -> Result<()> {
    let (root, bundle) = install_paths()?;
    let key = key()?;
    let new = inventory(&bundle, env!("DOUYINCUT_VERSION"), &key)?;
    check_full_install(&root, &new, &key)
}

// Only cleanup failures after complete verification may permit launch.
pub enum InstallOutcome {
    Verified,
    CleanupWarning(String),
}

pub fn finish_install() -> Result<InstallOutcome> {
    let (root, bundle) = install_paths()?;
    let retire =
        std::env::args_os().nth(3).as_deref() == Some(std::ffi::OsStr::new("--retire-obsolete"));
    verify_install(&root, &bundle, env!("DOUYINCUT_VERSION"), &key()?, retire)
}

fn verify_install(
    root: &Path,
    bundle: &Path,
    version: &str,
    key: &VerifyingKey,
    retire: bool,
) -> Result<InstallOutcome> {
    let incoming = inventory(bundle, version, key)?;
    let installed = inventory(root, version, key)?;
    if incoming.files != installed.files {
        return Err("安装清单与完整包不一致".into());
    }
    let cancel = AtomicBool::new(false);
    let mut retained = HashSet::new();
    for file in &installed.files {
        if !matches_file(&safe(root, &file.path)?, file, &cancel) {
            return Err(format!("安装后校验失败：{}", file.path));
        }
        retained.insert(file.path.to_ascii_lowercase());
    }
    if retire {
        if let Err(reason) = retire_obsolete(root, bundle, key, &retained) {
            return Ok(InstallOutcome::CleanupWarning(reason));
        }
    }
    Ok(InstallOutcome::Verified)
}

// Inno saves the old signed inventory in its private temporary directory.
fn retire_obsolete(
    root: &Path,
    bundle: &Path,
    key: &VerifyingKey,
    retained: &HashSet<String>,
) -> Result<()> {
    let old = installed_manifest(&bundle.join("previous"), key)?;
    for file in &old.files {
        if retained.contains(&file.path.to_ascii_lowercase()) {
            continue;
        }
        let path = safe(root, &file.path)?;
        if !path.try_exists().map_err(err)? {
            continue;
        }
        let mut source = File::open(&path).map_err(|e| format!("无法核对 {}：{e}", file.path))?;
        if source.metadata().map_err(err)?.len() != file.size {
            continue;
        }
        let mut digest = Sha256::new();
        let size = io::copy(&mut source, &mut digest).map_err(err)?;
        if size == file.size && format!("{:x}", digest.finalize()) == file.sha256 {
            fs::remove_file(&path).map_err(|e| format!("无法清理 {}：{e}", file.path))?;
        }
    }
    Ok(())
}

fn check_full_install(root: &Path, new: &Manifest, key: &VerifyingKey) -> Result<()> {
    let mut owned = HashSet::new();
    if safe(root, INVENTORY)?.try_exists().map_err(err)?
        || safe(root, SIGNATURE)?.try_exists().map_err(err)?
    {
        let old = installed_manifest(root, key)
            .map_err(|e| format!("无法确认现有文件归属，请选择新目录：{e}"))?;
        owned.extend(old.files.into_iter().map(|f| f.path.to_ascii_lowercase()));
    } else if safe(root, "douyincut.exe")?.try_exists().map_err(err)? {
        // A missing half or invalid signature must never fall back to old installers.
        return legacy::prepare(root, new);
    }
    for f in &new.files {
        checked_target(root, &f.path, owned.contains(&f.path.to_ascii_lowercase()))?;
    }
    Ok(())
}

fn checked_target(root: &Path, name: &str, owned: bool) -> Result<PathBuf> {
    let path = safe(root, name)?;
    if path.try_exists().map_err(err)? && (!owned || !path.is_file()) {
        return Err(format!(
            "安装目录有同名非托管文件或目录，请先移走再重试：{name}"
        ));
    }
    Ok(path)
}

fn matches_file(path: &Path, f: &Entry, cancel: &AtomicBool) -> bool {
    File::open(path).is_ok_and(|mut input| {
        copy_verified(
            &mut input,
            &mut io::sink(),
            f.size,
            &f.sha256,
            cancel,
            |_| {},
        )
        .is_ok()
    })
}

struct Change {
    name: String,
    source: Option<usize>,
    offset: u64,
}
fn plan(root: &Path, old: &Manifest, new: &Manifest, cancel: &AtomicBool) -> Result<Vec<Change>> {
    let mut existing: HashMap<_, _> = old
        .files
        .iter()
        .map(|f| (f.path.to_ascii_lowercase(), f))
        .collect();
    let mut changes = vec![];
    let mut offset = 0;
    for (index, f) in new.files.iter().enumerate() {
        if cancel.load(Ordering::SeqCst) {
            return Err("下载已取消".into());
        }
        let path = checked_target(
            root,
            &f.path,
            existing.remove(&f.path.to_ascii_lowercase()).is_some(),
        )?;
        if !matches_file(&path, f, cancel) {
            changes.push(Change {
                name: f.path.clone(),
                source: Some(index),
                offset,
            })
        }
        offset += f.size;
    }
    for f in existing.into_values() {
        if matches_file(&safe(root, &f.path)?, f, cancel) {
            changes.push(Change {
                name: f.path.clone(),
                source: None,
                offset: 0,
            })
        }
    }
    Ok(changes)
}

#[derive(Clone)]
pub(super) struct Assets {
    pub prefix: String,
    pub size: u64,
}
const STAGE_PREFIX: &str = ".douyincut-stage-";
const OWNER: &str = ".douyincut-owner";

// Parent and helper may briefly overlap. The scavenger must get an exclusive
// lock and a directory-bound ownership record before deleting known files.
pub(super) struct StageDirectory {
    path: PathBuf,
    lease: Option<File>,
    cleanup: bool,
}

fn owner(path: &Path, exclusive: bool) -> Result<(File, usize)> {
    let name = path
        .file_name()
        .and_then(|n| n.to_str())
        .filter(|n| n.starts_with(STAGE_PREFIX))
        .ok_or("暂存目录无效")?;
    let file = File::open(safe(path, OWNER)?).map_err(err)?;
    if exclusive {
        file.try_lock().map_err(err)?
    } else {
        file.try_lock_shared().map_err(err)?
    }
    let mut record = String::new();
    (&file).take(256).read_to_string(&mut record).map_err(err)?;
    let count = record
        .strip_prefix(&format!("DouyinCut/1 {name} "))
        .and_then(|s| s.parse::<usize>().ok())
        .filter(|n| *n <= MAX_MANIFEST as usize)
        .ok_or("暂存标记无效")?;
    Ok((file, count))
}
impl StageDirectory {
    fn create(root: &Path, count: usize) -> Result<Self> {
        let temp = tempfile::Builder::new()
            .prefix(STAGE_PREFIX)
            .tempdir_in(root)
            .map_err(err)?;
        let name = temp.path().file_name().unwrap().to_string_lossy();
        let mut file = File::create_new(temp.path().join(OWNER)).map_err(err)?;
        write!(file, "DouyinCut/1 {name} {count}").map_err(err)?;
        drop(file);
        let guard = Self::claim(temp.path())?;
        let _ = temp.keep();
        Ok(guard)
    }
    fn claim(path: &Path) -> Result<Self> {
        let (lease, _) = owner(path, false)?;
        Ok(Self {
            path: path.to_owned(),
            lease: Some(lease),
            cleanup: true,
        })
    }
    fn path(&self) -> &Path {
        &self.path
    }
    pub(super) fn handoff(mut self) {
        self.cleanup = false;
    }
}

impl Drop for StageDirectory {
    fn drop(&mut self) {
        drop(self.lease.take());
        if self.cleanup {
            let _ = clean_stage(&self.path);
        }
    }
}
fn clean_stage(path: &Path) -> Result<()> {
    let (_lock, count) = owner(path, true)?;
    for entry in fs::read_dir(path).map_err(err)? {
        let name = entry.map_err(err)?.file_name();
        let Some(name) = name.to_str() else { continue };
        if name == INVENTORY
            || name == SIGNATURE
            || name
                .parse::<usize>()
                .is_ok_and(|i| i < count && i.to_string() == name)
        {
            fs::remove_file(safe(path, name)?).map_err(err)?;
        }
    }
    fs::remove_file(path.join(OWNER)).map_err(err)?;
    drop(_lock);
    fs::remove_dir(path).map_err(err)
}
pub(super) fn recover_stages(root: &Path) {
    if let Ok(entries) = fs::read_dir(root) {
        for entry in entries.flatten() {
            if entry
                .file_name()
                .to_string_lossy()
                .starts_with(STAGE_PREFIX)
            {
                let _ = clean_stage(&entry.path());
            }
        }
    }
}

pub(super) struct Stage {
    pub temp: StageDirectory,
    pub version: String,
}

async fn fetch(
    http: &reqwest::Client,
    url: &str,
    max: u64,
    cancel: &AtomicBool,
) -> Result<Vec<u8>> {
    let mut response = cancellable(cancel, http.get(url).send())
        .await?
        .error_for_status()
        .map_err(|e| err(e.without_url()))?;
    let mut bytes = vec![];
    while let Some(chunk) = cancellable(cancel, response.chunk()).await? {
        if (bytes.len() + chunk.len()) as u64 > max {
            return Err("附件过大".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(bytes)
}
pub(super) async fn checksum(
    http: &reqwest::Client,
    url: &str,
    cancel: &AtomicBool,
    key: &VerifyingKey,
) -> Result<Vec<u8>> {
    let bytes = fetch(http, url, 1024, cancel).await?;
    verify(
        key,
        &bytes,
        &fetch(http, &format!("{url}.sig"), 64, cancel).await?,
    )?;
    Ok(bytes)
}

pub(super) async fn download(
    host: &UpdateHost,
    assets: &Assets,
    version: &str,
    on_plan_ready: impl Fn() + Send,
) -> Result<()> {
    let root = std::env::current_exe()
        .map_err(err)?
        .parent()
        .unwrap()
        .to_owned();
    stage_files(host, assets, version, root, key()?, on_plan_ready).await
}

async fn stage_files(
    host: &UpdateHost,
    assets: &Assets,
    version: &str,
    root: PathBuf,
    key: VerifyingKey,
    on_plan_ready: impl Fn() + Send,
) -> Result<()> {
    let http = http_client()?;
    let cancel = &host.cancelled;
    let body = fetch(
        &http,
        &format!("{}.json", assets.prefix),
        MAX_MANIFEST,
        cancel,
    )
    .await?;
    let sig = fetch(&http, &format!("{}.json.sig", assets.prefix), 64, cancel).await?;
    let new = parse(&key, &body, &sig, version)?;
    if new.files.iter().map(|f| f.size).sum::<u64>() != assets.size {
        return Err("文件包长度错误".into());
    }
    let old = inventory(&root, env!("DOUYINCUT_VERSION"), &key)?;
    let temp = StageDirectory::create(&root, new.files.len())?;
    fs::write(temp.path().join(INVENTORY), body).map_err(err)?;
    fs::write(temp.path().join(SIGNATURE), sig).map_err(err)?;
    let changes = plan(&root, &old, &new, cancel)?;
    let total = changes
        .iter()
        .filter_map(|c| c.source)
        .map(|i| new.files[i].size)
        .sum();
    host.change(|s| {
        s.status.total_bytes = total;
        s.status.changed_files = changes.len();
        s.status.plan_ready = true;
        s.status.message = if total == 0 {
            "已完成比对，无需额外下载文件".into()
        } else {
            format!("正在准备 {} 项文件变更", changes.len())
        };
    });
    on_plan_ready();
    let mut done = 0;
    for change in changes {
        let Some(i) = change.source else { continue };
        let f = &new.files[i];
        let path = temp.path().join(i.to_string());
        let mut file = File::create_new(&path).map_err(err)?;
        let mut received = 0;
        let mut hash = Sha256::new();
        if f.size != 0 {
            let range = format!("{}-{}", change.offset, change.offset + f.size - 1);
            let mut response = cancellable(
                cancel,
                http.get(format!("{}.pack", assets.prefix))
                    .header("Range", format!("bytes={range}"))
                    .send(),
            )
            .await?;
            if response.status() != StatusCode::PARTIAL_CONTENT
                || response
                    .headers()
                    .get("content-range")
                    .and_then(|h| h.to_str().ok())
                    != Some(&format!("bytes {range}/{}", assets.size)[..])
            {
                return Err("服务器不支持精确分段下载".into());
            }
            while let Some(chunk) = cancellable(cancel, response.chunk()).await? {
                received += chunk.len() as u64;
                if received > f.size {
                    return Err("文件超长".into());
                }
                hash.update(&chunk);
                file.write_all(&chunk).map_err(err)?;
                host.record_download_progress(done + received);
            }
        }
        if received != f.size || format!("{:x}", hash.finalize()) != f.sha256 {
            return Err("文件长度或 SHA-256 校验失败".into());
        }
        file.sync_all().map_err(err)?;
        done += received;
    }
    let mut state = host.state.lock().map_err(err)?;
    if cancel.load(Ordering::SeqCst) {
        return Err("下载已取消".into());
    }
    state.speed.reset();
    state.status.download_speed_bps = 0;
    state.stage = Some(Stage {
        temp,
        version: version.into(),
    });
    state.status.phase = "ready".into();
    state.status.message = "变动文件已校验，等待安装确认".into();
    Ok(())
}

fn transaction(
    root: &Path,
    stage: &Path,
    old: &Manifest,
    new: &Manifest,
    finish: impl FnOnce() -> Result<()>,
) -> Result<()> {
    let cancel = AtomicBool::new(false);
    let mut changes = plan(root, old, new, &cancel)?;
    for c in &changes {
        if let Some(i) = c.source {
            if !matches_file(&safe(stage, &i.to_string())?, &new.files[i], &cancel) {
                return Err("暂存文件已变化，请重新下载".into());
            }
        }
    }
    let backup = tempfile::Builder::new()
        .prefix(".douyincut-backup-")
        .tempdir_in(root)
        .map_err(err)?;
    let mut undo = Vec::new();
    for name in [INVENTORY, SIGNATURE] {
        changes.push(Change {
            name: name.into(),
            source: Some(usize::MAX),
            offset: 0,
        });
    }
    let result = (|| {
        for c in changes {
            let dest = safe(root, &c.name)?;
            let saved = backup.path().join(&c.name);
            let existed = dest.try_exists().map_err(err)?;
            if existed {
                if !dest.is_file() {
                    return Err("更新目标不是文件".into());
                }
                fs::create_dir_all(saved.parent().unwrap()).map_err(err)?;
                fs::rename(&dest, &saved).map_err(err)?;
            }
            undo.push((dest.clone(), existed.then_some(saved), false));
            if let Some(index) = c.source {
                let name = if index == usize::MAX {
                    c.name
                } else {
                    index.to_string()
                };
                fs::create_dir_all(dest.parent().unwrap()).map_err(err)?;
                fs::rename(safe(stage, &name)?, dest).map_err(err)?;
                undo.last_mut().unwrap().2 = true;
            }
        }
        for f in &new.files {
            if !matches_file(&safe(root, &f.path)?, f, &cancel) {
                return Err(format!("安装后校验失败：{}", f.path));
            }
        }
        finish()
    })();
    if let Err(reason) = result {
        let mut failed = false;
        for (dest, saved, installed) in undo.into_iter().rev() {
            if installed {
                if let Err(e) = fs::remove_file(&dest) {
                    failed |= e.kind() != io::ErrorKind::NotFound
                }
            }
            if let Some(saved) = saved {
                failed |= fs::rename(saved, dest).is_err()
            }
        }
        if failed {
            return Err(format!(
                "更新失败：{reason}。回滚未完成，备份保留在 {}",
                backup.keep().display()
            ));
        }
        return Err(format!("更新失败，已回滚：{reason}"));
    }
    Ok(())
}

pub(super) fn launch_checked<T>(
    host: &UpdateHost,
    stage: Stage,
    key: &VerifyingKey,
    start: impl FnOnce(&Stage) -> Result<T>,
) -> Result<(Stage, T)> {
    let root = stage.temp.path().parent().ok_or("暂存目录无效")?;
    let old = inventory(root, env!("DOUYINCUT_VERSION"), key)?;
    let new = inventory(stage.temp.path(), &stage.version, key)?;
    let cancel = AtomicBool::new(false);
    for c in plan(root, &old, &new, &cancel)? {
        if let Some(i) = c.source {
            if !matches_file(
                &safe(stage.temp.path(), &i.to_string())?,
                &new.files[i],
                &cancel,
            ) {
                return Err("暂存文件校验失败，请重新下载".into());
            }
        }
    }
    match start(&stage) {
        Ok(child) => Ok((stage, child)),
        Err(e) => {
            // Only launch errors are retryable. The next attempt must validate again.
            host.change(|state| state.stage = Some(stage));
            Err(format!("无法启动安装助手，请解除占用或检查权限后重试：{e}"))
        }
    }
}

pub(super) fn launch(stage: &Stage, cache: &Path) -> Result<std::process::Child> {
    let exe = std::env::current_exe().map_err(err)?;
    fs::create_dir_all(cache).map_err(err)?;
    let helper = cache.join("apply.exe");
    if helper.try_exists().map_err(err)? {
        fs::remove_file(&helper).map_err(err)?
    }
    let mut output = File::create_new(&helper).map_err(err)?;
    io::copy(&mut File::open(exe).map_err(err)?, &mut output).map_err(err)?;
    drop(output);
    Command::new(helper)
        .arg("--apply-files")
        .arg(stage.temp.path())
        .arg(&stage.version)
        .arg(std::process::id().to_string())
        .stdin(Stdio::piped())
        .spawn()
        .map_err(err)
}

pub fn helper() -> Result<()> {
    let mut args = std::env::args_os().skip(2);
    let stage = PathBuf::from(args.next().ok_or("缺少暂存目录")?);
    let version = args
        .next()
        .and_then(|v| v.into_string().ok())
        .ok_or("缺少目标版本")?;
    let pid = args
        .next()
        .and_then(|v| v.to_string_lossy().parse::<u32>().ok())
        .ok_or("缺少进程编号")?;
    run_helper(stage, version, pid, io::stdin())
}

fn run_helper(stage: PathBuf, version: String, pid: u32, mut input: impl Read) -> Result<()> {
    let root = stage.parent().ok_or("安装路径无效")?;
    let current = env!("DOUYINCUT_VERSION");
    let next = semver::Version::parse(&version).map_err(err)?;
    if !stage.is_absolute()
        || !stage
            .file_name()
            .unwrap()
            .to_string_lossy()
            .starts_with(".douyincut-stage-")
        || next <= semver::Version::parse(current).map_err(err)?
        || !next.pre.is_empty()
        || !next.build.is_empty()
    {
        return Err("安装参数错误".into());
    }
    let _cleanup = StageDirectory::claim(&stage)?;
    let mut gate = [0; 1];
    if input.read_exact(&mut gate).is_err() || gate != [1] {
        return Ok(());
    }
    #[cfg(windows)]
    unsafe {
        use windows_sys::Win32::{
            Foundation::{CloseHandle, WAIT_OBJECT_0},
            System::Threading::{OpenProcess, WaitForSingleObject, PROCESS_SYNCHRONIZE},
        };
        let process = OpenProcess(PROCESS_SYNCHRONIZE, 0, pid);
        if !process.is_null() {
            let result = WaitForSingleObject(process, 90000);
            CloseHandle(process);
            if result != WAIT_OBJECT_0 {
                return Err("等待程序退出超时".into());
            }
        }
    }
    let instance = match crate::instance::CurrentUserInstance::acquire("com.douyincut.desktop")? {
        crate::instance::InstanceAcquisition::Primary(i) => i,
        _ => return Err("应用仍在运行，已中止安装".into()),
    };
    let key = key()?;
    let old = inventory(root, current, &key)?;
    let new = inventory(&stage, &version, &key)?;
    transaction(root, &stage, &old, &new, || {
        inventory(root, &version, &key)?;
        drop(instance);
        Command::new(root.join("douyincut.exe"))
            .spawn()
            .map_err(err)?;
        Ok(())
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use ed25519_dalek::{Signer, SigningKey};
    use serde_json::json;
    fn body(version: &str, files: &[(&str, &[u8])]) -> Vec<u8> {
        serde_json::to_vec(&json!({"schema":1,"target":"windows-x64","version":version,"files":files.iter().map(|(path,data)|json!({"path":path,"size":data.len(),"sha256":format!("{:x}",Sha256::digest(data))})).collect::<Vec<_>>() })).unwrap()
    }
    #[test]
    fn shutdown_waits_for_cancelled_workers_and_releases_ready_files() {
        let dir = tempfile::tempdir().unwrap();
        for _ in 0..3 {
            let host = std::sync::Arc::new(UpdateHost::default());
            let worker = host.clone();
            let (done, finished) = std::sync::mpsc::channel();
            host.change(|s| s.download_done = Some(finished));
            let temp = StageDirectory::create(dir.path(), 1).unwrap();
            let path = temp.path().to_owned();
            fs::write(path.join("0"), b"partial").unwrap();
            let task = std::thread::spawn(move || {
                while !worker.cancelled.load(Ordering::SeqCst) {
                    std::thread::yield_now();
                }
                drop(temp);
                done.send(()).unwrap();
            });
            host.shutdown();
            assert!(!path.exists());
            assert!(ensure_available(&host.state.lock().unwrap()).is_err());
            task.join().unwrap();
        }
        let host = UpdateHost::default();
        let temp = StageDirectory::create(dir.path(), 1).unwrap();
        let path = temp.path().to_owned();
        host.change(|s| {
            s.stage = Some(Stage {
                temp,
                version: "9.0.0".into(),
            })
        });
        host.shutdown();
        assert!(!path.exists());
    }

    #[test]
    fn helper_early_return_and_startup_cleanup_preserve_foreign_files_and_backups() {
        let root = tempfile::tempdir().unwrap();
        let dir = root.path();
        let temp = StageDirectory::create(dir, 2).unwrap();
        let path = temp.path().to_owned();
        fs::write(path.join("1"), b"payload").unwrap();
        recover_stages(dir);
        assert!(path.join("1").exists());
        temp.handoff();
        run_helper(path.clone(), "99.0.0".into(), 1, &b""[..]).unwrap();
        assert!(!path.exists());

        let backup = dir.join(".douyincut-backup-example");
        let foreign = dir.join(".douyincut-stage-example");
        for protected in [&backup, &foreign] {
            fs::create_dir(protected).unwrap();
            fs::write(protected.join("0"), b"keep").unwrap();
        }
        let temp = StageDirectory::create(dir, 1).unwrap();
        let path = temp.path().to_owned();
        fs::write(path.join("0"), b"obsolete").unwrap();
        fs::write(path.join("notes.txt"), b"mine").unwrap();
        temp.handoff();
        recover_stages(dir);
        assert!(!path.join("0").exists());
        assert!(path.join("notes.txt").exists());
        assert!(backup.join("0").exists());
        assert!(foreign.join("0").exists());
    }

    #[test]
    fn full_upgrade_retires_obsolete_files_before_the_next_version_reintroduces_them() {
        let key = SigningKey::from_bytes(&[17; 32]);
        let public = key.verifying_key();
        let write_inventory = |root: &Path, version: &str, files: &[(&str, &[u8])]| {
            let bytes = body(version, files);
            fs::create_dir_all(root).unwrap();
            fs::write(root.join(INVENTORY), &bytes).unwrap();
            fs::write(root.join(SIGNATURE), key.sign(&bytes).to_bytes()).unwrap();
        };
        let b: Vec<(&str, &[u8])> = vec![
            ("douyincut.exe", b"exe"),
            ("frontend/index.html", b"html"),
            ("runtime/DouyinCutRuntime.exe", b"py"),
            ("media/ffmpeg.exe", b"ff"),
            ("media/ffprobe.exe", b"fp"),
        ];
        let mut a = b.clone();
        a.push(("runtime/extra.dll", b"owned"));
        let c = body("3.0.0", &a);
        let next = parse(&public, &c, &key.sign(&c).to_bytes(), "3.0.0").unwrap();
        for modified in [false, true] {
            let root = tempfile::tempdir().unwrap();
            let bundle = tempfile::tempdir().unwrap();
            let dir = root.path();
            let tmp = bundle.path();
            for (name, data) in &a {
                let path = dir.join(name);
                fs::create_dir_all(path.parent().unwrap()).unwrap();
                fs::write(path, data).unwrap();
            }
            let extra = dir.join("runtime/extra.dll");
            if modified {
                fs::write(&extra, b"mine!").unwrap();
            }
            fs::write(dir.join("runtime/unknown"), b"owned").unwrap();
            write_inventory(dir, "1.0.0", &a);
            write_inventory(tmp, "2.0.0", &b);
            let target = inventory(tmp, "2.0.0", &public).unwrap();
            check_full_install(dir, &target, &public).unwrap();
            let previous = tmp.join("previous");
            fs::create_dir(&previous).unwrap();
            for name in [INVENTORY, SIGNATURE] {
                fs::copy(dir.join(name), previous.join(name)).unwrap();
                fs::copy(tmp.join(name), dir.join(name)).unwrap();
            }
            // A failed installation or invalid old signature must not authorize cleanup.
            fs::write(dir.join("douyincut.exe"), b"bad").unwrap();
            assert!(verify_install(dir, tmp, "2.0.0", &public, true).is_err());
            assert!(verify_install(dir, tmp, "2.0.0", &public, false).is_err());
            assert!(extra.exists());
            fs::write(dir.join("douyincut.exe"), b"exe").unwrap();
            fs::remove_file(dir.join("frontend/index.html")).unwrap();
            assert!(verify_install(dir, tmp, "2.0.0", &public, true).is_err());
            assert!(extra.exists());
            fs::write(dir.join("frontend/index.html"), b"html").unwrap();
            fs::write(previous.join(SIGNATURE), [0; 64]).unwrap();
            assert!(matches!(
                verify_install(dir, tmp, "2.0.0", &public, true).unwrap(),
                InstallOutcome::CleanupWarning(_)
            ));
            assert!(matches!(
                verify_install(dir, tmp, "2.0.0", &public, false).unwrap(),
                InstallOutcome::Verified
            ));
            assert!(extra.exists());
            write_inventory(&previous, "1.0.0", &a);
            assert!(matches!(
                verify_install(dir, tmp, "2.0.0", &public, true).unwrap(),
                InstallOutcome::Verified
            ));
            assert_eq!(fs::read(dir.join("runtime/unknown")).unwrap(), b"owned");
            let changes = plan(dir, &target, &next, &AtomicBool::new(false));
            let full = check_full_install(dir, &next, &public);
            if modified {
                assert_eq!(fs::read(extra).unwrap(), b"mine!");
                assert!(changes.is_err() && full.is_err());
            } else {
                assert!(!extra.exists());
                full.unwrap();
                let changes = changes.unwrap();
                assert_eq!(changes.len(), 1);
                assert_eq!(changes[0].name, "runtime/extra.dll");
            }
        }
    }

    #[test]
    fn full_install_checks_ownership_even_without_a_previous_delta_attempt() {
        let key = SigningKey::from_bytes(&[13; 32]);
        let public = key.verifying_key();
        let root = tempfile::tempdir().unwrap();
        let dir = root.path();
        let mut files: Vec<(&str, &[u8])> = vec![
            ("douyincut.exe", b"exe"),
            ("frontend/index.html", b"old"),
            ("runtime/DouyinCutRuntime.exe", b"py"),
            ("media/ffmpeg.exe", b"ff"),
            ("media/ffprobe.exe", b"fp"),
        ];
        let old_bytes = body("1.0.0", &files);
        files.push(("media/custom.dat", b"new"));
        let target = body("2.0.0", &files);
        let new = parse(&public, &target, &key.sign(&target).to_bytes(), "2.0.0").unwrap();
        check_full_install(dir, &new, &public).unwrap();
        fs::create_dir(dir.join("media")).unwrap();
        fs::write(dir.join("media/custom.dat"), b"mine").unwrap();
        assert!(check_full_install(dir, &new, &public).is_err());
        fs::write(dir.join(INVENTORY), &old_bytes).unwrap();
        fs::write(dir.join(SIGNATURE), key.sign(&old_bytes).to_bytes()).unwrap();
        let old = installed_manifest(dir, &public).unwrap();
        assert!(plan(dir, &old, &new, &AtomicBool::new(false)).is_err());
        assert!(check_full_install(dir, &new, &public)
            .unwrap_err()
            .contains("media/custom.dat"));
        assert_eq!(fs::read(dir.join("media/custom.dat")).unwrap(), b"mine");
        fs::rename(dir.join("media/custom.dat"), dir.join("media/saved.dat")).unwrap();
        fs::write(dir.join("media/ffmpeg.exe"), b"old").unwrap();
        check_full_install(dir, &new, &public).unwrap();
        fs::write(dir.join(SIGNATURE), [0; 64]).unwrap();
        assert!(check_full_install(dir, &new, &public).is_err());
    }

    #[test]
    fn rejects_unsafe_paths() {
        for name in [
            "workspace.json",
            "frontend/../x",
            "media/C:evil",
            "runtime/CON.txt",
            "runtime/a\\b",
            "frontend/x. ",
            "media//x",
            "media/COM1",
            "runtime/A~1",
        ] {
            assert!(!valid_path(name), "{name}")
        }
    }
    #[tokio::test]
    async fn signed_jump_only_requests_changed_bytes_and_rolls_back() {
        use std::net::TcpListener;
        let key = SigningKey::from_bytes(&[8; 32]);
        let public = key.verifying_key();
        let current = env!("DOUYINCUT_VERSION");
        for fail in [false, true] {
            let root = tempfile::tempdir().unwrap();
            let dir = root.path();
            let mut files: Vec<(&str, &[u8])> = vec![
                ("douyincut.exe", b"exe"),
                ("frontend/index.html", b"old"),
                ("runtime/DouyinCutRuntime.exe", b"py"),
                ("media/ffmpeg.exe", b"ff"),
                ("media/ffprobe.exe", b"fp"),
                ("frontend/obsolete", b"old"),
            ];
            for (path, data) in &files {
                let dest = dir.join(path);
                fs::create_dir_all(dest.parent().unwrap()).unwrap();
                fs::write(dest, data).unwrap();
            }
            fs::write(dir.join("frontend/user"), b"keep").unwrap();
            let before = body(current, &files);
            fs::write(dir.join(INVENTORY), &before).unwrap();
            fs::write(dir.join(SIGNATURE), key.sign(&before).to_bytes()).unwrap();
            files.pop();
            files[1].1 = b"new";
            let after = body("9.0.0", &files);
            let signature = key.sign(&after).to_bytes();
            assert!(parse(&public, &after, &signature, "8.0.0").is_err());
            assert!(parse(&public, &after, &[0; 64], "9.0.0").is_err());
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let prefix = format!("http://{}", listener.local_addr().unwrap());
            let server = std::thread::spawn(move || {
                for (n, data) in [after.as_slice(), &signature, b"new"]
                    .into_iter()
                    .enumerate()
                {
                    let (mut socket, _) = listener.accept().unwrap();
                    let mut buf = [0; 4096];
                    let len = socket.read(&mut buf).unwrap();
                    let status = if n == 2 {
                        assert!(String::from_utf8_lossy(&buf[..len])
                            .to_lowercase()
                            .contains("range: bytes=3-5"));
                        "206 Partial Content\r\nContent-Range: bytes 3-5/12"
                    } else {
                        "200 OK"
                    };
                    write!(
                        socket,
                        "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        data.len()
                    )
                    .unwrap();
                    socket.write_all(data).unwrap();
                }
            });
            let host = UpdateHost::default();
            stage_files(
                &host,
                &Assets {
                    prefix: format!("{prefix}/test"),
                    size: 12,
                },
                "9.0.0",
                dir.to_owned(),
                public,
                || {},
            )
            .await
            .unwrap();
            server.join().unwrap();
            // A stale full-package click must not start a request or replace the
            // verified delta, even if connectivity is gone or cancel arrives late.
            host.change(|s| {
                s.status.incremental = true;
                s.candidate = Some(Candidate {
                    assets: None,
                    version: "9.0.0".into(),
                    url: "offline".into(),
                    checksum_url: "offline".into(),
                    filename: "fixture.exe".into(),
                    size: 999,
                });
            });
            for full in [true, false] {
                let (_, finished) = std::sync::mpsc::channel();
                assert!(
                    matches!(prepare_download(&host,full,false,finished),Err(e) if e.contains("已就绪"))
                );
                cancel_active_download(&host);
                assert!(!host.cancelled.load(Ordering::SeqCst));
                let state = host.state.lock().unwrap();
                assert_eq!(state.status.phase, "ready");
                assert!(state.status.incremental && state.download_done.is_none());
                assert_eq!(
                    fs::read(state.stage.as_ref().unwrap().temp.path().join("1")).unwrap(),
                    b"new"
                );
            }
            let ready = {
                let mut state = host.state.lock().unwrap();
                assert_eq!(state.status.downloaded_bytes, 3);
                assert!(ensure_available(&state).is_err());
                state.stage.take().unwrap()
            };
            assert!(
                launch_checked::<()>(&host, ready, &public, |_| Err("apply.exe 占用".into()))
                    .is_err()
            );
            let retry = host.state.lock().unwrap().stage.take().unwrap();
            let (ready, ()) = launch_checked(&host, retry, &public, |_| Ok(())).unwrap();
            let stage = ready.temp.path();
            let old = inventory(dir, current, &public).unwrap();
            let new = inventory(stage, "9.0.0", &public).unwrap();
            let result = transaction(dir, stage, &old, &new, || {
                if fail {
                    Err("模拟启动失败".into())
                } else {
                    Ok(())
                }
            });
            assert_eq!(result.is_err(), fail);
            assert_eq!(
                fs::read(dir.join("frontend/index.html")).unwrap(),
                if fail { b"old" } else { b"new" }
            );
            assert_eq!(dir.join("frontend/obsolete").exists(), fail);
            assert_eq!(fs::read(dir.join("frontend/user")).unwrap(), b"keep");
            inventory(dir, if fail { current } else { "9.0.0" }, &public).unwrap();
        }
    }
}
