# srkit — Stingray 引擎资源解包/打包工具（Helldivers 2）

> **0.8.0** 支持将复合碰撞体叠加到静态模型，检查 LOD、车辆字段和全局材质，并在已验证的模板上编辑几何。
> 核心仅用 Python 标准库。处理 `.blend` 和渲染预览才调用外部 Blender。工作区编辑默认预览，加 `--apply` 才会备份并写入。

从[三材质装备箱示例](docs/meshes.md)开始试跑 `mesh inspect / export / validate / preview / import`，无需游戏文件。也可以直接查看[材质与 DDS 处理](docs/surfaces.md)。

## Agent Skill

仓库随附 [hd2-resource-modding](skills/hd2-resource-modding/SKILL.md)。可直接将下方指令交给能读本地文件的 Agent。

> 先读仓库的 `skills/hd2-resource-modding/SKILL.md`，按任务选择同目录下的 references。请从仓库根目录运行 `python -m srkit --version`，核对当前版本和命令帮助。保留原始资源，在独立工作区进行修改和离线验证。

支持安装 Skill 的客户端可将整个 `skills/hd2-resource-modding/` 目录复制到自己的技能目录，保留 `agents/`、`references/` 和 `scripts/`。例如 Codex 的默认目标是 `~/.codex/skills/hd2-resource-modding/`。已有同名技能时先核对本地修改。`pip install` 仅安装 srkit 的 Python 包和命令。Skill 及配套指南可直接从源码目录使用。

技能内附两个只读脚本。[inspect_unit.py](skills/hd2-resource-modding/scripts/inspect_unit.py) 检查工作区内的模型材质引用，[check_manifest.py](skills/hd2-resource-modding/scripts/check_manifest.py) 检查 Mod 管理器 V1 清单及其路径。需要用户提供的游戏资源或模板见[物理几何工作流](docs/physics-plus.md)。

## 0.8.0 物理几何与联合创作

* [社区交接资料复核](docs/physics-handoff.md)整理原车、前置货斗版及 V45 的证据、差异和复验命令。仓库不含外部交接包、游戏文件或社区脚本。
* [物理几何工作流](docs/physics-plus.md)介绍 `physics shapes`、`colliders`、`preview --colliders`、`vehicle`、`set-vehicle`、`resize` 和作为实验功能的 `pack --clone-key`。
* [Havok 形状树](docs/havok-shapes.md)可展开复合体、LOD 和凸包面表。[前置框生成](docs/physics-forge.md)可在三种已验证 FRV 上用本地模板重建底盘前段并添加八个凸子体。仅限离线试验，未验证游戏内行为。

## 0.7.0 独立 Physics 资源

* 用 [Physics 工作流](docs/physics.md)了解 `physics inspect`、`set-mass` 和 `pack`。联合打包按 Unit 头检查可选 Bones、State Machine，写入新目录并复读。旧 raw 工作区可检视，编辑请重新解包。
* [Havok 读取范围](docs/havok.md)和[同型模板移植](docs/physics-shape.md)列出支持的结构与拒绝条件。只复用同一 Physics 内已烘焙的兼容模板。任意形状生成、创建新 FileID 和游戏内效果尚未验证。
* [Blender 检视](docs/physics-blender.md)分别显示节点匹配与局部形状。用 `python tests/make_physics_demo.py demo` 生成无需游戏文件的示例。

## 0.6.0 新拓扑和挂点

* [网格重建](docs/mesh-rebuild.md)介绍 `mesh rebuild`、多网格联改、预览摘要、备份与复读。只调整现有坐标或 UV 时仍可用 `mesh import`。
* [Blender 拓扑编辑](docs/blender-rebuild.md)和[顶点模板、法线及权重](docs/rebuild-vertices.md)说明继承哪些属性、如何检查新顶点。可用 `python tests/make_rebuild_demo.py demo --verify --views` 生成合成装备箱并验证加装提手的全过程。
* [挂点和节点树](docs/transforms.md)介绍 `transform list`、`transform set-position` 和可选的 `--physics` 联查。

