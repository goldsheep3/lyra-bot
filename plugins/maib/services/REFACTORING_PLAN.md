# maib services 重构剩余事项

按 `maib/dev @ a719f70` 静态核对。身份字段、平台绑定和默认来源的迁移已移至 AID 重构规划。

## 1. 事务与并发

- [x] [用户创建](user.py) 已移除建档时的水鱼请求，内部建档通过数据库冲突处理复用调用方事务。
- [x] [Aime 绑定](aime.py) 已区分本人和他人绑定冲突。SQLite 并发首次绑卡测试通过。
- [x] [在线配对](websync.py) 建档与配对同事务，条件更新占用配对码，SQLite 并发兑换、重发和过期测试通过。

## 2. 内部接口与依赖

- [ ] [websync.py](websync.py) 已将内部数据库方法私有化。继续检查 [catalog.py](catalog.py) 的 `_search_query` 和 [maintenance/catalog.py](maintenance/catalog.py) 的批量更新函数。
- [ ] 消除内部模块对公开业务模块的反向依赖。[_record.py](_record.py) 从 [catalog.py](catalog.py) 导入标题批查函数，[_refresh.py](_refresh.py) 依赖 [b50.py](b50.py) 的缓存锁、轻量查询和回写函数。将共享实现下沉到私有模块，继续复用调用方事务。

## 3. 待验证

- [ ] 在 SQLite 和 PostgreSQL 上验证批量插入、重复导入、回填及冲突处理。对记录写入、成绩聚合、Rating 刷新和来源哈希更新注入失败，确认同一用例内没有部分提交。
- [ ] 回归 matcher、Web API、MCP 与维护任务，覆盖列表筛选和排序、B50、别名权限、Aime 并发绑定、配对码并发兑换及 ShortID 重映射。已有离线服务测试，真实平台消息与 PostgreSQL 并发仍需上线前验证。


# maib AID 重构规划

基线为 `maib/dev @ a719f70`，maib 迁移基线为 `835a2b88c9d1`，账号依赖为 `nonebot-plugin-locales v0.2.1`。
下文路径相对 `plugins/maib/`。后面的旧字段和调用点表保留为切换前基线。

## 1. 目标与阶段

| 阶段 | 交付内容 | 完成条件 |
|---|---|---|
| AID-1 | 身份依赖清单、映射规则、只读预检与演练方案 | 补建、绑定及复检已完成。切换前须用新版工具在最终快照上复检 |
| AID-2 | 七张表、领域对象、服务和入口共同切换到 AID，删除 QQ 列前持久化历史水鱼 ref | 停机迁移后通过第 8 节验收，同一发布不混用 QQ 与 AID |
| 水鱼 OAuth（P0） | AID-2 入库验收后立即执行，先于 Provider 和 Cleanup | 复用已存 ref，首次授权和每次重新授权均用 `aid:` 现场计算，按第 7 节停用 Developer-Token |
| Provider | 用户分服默认来源、查询与缓存一致性 | 单独迁移，默认来源切换不影响原始记录 |
| Cleanup | 未游玩状态、旧兼容代码、过期文档 | 真实零分与未游玩可区分，回归通过 |

保留当前 services 的模块划分、显式事务、整数达成率和谱面组合键。
`ffc0da0` 仅参考身份归属，沿用当前 `MaiSync`、`MaiLxns` 和 `(shortid, difficulty)`。允许按阶段停机，不要求长期双写。

## 2. 根 AID 与当前访问身份

业务行的 `aid` 指向拥有该行的根账号。平台账号通过 locales 的绑定访问某个根账号。绑定与解绑只改变指针，maib 不搬迁、合并或删除原账号的数据。业务字段统一用 `aid`，别名作者用 `create_by`。

