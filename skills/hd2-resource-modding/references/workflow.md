# 工具选择与离线检查

## 先区分两种 Blender 环境

| 路径 | 版本依据 | 用途 |
|---|---|---|
| srkit 独立后台进程 | 本地在 Blender 5.3.1 测过导出、读回及七视图 | 局部几何、逐顶点 UV、分槽示意色。0.6 支持在原分段重建拓扑和拆分 UV 接缝。无需加载 SDK。 |
| [Wiki 入门](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/overview.html)和本地 3.9.4 插件源码 | 两者给出的范围为 Blender 4.0–4.3 | 对照旧教程，使用对应版本插件。 |
| [SDK 3.13.0 版本检查](https://github.com/Boxofbiscuits97/HD2SDK-CommunityEdition/blob/v3.13.0/__init__.py#L232-L236) | 代码接受 Blender 4.x 和 5.0–5.2 | 插件对版本的判断只是一道检查，仍应在目标版本先试一个副本。 |

优先核对实际启用的插件及其版本。仓库根目录的源码可能与已安装插件不同。Blender 5.3.1 的独立流程成功不代表 SDK 3.13.0 能加载。多个版本并存时用命令的 `--blender` 指定程序，无需变更系统默认版本。避免在高版本中覆盖旧版工程。

## 反查使用范围

用 srkit 0.4 查询时，归档和工作区都可以直接作为来源。只传 Unit 目录会查所属包。需要反复查询整套游戏数据时，先运行一次 `srkit resource index DATA -o NEW.sqlite --json`，再复用快照。游戏更新后新建快照。检查工作区编辑的效果时直接查询工作区。

```text
srkit unit dependencies NEW.sqlite --id UNIT_ID --summary --json
srkit resource references NEW.sqlite --type texture --id TEXTURE_ID --summary --json
srkit resource references NEW.sqlite --type material --id MAT_ID --summary --json
srkit unit dependencies DATA --package PACKAGE --id UNIT_ID --json
```

检查退出码、`scan.sources`、`scan_complete` 和 `truncated`。部分扫描或达到 `--limit` 时先解决缺口再判断影响。`ambiguous` 表示同类型 ID 有多份定义，单包再查。`unresolved` 只表示当前范围没找到定义。正查 `slot_issues` 列出分段使用的无绑定或多绑定槽。反查默认沿贴图到材质再到 Unit，`--direct` 只看一跳。`--summary` 合并相同的关系，`occurrences` 是原始记录条数。按不同 Unit ID、来源包和实际分段区分使用者。空结果不能证明可以删除。

快照不能叠加 `--include` 或 `--package`。限定来源时改查原归档或工作区。`truncated=false` 只说明关系条数未截断。检查 `definitions_truncated`，摘要每个节点只展示一个定义，普通结果最多列 10 个。去掉 `--summary` 后按 `edges[].package` 看每条引用的来源。完整定义清单可用 `srkit list DATA --type TYPE --id ID --json` 核对。

## 找资源

以 Windows PowerShell 为例。`$kit` 为 srkit 可执行文件，`$data` 为游戏归档或已有补丁目录，`$id` 是资源 ID，`$pkg` 是确认后的源包，`$ws` 是新的离线工作区。对十六进制 FileID 明写 `0x`，保留 64 位整数精度。不同类型可能共享同一 FileID。

```powershell
& $kit list $data --type unit --id $id --json
& $kit unpack $data --package $pkg --type unit --id $id -o $ws
& $kit verify $ws --json
```

同一 ID 命中多个包时核对来源、版本和覆盖关系。`list` 可能跳过读失败的包，结合 stderr 检查。使用 SDK 时可按[归档搜索工具](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/sdk%20functions/special-tools.html)用已知 ID 定位，或按[SDK 功能页](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/sdk%20functions/functions.html)区分导入场景、加入补丁、保存条目和最终写文件。一个步骤成功不会自动证明后续步骤已发生。

下例中 `$unit` 为解包后实际的 Unit 目录，`$skill` 为本技能所在目录。

```powershell
& $kit unit inspect $unit --json
& $kit mesh inspect $unit --json
python "$skill/scripts/inspect_unit.py" $unit
```

若需补齐材质，复用 `list` 和 `unpack`，指定 `--type material` 与上一步的材质 ID，解到单独的工作区。贴图同理。为检查脚本追加 `--resources <另一个包的 resources 目录>`。它按 srkit 的默认资源文件夹命名查找；目录改名或资源以 raw 解包时，需检查包内 `package.json` 与原归档。

## 试改与回读

从检查结果选择 `$i`。工作文件使用新的路径。以下命令以可信的本地 Blender 副本为例，也可使用 JSON。

```powershell
& $kit mesh export $unit --mesh $i -o $edit --json
# 在副本中完成用户要求的改动，再预览并核对目标范围。
& $kit mesh preview $edit -o $views --json
& $kit mesh validate $edit --reference $unit --json
if ($LASTEXITCODE) { throw 'Validation failed' }
& $kit mesh import $unit $edit --json
```

需要锁定某个接口时，准备 JSON 数组，如 `[{"section_index":0,"vertex_index":7,"tolerance":0.001}]`，按实际位置选择顶点和局部单位容差。把 `--anchors FILE` 或 `--max-displacement D` 同时传给校验、预览写回和实际写回命令。`--apply` 只加在最后的 `mesh import`。检查 `changed_vertices`、`changed_components` 及 `changed_bytes`。原始快照 `mesh*_vertices.json` 不会参与编码。`mesh transform` 可直接按局部轴做缩放和平移。避免用 `unit patch-raw` 猜测骨骼矩阵。

## 模型部分缺失或完全不可见

- 先查目标 Unit、网格的 LOD 功能、SDK 是否需要导入静态网格、补丁是否包含该条目。看不到某部分时核对材质遮罩、面绕序、法线、对象原点和包围数据。
- [SDK 设置](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/sdk%20functions/settings.html)说明某些导出需要三层 UV。首层用于常规采样，后两层涉及伤口尺寸和贴花。按目标模板比较。单 UV 的 SDK 新网格可检查 `Force 3 UV Sets`，已有独立用途的层要保留。原版不同 LOD 可能有不同 UV 层数，不要把少于三层一律判为损坏。srkit 固定布局写回不能补建层。
- 已编辑的几何可能改变光照和剔除表现。srkit 保留法线、切线、原有包围数据及其他 LOD。若需更新这些数据，切换到能处理对应数据的工具并验证。