可同时替换多个已有网格。保留原分段、材质、骨骼索引和 LOD 表。暂不新增 LOD 层级或创建 Physics。

## 0.5.0 局部换色与独立变体

先用 `resource references` 查清材质和纹理的共享范围，再用 `variant create` 预览新 ID 和槽位改写。在新工作区只编辑副本，用 `variant inspect` 审核依赖，最后执行 `variant pack` 并复读。原工作区保持不变。

* [从三个槽共用同一材质到单独修改一个槽](docs/variants.md)包含可直接运行的 PowerShell 示例，也说明了如何使用 `material clone` 和 `texture clone`。
* [生成和验证 FileID](docs/variant-ids.md)介绍可复现的分配键、手动 ID 和多份索引碰撞检查。

## 0.4.0 资源工作流

| 任务 | 命令和指南 |
|---|---|
| 改色前先查使用范围 | [unit dependencies、resource references 与可复用的 resource index](docs/dependencies.md) |
| 确认不同距离使用的网格、分段、槽和 UV | [mesh lod-report](docs/lod-report.md) |
| 只改现有材质的标量、向量或单个分量 | [material inspect 与 material set-variable](docs/material-variables.md) |
| 合成 Advanced、Basic、Basic+ 或自定义 RGBA | [texture pack-channels](docs/channel-packing.md) |
| 转为 DX10 DDS，生成 mip，压缩并比对目标布局 | [texture convert](docs/texture-convert.md) |

`srkit` 读写 Stingray 引擎的资源归档：`bundles.nxa` / legacy 三件套 / DSAR 单文件、`.patch_N`
补丁归档、以及 `unit`(mesh) / `texture` / `material` / `bones` / `lua` 等资源类型。

## 这个仓库 **不** 包含什么

明确划清边界，避免误导：

| 不包含 | 原因 |
|---|---|
| **运行期内存改写**（原 `memmod` 模块） | 新版游戏里 Lua 已无 `ffi`、且外部进程读内存被 EAC 拒绝 ⇒ 那条路已不可用，代码不再发布 |
| **Lua addon 构建管线**（原 `modkit` / `srkit mod`） | 它内含运行期内存模板与各 build 的 PE 签名，属于上面那条已失效的路 |
| 游戏资产 | 仓库只有代码与自检夹具，不含任何游戏文件 |
| 特定 build 的偏移补丁集 | 见下方「跨版本」 |

本仓库只做**资源层**：解包、解析、改字节、重新打包、往返校验。

## 安装

```bash
# 无依赖，直接跑
git clone https://github.com/deepseekv41flash/hd2-srkit.git srkit && cd srkit
python -m srkit --help

# 或者装成命令（可选）
pip install -e .
srkit --help
```

核心需要 Python ≥ 3.10。通道组合另装 Pillow，可用 `python -m pip install -e ".[images]"`。格式转换需外部 DirectXTex `texconv`，可用 `--texconv PATH` 指定。

## 快速开始

```bash
# 1) 看归档里有什么（自动识别 bundles.nxa / legacy 三件套 / DSAR）
python -m srkit info "D:/SteamLibrary/steamapps/common/Helldivers 2/data"

# 2) 列资源（可按类型过滤）
python -m srkit list "D:/HD2/data" --type unit --type texture --limit 20

# 3) 解包成工作区（JSON 描述 + 原始 payload）
python -m srkit unpack "D:/HD2/data" --package <package> --type unit -o ./ws

# 4) 往返校验：解码 → 编码 → 与原始字节逐字节比较
python -m srkit verify ./ws

# 5) 改完重新打包（默认 legacy 三件套；--compress 输出 DSAR）
python -m srkit pack ./ws -o ./repacked

# 6) 重建成零售版 bundle 集合
python -m srkit rebuild-bundles ./repacked -o ./bundles

# 7) 单个资源
python -m srkit extract "D:/HD2/data" --id <resource-id> -o out.unit

# 8) 空 unit 模板 → 造新 unit（补位/换壳）
python -m srkit emptyunit <patch> --retarget <resource-id> --name <package>.patch_0 -o ./out

# 9) 自检（不需要游戏文件）
python tests/selftest.py
```

