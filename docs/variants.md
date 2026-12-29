# 为一个部件创建独立材质变体

原材质可能被多个 Unit、多个槽甚至多个 LOD 共用。只给一个部件换色时，先查 [引用范围](dependencies.md) 和 [LOD 分段](lod-report.md)，再用 `variant create` 保留目标 Unit 的 ID，把选中的材质槽指向新材质。仅当需要修改贴图像素时，才额外复制对应的纹理。

| 场景 | 命令 | 最小补丁内容 |
|---|---|---|
| 只改一个 Unit 的部分材质参数 | `variant create` | 原 ID 的 Unit、新 ID 的材质 |
| 还需改一张贴图 | `variant create --texture SLOT SOURCE` | 上述两项及新 ID 的纹理 |
| 单独制作可复用材质 | `material clone` | 新材质和选定的纹理副本 |
| 单独制作可复用贴图 | `texture clone` | 一张新纹理 |

## 离线练习

从源码仓库根目录启动 PowerShell，依次执行下面的代码块。只需 Python 3.10+ 和标准库。所有文件写入本次新建的临时目录。此例仅演示资源关系和参数写回，合成包不用于游戏。

### 1. 建立已知的共享关系

装备箱的 Unit 槽 119、120、121 都指向同一个材质。样本中的纹理引用为演示 ID。先在练习工作区内将材质的纹理槽 0 指向样本自带的 4 × 4 贴图。此处 `--apply` 只用于准备练习数据。

```powershell
function Invoke-SrkitVariantExample {
    $result = python -m srkit @args --json | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or !$result.ok) { throw "srkit failed $($result.errors -join ', ')" }
    $result
}

$root = Join-Path $env:TEMP ("srkit-variant-" + [guid]::NewGuid())
$source = Join-Path $root source
$variant = Join-Path $root skin
$patch = Join-Path $root patch
$index = Join-Path $root sample.sqlite
python tests/make_mesh_sample.py "$root\input"
if ($LASTEXITCODE) { throw 'Sample creation failed' }
python -m srkit unpack "$root\input" -o $source
if ($LASTEXITCODE) { throw 'Unpack failed' }

$res = "$source\9ba626afa44a3aa3\resources"
$unit = "$res\unit_0000000000001002"
$mat = "$res\material_0000000000001003"
$tex = "$res\texture_0000000000001001"
$seed = Invoke-SrkitVariantExample material set-texture $mat --slot 0 --expect 0xABCDEF0123456789 --texture 0x1001 --apply
$scan = Invoke-SrkitVariantExample resource index $source -o $index
```

### 2. 预览并生成独立工作区

这里只改 Unit 槽 119。参数 `--texture 0 -` 表示同时克隆所选材质的纹理槽 0，最后的 `-` 表示在该材质所属包内寻找引用的纹理。只换色且沿用原图时可以省略整个 `--texture 0 -`。

```powershell
$selection = @('variant', 'create', $unit, '--slot', '119', '--expect', '0x1003',
               '--texture', '0', '-', '--namespace', 'demo/amber/v1', '--index', $index, '-o', $variant)
$preview = Invoke-SrkitVariantExample @selection
$preview.plan.remaps | Format-Table owner, slot, before, after
$preview.plan.dependencies.included
$preview.warnings
if ($preview.applied -or (Test-Path -LiteralPath $variant)) { throw 'Unexpected preview write' }

$created = Invoke-SrkitVariantExample @selection --expect-plan $preview.plan_sha256 --apply
$materialRow = $created.plan.resources | Where-Object type -eq material
$textureRow = $created.plan.resources | Where-Object type -eq texture
$copyMat = Join-Path $variant $materialRow.directory
$copyTex = Join-Path $variant $textureRow.directory
Invoke-SrkitVariantExample texture inspect $copyTex
```