| 场景 | 取值依据 | 使用位置 |
|---|---|---|
| 首次迁移旧 QQ 数据 | QQ 对应的 `locales_platform_binding.created_aid` | 一次性历史回填 |
| 当前请求 | `await get_aid(bot, event)` 得到当前 `binding.aid` | 本人查询、写入和权限校验 |
| 指定平台用户 | 提及按所在平台解析，手输数字始终按 QQ 号解析当前绑定 | 查他人歌曲、列表、B50 |
| 从 AID 获取可用 QQ | `await find_user_id(aid, "onebot v11")`，结果为字符串或空 | QQ 头像等平台请求 |
| 在线同步 | 认证成功的 `MaiSync.aid` | 配对、上传及后台任务 |

例如 QQ 的原始账号为 1001，Telegram 的原始账号为 1002。Telegram 绑定至 1001 后，两端都访问 1001。此时新增的成绩归 1001。解绑后 Telegram 恢复访问 1002，包含原有成绩。反向绑定也要测试，若 **QQ 当前指向 1002**，旧 QQ 数据仍回填至 1001，当前请求访问 1002。

### 2.1 locales 接入约束

- 本地锁定版本按 `bot.adapter.get_name().strip().lower()` 规范化平台名，当前为 `onebot v11` 和 `telegram`。用户 ID 按字符串匹配。上线前核对实际平台取值，不能把同号 QQ 和 Telegram 当作同一人。
- `get_aid(platform, user_id)` 和事件重载均会按需创建账号。只读预检不能调用。当前公开 API 没有直接返回 `created_aid` 的接口，迁移使用版本固定的只读绑定快照，本人身份使用 locales 公开接口。
- `(platform, user_id)` 和 `(aid, platform)` 各自唯一。解绑恢复 `created_aid`。不按绑定顺序推断历史所有者，也不递归追踪其他平台。
- 明确区分 `actor_aid` 与 `target_aid`。指定目标仅用于已有查询能力，不能替代操作者取得配对、删别名或解绑卡片的权限。显式目标解析失败时不回退到本人。显式代查和水鱼授权校验使用 locales 的只读接口 `query_aid(platform, user_id)`，未绑定时返回 `None`，不创建账号。
- 建议由 matcher 的身份适配函数接收 Bot/Event，业务服务只接收 AID。无 QQ 也能创建用户、查看已有成绩和使用 Aime。头像使用默认图。水鱼授权与同步按第 7 节处理。

## 3. 数据模型与约束

以 [ORM 定义](_models.py) 和 [领域对象](../utils/models.py) 为准。AID 与 locales 的 Integer 对齐，由 locales 分配。maib 的 AID 主键显式禁用自增。初期按逻辑引用校验账号存在性，跨插件外键留待确认数据库部署和迁移顺序后决定。

| 表 | 现状 | AID-2 目标 |
|---|---|---|
| `maib_maiusers` | `qq` 主键，`tg` 可空唯一 | `aid` 主键，按第 7.2 节新增 `diving_fish_ref`，后续迁移补建 `diving_fish_sub`，核对回填和旧绑定后移除 `qq`、`tg`，保留资料、牌子及分服统计 |
| `maib_maichartachs` | `qq` 可空 | 已持久化成绩要求有效 `aid`，唯一键为 `(shortid, difficulty, aid, server, provider)` |
| `maib_mairecords` | `qq` 索引，`hash` 唯一 | `aid` 非空并建索引，重建去重值，保留尚未匹配的空 `shortid` |
| `maib_maisync` | `qq` 唯一 | `aid` 非空唯一，保持每账号一条配对记录及撤销状态 |
| `maib_mailxns` | `qq` 主键 | `aid` 主键，保留授权状态、范围、到期与更新时间 |
| `maib_maimes` | `access` 主键，`qq` 可空 | `access` 不变，`aid` 可空并建索引，空值仍表示未绑定 |
| `maib_maialiases` | `create_qq` 与可空 `create_by` | 回填 `create_by`，新增非空 `provider`，保留 `(shortid, name)` 唯一 |

### 3.1 别名来源

| 旧值 | 目标 `create_by` | 目标 `provider` |
|---|---|---|
| 有效正数 QQ | 对应根 AID | `user` |
| `-101` | NULL | `yuzuchan` |
| `-102` | NULL | `lxns` |
| 空值或其他非正数，且无已知作者 | NULL | `unknown`，计入审计 |

