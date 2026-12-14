# Windows 随包媒体工具（工单 03）

## 构建输入

当前锁定 Gyan Windows x64 静态构建 `9.0.2-essentials_build-www.gyan.dev`。v0.27.0 构建时已核对 FFmpeg 与 ffprobe 的版本输出，以及两项程序、LICENSE、README.txt 的 SHA-256。packaging/windows/media-manifest.json 记录来源、四个文件的 SHA-256 和需要的编码器，不根据 PATH 自动选择别的版本。

先取得该版本的完整解压目录，使用显式路径准备工具：

~~~powershell
./.venv/Scripts/python.exe scripts/prepare-windows-media.py --source 'C:/构建依赖/ffmpeg-9.0.2-essentials_build'
./scripts/build-windows-session.ps1 -MediaSource 'C:/构建依赖/ffmpeg-9.0.2-essentials_build'
~~~

媒体准备步骤另外要求版本匹配的 `packaging/windows/media-sources.json`。该清单记录来源和本地文件摘要。当前文件明确记录 `redistribution_ready: false`，它不是完整 SBOM、对应源码归档或许可证包。

准备阶段验证 bin/ffmpeg.exe、bin/ffprobe.exe、LICENSE、README.txt 的哈希，并实际枚举 libx264、aac、pcm_s16le、mjpeg 编码器。验证成功后复制这四个文件、来源清单和资源 manifest 到 `.runtime/windows-packaging/media/`。冻结运行时再核验来源清单哈希。PyInstaller 使用显式资源目录，构建前再次核对清单。二进制不提交到 Git。

冻结输出 _internal/media/ 包含四个文件与 manifest.json。生产运行时先验证全部文件哈希，再以绝对路径传给三个后台角色。冻结程序忽略开发环境中的 DOUYINCUT_FFMPEG / DOUYINCUT_FFPROBE，资源缺失或损坏直接报错，不回退全局工具。源码开发仍可由 Settings / 环境变量指定工具；统一启动器会在子进程环境中优先指定当前或主 Git 工作树 `.runtime/windows-packaging/media/` 的完整 FFmpeg / ffprobe 工具对，无需设置持久系统变量。该启动器定位不改变冻结运行时行为。

## 许可证与对外发布边界

本次保留上游 GPL v3 LICENSE、包含构建配置及来源的 README.txt，并随冻结资源分发。它们证明本地输入的许可证声明，不能代替完整的再分发准备。

### 历史核查（8.1 full）

以下 8.1 的核验记录仅适用于当时的构建，不能作为 9.0.2 的对应源码或许可证明。

来源研究记录在 `.scratch/windows-packaging/research-media-sources.md`。2026-10-28 已下载 Gyan 8.1 full ZIP，整体 SHA-256 与 release API 的上游值一致；压缩包中的 `ffmpeg.exe`、`ffprobe.exe`、`LICENSE`、`README.txt` SHA-256 均与当时锁定文件一致。FFmpeg 主源码归档固定到提交 `9047fa1b084f76b1b4d065af2d743df1b40dfb56`，已下载并验证包含源码、LICENSE.md 与 COPYING.GPLv3；归档及两份许可证的大小和 SHA-256 记录在 `media-sources.json` 与本地 `.runtime/windows-packaging/media-source-evidence/download-record.json`。

本地 README 列出 70 个外部库版本，FFmpeg 实测 build configuration 记录 102 个开关；依赖表仍含未固定的 `openal-soft latest`。Gyan 发布压缩包包含二进制、README 和许可证，但不含主源码或外部依赖源码。检查的 release API 只列二进制归档；`GyanD/codexffmpeg` 仓库递归树仅含 README 与 funding 文件；官方构建页介绍构建类型、分支和库范围，没有该固定 release 对应的获取依赖、补丁和复现构建配方。逐项外部源码、确切许可证原文、构建脚本、补丁和工具链尚未收齐。机器可读的 `media-sources.json` 将已核验材料与待补资料区分，并保持 `redistribution_ready: false`。不得把 FFmpeg 主源码与许可证误称为 Gyan 静态构建全部对应源码或完整许可审查结论。

