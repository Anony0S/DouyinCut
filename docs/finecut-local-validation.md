# 精剪 Agent（Finecut v2）本地验证记录

当前规格依据：[精剪 Agent 规格](../.trellis/spec/project/finecut.md) · [验收清单](../.trellis/spec/project/acceptance.md)

## 启动与回归命令

在主工作区运行，环境为 Python 3.12（`uv`）、Node.js 20/22（`pnpm 10`）与随包 FFmpeg / ffprobe（`desktop/src-tauri/runtime/media/` 或 `.runtime/windows-packaging/media/`）。开发启动器会启动真实后台 worker；点击开始剪辑并在授权弹窗确认后，会使用本机云端配置并可能产生服务商费用。

```powershell
# 开发启动（浏览器）或 Tauri 桌面端
uv run python scripts/dev.py
pnpm --dir desktop run tauri dev

# 后端回归（离线模拟云端，零付费调用）
$env:PATH = "$PWD\desktop\src-tauri\runtime\media;$env:PATH"
uv run --project backend pytest `
  backend/tests/test_finecut.py `
  backend/tests/test_finecut_agent_v2.py `
  backend/tests/test_finecut_cost.py `
  backend/tests/test_finecut_evidence.py `
  backend/tests/test_finecut_guard.py `
  backend/tests/test_finecut_publish_handoff.py `
  backend/tests/test_finecut_recovery.py `
  backend/tests/test_finecut_rendering.py `
  backend/tests/test_publish.py `
  backend/tests/test_roughcut.py -q -o cache_dir=.scratch/pytest_cache

# 前端构建与交互检查
pnpm --dir desktop build
pnpm --dir desktop test:finecut
pnpm --dir desktop test:publish
pnpm --dir desktop test:roughcut
pnpm --dir desktop test:routing
```

> 所有后端自动化测试使用隔离临时目录与本地传输替身截获云端请求，不修改用户业务数据库、不读取或修改原始视频、不产生付费云端调用。当本机 `.scratch/commerce-finecut/examples/manifest.json` 缺失时，07 / 04 原片回放项自动跳过。

## Finecut v2 自动化核验覆盖范围

1. **协议与零重型依赖渲染（`test_finecut_rendering.py`）**
   - 中文字体探测（微软雅黑 / 黑体 / 宋体）与 TrueType/TTC 缺字预检（拦截私用区/缺字字符，防止豆腐块上线）。
   - 多声部温暖和弦伴奏合成（`pulse` / `breeze`，48kHz 立体声 WAV）及本地音乐目录安全扫描（深度 ≤ 2、跳过符号链接/联接点、拒绝路径穿越）。
   - 全布局 9:16 H.264/AAC 成片与 3:4（1080×1440）四层渐变封面渲染：`single`（含二维推近、`clean_boxes`、段内多补镜 `sub_shots`）、`split_2`、`split_3`、`editorial_card`、`pip`（18px 真圆角蒙版）。
   - `libass` 微动效契约：成片脚本包含对照卡标题滑入、多格标签 90ms 错峰弹出、角标左滑与短字幕缓出；单帧预览（`preview_scene_frame`）保持静态全不透明。
   - 音频管线同步回归：6 镜含 `highpass` + `loudnorm` + `12ms acrossfade` + 无声补镜混合后音画时长误差 < 50ms，原声与混音均独立校验 RMS > −60 dBFS。
   - 本机 `07 雪山物语` 与 `04 暖绒小蛮腰` 离线实片成片与封面渲染校验。

2. **本地预筛、4 工具主动看片与双模型独立审片（`test_finecut_agent_v2.py`、`test_finecut_guard.py`、`test_finecut_recovery.py`）**
   - `vision.py` 本地 FFmpeg `scdet` + `signalstats` 0-Token 视觉特征扫描缓存、4×4 毫秒水印网格、3–4 fps 动作条。
   - 受控轮次 4 工具循环（`search_speech` / `browse_contact_sheet` / `inspect_action_strip` / `preview_scene_frame`）、请求级工具缓存与轨迹落库。
   - 跨供应商独立审片配置与密钥解析（支持 `finecut_review_api_key` 凭据槽与百炼 `compatible-mode/v1` 回退，HTTP 422 拦截非法槽位，密钥绝不落 SQLite）。
   - `target="position"` 局部改稿默认锁定 `anchor ± 1` 之外的全部无关分镜，0 次重复渲染锁定分段，并验证 `PlannedCut` 毫秒解析后再裁定锁定区间。
   - 显式退出中断保护、同版本缓存恢复、`target="music"` 纯换曲 0 创作调用。

3. **事实核验去误杀与人工确认放行（`test_finecut_evidence.py`、`test_finecut_publish_handoff.py`）**
   - 保留未核实促销价、无单位优惠价、买赠与跨镜连续价格承诺拦截，保留原声与商品资料数值冲突核查。
   - 放行正常尺码讲解（如“身高 170 穿 2 码”）与常规“手持/比搭”描述，排除内部 `cut.alternatives` 误触发，相邻短字幕以逗号分隔防数字粘连，允许有声作品内 ≤5s 无声补镜。
   - 待确认版本支持人工核实放行（`POST /api/v1/finecut/{version}/confirm`），显式记录人工确认并重签摘要，不伪造自动审片通过。
   - 交接发布助手完整同步 9:16 成片、3:4 封面、商品信息及 `publish_title` / `publish_body` / `#话题`，原有粗剪与剪映草稿流程不受影响。

## 实机验收与未自动覆盖边界

- **已在本机 Tauri 桌面端实测通过**：真实云端创作（含 60s 档位生成 ~60s / 15 镜成片）、局部位置改稿与缓存复用、人工确认放行、交接并打开抖音发布页、本地音乐库与独立审片设置弹窗及连接测试。
- **需按实际环境持续验收**：不同云端服务商的带声视频审片模型兼容性与账单费用、长时间直播监控并行时的资源占用、以及签名 Windows 安装包内的完整运行周期。
