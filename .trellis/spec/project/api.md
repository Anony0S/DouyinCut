# 本地接口与前端路由

[返回项目规格与文档入口](index.md)。维护规则和迁移来源见索引；原章节编号保留用于追溯。

## 7. 本地接口

所有接口前缀 `/api/v1`，长任务返回任务 ID。只维护当前流程需要的接口。

| 接口 | 当前用途 |
| --- | --- |
| `POST /auth` | 本地会话 Cookie |
| `GET /health` | 认证的桌面会话就绪检查，返回 status / version；处理时只返回固定状态 |
| `GET /projects` | page（默认 1）、page_size（默认 24，最大 100）、search（匹配文件名、商品名、来源直播间）、status（`all` / `pending` / `processing` / `paused` / `failed` / `attention` / `completed` / `cancelled`）、sort（`created` 默认按添加时间倒序 / `updated` 按最近更新倒序）；自动排除仅通过精剪导入且无粗剪草稿/方案/任务的 `purpose=finecut` 素材及对应导入占位卡；返回 items（含 `created_at`、`updated_at`、来源直播间、最新封面 ID、方案数、草稿标记、任务数与 `primary_job`）/ total / page / page_size / pages / `status_counts` / `pending_imports` |
| `GET /projects/{asset_id}` | 当前视频、资料草稿、同源方案 / 候选 / 产物 / 相关任务及最新分析。同源方案返回各自最新修订，按首次创建时间和方案 ID 倒序排列 |
| `PATCH /projects/{asset_id}` | 保存 product_name、prompt_id、prompt_name、instructions、supplement（可选本视频补充要求，最多 1000 字符）、target_duration_us（15000000–120000000，默认 60000000）、duration_tolerance_us（0–30000000，默认 15000000） |
| `DELETE /projects/{asset_id}` | 删除项目及本地专属数据；活动任务时拒绝，OSS 临时音频保留 |
| `POST /assets/upload?filename=...&purpose=...` | 认证的原始二进制流，本地复制与排队探测；可选 `purpose`（默认 `project`，精剪页直接添加传 `finecut`）标记素材归属 |
| `POST /assets/import-local` | Windows 桌面文件选择器提交原件绝对路径 `path`。复制到工作目录，排队探测并保存原件位置和文件标识。 |
| `GET /assets`、`GET /assets/{id}/media`、`GET /assets/{id}/thumbnail` | 素材查询、原素材范围预览与项目卡片低清首帧缩略图（磁盘缓存于 `previews/thumbnails/<asset_id>.jpg`，删除项目时一并清理） |
| `POST /assets/{id}/analyze` | product_name、prompt_id、prompt_name、instructions、supplement、target_duration_us、duration_tolerance_us、refresh_asr、short_filler_filter 及可选临时覆盖模型 `model_provider_id` / `model_id`。short_filler_filter 默认 null，开启时传对象，内含 max_chars（整数，至少 1，默认 5）和 max_duration_ms（整数，至少 100，默认 1000），两者均为严格上界。任务快照保存过滤设置、模板名称与解析后的模型配置及密钥槽位，生成的方案保留 prompt_name |
| `GET /plans`、`PATCH /plans/{id}`、`DELETE /plans/{id}` | 方案查询、保存新版本 / 自动排队预览（保存时自动为手动从全量 ASR 插入或按句界扩展的同项目片段生成新候选并重映射字幕）、删除单个方案及其本地产物 |
| `POST /plans/{id}/approve` | 审核保存版本；当前界面不调用 |
| `POST /plans/{id}/exports` | 只接受 format=mp4，默认 mp4；当前界面不调用 |
| `POST /plans/{id}/jianying-drafts` | body 包含 revision、可选 cover_id 及 reference_ids（默认空列表）。带封面时 cover_id 必须属于同一视频项目、方案和修订，reference_ids 为弹窗内本地及平台参考图标识，必须属于同一视频项目；所传参考图缺失返回 410。后台为该修订创建新草稿并返回任务 |
| `POST /product-platform/products/images` | 取星斗参考图。body 包含 asset_id、product_id 和可选 refresh（默认 false）。按项目来源直播间当前绑定选择平台；手动导入的视频沿用星斗。星斗 product_id 对应详情 `xdBizId`，缓存按项目、平台及商品 ID 隔离。星动力参考图随项目商品查询返回。返回本地图片 ID、接口地址及 cached 状态，不持久化带签名的原始图片 URL |
| `POST /assets/{asset_id}/cover-references` | 以原始文件内容上传当前项目的本地参考图，支持 PNG、JPEG、WebP，大小上限 20 MiB。返回可用于封面任务的 `id` 和本机预览 `url`。 |
| `GET /assets/{asset_id}/cover-references` | 返回当前项目本地上传的参考图列表 `images`。 |
| `GET /assets/{asset_id}/cover-references/{image_id}` | 读取当前项目已获取或上传的参考图 |
| `DELETE /assets/{asset_id}/cover-references/{image_id}` | 删除当前项目本地上传的参考图。图片被活动封面或剪映草稿任务引用时返回 409。 |
| `POST /assets/{asset_id}/covers` | body 包含 plan_id、revision、reference_id、prompt（包含商品名称的提示词快照，最多 4300 字符）。校验当前已保存方案修订后排队 `cover` 任务，使用独立 OpenAI Images 兼容服务生成草稿列表封面 |
| `GET /assets/{asset_id}/covers/{cover_id}/media` | 读取成功封面任务的本地图片结果；封面与方案修订及视频项目绑定 |
| `GET /assets/{asset_id}/covers/{cover_id}/original` | 读取同项目成功封面任务的生图服务原图；不存在或已删除时返回 410 |
| `GET /exports`、`GET /exports/{id}/media` | 产物历史与播放 |
| `GET/POST /live/monitors`、`PATCH/DELETE /live/monitors/{id}` | 抖音监控项列表、添加、修改设置（auto_record / notify_live / notify_offline / notify_split_complete）、移除；活动录制期间拒绝删除 |
| `PATCH /live/monitors/{id}/product-platform` | body.binding 保存直播间商品平台绑定，传 null 解除绑定。新增直播间也可传 product_platform。达多多填写 ip_id，星动力从当前签约达人选择 ip_id |
| `GET/POST /live/monitors/{id}/product-catalog` | 读取达多多同步状态，或排队更新本地目录 |
| `GET/POST /live/monitors/{monitor_id}/sessions/{session_id}/product-availability` | 读取星斗 / 星动力当前场次批量商品库存检测进度（`state`、`checked`、`total`、`error`、`error_code`），或排队按本场去重商品限速串行检测并写入本机缓存；未绑定或达多多返回 409，登录失效返回 401 |
| `GET /live/monitors?window_start=…&window_end=…&include_end_recording=…` | 两个 Unix 秒时间戳须成对提供且开始早于结束；不提供范围时使用服务端最近 24 小时。按窗口返回每个直播间所有相交场次，不限 20 场。已结束场次要求 started < window_end 且 ended > window_start；录制中默认要求 started < window_end。include_end_recording=true 时额外包含恰好在 window_end 开始录制的场次；前端今天及历史日期窗口均发送 false，排除恰好次日 00:00 开始的录制。省略范围时采用服务端最近窗口语义。无效或非有限范围返回 422。列表内的场次只返回摘要：id、status、started、ended、end_time_source 与 product_error（该场次存在商品列表获取错误，或商品消息连接状态为 error），不含分段、讲解区间、商品片段等详情；详情按场次标识读取 |
| `GET /live/monitors/{monitor_id}/sessions/{session_id}` | 按稳定场次标识读取完整当前详情（分段、商品事件、讲解区间、商品片段、当前商品、监听状态与目录错误），不受时间窗口限制。每条讲解区间附带纯本地读取的 `platform_product`（达多多从本地目录匹配，星斗 / 星动力从本机缓存读取，未绑定或无商品名返回 null）。商品片段的 `status` 记录生成与导入状态，`project_status` 为导入前的 null 或导入后的 `roughcut_*`、`draft_*`、`project_missing`，判定见[商品视频片段状态](live-monitoring.md#页面)。成功读取但该直播间下无此场次时返回 200 / null，前端据此确认选择已失效；鉴权错误或存储失败保持非成功响应，不伪装成 null |
| `POST /live/monitors/{monitor_id}/sessions/{session_id}/product-listener/retry` | 当前录制场次在商品列表或商品消息连接错误时请求重试；由监控进程按错误类型刷新商品目录、重连消息或两者同时执行；已有目录且只有消息连接异常时不请求目录，重复请求或无可重试错误返回 409 |
| `DELETE /live/monitors/{monitor_id}/sessions/{session_id}` | 删除已结束场次的监控记录及未导入、未被项目引用的场次目录文件；录制中、导入中、商品片段活动任务或项目引用保护时返回 409；返回删除记录数、清理文件数 / 体积及保留文件数 |
| `POST /live/monitors/{id}/recording` | action=start / stop 手动开始或停止录制；未开播时开始返回 409 |
| `POST /live/segments/{id}/import` | 内部媒体块导入端点；当前界面不调用 |
| `POST /live/segments/{id}/open` | body 的 reveal=true 在资源管理器中选中文件，否则用系统默认播放器打开；仅限直播录制目录内的现有文件 |
| `DELETE /live/segments/{id}` | 内部媒体块清理端点；当前界面不调用，活动或被项目引用时返回 409 |
| `GET /live/product-periods/{id}/split-plan` | 获取单次讲解的来源分段、缺失 / 待封存状态及切分任务状态 |
| `POST /live/product-periods/{id}/product-clips` | body 的 confirmed_missing_segment_ids 确认缺失来源；按该次讲解已封存部分排队，部分缺失先返回确认信息，无新增区间返回 noop，全部来源不可用返回 409 |
| `POST /live/sessions/{session_id}/product-clips/merge` | body 的 period_ids 必须是同一场次、同一商品 ID 的至少两次讲解；按录制顺序拼接已封存窗口并创建单个独立成品。缺失来源先返回 confirmation_required，confirmed_missing_sources 按 `period_id:segment_id` 确认后只拼可用窗口；所选讲解无已封存可用内容返回 noop |
| `GET /live/monitors/{monitor_id}/product-periods/search` | 搜索当前直播间全部历史场次的商品讲解，支持 `keyword`（商品名或商品 ID）、`days`、`min_duration_seconds`、`only_available`、`sort`（`time_desc` / `time_asc` / `duration_desc`）、`limit`、`offset`；返回总条数、场次起止时间、可用时长、首个已封存来源及纯本地读取的平台库存缓存 |
| `GET/POST /live/monitors/{monitor_id}/cross-session-merges` | 读取该直播间的跨场次合并历史（含活动任务进度与导入后项目状态）；POST 提交 `period_ids`（至少 2 次同直播间讲解，不限同场次或同商品 ID）、可选 `product_name` 和 `confirmed_missing_sources`，按录制时间正序排队跨场次合并任务并输出至 `cross_merged/` 目录 |
| `POST /live/product-clips/{id}/import` | 将单场、单场合并或跨场次合并商品片段及所属直播间 ID 排入 import 任务，成功后创建记录来源直播间的视频项目；可选传 `{"auto_roughcut": true}` 在导入成功后按当前默认剪辑模板自动排队 `analyze` 粗剪（云端/OSS 配置或凭据缺失返回 400，状态冲突或无商品名返回 409） |
| `POST /live/product-clips/batch-import` | body 传 `clip_ids`（1–100 条）与可选 `auto_roughcut`（默认 false），保序去重批量排队导入或导入并按默认模板自动粗剪；`auto_roughcut=true` 时先整体校验云端/OSS 配置（缺失返回 400），单条不符合条件记入 `skipped` 而不阻塞其余片段 |
| `POST /live/product-clips/{id}/open` | body 的 reveal=true 在资源管理器中选中文件，否则用系统默认播放器打开；仅限直播录制目录内的现有文件 |
| `DELETE /live/product-clips/{id}` | 删除商品片段记录；未导入时同时删除录制目录内片段文件，已导入时保留项目文件；生成中 / 导入中返回 409 |
| `GET /jobs`、`GET /jobs/{id}` | 任务状态；列表支持 limit / offset 或配对的 before_created / before_id 游标、以及可选 `scope`（`all` / `active` / `attention` / `live_clips`）与 `asset_id` 筛选，按 created DESC、id DESC 排序，并附带解析后的 `asset_id` 与 `display_title`；任务栏每次请求 21 条展示 20 条 |
| `GET /activity` | 需本地认证的只读标题栏摘要。返回快照时间 `time`、活动任务总数 `active`、优先执行中再排队的前 8 项 `jobs`、最近更新的 3 项已暂停任务 `paused`（不计入活动总数）、按更新时间倒序的最近 6 项成功或失败结果 `recent`、按开录时间排序的当前录制 `recordings`（直播间与场次标识、名称、开始时间和当前商品名）。任务仅含标识、类型、状态、进度、更新时间、项目标识和显示名称，不返回配置、原始任务参数、输出路径或错误详情。 |
| `GET /activity/resources` | 需本地认证的只读系统资源摘要。返回本机 CPU 与内存占用百分比 `cpu_percent`、`memory_percent` 和工作目录所在磁盘可用字节数 `free_bytes`。不可用的读数返回 `null`，不返回路径、进程或文件信息。 |
| `GET /jobs-summary` | 全部任务的 total、updated_at、active、attention、live_clips_active、live_clips_attention 汇总 |
| `POST /jobs/{id}/pause`、`resume`、`cancel`、`retry` | 任务控制；普通重试不解除 ASR 未确定标记 |
| `POST /jobs/{id}/acknowledge_asr_uncertain` | 用户核查云端请求记录后，释放当前素材 / 接口 / ASR 模型的未确定标记并重新排队；不删除成功缓存 |
| `GET /jobs/{id}/transcript` | 查看汇总全量 ASR 对话与源时间戳 |
| `GET /jobs/{id}/error-detail` | 完整脱敏错误详情 |
| `GET /events` | fetch SSE，`jobs` 携带与 `/jobs-summary` 相同的六项汇总。首次连接、重连、任务增删或状态变化时发送完整汇总；仅进度变化时附加 `progress_jobs`（变化任务的 `{id, kind}` 数组），仅续租或进度值未变时只发心跳注释。新连接先建立状态修订基线，之后新建或状态变化另发 `job-status-changed`，删除、进度和心跳不触发提醒。共用认证、退避重连与卸载取消，已连接的流连续 20 秒未收到数据（包括心跳）时取消读取并退避重连 |
| `GET /settings/cover-prompts`、`POST /settings/cover-prompts`、`PUT/DELETE /settings/cover-prompts/{prompt_id}` | 读取和管理当前工作目录共享的封面提示词。新增和修改传 name（最多 80 字符）和 prompt（Markdown，最多 4000 字符），两项必填。列表条目含 id、name、prompt |
| `GET /settings/editing-prompts`、`POST /settings/editing-prompts`、`PUT/DELETE /settings/editing-prompts/{prompt_id}`、`POST /settings/editing-prompts/{prompt_id}/default` | 读取和管理当前工作目录共享的剪辑要求模板。新增和修改传 name（最多 80 字符）、prompt（Markdown，最多 4000 字符）和可选 is_default；`/default` 将指定模板设为新项目唯一默认项；列表条目含 id、name、prompt、is_default。首次返回“通用商品口播”默认模板 |
| `GET /settings/models`、`POST/PATCH/DELETE /settings/models/providers[/{id}]` | 读取和管理模型服务商列表（预设模板、协议、Base URL / 可选端点覆盖、模型清单与能力标签、凭据脱敏状态）；每个服务商密钥以 `provider_api_key:<id>` 存于系统凭据存储，首次读取自动从旧版 `config/cloud` 无损迁移 |
| `POST /settings/models/fetch-models`、`POST /settings/models/test` | 代理调用服务商 `GET {base_url}/models` 拉取模型清单并推断能力标签；或按模型能力发起单次轻量连通性测试（不保存表单或创建业务任务） |
| `PUT /settings/models/assignments` | 保存粗剪、智能精剪、语音识别、封面生图与发布标题五个场景的默认模型绑定及超时/并发参数，并同步至 `config/cloud` |
| `GET/PATCH /settings/cloud`、`PATCH /settings/cloud/oss`、`POST /settings/secrets` | 读取/兼容写入云端配置与独立保存 OSS Endpoint / Bucket；密钥保存至系统凭据存储，配置加载仅返回状态及缩略值 |
| `POST /settings/cloud/test-model` | 保留的文本连接探测接口；按 body.config 与可选 api_key 测试文本生成，不保存设置或密钥 |
| `POST /settings/cloud/test-oss` | 本地认证后按 body.config 的 oss_endpoint、oss_bucket 与可选 access_key_id / access_key_secret 测试小对象上传；两项空密钥分别使用已保存凭据。返回 ok、elapsed_ms、message，不保存表单或创建任务；总等待不超过 30 秒及进程清理时间，未授权返回 401 |
| `POST /settings/secrets/{name}/reveal` | 显式获取完整密钥（支持 `provider_api_key:<id>`、OSS、抖音 Cookie 及兼容槽位），禁止缓存 |
| Tauri `scan_douyin_login` | 仅限本机工作台发起。独立官方抖音窗口扫码后，原生层使用现有会话令牌调用 `POST /settings/secrets` 保存 `douyin_cookie`，返回 `saved` 及掩码预览或 `cancelled`。 |
| Tauri `open_xingdongli_products` | 本机工作台传当前直播间 ID，打开或聚焦同源的星动力商品列表窗口。窗口通过现有本机会话读取商品，地址只携带直播间 ID。 |
| Tauri `xingdongli_products_always_on_top` | 商品列表窗口读取自身的系统置顶状态，传 `pinned` 布尔值时先设置再返回当前状态。 |
| Tauri `open_live_product_search` | 本机工作台传当前直播间 ID，打开或聚焦同源的跨场次商品搜索与合并窗口（`/live-product-search.html?monitor_id=...`）。 |
| Tauri `live_product_search_always_on_top`、`open_project_in_workbench` | 跨场次商品搜索合并窗口切换自身系统置顶状态，或在主工作台聚焦并跳转到指定 `asset_id` 的粗剪编辑页。 |
| `GET /product-platform/status` | 只返回星斗本机登录状态、脱敏账号和所选合作范围，不返回令牌 |
| `POST /product-platform/send-code`、`login` | body.mobile；登录另外包含 sms_code，验证码不持久化；发送成功后本服务会话内限制 60 秒再次发送 |
| `POST /product-platform/scope`、`logout` | 选择关联范围 main_ip_id，或清理本机登录；不登出用户其他浏览器 |
| `GET /product-platform/daduoduo` | 读取已绑定达多多的直播间及其目录状态 |
| `GET /product-platform/xingdongli` | 读取星动力本机状态、脱敏账号信息和签约达人 |
| `POST /product-platform/xingdongli/send-code`、`login`、`refresh`、`logout` | send-code 传 mobile 发送短信验证码（本服务会话内 60 秒冷却）。login 传 mobile 和 sms_code 登录并验证后保存令牌与签约达人（验证码不持久化）。refresh 验证已保存令牌并刷新账号与达人。logout 清除本机登录 |
| `POST /product-platform/products/search` | 直播商品查询传 monitor_id，项目参考图搜索传 asset_id。星斗和达多多要求非空 keyword，返回 product、scope_name 和 can_add_to_showcase；星斗对首条有直播记录的商品额外通过 `/prod/live/live/product/queryByParam` 与 `/prod/live/live/segment/getProduct` 获取并校验匹配的 `detailUrl` 写入 `promotion_url`，无直播记录、商品不匹配或获取失败时为 null。星动力直播间允许空 keyword 和非负偏移 start，另返回 products、total、start、length。星动力的 sort_type 支持 time（默认）、todaySales、sales、7Sales、30Sales，sort_order 支持 desc（默认）和 asc，分别传给平台的 sortType 和 sortOrder。星动力商品的 listing_time 取自 createTime，promotion_url 取自 promotionUrl，缺失或为空时为 null。直播间未绑定、达人不在当前账号名单或尚无达多多本地目录时返回 409。星动力项目参考图查询要求非空 keyword，从首条商品的 productImg 下载参考图，并在 reference_images 返回本地 id 和 url。无匹配或缺少受支持的图片地址时返回空数组；下载失败时仍返回已匹配的商品，reference_images 为空，并返回 reference_image_error。refresh 默认 false，复用同项目、签约达人、商品的缓存，传 true 时重新下载。达多多项目参考图请求返回 409 / REFERENCE_IMAGES_UNSUPPORTED |
| `POST /product-platform/products/add-to-showcase` | 直播间调用传 monitor_id 和星斗平台商品 ID（platform_product_id）。后端检查当前绑定并从所选合作范围读取 `ipId` 与 `memberTalentId` 执行单商品添加。返回 `{added: true}`，星斗登录失效返回 401，平台不支持或缺少范围或达人关联时返回 409 |
| `GET/PUT /settings/jianying-drafts`、`POST /settings/jianying-drafts/open` | 读取和保存剪映草稿根目录配置（`drafts_dir` 传已存在的绝对目录路径，传 `null` 恢复自动探测 Windows 默认剪映目录）；`open` 在 Windows 资源管理器打开当前生效草稿目录，缺失时返回 409 |
| `GET/PUT /settings/jianying-subtitle-style` | 读取和保存剪映草稿字幕样式预设（字号、垂直 Y 偏移、文字色、描边开关/颜色/宽度、背景底色开关/颜色/透明度、单行字数上限），`PUT` 传 `{"reset": true}` 恢复默认样式；随工作目录保存 |
| Tauri `pick_jianying_drafts_dir` | 仅限本机工作台调用，打开 Windows 原生目录选择器返回所选剪映草稿根目录路径或 `null` |
| `GET /finecut`、`GET /finecut/{session}` | 会话列表（含作品数、版本数、封面版本 ID 与待确认标记）、按会话查看任务、过程、用量、素材可用性/音轨与缓存转写状态、作品修订及有效交接版本列表 `handed_off`。详情响应中的每个版本只读派生当前核验状态 `evidence_status`（`approved` / `manual_confirmed` / `needs_confirmation` / `invalid`，不修改存储原记录）：`invalid` 表示缺少当前核验记录或核验签名失效（含旧 `evidence-v6` 及历史 `manual_confirmed=true` 记录），前端据此仅提示需生成新版且隐藏人工确认、交接与已放行标记（保留预览、修改及完整性合格时导出）；`evidence_gap` 给出本机核验阻断原因（促销/价格风险、静音或原声异常等），非空时阻断交接并禁用 `target=review`；`repair_stop_reason=local_evidence` 表示当前版未通过本机核验或缺少当前核验记录 |
| `DELETE /finecut/{session}` | 删除指定精剪会话的精剪任务、尝试记录、版本对象、发布交接登记、任务级缓存及工作目录 `<data_dir>/finecut/<job_id>` 下的本地产物；若关联源素材为 `purpose=finecut` 且不再被其他精剪会话引用、亦无粗剪草稿/方案/任务，则联动清理该素材记录及其位于工作目录 `recordings/imports`、`previews`、`covers` 下的副本，并将关联直播商品片段复位为 `completed`；保留普通粗剪项目、直播录制文件、已登记原始视频及已导出文件夹；存在进行中或已暂停精剪任务时返回 409，会话不存在返回 404 |
| `GET/PUT /finecut/settings` | 读取和保存精剪低频偏好（本地音乐目录 `music_dir`、导出弹窗最近记住的目录 `export_dir`、默认参数含 `default_target_duration` / `default_duration_tolerance`、AI 封面背景重绘总开关 `ai_cover_enabled`、默认启用技能 `default_skills`）；读取时附带当前封面生图模型就绪状态 `image_model_ready` / `image_model_name` |
| `GET /finecut/skills`、`PUT/DELETE /finecut/skills/{skill_id}` | 列出内置与工作目录自定义精剪 Skills（`editing` / `cover` / `copy` 三类及当前实际生效默认 `active_default_ids`）；新增或覆盖 Skill（Markdown Frontmatter 文件保存于 `<data_dir>/finecut/skills/`，`default` 省略时保留既有技能的文件默认标记、新建缺省 `false`，与 `/finecut/settings` 的用户选定 `default_skills` 区分）；删除自定义 Skill 或还原内置覆盖项 |
| `GET /finecut/tools` | 列出已注册的智能精剪 Agent 工具目录（只读取证工具与原子编辑工具的名称、标签、类别与说明） |
| `POST /finecut/music-library/scan` | 安全扫描本地音乐目录（最大深度 2、跳过符号链接/目录联接、至多 200 首）并返回曲目 ID、时长与采样响度 |
| `POST /finecut/scope` | 本机检查单个来源 `{id,start,end}`，返回已有本地句级转写标记 `has_speech` 与换款词参考位置绝对毫秒 `boundary`（未命中为 null；仅供参考，不阻断任务）。 |
| `POST /finecut` | 须 `authorized=true` 并提交来源区间 `{id,start,end}`（整数毫秒），无开剪前强制勾选门禁，也不因本地转写换款关键词正则拦截。另传商品、要求、数量、音乐（含 `library` 本地目录曲目，多轮 `keep` 自动从基线及祖先链解析有效曲目来源与 ID）、可选临时模型覆盖 `provider_id` / `model_id` 及修改基线（`target=position` 默认锁定锚定 ±1 之外分镜并复用渲染缓存），返回 finecut 任务。向后兼容的 `target=review` 改为 0-LLM 本机复检（复用原版成片与封面并重新核验完整性与本机规则，不再调用云端审片）；商品资料改变、基线缺当前核验记录或存在 `evidence_gap` 返回 422，不排队。 |
| `POST /finecut/music?licensed=yes` | 导入已获许可的曲目，二进制正文，返回本地 ID |
| `GET /finecut/{version}/{video或cover}` | 按修订播放、预览或 download=true 下载配套文件；文件缺失、越出目录或 SHA-256 摘要不符返回 410 |
| `POST /finecut/{version}/export` | 先经 `verify_pair()` 校验成片与封面路径及 SHA-256 完整性（缺失返回 410，内容不符返回 422 且不创建导出目录），核验通过后再在已配置的导出文件夹（或指定 `directory`）下自动新建独立子文件夹（支持自定义 `title` 作为子文件夹与文件名前缀，重名时追加 `_2`、`_3`；未传 `title` 时按商品名、版本号和时间戳命名），复制该版本的 9:16 成片与 3:4 独立封面并在 Windows 打开目标文件夹 |
| `POST /finecut/{job_id}/acknowledge?checked=yes` | 核查后释放该失败精剪任务的不确定请求并按统一精剪模型解析逻辑重试（始终固定使用原任务指定的服务商、模型与密钥槽，即便默认精剪分配随后被清空或调整也不切换；原服务商失效或移除时返回 422 并保留阻塞记录，不静默切至粗剪或其他服务商） |
| `POST /finecut/{version}/confirm` | 校验当前版本成片与封面文件完整性（`verify_pair`）及当前核验签名后，独立记录用户显式人工核实确认（`manual_confirmed=true`、`manual_confirmed_at` 并重签 `evidence_stamp`，即使本机核验已通过也独立记录确认动作），返回 `version`、`manual_confirmed`、`manual_confirmed_at`、`can_handoff` 与只读派生 `evidence_status`，保留原核验与历史记录供追溯，并为待确认版本解锁交接发布助手；核验签名失效的历史版本返回 422 |
| `POST /finecut/{version}/handoff` | 校验 `can_handoff`（当前核验签名有效，且本机核验通过无 `evidence_gap` 或已经人工核实确认）及 `verify_pair()` 文件摘要，未满足返回 422；放行修订只登记一次，返回 version、created、publish_title、publish_body、hashtags，不写发布状态 |
| `GET /publish/overview` | 列出已交接的精剪版本（含商品、封面、标题、会话与角度）及缺件、文件不符或核验失效告警 `finecut_issues`，另扫描已配置的剪映成片导出目录并返回账号列表、目录列表（含可访问状态与数量）、可用直播间及视频列表（含草稿反查结果、自动匹配账号、封面地址、纯本地反查的挂车商品信息 `product_cart`、已缓存的推荐标题与话题 `title_suggestions` 与发布状态） |
| `POST /publish/videos/title-suggestions` | 接受已配置扫描目录内视频路径 `path` 与可选 `refresh`（默认 false），优先复用本机缓存，按需基于关联方案字幕 / 转写口播与商品名调用当前已配置文本模型生成最多 3 条抖音标题与 `#` 规范化话题并缓存返回；未配置文本模型返回 400 |
| `POST /publish/videos/product-link` | 接受已配置扫描目录内视频路径 `path` 与可选 `refresh`（默认 false），优先返回本地 `platform_product_links` 缓存的挂车商品链接；缺失或 `refresh=true` 时按直播间绑定对星斗 / 星动力按需实时查询并更新本地缓存（达多多或未绑定直接返回原挂车信息不发外网请求） |
| `POST /publish/accounts`、`PATCH/DELETE /publish/accounts/{id}` | 新增、修改或删除抖音发布账号（备注名、专属标识颜色 `color` 与关联直播间 `monitor_ids`） |
| `POST /publish/folders`、`PATCH/DELETE /publish/folders/{id}` | 新增、修改或移除剪映成片导出扫描目录（绝对路径、别名、可选默认主播与默认抖音号；移除不删除磁盘文件） |
| `PATCH /publish/videos/status`、`POST /publish/videos/open` | 切换已配置目录内或已交接精剪视频的 `pending` / `published` / `discarded` 状态（`published` 记录发布账号、颜色与文件大小/修改时间用于检测重导出；`discarded` 仅标记已弃用并记录 `discarded_at`，不删除本地文件且可恢复为 `pending`），或在 Windows 资源管理器选中 / 打开该视频文件 |
| Tauri `open_douyin_creator_window`、`reset_douyin_creator_profile`、`pick_publish_folder` | 仅限本机工作台调用：打开或聚焦带左侧发布助手栏的账号独立分栏创作者窗口（可选携带 `videoKey` 定位目标视频）、关闭并清理对应账号登录态目录、或打开 Windows 原生导出目录选择器 |
| Tauri `creator_assistant_*` | 仅授权给 `publish-assistant-*` 本地助手子视图（不授权给外部创作者网页）：控制分栏折叠（`set_collapsed`）、通知主窗口刷新（`notify_updated`），以及通过 WebView2 CDP 向同窗口右侧创作者页面注入本地视频文件（`inject_video`） |
| `GET/PUT /settings/workspace-layout` | 布局偏好：`left_width` 为素材与粗剪左侧卡片宽度（像素，230–10000 或 null），`finecut_left_width` 为精剪双卡左侧宽度（280–10000 或 null），`finecut_single_width` 为精剪单卡居中内容列宽度（480–10000 或 null），`projects_tasks_pinned` 为视频项目右侧任务栏是否固定（默认 false）；PUT 局部合并更新，随工作目录保存 |
| `GET /settings/storage-overview` | 扫描工作目录总占用、磁盘剩余空间及各业务分类的总占用与超过 `retention_days`（默认 7，0 表示全部）的可清理文件 / 记录统计，返回互斥分类明细、外部登记原视频列表及 `snapshot_id` |
| `POST /settings/storage-cleanup` | 确认后提交 `retention_days`、`categories`（勾选的分类列表）和 `snapshot_id`。在事务内重新核对快照，变化返回 409，写入冲突返回 423；按所选分类安全清理文件、空目录及记录，返回实际释放空间与保留数量 |
| `GET /settings/cleanup-unused-files` | 保留的只读统计端点，接受 `clear_expired_data` 和 `retention_days` |
| `POST /settings/cleanup-unused-files` | 保留的按选项提交清理端点 |
| `GET /health`（无前缀）、`GET /diagnostics` | 服务存活检查与本机环境诊断 |
| `GET /logs` | 返回 files（非空日志文件：category=runtime / live / task、name、size、modified，直播录制日志含 group=monitor_id、group_type=live_session、monitor_name、session_started、session_status，任务日志含 group、group_type=job / product_clip、job_kind、product_name）与 runtime_available；应用运行日志在前，直播录制与任务日志按修改时间倒序 |
| `GET /logs/{category}/{name}?after=…` | 读取日志内容。不带 after 时返回末尾最多 512 KB 并从整行开始；带 after（字节偏移）时返回其后的新增内容。返回 text、start、next（下次读取的偏移）、size、truncated、reset（文件短于 after，已改为返回新内容末尾）。只接受三处受控日志目录内的有效 `.log` 文件名（运行日志仅限当前与上一份，直播录制日志限 `session_<id>.log` 并自动脱敏签名流地址）；名称无效返回 422，文件不存在返回 404 |
| `POST /logs/open` | body 的 category（runtime / live / task）必填、name 可选：提供 name 时在资源管理器中选中该日志文件，否则打开对应日志目录；仅支持 Windows |
| `DELETE /logs` | 清空应用运行日志、删除上一份运行日志、已结束直播录制的 `ffmpeg.log`（保留视频文件及录制中日志）及非活动任务的日志文件；返回 runtime_cleared、deleted_files、retained_files、bytes_reclaimed |
| `GET /products`、`GET /candidates`、`GET /assets/{id}/batches` | 辅助查询：商品、候选及素材 ASR 分段，编辑页不依赖 |

导入拒绝不支持后缀、空文件；使用随机存储名与原显示名，路径不接受文件名目录跳转，失败清理副本 / 临时文件。分析前校验商品名称、音轨、文本与语音各自的模型密钥和 OSS 配置。同素材活动分析返回 409。

精剪交接文件通过版本白名单接入原发布助手的视频操作接口，无须添加导出目录。`finecut_session`、`finecut_version` 与 `finecut_angle` 指向已交接会话与版本，不伪造剪映草稿。

### 7.1 前端路由与页面状态

| 路径 | 页面 | 说明 |
| --- | --- | --- |
| `#/`、未知路径 | 默认入口 | 跳转 `#/live-monitoring`；已知页面直接链接按对应路由打开 |
| `#/projects` | 视频项目 | 等高卡片网格（含内嵌任务控制）与右侧双态任务栏（抽屉 / 固定分栏）；`page`、`search`、`status`、`sort` 作为可恢复的查询参数 |
| `#/projects/{asset_id}/edit`、`#/projects/edit` | 素材与粗剪 | 有项目时只加载当前源视频及其关联方案、产物、候选和任务；无打开项目时进入空状态，提供新建视频项目与前往直播监控入口 |
| `#/live-monitoring` | 直播监控 | 管理抖音直播间，查看检测状态、录制场次、商品讲解区间及商品视频片段。切换路由时在应用内保留[直播监控页状态](live-monitoring.md#页面) |
| `#/finecut` | 精剪 Agent | 页内管理创作、会话、作品与独立修订 |
| `#/publish` | 抖音发布 | 多账号创作者窗口入口、剪映成片导出目录扫描、按草稿名反查商品/主播/封面及发布状态管理 |
| `#/settings` | 云端设置 | 模型、OSS 存储、直播登录和商品平台独立管理。cloudTab=product-platform 打开平台页，默认星斗，platform=daduoduo 或 platform=xingdongli 定位对应平台 |
| `#/local-settings` | 本地设置 | 工作目录管理、清理未使用文件、版本更新、主题、主题色和窗口偏好 |
| `#/logs` | 运行日志 | 查看、搜索、跟随和清理应用运行日志、直播录制日志与任务日志 |

本地设置的外观偏好通过 Tauri 命令读写。`get_appearance_preference` 返回 `{ appearance, accent, activity, surface }`，`set_appearance_preference` 接收同名参数。模式为 `system`、`light` 或 `dark`，主题色为 `#RRGGBB`，写入前校验并统一小写。`surface` 包含 `gradient`（`classic`、`lagoon`、`lilac`、`peach`、`meadow`、`plain`）和 `transparency`（0–60 的整数百分比）。旧配置缺少 `surface` 时使用 `classic` 和 28。`activity` 字段见[设置与日志](settings.md)。保存后其他应用内 WebView 收到 `douyincut-appearance-change` 事件，`detail` 携带上述四个字段。外部登录页仅同步原生窗口深浅主题。

主工作台通过 Tauri 命令 `main_window_content_size` 读取原生客户区的物理像素尺寸 `[width, height]`。窗口隐藏、最小化或尺寸为零时返回 `null`。前端按设备像素比换算后校验视口尺寸。Windows 托盘收起前发送 `douyincut-window-hiding`，从托盘或单实例唤回隐藏或最小化的窗口后发送 `douyincut-window-restored`。两者均是窗口内的 DOM 事件。

进入受保护页面先建立本地会话；路由切换会保存当前商品资料草稿。当前项目存在未保存片段调整时，切换到其他项目或新建视频会被阻止；保存失败时地址和编辑内容保持不变。导航中的异步项目加载使用序号校验，旧请求不能覆盖较新的页面。直接打开不存在的项目保留地址并显示可重试错误，不触发分析或其他付费请求。刷新页面只恢复已保存资料和方案，未保存片段不写入浏览器存储。

入口与导航保护的实现见 [router.ts](../../../desktop/src/router.ts)；工作台保存调整、预览和生成剪映草稿的界面见 [WorkspaceView.vue](../../../desktop/src/views/WorkspaceView.vue)。

### Windows 软件更新命令

Tauri 主程序负责 GitHub 访问与文件管理，前端不传 URL 或安装路径。`get_update_status` 返回阶段、版本、说明、消息、可用性、字节进度，以及 automatic、incremental、changedFiles 和 fullBytes。`set_automatic_updates({ enabled })` 在原生应用配置目录保存开关。`check_for_update` 手动检查，ready 时拒绝重新检查及两种下载命令并保留已校验文件。取消命令仅在 downloading 阶段生效。`download_update` 下载当前方案，`download_full_update` 选择完整包，`cancel_update_download` 取消下载。仅生产工作台在用户确认后调用 `install_update`，要求 ready。详见[软件更新](settings.md#本地设置与软件更新)。