Gyan 在其他版本的对应源码询问中要求使用官方邮箱联系，并提供应用和组织链接；公开答复见 [#249](https://github.com/GyanD/codexffmpeg/issues/249#issuecomment-6264377917)、[#250](https://github.com/GyanD/codexffmpeg/issues/250#issuecomment-6380032174)、[#251](https://github.com/GyanD/codexffmpeg/issues/251#issuecomment-6380026779)。这些不是本项目版本的供应方答复。询问稿已准备于 `.scratch/windows-packaging/gyan-corresponding-source-request.md`；需填入真实公开身份链接后由发布方从官方邮箱发出。没有发送请求，完整材料也尚未交付。

### 当前分发范围

当前规格仅涵盖用户个人本机安装和使用；固定媒体资源、哈希校验及实际流程验收已按此范围完成。当前不计划上架商店或向他人提供安装包，因此无需为本次个人使用准备应用 / 组织公开链接或向供应方发送询问。若将来计划向他人提供安装包，必须先取得并核验该固定构建的完整可访问对应源码、构建材料及相关许可证，按实际分发方式核对义务，再由明确的发布验收把媒体依赖记录为可再分发。上游材料缺失时，需要先选择并重新固定可追溯构建，再完整回归；不可静默替换依赖。`redistribution_ready: false` 继续准确表示对外分发材料未齐，不表示个人本机打包或功能验收未完成。

## 无付费媒体验收

~~~powershell
./.venv/Scripts/python.exe scripts/verify-windows-media.py --runtime desktop/src-tauri/runtime/DouyinCutRuntime/DouyinCutRuntime.exe --keep-output .runtime/m03
~~~

--keep-output 必须是不存在的隔离目录；不指向真实工作数据。省略时自动使用临时目录。验证器复制冻结程序，在中文 / 空格工作路径运行，PATH 只保留 Windows 系统目录，同时将媒体环境变量设为不存在的程序，证明生产包使用随包工具。

验收使用 6 秒红 / 蓝画面及 440 / 880 Hz 音轨，真实上传、探测、任务执行、认证 Cookie、SSE、视频 Range、方案调整 / 审核、预览与最终 MP4 / SRT 均走冻结生产 API。通过解码画面颜色、音频过零次数、音视频时长及字幕顺序核对内容；比较哈希确认原视频和历史成片保持不变。缺少工具时验证启动失败且没有后台角色。

云端仅在运行时停止时写入当前格式的已成功 ASR / 决策缓存，模型域名使用 .invalid，进程注入假凭据，实际付费请求为零。没有新增生产 mock 模式或绕过认证。此项不覆盖真实 OSS 上传、模型传输、计费及退出重发。

源码测试在公开导出 / worker 边界注入文件系统写入拒绝，验证原视频和已发布成片不被清理。任务错误明确显示输出目录及权限、空间、占用排查提示，临时目录按当前机制清理。

自动验收报告 acceptance.json 区分“生产前端静态资源已服务”与“原生界面已点击”。前端导入、方案保存、审核和导出语义由现有 Vue 行为脚本回归；受限环境中的 WebView 自动交互仍有缺口。普通桌面用户确认单独记录到 manual-acceptance.json，不能把行为脚本记作实际原生界面验收。

## 2026-10-27 验证结果

最终报告为 .runtime/m03-final/acceptance.json，包含正常退出和缺工具拒绝检查；仅在全部检查通过后发布 passed。后端完整 225 项测试、前端全部 11 组脚本、Vue 类型检查、生产构建、冻结基础会话、Rust SessionHost 集成测试通过。规范 / 规格复审发现的上传错误反馈和报告时机问题已修复并复核。

首次较长路径验收第二次预览发生过 PermissionError；原路径再次导出和后续更长目录完整冻结复验成功，当前无法稳定复现。没有证据确定路径长度或占用为根因，未加入盲目重试；现有日志可记录后续媒体文件系统异常。

普通桌面入口为项目根目录 launch-media-check.cmd，使用 .runtime/m03-final/desktop-check/ 独立程序副本、独立 WebView profile 和合成工作区。验收步骤为打开“用户 原视频.mp4”项目，核对源视频、已有预览 / 成片可播放、字幕和路径可见，再执行一次当前已审核方案导出；可另导入 .runtime/m03-final/用户 原视频.mp4 验证文件选择。不要在测试配置启动云端分析，也不要选真实素材。

2026-10-27 用户反馈“我已经进行测试了，功能正常”，记录所要求的普通桌面播放 / 导出流程人工验收通过，证据见 .runtime/m03-final/manual-acceptance.json。再次导入属于此前可选步骤，用户没有逐项说明，故不单独宣称该步骤或全部支持格式已经人工实测。自动报告保留其原有 not_automated 标记；完整对应源码及外部许可证仍未完成。

### 2026-10-27：下载并核验固定上游材料

- FFmpeg 固定提交 `9047fa1b084f76b1b4d065af2d743df1b40dfb56` 的源码归档已从 GitHub API 下载到 `.runtime/windows-packaging/media-source-evidence/ffmpeg-source.tar.gz`，SHA-256 `f989a6d8605ea13687af9eac793e177089b943c66b59f8ecb0d85fe490d5bdf7`；已检查归档含 `fftools/ffmpeg.c`、`LICENSE.md`、`COPYING.GPLv3`。两份固定提交许可证也已下载并记录 SHA-256。
- Gyan `ffmpeg-8.1-full_build.zip` 已下载并匹配官方 release API SHA-256 `587b1c37de29c5003d01cf65da10001bac43a58b88e61af0fc77c61daff04761`。包内 FFmpeg、ffprobe、LICENSE、README 的 SHA-256 与当前已使用资源全部一致，锁定二进制来源得到验证。
- 进一步检查 Gyan release API、项目 GitHub 递归树和官方构建页。发布仍只提供二进制归档，项目树没有构建配方；官方页面描述 full / essentials 内容，不含固定版本外部依赖获取、补丁或完整复现配方。
- Gyan 静态构建中的 70 项外部依赖源码及许可证未收齐，`openal-soft` 版本仍记为 `latest`。因此主 FFmpeg 源码已取得，但完整 Corresponding Source / 构建脚本仍不完整，来源清单继续 `redistribution_ready: false`，工单 03 的媒体再分发验收保持未完成。

### 2026-10-27：来源清单与隔离导入验收准备

- 新增 `.scratch/windows-packaging/research-media-sources.md` 与 `packaging/windows/media-sources.json`，固定完整 FFmpeg 提交、Gyan 发布 ZIP 的上游摘要、实测构建配置和 README 中的 70 个外部库版本；源码包未能经本轮 TLS 下载验证，所有未收齐资料明示为缺口，并将 `redistribution_ready` 保持为 false。
- 构建准备 CLI 现在要求版本及 README 摘要匹配的来源清单，并将其纳入冻结运行时哈希校验；缺失、错版或篡改时拒绝构建 / 启动。新增公开 CLI 验证 6 项通过。已用固定媒体工具重备资源，并重建冻结运行时；完整媒体验收再次通过，真实付费请求数为 0。
- 原生文件选择器导入仍未由用户验收。运行 `uv run python scripts/prepare-windows-media-import-check.py` 会生成新空工作区、测试版及 `launch-import-check.cmd`；测试输入是合成 6 秒 160×120 视频，云端设置指向 `.invalid`。请在退出所有其他 DouyinCut 窗口后启动该 launcher，在“新建视频项目”选择 fixture 输出中 `synthetic_video` 指向的文件，等项目加载并确认显示 6 秒及 160×120，然后通过托盘菜单退出；不要点击云端分析。成功后原文件 SHA-256 不变、导入副本与项目素材由隔离工作区接收。此项仍需真实 Windows 文件选择器桌面操作，自动 API 上传不替代它。
- GPL 对应源码、外部库精确许可证及完整构建材料仍未齐备，工单 03 继续保持 `ready-for-human`；工单 05 因 03 未完成，暂不能开始。

### 2026-10-27：隔离导入启动器误拦截修正

用户报告启动后只有命令窗口，无应用窗口。复现发现：PowerShell `Get-Process` 在未找到应用进程时，即便使用 `-ErrorAction SilentlyContinue`，原命令仍返回 1；批处理因此误走“已有进程”分支，根本没有启动桌面程序，运行时日志也未生成。启动器现在在未找到进程时显式 `exit 0`，找到进程仍 `exit 1`。同步修正生成脚本及已交付 `1793108258504987400/launch-import-check.cmd`，无需另建或清空工作区。修正后同一检查连续两次在无匹配进程时放行；另用实际存在的 `cmd` 进程验证拦截分支仍有效。证据记录于测试目录 `launcher-check.json`；它验证启动检查的退出码，不代表原生应用窗口或文件选择器验收通过。

### 2026-10-27：用户确认原生导入正常

用户按修正后的启动 / 原生文件选择器导入步骤复测并回复“可以 工作正常”。据此记录普通桌面启动、文件选择及项目导入人工验收通过。只读核对隔离工作区发现导入任务成功，素材为 6 秒、160×120；结果指向同一素材记录，副本位于隔离工作区 `recordings/imports/`，副本及原输入 SHA-256 与准备时一致。证据保存为 `.runtime/windows-packaging/media-import-check/1793108258504987400/manual-acceptance.json`，区分用户桌面反馈与本地只读验证，不表示所有支持格式或真实云端流程已测试。

工单 03 的导入验收项现已完成；完整对应源码、外部库许可证及构建配方仍是唯一未完成项，故继续保持 `ready-for-human`，不解除工单 05 的依赖。

### 2026-10-28：按个人本机使用范围完成工单 03

用户确认软件仅供个人使用，暂不计划应用商店上架或向他人提供安装包。工单 03 的冻结媒体功能、桌面播放 / 导出和文件选择器导入均已完成；此前记录的对应源码、外部库许可证及构建配方缺口不阻止当前个人本机使用，因此工单 03 标记为 `resolved` 并解除工单 05、10 的前置依赖。`packaging/windows/media-sources.json` 仍保持 `redistribution_ready: false`，没有把未取得的材料标记为齐备。