## 用合成样本预览和应用修改

以下 PowerShell 示例在临时目录中创建样本包，无需游戏文件。槽 ID 和材质 ID 均为示例值。

```powershell
$root = Join-Path $env:TEMP ("srkit-" + [guid]::NewGuid())
$ws = Join-Path $root ws
$unit = Join-Path $ws '9ba626afa44a3aa3\resources\unit_0000000000001002'
python tests/make_sample.py $root
python -m srkit unpack "$root\bundled" -o $ws --decode-vertices
python -m srkit verify $ws --json
python -m srkit unit validate $unit --json
python -m srkit unit set-material $unit --slot 0x77 --expect 0x1234 --material 0x1235 --json
```

预览应返回 `applied: false`，且 `changed_fields` 仅包含 `/materials/0/material_id`。确认后执行下列命令。

```powershell
python -m srkit unit set-material $unit --slot 0x77 --expect 0x1234 --material 0x1235 --apply --json
if ($LASTEXITCODE) { throw 'Edit failed' }
python -m srkit pack $ws -o "$root\out" --json
if ($LASTEXITCODE) { throw 'Pack failed' }
python -m srkit unpack "$root\out" -o "$root\readback" --type unit
python -m srkit unit validate "$root\readback\9ba626afa44a3aa3\resources\unit_0000000000001002" --json
```

复读时应看到 `material_id` 为十进制字符串 `"4661"`。实际使用时需另外确认目标材质存在。

对已知偏移的二进制段，`unit patch-raw` 要求当前整段的 SHA-256、相对偏移和等长的新旧字节。例如，以下命令只预览合成样本的 4 字节修改。

```powershell
$sha = (Get-FileHash -LiteralPath "$unit\opaque_transform_info.bin" -Algorithm SHA256).Hash
python -m srkit unit patch-raw $unit --section transform_info --offset 52 --sha256 $sha --expect 00000000 --replace 00002842 --json
```

两种编辑命令都会在内存中检查目标 TOC 字节范围和伴随数据，再解码复核。加 `--apply` 才会备份并替换工作区文件。原始字节修改不会同步父子变换或矩阵，内部语义仍需独立确认。

## 0.2.0 工作区兼容性

* `unit` 是正式类型名，旧命令 `--type mesh` 仍可使用。新目录以 `unit_` 开头，旧工作区按 `package.json` 记录的路径读取。
* `unit validate` 检查版本、布局、组件与步长、缓冲区范围、分段和材质引用。默认只写入已知版本 10800437 和 10800438。实验选项 `pack --allow-unknown-version` 保留其他校验。
* `payloads[].mode` 区分结构化输入 `editable_structured`、原始字节 `raw_binary` 和只读导出 `derived_view`。新工作区拒绝修改 `transforms`、`customization` 快照以及已记录的顶点和索引视图。旧版无法核对的 customization 会给出警告。
* `--decode-vertices` 按分段切片。单段保留 `mesh0_vertices.json` 等文件名，多段使用 `mesh0_section1_vertices.json` 等文件名。每个文件的 `note` 记录材质、流号和范围。
* 打包仅包含 `package.json.entries` 列出的条目。已列出的资源缺失或编码失败会阻止该包写出。多包任务中其他包仍可成功，旧输出可能保留。脚本应检查退出码、`pack --json` 的 `ok`、`errors` 和实际输出数量。
* 仅在显式指定 `--allow-source-fallback` 时才尝试恢复源条目。即使恢复成功，仍以退出码 1 报告 `source_fallback`，因为恢复的资源缺少本次修改。

## 能力一览