预期有两条改写记录。Unit 的槽 119 改用材质副本，材质副本的纹理槽 0 改用纹理副本。合成样本还引用了没有随包提供的其他 ID，出现外部依赖缺失警告符合预期。请勿将此警告处理方式直接套用到正式补丁。

### 3. 修改副本并打包

下面只改材质副本。若要修改纹理副本，可在打包前以 `$copyTex` 为目标执行[贴图替换](surfaces.md)。本例保留复制的纹理用于验证重映射，像素保持不变。

```powershell
$edit = @('material', 'set-variable', $copyMat, '--index', '1', '--component', '2',
          '--expect', '0.75', '--value', '0.1')
$change = Invoke-SrkitVariantExample @edit
$change.values_after
$applied = Invoke-SrkitVariantExample @edit --apply
$audit = Invoke-SrkitVariantExample variant inspect $variant --index $index
$audit.changed
if ($audit.changed.Count -ne 1 -or $audit.changed[0].resource -ne $materialRow.resource) {
    throw 'Unexpected changed resources'
}
$built = Invoke-SrkitVariantExample variant pack $variant -o $patch --index $index --expect-state $audit.state_sha256
if (!$built.patch.verified -or $built.patch.entry_count -ne 3) { throw 'Unexpected patch' }
$built.patch.files | Format-Table name, size, sha256
```

### 4. 从补丁独立复读

检查未选的槽 120、121 仍指向原材质，并验证材质副本引用的是新贴图。源材质的参数仍应为 0.75。

```powershell
$read = Join-Path $root readback
python -m srkit unpack $patch -o $read
if ($LASTEXITCODE) { throw 'Readback failed' }
$trace = Invoke-SrkitVariantExample unit dependencies $read --id 0x1002
$slots = $trace.edges | Where-Object field -eq material
foreach ($slot in 119,120,121) {
    $expected = if ($slot -eq 119) { $materialRow.resource } else { 'material:0x0000000000001003' }
    $binding = $slots | Where-Object slot -eq $slot
    if ($binding.target -ne $expected) { throw "Unexpected material in slot $slot" }
}
$map = $trace.edges | Where-Object { $_.source -eq $materialRow.resource -and $_.slot -eq 0 }
if ($map.target -ne $textureRow.resource) { throw 'Unexpected texture' }
$old = Invoke-SrkitVariantExample material inspect $mat
$new = Invoke-SrkitVariantExample material inspect (Join-Path $read $materialRow.directory)
if ($old.shader_variables[1].values[2] -ne 0.75 -or
    [Math]::Abs($new.shader_variables[1].values[2] - 0.1) -gt 1e-6) { throw 'Unexpected value' }
"Verified $root"
```

## 独立克隆

下面的预检沿用练习中的源目录和索引。要保存某个预检结果，在对应命令后加 `-o 新工作区路径 --apply`。独立克隆不会修改任何现有使用者。需要在最终消费这些资源的 Unit 或材质中绑定新 ID，并在交付时保证副本可用。

```powershell
$matPreview = Invoke-SrkitVariantExample material clone $mat --namespace demo/shared-material --texture 0 - --index $index
$texPreview = Invoke-SrkitVariantExample texture clone $tex --namespace demo/shared-texture --index $index
$matPreview.plan.dependencies.included
$texPreview.plan.dependencies.included
```

## 实际资源的选择与检查

