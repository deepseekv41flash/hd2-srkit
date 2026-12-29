# Unit 节点与挂点

`transform list` 从解包后的 `opaque_transform_info.bin` 读取当前节点树。`transform set-position` 按节点序号修改一处局部位置，同时同步该节点和所有后代在存储矩阵中的平移项。两条命令只需要 Python 或 srkit 可执行文件。`mesh transform` 另用于编辑顶点坐标。

## 查找节点并预览

以下 PowerShell 示例中，`$unit` 指向解包后的 Unit 资源目录，也可传入其 `resource.json`。用 `--name` 搜索时按原始大小写计算 32 位哈希，不依赖名称表。可用 `--hash 0x57520ABF`、`--index 21` 或不传筛选参数。`--hashlists` 指定可选的名称表目录。

```powershell
$view = python -m srkit transform list $unit --name attach_muzzle --json | ConvertFrom-Json
if (-not $view.ok -or -not $view.matrix_consistent -or $view.match_count -ne 1) {
    throw 'Check node matches and matrix warnings'
}
$n = $view.nodes[0]
$n | Select-Object index,name_hash_hex,parent_index,children,meshes,position,world_position
$xyz = @($n.position)
$target = @($xyz[0], ($xyz[1] + 0.01), $xyz[2])
$edit = @('transform','set-position',$unit,'--index',$n.index,
          '--expect-hash',$n.name_hash_hex,'--sha256',$view.sha256,
          '--expect') + $xyz + @('--position') + $target + @('--json')
$preview = python -m srkit @edit | ConvertFrom-Json
if (-not $preview.ok) { throw ($preview.errors -join ' ') }
$preview | Select-Object affected_indices,changed_bytes,world_before,world_after,warnings
```

序号从 0 起算。查看 `parent_index`、`children` 和直接使用该节点的 `meshes`，判断移动会影响哪部分模型。名称或哈希匹配可能有多个结果，需要先核对实际序号。

`--expect` 比较三个分量的原始 float32 位，包含正负零差异。保留命令输出的完整精度。`--expect-hash` 和 `--sha256` 可分别核对节点名哈希和整个 transform 段的指纹。局部坐标使用源资源的轴和单位。示例中的 0.01 只是试验增量。

## 确认范围后写入

```powershell
$result = python -m srkit @edit --apply | ConvertFrom-Json
if (-not $result.ok) { throw ($result.errors -join ' ') }
$result.backup
python -m srkit transform list $unit --index $n.index --json
```

默认只预览。`--apply` 在原目录备份二进制段，并替换该段。返回的 `ranges` 包含每个 12 字节位置字段的段内偏移、TOC 偏移和修改前后的字节。`changed_bytes` 只统计实际不同的字节。命令先验证编解码后 TOC 仅在指定字段变化，GPU 和 stream 保持一致，再检查矩阵关系。

`resource.json.transforms` 仍保留解包时的只读快照。再次编辑前用 `transform list` 获取当前坐标及新指纹。`pack` 对已修改的 opaque 段会保留警告。打包后应重新解包复读，最后在游戏内对照验证。原有蒙皮绑定、动画、灯光数据、包围盒和独立 Physics 资源均未重写。

## 可选的 Physics 核对

`$physics` 指向同一 FileID 的原始 Physics 资源目录。建议从同一构建、同一包同时解出两类资源。

```powershell
$tree = python -m srkit transform list $unit --physics $physics --json | ConvertFrom-Json
if (-not $tree.ok) { throw ($tree.errors -join ' ') }
$tree.physics.counts
$tree.physics.references | Where-Object { $_.status -in 'missing','ambiguous' }
```

此功能只读，按 PR 与 AR 的两层偏移表找到一级记录 B 和子记录 R，对照 `B+0x08`、`R+0x0C` 的非零哈希与 Unit 节点名哈希。即使指定节点筛选，也会对照整棵树。`references` 给出候选字段的 TOC 偏移及 `unique / ambiguous / missing / zero` 状态，`node_indices_by_hash` 保存所有匹配序号。来源不同时要另行核实包和版本。匹配不能证明游戏里的绑定或碰撞行为。该命令只报告节点关系。使用 [physics inspect](physics.md) 查看独立 Physics 结构和可识别的 Havok 几何。

## 矩阵关系与局限

按行向量解释数据，每个局部 3×3 旋转矩阵按行乘以对应的缩放值，最后一行取局部位置及 1。子节点的存储矩阵应满足 `world = local × parent_world`。根节点的父矩阵按单位矩阵处理。这里的世界坐标相对于 Unit 自身，不含关卡实例变换。

实现检查根节点、父节点顺序、层级标记、有限数值和全部存储矩阵，相对和绝对容差均为 `2e-5`。当父节点旋转或缩放时，局部位移按父矩阵的 3×3 基变换，再平移子树的世界坐标。原始局部旋转、缩放、后代局部位置、矩阵基、父子关系、节点哈希、填充字节都保持原样。树或矩阵不一致时，列表给出警告并禁用位置写入。超出 float32 范围、无实际变化或世界位移因存储精度消失时会拒绝应用。

在构建 27243501 的离线检查中，每个 Unit FileID 取一份，共 8,138 份、167,054 个节点通过上述矩阵关系检查。另对一个挂点、一个碰撞节点和一个含 192 个节点的子树验证了打包复读。以上结果仅代表这些样本的静态数据关系。