| 模块 | 能力 |
|---|---|
| `container/repo.py` | 识别并遍历 `data/` 下的归档形态；`.patch_N` 覆写语义 |
| `container/bundle.py` | `bundles.nxa` 索引与重建 |
| `container/dsar.py` | DSAR（LZ4 分块）读写 |
| `container/package.py` | toc 包解析/序列化；流大小修复；padding/对齐 |
| `container/stream_metadata.py` | `.stream` 段大小的解析与推断（Unit/Bones 归零、Texture 取 toc 体） |
| `container/unit_refs.py` | unit / material 内部引用的列举与重写 |
| `container/empty_unit.py` | 空 unit 模板抽取、克隆、审计、消毒 |
| `resources/unit_validation.py` | 编码前检查 unit 结构和必要载荷，返回错误与警告 |
| `unit_tools.py` | `inspect_unit`、`set_light`、`set_material` 和 `patch_raw`，支持预览、备份和读回复核 |
| `mesh_io.py`、`geometry.py` | 固定布局网格交换、几何检查、顶点位移约束、定长索引编辑 |
| `mesh_rebuild.py`、`rebuild_buffers.py`、`rebuild_vertices.py` | 模板顶点、重建索引、多流搬迁与复读 |
| `transform_tools.py`、`transform_physics.py` | 挂点局部平移、子树矩阵更新与物理节点核对 |
| `resources/physics.py`、`resources/havok.py`、`physics_*.py` | Physics 结构、局部形状、有限写入、检视和同 ID 打包 |
| `blender_bridge.py` | Blender 后台导入导出、材质分段示意、七视图检查 |
| `surface_tools.py` | 材质贴图引用与同布局 DX10 DDS 像素替换 |
| `resources/*` | `unit`(mesh/顶点/骨骼)、`texture`、`material`、`bones`、`lua` 编解码，其余类型 raw 回退 |
| `util/ids.py` | Stingray 名称哈希（Murmur32/64）、类型名表、资源 ID 解析 |
| `util/hashing.py` | 引擎侧 djb2-33 等哈希 |
| `util/lz4block.py` | 纯 Python LZ4 block 压缩/解压 |
| `workspace.py` | 工作区布局、打包/解包/校验流水线 |

运行 `python -m srkit codecs` 可看当前注册的全部资源类型与是否可解码。

## 自检

```
$ python tests/selftest.py
ok    lz4 / dsar / package / bundles / texture / material / bones / ids / unit
ok    patch-layout / lua / real-variants / workspace / bundled-workspace
ok    stream-metadata / unit-refs / empty-unit
all checks passed      # 17 checks
```

回归测试自带夹具。要启用实际的 Blender 集成测试，可先在 PowerShell 中执行 `$env:SRKIT_TEST_BLENDER='1'`。

```bash
python -m unittest discover -s tests -v
```

可选的真实数据检查从本机归档读取样本。第一条命令比较未编辑往返。第二条在内存中分别改动灯光强度、材质 ID、闲置槽 ID、LOD 和分段材质索引，并比较预期字节和复读值。两者均不安装 mod，也不验证实机加载。

```bash
python -m srkit check <data> --type unit --limit 400 --json -
python tests/validate_unit_edits.py <data> --json edits.json
```

## 跨版本

资源格式是引擎层的，跨 build 基本稳定；但**内容**会变（类型表、流大小、补丁索引）。
早期归档验证基线是 **build 25988413**。独立 Physics 的往返测试覆盖 **26088801** 和 **27243501**，[三款 FRV 的模板](docs/physics-forge.md)按已验证的原版和供体摘要匹配。游戏更新后请先跑一遍 `python tests/selftest.py`，
再用 `info` / `verify` 对真实的 `data/` 做抽样。

## 相关

- 逆向笔记与数据表工具（同一 build）：**[hd2-25988413](https://github.com/deepseekv41flash/hd2-25988413)**
  —— 密封盒、内容哈希闸门、实体组件表、可选弹种等。

## 许可

MIT
