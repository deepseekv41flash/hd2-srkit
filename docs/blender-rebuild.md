# 从 Blender 读取改过拓扑的网格

沿用 [Unit 网格导出示例](meshes.md) 中的 `$root`、`$unit` 和 `case.blend`。只打开可信的本地文件。在 Blender 中编辑原分段，另存为 `case-edited.blend`。导出和读取都可用 `--blender` 指定程序，也可设置 `SRKIT_BLENDER`。

```powershell
$edited = Join-Path $root 'case-edited.blend'
$edit = @('mesh','rebuild',$unit,$edited,'--mesh','0','--json')
$plan = python -m srkit @edit --save-document "$root/review.json" | ConvertFrom-Json
if ($LASTEXITCODE -or -not $plan.ok) { throw 'Rebuild preview failed' }
$plan | ConvertTo-Json -Depth 10
```

先核对模板映射、预览报告和其他 LOD。确认后执行 `python -m srkit @edit --expect-plan $plan.plan_sha256 --apply`。再打包到新目录、重新解包，检查该网格的几何、材质、阴影和接缝。更新工作区后要重新导出，旧文件的来源指纹会失效。

## 新顶点如何选模板

每个 Blender 网格对象对应原 Unit 中的一个分段。网格的 `srkit_vertex_index` 属性位于点域，类型为整数。数值表示**原分段导出时的局部顶点编号**，可以指向同一分段中的任意原顶点，允许重复。编号可在原始网格 JSON 的 `sections[i].positions` 中查找，起点为 0。

- 移动或删除顶点时保留该属性。复制、挤出、细分或脚本新建顶点后，在 Blender 电子表格中复核映射。新点的属性可能是默认值 0，也可能由 Blender 插值得到。合法编号仍有可能选错模板。
- 为新点选择附近、同一装配部位且具有合适法线和蒙皮权重的原顶点。默认继承模板中未重算的顶点数据。读取器不猜测最近点，不从 Blender 骨骼组重建权重。缺少映射或索引越界时停止。
- 例如在编辑模式选中一组新点，切回对象模式，在 Blender 的 Python 控制台中执行以下代码。将 7 改为原分段中已经核对过的顶点编号。不同部位应分别设置。

```python
import bpy
mesh = bpy.context.active_object.data
ids = mesh.attributes["srkit_vertex_index"]
for v in mesh.vertices:
    if v.select:
        ids.data[v.index].value = 7

mesh.update()
```

## 文件约束

支持增减顶点、增减面、改变三角形顺序、四边形和多边形三角化，以及每个 UV 层的接缝。读取时使用 Blender 的三角化结果。对同一顶点，只要任意一层存在不同的面角 UV，就为每套不同的 UV 组合创建一个输出顶点，沿用该点的模板编号。各输出位置会应用对象的世界矩阵。镜像后请检查面朝向，读取器按 Blender 三角形绕序输出。

保留 `srkit_mesh.json` 文本、各对象的 `srkit_section_index`、单个原材质槽、原 UV 层名称和顺序。每段都要有面，删除游离顶点和边，应用修改器，移除父级、约束、动画和形态键。整段的增删、合并及跨段模板不受支持。普通 `mesh import` 仍遵循原有固定拓扑限制。

## Python 接口

以下代码从仓库根目录以普通 Python 执行。读取阶段不会修改工作区或 Blender 文件。可在提交重建前逐项检查 `template_indices`，或将返回值序列化为网格 JSON。

```python
from pathlib import Path
from srkit.blender_bridge import read_rebuild
from srkit.mesh_io import WorkspaceMesh

def inspect_edit(unit_path, blend_path, mesh_index):
    source = WorkspaceMesh.open(unit_path, mesh_index).document
    edited = read_rebuild(Path(blend_path), source)
    for section in edited["sections"]:
        print(section["section_index"], len(section["positions"]),
              len(section["triangles"]), section["template_indices"][:10])
    return edited
```

读取器会核对原 Unit 的来源指纹、文件 ID、网格序号、原始拓扑摘要及分段信息。最终是否可以重建，还取决于目标 GPU 布局及量化后的几何检查。
