# 从 Unit 到 Blender，再写回原网格

本页说明固定拓扑的 `mesh import`。如需增删顶点和面、拆 UV 接缝或重算法线，请转到 [0.6 的网格重建流程](mesh-rebuild.md)。移动挂点用 [transform set-position](transforms.md)。

srkit 0.3.0 每次编辑一个已有网格。解包、检查、JSON 交换、平移缩放和打包都可使用 Python 标准库。导入或导出 `.blend` 以及渲染 PNG 时会启动独立的 Blender 后台进程。可用 `--blender` 指定可执行文件，也可以设置 `SRKIT_BLENDER`，默认查找 PATH。已在 Windows 的 Blender 5.3.1 上验证。

## 第一次试跑

下面的 PowerShell 示例会生成一个原创的三材质装备箱，含 2,080 个顶点和 3,912 个三角形。它使用合成的 Unit 和占位材质，只用于离线测试。以下命令从仓库根目录运行。

```powershell
$root = Join-Path $env:TEMP ("srkit-case-" + [guid]::NewGuid())
$ws = Join-Path $root ws
$unit = Join-Path $ws '9ba626afa44a3aa3/resources/unit_0000000000001002'
python tests/make_mesh_sample.py "$root/input"
python -m srkit unpack "$root/input" -o $ws
python -m srkit verify $ws --json
python -m srkit mesh inspect $unit --json
python -m srkit mesh export $unit --mesh 0 -o "$root/case.json" --json
python -m srkit mesh export $unit --mesh 0 -o "$root/case.blend" --json
python -m srkit mesh preview "$root/case.blend" -o "$root/views" --size 512 --json
```

真实资源可将 `$unit` 改为已解包的资源目录。先查看 `mesh inspect` 的 `mesh_index`、`lod_index`、`stream_index` 和各段的材质槽。网格序号与 LOD 序号是不同字段，序号 0 可能是低精度模型。每个分段在 Blender 中对应一个独立网格对象，以原始局部坐标显示。没有应用骨架、世界矩阵和场景装配关系。

`preview` 也接受 Unit 目录加 `--mesh N`，或导出的 JSON。它按材质槽上色，用同一正交比例渲染前、后、左、右、上、下和等轴测七个 PNG，适合检查轮廓与分段。颜色是示意色，未模拟游戏着色器。每次使用新的输出路径。只打开可信的本地 Blender 文件。

## 两种编辑方式

**使用 Blender 或 JSON 编辑。** 在 Blender 中移动顶点或对象并保存，或让脚本修改 JSON 中的 `positions`、`uv_layers`。单个顶点在同一层的所有面角必须有相同的 UV。新增顶点、换槽、修改三角形顺序、分裂 UV、未应用修改器及绑定都会阻止导入。网格材质节点的外观不参与写回。不要移除内嵌文本、对象分段标记和顶点编号属性。

```powershell
$edited = "$root/case.blend"
python -m srkit mesh validate $edited --reference $unit --max-displacement 0.05 --json
if ($LASTEXITCODE) { throw 'Mesh constraints failed' }
$edit = @('mesh','import',$unit,$edited,'--max-displacement','0.05','--json')
$plan = python -m srkit @edit | ConvertFrom-Json
if (-not $plan.ok) { throw ($plan.errors -join ' ') }
if ($plan.changed_bytes -gt 0) {
    python -m srkit @edit --apply
    if ($LASTEXITCODE) { throw 'Mesh import failed' }
}
```

如尚未编辑，`changed_bytes` 应为 0，工作区不会生成备份。`mesh validate` 单独检查 JSON 或 Blender 文件可发现无效索引和退化面。加 `--reference` 时还核对目标 Unit 和实际存储精度，原有退化面会降级为警告。

**直接变换网格。** 以下命令不使用 Blender。先绕局部原点缩放，再做平移。可用 `--pivot X Y Z` 指定中心。`mesh transform`、`mesh import` 和 `mesh validate --reference` 均支持 `--anchors`，可固定装配面上的若干参考顶点。距离使用原模型局部单位，阈值由项目自定。

```powershell
'[{"section_index":0,"vertex_index":0,"tolerance":0.002}]' |
    Set-Content "$root/pins.json" -Encoding utf8
$move = @('mesh','transform',$unit,'--mesh','0','--scale','1','1','1',
          '--translate','0.001','0','0','--anchors',"$root/pins.json",'--json')
python -m srkit @move
if ($LASTEXITCODE) { throw 'Preview failed' }
python -m srkit @move --apply
if ($LASTEXITCODE) { throw 'Transform failed' }
python -m srkit pack $ws -o "$root/out" --json
if ($LASTEXITCODE) { throw 'Pack failed' }
python -m srkit unpack "$root/out" -o "$root/readback" --type unit
python -m srkit mesh validate "$root/readback/9ba626afa44a3aa3/resources/unit_0000000000001002" --mesh 0 --json
```

`verify` 与原归档对比，编辑后会显示预期差异。需重新解包并确认新值。`--apply` 前会检查原始字节，成功后返回备份路径和改动字节数。写回后旧导出会因源指纹变化而失效，请重新导出。`unpack --decode-vertices` 创建的顶点与索引快照一直是只读的，重新解包才会刷新。

## 局部索引和灯光

`mesh set-triangle` 只允许替换一个现有的 16 或 32 位索引三元组。以最新导出的 `sections[段号].triangles[面号]` 为准。各段按实际引用的顶点压紧编号，通常与原始 GPU 索引不同。下面的数字仅示意翻转绕序。此操作不检查邻面绕序、交叠或背面剔除效果。

```powershell
python -m srkit mesh set-triangle $unit --mesh 0 --section 0 --triangle 0 --expect 0 2 1 --indices 0 1 2 --json
python -m srkit unit inspect $unit --json
python -m srkit unit set-light $unit --index 0 --expect 2.0 --intensity 1.5 --json
```

上述编辑默认预览，核对后加 `--apply`。灯光强度按 float32 原始值比对，保留其他字段。材质和贴图操作见[贴图指南](surfaces.md)。

## 写回边界

- `srkit/mesh-v1` 记录文件 ID、网格序号、源指纹和各段的顶点、三角形、材质槽与 UV。写入地址从目标 Unit 的原始布局推导。分段共享同一顶点时必须给出一致的存储值。涉及其他网格或流的重叠范围会拒绝修改。
- 支持本地三角形列表、float32/float16 的三维位置或四维位置的前三个分量、二维 float32/float16 UV。UV 的 V 坐标按 Blender 约定翻转。未改动分量保留原始字节。非有限值、溢出和量化后新增的退化三角形会阻止导入。开放边和非流形边会报告数量，材质分段和 UV 接缝也可能产生开放边。
- 保留原来的法线、切线、权重、骨骼、物理、包围数据及其他 LOD。大幅变形、旋转或改 UV 后可能出现光照、裁剪、碰撞和 LOD 跳变。顶点约束仅核对选定点的位置，不推断真实骨骼挂点，也不模拟关节运动。新增拓扑、重烘焙或重建 GPU 缓冲需要专门的后续流程。