先检查已有 `create_by`。有效且与映射一致时保留。只有有效作者而无 QQ 时核实来源。作者冲突、无效 AID、正数 QQ 未映射均列为阻断项。系统来源不注册虚拟账号。普通用户只能删除 `provider == "user" and create_by == actor_aid` 的记录。批量导入同名别名仍跳过，不能覆盖现有作者。ShortID 重映射同时保留作者与来源。

## 4. 调用点迁移清单

以下为目标接口和改动范围。未标目录的文件默认位于 `services/`，同组的 `info.py`、`info_list.py` 位于 `matcher/`。继续由公开服务管理事务，内部方法复用调用方 session。按业务链路提交，在同一次 AID-2 发布中启用。

| 文件或入口 | 需要完成的改动 |
|---|---|
| [matcher/context.py](../matcher/context.py)、`info.py`、`info_list.py` | 统一解析本人、提及和文本目标，先区分平台再解析 AID。保留现有目标优先级，双服、Grid、B50 共用解析结果 |
| [user.py](user.py) | 用 `get_or_create(*, aid)` 收口两个平台入口。删除 `get_qq_from_telegram`。创建用户不依赖水鱼网络请求，`get_diving_fish_check_at` 按 AID 查询 |
| `utils/models.py`、`_models.py` | 修改 MaiUser、MaiChartAch、MaiRecord、MaiAlias 与转换、复制、合并逻辑。无用户的谱面展示可用 `aid=None`，落库前校验归属 |
| `_catalog.py`、`catalog.py`、`query.py` | 成绩预加载及过滤用目标 AID，未指定用户的纯曲库查询不加载用户成绩。保留单服和 ALL 的分服过滤 |
| `b50.py`、`_refresh.py` | 读取、锁定、刷新同一 AID 的统计。核对缓存更新时间、B35/B15 分界、双服和特殊查询 |
| [matcher/sync.py](../matcher/sync.py)、`utils/sync.py` | 区分平台消息 ID、水鱼授权主体和写入 AID。Legacy、V3、水鱼解析不可将外部 `user_id` 当作 AID |
| [achievement.py](achievement.py)、[_record.py](_record.py) | 修改 `check_diving_fish`、`update_achievements`、`ingest_records`、批量插入和聚合。由可信入口确定 AID，再生成记录 hash。一个批次只能属于同一用户 |
| `maintenance/record.py`、`maintenance/id_mapping.py` | 按 AID、服务器、来源分组回填。谱面重映射不可跨用户或跨来源合并，重算受影响统计 |
| `matcher/alias.py`、`alias.py`、`maintenance/alias.py`、`fetch.py` | 用户新增、删除按操作者 AID。自动导入改为 `sync_aliases(..., provider=...)`，去掉负 QQ |
| `matcher/maime.py`、`aime.py` | 替换 `_resolve_qq`、所有权比较、条件更新、返回字典及列表。检查拾卡提示 `Target QQ`，无公开联系方式时使用通用提示，不展示内部 AID |
| [websync.py](websync.py)、[web_api/__init__.py](../web_api/__init__.py) | 覆盖配对创建、交换、认证、撤销和内部后缀为 2 的函数。后台任务传认证得到的 AID，忽略上传内容中的身份。保持外部响应格式 |
| `debug/public_data.py`、`debug/user_header.py`、本地化文本 | 调整样例构造、错误提示和参数名，检查无 QQ 用户的消息与绘图 |

QQ 头像、消息提及、文件发送、群号和 Telegram 文件缓存仍使用平台参数。不能全局替换 `qq` 或 `user_id`。水鱼授权归根 AID，切换后按已保存的 `diving_fish_ref` 换票。

## 5. AID-1 只读预检