- 输入为完整解包的资源目录或其中的 `resource.json`。创建时会读取当前的有效编辑，核对资源身份、载荷和编码复读。请保留所需 GPU 与 stream 文件。外部归档需先解包，索引只提供 ID 检查和定义计数。
- `variant create` 默认在 Unit 所属包查找 `--expect` 指定的材质。跨包时加 `--material MAT_DIR`，并用 `--texture SLOT TEX_DIR` 指定其他包内的纹理。来源 ID 必须匹配当前引用。
- `--slot` 是 Unit 的材质槽键，`--texture` 的第一个值是 `material inspect` 输出中的 `textures[].slot`。两者均可重复指定。所有选中的 Unit 槽须指向同一 `--expect`，会共同使用一个新材质。同一张纹理选中多个槽时只复制一次，未选槽保留原引用。修改一个 Unit 槽会影响它在该 Unit 内的所有分段和 LOD。
- 使用不同的 `--namespace` 区分外观。相同的命名空间、根资源、Unit 槽选择和源资源身份会生成可复现的 ID。需要手工指定时，`variant create` 用 `--new-material ID`，独立克隆用 `--new-id ID`。选中的纹理用 `--new-texture SLOT ID`。若省略命名空间，须明确提供所有新 ID。FileID 用十进制或带 `0x` 前缀的十六进制字符串。详见 [FileID 分配](variant-ids.md)。
- 创建时自动排除各输入工作区登记的资源 ID 以及其中所有 Unit 和材质的已识别引用，包含缺少本地定义的引用。建议在创建、检查和打包时都传入最新的游戏与关联 Mod [索引](dependencies.md)。可重复使用 `--index FILE`。创建时使用的快照不会自动用于后续检查。已含本次新 ID 的快照会触发冲突，检查时应提供准备同时生效的其他来源。
- 使用 `--require-resolved` 时必须传入至少一份索引。若已识别的有类型外部依赖没有定义，命令会失败。默认只发出警告。查看 `external_checked`、`external_counts`、`warnings`，并单独复核多个候选包及加载顺序。严格检查不覆盖未知字段、材质模板或未识别的间接引用。

## 计划清单与发布边界

变体工作区内的 `variant.json` 记录创建计划，根目录 `manifest.json` 保存计划文件与包清单的校验值。输出 JSON 中可从 `plan` 查看同一份计划。

自动化时，创建或克隆可用 `--expect-plan` 携带预检的 `plan_sha256`，打包可用 `--expect-state` 携带最新 `variant inspect` 的 `state_sha256`。计划或有效编辑发生变化时，命令会拒绝写入。先重新检查差异，再使用更新后的摘要。

| 字段 | 含义 |
|---|---|
| `resources` | 资源目录、原始与新 ID、来源包、角色及初始摘要。只有目标 Unit 使用 `override`，副本使用 `clone`。 |
| `remaps` | 实际改写的所有者、槽键、改写前后 ID 和 TOC 字节偏移。 |
| `dependencies.included` | 本次计划写出的资源。 |
| `dependencies.external` | 由原版或其他补丁提供的直接依赖。 |
| `dependencies.metadata` | 模板 ID 和尚未确认类型的头部引用。 |
| `dependencies.links`、`dependencies.slot_issues` | 按引用区分来源、目标和范围，列出分段使用位置及缺失或不唯一的本地绑定。 |

`variant inspect` 和 `variant pack` 都会重新读取资源、检查计划校验值、条目集合和引用关系。`changed` 是相对创建完成时的有效数据差异，因此刚创建时为空。它不会列出已写在 `remaps` 中的初始改写。若需要改变引用或增加资源，请从源工作区重新创建计划。不要手改 `variant.json`。只需要修改标量、向量或纹理时，在副本目录使用常规编辑命令。

创建和克隆默认预览，加 `--apply` 后才写入新工作区。`variant pack` 直接生成补丁并复读，支持 `--compress` 和 `--name 完整补丁名`。默认包名为 `9ba626afa44a3aa3.patch_0`。创建与打包的输出目录都必须尚不存在，放在已有工作区外。只交付 `patch.files` 列出的文件，包含实际需要的伴随文件。变体工作区没有可直接回退的原始同名包，普通 `verify` 需要另给同名基准源。

普通 `pack` 遇到变体工作区也会校验依赖清单和复读，并要求新输出目录。全局索引复查和状态摘要校验请用 `variant pack`。

复读能核对资源字节和引用关系。材质模板兼容性、游戏实际加载顺序、配色和远近切换效果仍需另行验证。
