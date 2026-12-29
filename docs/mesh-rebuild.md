# 重建 Unit 网格和 GPU 缓冲

`srkit mesh rebuild` 可以替换现有网格的顶点和三角形，保留每个材质分段的身份。可直接处理 JSON，也可让 Blender 读取改过拓扑的场景。仅改原有顶点坐标或 UV 时，[固定布局导入](meshes.md)另有锚点约束。移动装配节点见[挂点编辑](transforms.md)。

## 先用合成装备箱验证

从仓库根目录运行以下 PowerShell 示例。需要 Python 3.10 或更新版本。示例使用 Blender 后台进程创建并复读合成 .blend，支持 `--blender 路径` 或 `SRKIT_BLENDER`。只处理已有的 JSON 时不依赖 Blender。

```powershell
$root = Join-Path $env:TEMP ('srkit-b-' + [guid]::NewGuid())
python -B tests/make_rebuild_demo.py $root --verify --views
if ($LASTEXITCODE) { throw 'Demo failed' }
Get-Content -Raw "$root/summary.json" | ConvertFrom-Json
```

脚本生成三材质装备箱和带提手的版本，核对原有顶点、UV、面及材质，比较 .blend 和 JSON 生成的计划，再打包、解包并逐段复读。演示的网格从 2,080 个顶点和 3,912 个三角形增至 3,262 个顶点和 5,312 个三角形。示意色只用于分辨分段。样本不含游戏资产。

## 预览一次替换

已有装备箱示例包时，可令 `$root` 指向解压后的目录，从以下步骤开始。将 `python -m srkit` 换成本地 `srkit.exe` 也可以。每次试验都从原始包创建新工作区。

```powershell
$run = Join-Path $env:TEMP ('srkit-rebuild-' + [guid]::NewGuid())
$ws = Join-Path $run 'ws'
$rel = '9ba626afa44a3aa3/resources/unit_0000000000001002'
$unit = Join-Path $ws $rel
python -m srkit unpack "$root/base" -o $ws
if ($LASTEXITCODE) { throw 'Unpack failed' }
python -m srkit mesh inspect $unit --json
$edit = @('mesh','rebuild',$unit,"$root/case-edited.json",'--mesh',0,'--json')
$plan = python -m srkit @edit | ConvertFrom-Json
if ($LASTEXITCODE -or -not $plan.ok) { throw ($plan.errors -join ' ') }
$plan.meshes | ConvertTo-Json -Depth 8
$plan.blobs
$plan.warnings
```

检查各段模板使用量、位置范围、距离、材质和目标 LOD。需要查看 [Blender 生成的模板编号](blender-rebuild.md) 时，用 .blend 替换上面的输入文件，在单网格预览命令上附加 `--save-document "$run/review.json"`，指定一个新文件。JSON 中的 `template_indices` 决定每个新顶点从哪一个原顶点继承原始属性。新点被默认赋为 0 时尤其要核对。

```powershell
if (-not $plan.changed) { throw 'No change after storage conversion' }
python -m srkit @edit --expect-plan $plan.plan_sha256 --apply
if ($LASTEXITCODE) { throw 'Apply failed' }
python -m srkit pack $ws -o "$run/packed" --json
if ($LASTEXITCODE) { throw 'Pack failed' }
python -m srkit unpack "$run/packed" -o "$run/again"
if ($LASTEXITCODE) { throw 'Readback failed' }
$again = Join-Path "$run/again" $rel
python -m srkit mesh validate $again --mesh 0 --json
python -m srkit mesh lod-report $again --json
```

原游戏资源从 `mesh export UNIT --mesh N -o FILE` 开始。每次提交编辑后重新导出。旧文件仍可用于备份和比较，但原来的 `source_sha256` 无法写入新版本的 Unit。对于 `unpack --decode-vertices` 生成的只读快照，请在复读目录查看新数据。

## 同时替换不同 LOD 或不同流

```powershell
python -m srkit mesh rebuild $unit $first --mesh 0 --also 6 $second --json
```

这里的 `$unit` 需有网格 0 和 6，`$first` 与 `$second` 分别是同一原版 Unit 导出的文件，允许混用 .blend 和 JSON。可重复 `--also`，全部通过才写入。每个网格独立检查自己的分段和模板，先查看 `mesh lod-report`。不要推断同一序号的材质、骨槽或顶点可以跨 LOD 共用。现有 `lod_index` 在 SDK 中还用于定位骨骼映射。分组表保持原样，命令不会新增 LOD 层或推断切换距离。

## JSON 编辑规则

1. 保持 `format / file_id / mesh_index / source_sha256`、分段数、顺序、`section_index` 和 `material_slot_id`。所有地址及存储精度由目标 Unit 决定。
2. 每段的 `positions` 和每一层 `uv_layers` 都按新顶点顺序排列。每个顶点都必须被至少一个三角形使用，三角形索引从本段 0 起算。位置和 UV 有限，实际量化后仍须通过检查。
3. 增减顶点必须提供等长 `template_indices`。重新排序时也应显式映射。顶点数相同且省略映射时按原序对应。下方示例把一个三角形分成三个，新顶点从旧顶点 0 继承未填写的通道。示例展示具有单 UV 层的整段。
4. `--max-displacement D` 限制新顶点与所选模板的距离，按模型局部坐标检查输入和量化后的结果。[顶点编码说明](rebuild-vertices.md)涵盖可选 `weights`、`--shading normals` 和 `--shading tangent-space`。默认继承模板的法线、切线、颜色、蒙皮和未知字节。

```json
{
  "section_index": 0,
  "material_slot_id": 119,
  "positions": [[0,0,0], [1,0,0], [0,1,0], [0.25,0.25,0]],
  "triangles": [[0,1,3], [1,2,3], [2,0,3]],
  "uv_layers": [[[0,0], [1,0], [0,1], [0.25,0.25]]],
  "template_indices": [0,1,2,0]
}
```

## 回写与恢复

- `mode=unchanged` 时不写入。单网格属性修改且共享范围允许时，`in_place` 保留缓冲地址。其余情形 `relocate` 以流为单位回收仅由目标分段持有的旧范围，保留被其它网格使用的部分和未被引用的间隙，再写入新顶点及索引。同一原顶点窗口的多个材质段重新共用一段窗口，每段拥有自己的紧凑顶点副本，接缝处可能增加顶点数。
- 缓冲按原物理顺序排列，新起点按 16 B 对齐。保留原始属性布局、独立 stream 伴随文件、材质槽和未知 TOC 字段。遇到跨流缓冲重叠、待替换缓冲存在非零尾部填充、外部几何或不支持的顶点格式时，停止重排。
- 默认保持索引宽度。局部索引超出 65,535 时可显式使用 `--index-width 32` 将所选流整体升为 32 位。关联的其它网格一起转换索引宽度，复读时校验数值。
- 预览和写入均重编码、解码并复核变更范围。计划摘要包含目标 ID、所选网格、编码选项及三流前后摘要。建议在 `--apply` 时给出预览的 `--expect-plan`。写入前会复查源文件。报告的 `backups` 列出原 `resource.json` 和 `gpu.bin` 的备份，恢复时需配套还原两者。
- 写入采用逐文件替换，普通写入异常会尝试回滚。进程被强制终止或掉电时可能留下不完整工作区。保留原始归档，并避免同时写同一个 Unit。
- 包围数据、形状键、布料、物理、骨架和动画不随新拓扑重建。离线几何检查不覆盖遮挡、材质实际渲染、动作变形或游戏接受情况。请按需比较七视图、各角度及动作表现。