1. 记录两个插件的版本、实际迁移头、方言、时区和快照标识。核对七表字段、索引和约束，特别检查是否已运行 [835a2b88c9d1](../migrations/835a2b88c9d1_.py)。
2. 取六张业务表中全部非空 QQ 和别名正数 `create_qq` 的并集。单独统计空值、零、负值及仅出现在子表中的账号。只扫描用户表会漏掉部分作者与历史记录。
3. 用 `platform = 'onebot v11'` 与 `user_id = str(qq)` 匹配绑定。输出 `qq, created_aid, current_aid, status, affected_rows_by_table`。检查两个 AID 均存在于 `locales_user_account`。当前指针不同本身允许，单独列出。
4. 对旧 `MaiUser.tg` 按 `telegram` 查当前指针，与旧 QQ 所属根及当前指针对照。缺失或访问关系将改变时列出受影响账号，切换前明确处置。保留 locales 现有绑定，禁止根据旧 tg 字段静默重绑。
5. 预演七表新键和第 6 节去重值。分表输出原行数、可迁移数、合法空值数、异常数、目标唯一键冲突数。统计按行互斥，冲突另计。日志不输出授权凭据、配对码、完整卡号。映射与异常明细不提交 Git。
6. 核实水鱼迁移应用的 `client_id`，按第 7.3 节预演历史 QQ ref 回填。按根 AID 核对应填数、已保存数、缺口和跨根冲突。无需客户端密钥，不调用水鱼，不记录完整摘要。

| 情况 | 处置 |
|---|---|
| 找不到 QQ 绑定 | 预检报告缺口。单独补建阶段通过 locales 为确认的有效账号建号，重新导出并复核快照 |
| 目标根缺失、多个 QQ 意外归到同一根、目标唯一键重复 | 阻止切换，按原行定位，禁止自动取最大值或覆盖 |
| 成绩 QQ 为空或非法、业务记录无可证明的所有者 | 保留原数据并报告，明确处置前不得收紧约束 |
| 合法未绑定 Aime、系统别名、未知别名 | 分别按第 3 节处理，不参与建号 |
| 仅在子表出现的有效身份 | 使用同一映射，列出缺失资料。需补建的用户按默认值创建，单独核算新增数 |

## 6. AID-2 停机切换

### 6.1 历史记录去重

[MaiRecord.hash](../utils/models.py) 将 QQ 纳入去重值，写入路径依赖唯一索引。新版本将输入中的 `"qq": old_qq` 替换为 `"aid": root_aid`。迁移中冻结同版规范，避免将来导入已修改的业务模型。

- 保留 `title.strip()`、`cabinet.upper()`、`difficulty`、`category`、服务器值、`provider.strip()`、整数 achievement、dxscore、combo、sync 和 `int(play_at.timestamp())`。保持当前排序序列化及摘要格式，不纳入可回填的 shortid。
- 先用旧规则复算比对样本。遇到无时区时间，按实际历史入库环境核实秒值，参考 [148198073f8e](../migrations/148198073f8e_.py)。旧值不一致时先定位格式或时区差异。
- 在暂存列或新表中分批生成新值，用数据库唯一性检查定位重复行。保留源行 ID 便于核对。相同文件重放测试使用固定游玩时间，另测缺少时间时以提交时间兜底的行为。

### 6.2 发布与回退

1. 在副本演练并记录耗时。新建 Alembic revision，按实施时实际 head 接续，不改写已发布迁移。SQLite 验证批量重建表，PostgreSQL 验证约束、索引及事务行为。
2. 停止 matcher、上传、维护任务及其他写入，排空后台任务。冻结绑定变更，备份 maib、locales、旧代码版本和迁移头，验证可恢复。
3. 完成受控补建后重新预检。固定最终映射并核对快照，避免 Alembic 中实时调用 locales。阻断项未清零或快照已变化时停止。
4. 使用独立新列或影子表回填，避免 QQ 与 AID 数值交叉时原地更新主键冲突。按第 3 节重建约束、索引及别名来源，按第 6.1 节更新记录。核对通过后再移除旧列。
   **删除 QQ 列前**，用迁移应用的 `client_id` 和历史 QQ 原值计算 ref，写入 `created_aid` 对应用户的 `diving_fish_ref`。禁止用当前绑定替代历史映射。重跑只补空值，保留已有 ref。逐根核对新增摘要、已有值和归属，有历史 QQ 的用户仍缺 ref 或存在归属冲突时停止删列。
5. 部署对应代码，检查所有者、记录去重、授权归属与统计，执行第 8 节冒烟测试后恢复写入。保留迁移前后的审计结果。
6. 放量前失败时保持停写，按同一恢复点还原受影响数据库与旧代码。重新开放后如已有新增数据，先保全增量并制定回放方案。仅靠 AID 无法重建旧 tg 绑定及原始 QQ，不能假定简单降级可逆。

建议已有 MaiSync 和落雪授权仍归原根，保留有效期与撤销状态。绑定切换不把已签发的设备凭据转给新根。上线前单独确认存量凭据是否要求重新认证。

## 7. 水鱼 OAuth 切换（AID 入库后的第一优先级）

代码已接入，正式库尚未切换。先完成 AID-2，再运行 [ab3d951ec602](../migrations/ab3d951ec602_.py)，并配置与回填时一致的应用凭据。已有授权可以直接同步。群聊和私聊均可发送 `sytb`。需要授权时机器人在当前会话回复链接，在水鱼页面确认后再次发送 `sytb`。自动刷新失败时随本地结果附上提示。

[授权服务](diving_fish.py) 在发出设备授权链接后轮询。授权成功时在原会话回复水鱼用户名和昵称，失败时仅提示未完成绑定。群聊中链接和成功通知对群成员可见。设备码和令牌仅用于请求水鱼，用户名和昵称不入库。

### 7.1 交付顺序

1. **立即解除建档依赖。** [user.py](user.py) 创建用户时停止调用 `dev_player_records`，缺昵称使用本地默认展示名。验证无凭据、网络失败也能建档和绑定 Aime。同步准备授权客户端、模拟响应和停用旧请求的独立开关。
2. **AID 入库后立即用已持久化的 ref 接通本人同步。** 用近期通过旧接口查询过的已知授权用户验证 QQ ref 命中，再验证 `sytb` 的未授权、授权后重试和重复同步，最后接入 [info.py](../matcher/info.py)、[info_list.py](../matcher/info_list.py) 的自动刷新。
3. **截止前切断旧请求。** 若 AID 或新授权尚未通过验收，先停用旧在线同步，主动同步明确提示暂不可用，查歌、Grid 和 B50 继续用本地成绩。不得把失败报告成零更新。回退版本也应禁用旧接口。确认无调用后移除两个 `dev_player_record(s)` 方法、[请求工具](../network/tool.py) 的 Developer-Token 注入和旧配置引用。

### 7.2 分开保存 ref 与 sub

在 AID-2 的 Alembic 迁移中为 `maib_maiusers` 新增 `diving_fish_ref CHAR(64) NULL UNIQUE`，按第 6.2 节完成回填后再删除 QQ 列。无历史 QQ 且无已有 ref 的用户保留 NULL。原迁移 `c82fc67d44ae` 删除旧整数列 `diving_fish_sub`。后续迁移 `ab3d951ec602` 补建可空字符串列，初始值为 NULL，旧值不会自动恢复。仅在设备授权成功并核对用户资料后写入水鱼返回的 `sub`，不从成绩猜测账号。

持久化保存 64 位小写十六进制摘要，不带 `ref:`。历史回填无需换票，非空仅表示已知引用，授权是否有效由水鱼确认。删除 QQ 列、重启、绑定、解绑、换绑和令牌过期均不清除或重算已存 ref。一个 ref 最多归属一个根 AID，无需 `AID_REF` 标记。运行时仅授权服务读取该列，普通用户资料、消息和日志不暴露摘要。

### 7.3 复用存量授权与重新授权

统一按 `sha256(UTF8(client_id + ":" + external_id)).hexdigest()` 计算。历史 QQ 使用旧接口实际传入的原值，不加前缀。新授权使用 `external_id = f"aid:{aid}"`，例如 QQ 123 与 AID 123 的摘要输入分别为 `<client_id>:123` 和 `<client_id>:aid:123`。

| 当前状态 | 换票与持久化规则 |
|---|---|
| 正常同步，已有 ref | 直接使用数据库 ref 换票，不查询 QQ。成功即沿用。自动刷新遇到 `consent_required` 时停止在线同步 |
| 本人主动同步，ref 为空或已存 ref 返回 `consent_required` | 用当前根 AID 计算 AID ref。若该摘要刚刚换票并返回 `consent_required`，直接进入设备授权。否则用它尝试恢复已有授权，成功后写回，返回 `consent_required` 时进入设备授权 |
| 首次授权或任何一次重新授权 | 每次发起设备授权时都从本人当前根 AID 现场计算 `aid:` 摘要，即使与已存值相同也执行。记录本次根 AID、预期旧值和新 ref，暂时保留数据库旧值 |
| 设备轮询完成 | 核对水鱼返回的 sub、userinfo 中的 sub 和已保存的非空 sub。确认发起人的当前 AID 未变，原子写回 ref 和 sub，清除旧令牌。下次发送 `sytb` 时重新换票并同步成绩 |


按根 `aid` 和预期旧 ref 原子更新，旧值为空时用 `IS NULL`。并发更新后重读，仅接受同根同值。根已改变、引用已归其他根或出现不同写入结果时停止写入并报告冲突。取消、超时或换票失败均保留原值。网络错误、应用凭据异常、权限不足或限流均不得触发重新授权。若已知存量用户普遍未命中，先检查应用和摘要输入。

### 7.4 授权请求

在 [diving_fish.py](../network/diving_fish.py) 使用现有异步 HTTP 客户端，参照本地 `temp/水鱼sample.py`。沿用迁移应用的 `DIVING_FISH_CLIENT_ID` 与 `DIVING_FISH_CLIENT_SECRET`，客户端凭据只在服务端使用。

| 步骤 | 请求与结果 |
|---|---|
| 代用户取令牌 | 表单 POST `https://auth.diving-fish.com/oauth/token`，传客户端 ID、密钥、`scope=prober.records.read`、`grant_type=urn:diving-fish:params:oauth:grant-type:on-behalf-of`、`subject=ref:<subject_ref>` |
| 需要用户同意 | 仅当 AID ref 换票返回 HTTP 400 且 `error=consent_required`，由本人主动发起表单 POST `/oauth/device_authorization`。同一授权域名、客户端与 scope，`subject_ref` 填本次现场计算的 AID 摘要（不带 `ref:`），另传脱敏 `binding_label`。在当前会话发送 `verification_uri_complete`，群聊中提及发起人，提示完成后重试 `sytb` |
| 获取成绩 | GET `https://www.diving-fish.com/api/maimaidxprober/player/records`，使用 `Authorization: Bearer <access_token>`，不附带 QQ。验证 `records` 结构后沿用整数转换、来源 `diving-fish`、去重与 Rating 刷新 |

设备授权时使用 `device_code` 向 `/oauth/token` 提交 `urn:ietf:params:oauth:grant-type:device_code`。按返回的间隔和有效期轮询，默认 5 秒和 600 秒。遇到 `authorization_pending` 继续等待，遇到 `slow_down` 增加 5 秒。成功后使用本次令牌 GET `https://auth.diving-fish.com/oauth/userinfo`，读取 `preferred_username` 和 `name`。无需存储 refresh token。按客户端和主体隔离内存缓存，依据 `expires_in` 提前 30 秒失效。同一主体的并发换取应合并。授权、取令牌和拉取成绩均在数据库事务外完成。

### 7.5 失败处理与验收

- [ ] 删除 QQ 列并重启后，存量有效授权直接用数据库 ref 换票，无需重新授权。历史 QQ ref 需要同意时，本人可恢复同根已有 AID 授权。新用户及纯 Telegram 用户均用 `aid:` 建立授权。
- [ ] 分别验证历史 QQ ref 失效后改用 AID ref、AID ref 再次失效后重新授权。两次均现场重算、重新换票并写回。取消、超时和换票失败保留旧值。
- [ ] 同号 QQ 与 AID 生成不同摘要。换绑后新根不能继承原根引用。授权期间切换根、并发首次授权和并发重新授权均不得串号或覆盖冲突值。
- [ ] [同步入口](../matcher/sync.py) 区分未授权、无变化、限流和网络失败。保留 HTTP 状态与 OAuth 错误码，避免通用 JSON 包装丢失错误语义。401 只清理该主体缓存，下次重新换取。429 提示限流并遵守服务端重试时间。
- [ ] 自动查询遇到未授权时展示本地数据和授权提醒。代查和后台刷新不生成授权链接。群内主动同步时在群内回复授权链接，提醒其他成员不要代点。日志不得包含密钥、令牌、完整验证链接或授权响应正文。
- [ ] 失败不覆盖旧成绩、成功哈希或检查时间。核对成功响应包含完整成绩列表，重复同步无重复记录。若授权对应的水鱼账号发生变化，先阻止不同账号的成绩静默合并。
- [ ] 验证纯 Telegram 用户、两个平台指向同一 AID、解绑恢复原根、令牌失效及并发同步。移除旧凭据后验证建档、本地查询、曲库维护、JP 导入均可独立运行。

### 7.6 后续 Provider 与 Cleanup

在独立 revision 中为 ORM 和 utils 的 MaiUser 增加 `jp_default_provider`、`cn_default_provider`。初始值沿用 [历史默认值](../utils/constants.py) 的 JP `lyrasync-oto`、CN `diving-fish`。别名来源、乐曲来源、成绩来源分别管理。

- 查询显式来源优先，其次按目标 AID 的分服配置。ALL 分别解析两服。建议选定来源无记录时呈现未游玩，不隐式跨来源。仅特殊计算显式合并，结果不写回原成绩或标准 B50。
- 导入以实际协议来源为准。当前 `utils/sync.py` 按记录解析服务器，而 `achievement.ingest_records` 固定聚合 JP。接入多来源前明确协议范围，若仅支持 JP 则在写入前拒绝其他服，否则按 `(aid, server, provider)` 分组聚合。
- 同步调整 `_catalog.py`、`query.py`、`b50.py`、`_refresh.py` 及 `LMaiB50AllData.providers`。切换默认来源时在同一事务内刷新或失效对应服统计。非默认来源及特殊分界查询不得覆盖标准缓存。
- 保留按服一个成绩槽位的展示模型，查询层保证每服只返回选定来源。特殊计算单独获取多来源数据。Cleanup 再统一替换 `-1_000_000` 哨兵及绘图分支，保留真实零分。

## 8. 验收清单

- [ ] 预检重复执行不新增 locales 账号。七表行数与来源分布可对账，补建数单列，所有阻断项清零。
- [ ] 删列前核对历史 QQ 对应根的水鱼 ref 全部入库，重跑不覆盖已有值。删列并重启后按根读取，摘要与删列前一致。在线换票及重新授权按第 7.5 节验收。
- [ ] 同一数字的 QQ、Telegram 分别解析。双向绑定、解绑前后，原数据保持原根，新写入归操作时当前根。
- [ ] 纯 Telegram 用户可建档。缺 QQ 时跳过依赖 QQ 的功能，仍可查本人成绩。查询他人不授予其写权限。
- [ ] 不同用户、服务器、provider 的同谱面成绩隔离。固定样本下 B50、Grid、双服 info 和 Rating 汇总与迁移前一致。
- [ ] 同一历史文件再次上传不增加重复记录。未匹配记录后续回填、ShortID 重映射和缓存刷新仍归正确用户。
- [ ] 用户别名仅本人可删。两类系统来源、未知来源、重名导入及已有作者冲突覆盖测试。
- [ ] Aime 未绑定状态保持，其他 AID 无法解绑。配对重发、过期、撤销和后台上传验证通过，落雪授权不串号。
- [ ] 从 services 到 matcher、Web API、维护任务和调试样例逐项复查 QQ 残留，确认保留项均为平台语义。
- [ ] SQLite 与 PostgreSQL 副本完成升级及恢复演练。Provider 阶段另测切换单服来源、无记录、非默认查询和特殊合并。
