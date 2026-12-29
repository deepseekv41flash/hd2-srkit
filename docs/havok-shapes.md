# Havok 局部形状树

`physics shapes` 用于查看已有的 SH 根、复合体实例、LOD 槽位及其几何。它与 `physics inspect` 分开读取，旧工作区 `layout` 的 JSON 结构保持不变。全量树含顶点和三角形，定位单个 actor 时建议先限定 `--body`。

```powershell
$result = python -m srkit physics shapes $physics --body 0 --json | ConvertFrom-Json
if (-not $result.ok) { throw ($result.errors -join ' ') }
$root = $result.graphs[0].roots[0].tree
$root | Select-Object item, type_name, kind
$root.children | Select-Object index, slots, matrix
```

Python 可直接传入完整 TAG0 的半开区间，起点包含大端长度字。

```python
from srkit.resources.havok_shapes import read_shape_tree

tree = read_shape_tree(blob, start, start + length)
```

每个节点的 `item` 是当前 TAG0 中的 ITEM 编号，`type_name` 是已识别对象的实际类型。`children` 中每项由子项序号 `index`、子级到父级的矩阵 `matrix` 以及下一级节点 `shape` 组成。主体索引、R 序号、ITEM 编号和 LOD 槽位分别使用各自的编号。

## 读取依据

- **复合体**。按 TYPE 校验 `hknpCompoundShape.instances`，沿 PTCH 跟踪 `hkFreeListArray.elements` 的实例数组。每个 `hknpShapeInstance` 有 112 字节，以 `+80` 的 `hkRefPtr` 找到子对象。实例序号取数组位置，子对象的 DATA 顺序可与引用顺序不同。已验证的实例表未使用空槽。
- **变换**。`matrix` 采用扁平的 4×4 行向量约定。只取存储矩阵中每组的 XYZ，将第 4 列恢复为 `[0,0,0,1]`，平移在元素 12 到 14。存储的 W 通道可能带有附加数据。按 `局部点 × 实例矩阵 × 父矩阵` 计算。若 R 行记录了相同变换，只应用一次。在本次核对样本中，实例缩放 XYZ 均为 1。其他缩放或稀疏实例表标为未支持。
- **LOD**。`hknpLodShape.variants` 在偏移 64 处含 8 个 `hkRefPtr`。相同 ITEM 可能被多个槽引用，输出以首次出现顺序合并。`index` 为首个槽号，`slots` 保存全部槽号。例如 `[1,3,4,5,6,7]` 只需读一份几何。使用 `physics colliders` 或 Blender 检视时选择一个槽，槽号与渲染网格 LOD 的对应关系尚未验证。
- **几何**。`sphere`、`capsule`、`box` 采用[基础 Havok 检查](havok.md)的结构。`convex` 提供 `vertices`、`triangles` 和 `convex_radius`。三角形来自已存储的面表，按 `firstIndex` 和 `numIndices` 读取顶点索引，以每面的首点做扇形拆分，保留绕序。重复的面表区间只展开一次。两例 `hknpTriangleShape` 的双面三角形各有 1 字节尾部零填充，也按凸形叶节点返回。模型空间包围范围计算采用凸核顶点，未膨胀圆角。
- **未支持项**。`kind=unsupported` 与 `reason` 标明压缩网格或未知布局。不要将其外接盒当作真实表面。损坏的长度、引用、实例、拓扑、循环和超限展开会触发 `CodecError`。读取器只追踪根对象可达的受支持引用，无法证明游戏在特定场景采用哪个碰撞形状。

## 复核记录

对社区交接包 `HD2_P2_Handoff.zip` 中的 `data/catalog.csv`、`data/physics.bin`、`data/physics_shapes.csv` 按 SHA-256、区间及根类型交叉检查。去重样本的 9,430 个 SH 根可遍历到下表中的 30,147 个节点，LOD 共享槽位按相同引用合并。

| 类型 | 数量 |
|---|---:|
| Compound | 4,364 |
| LOD | 917 |
| Convex 与 Triangle | 18,625 + 2 |
| Box | 4,255 |
| Capsule | 687 |
| Sphere | 187 |
| CompressedMesh，保留类型和未支持原因 | 1,110 |

复合体共含 18,309 个实例。凸形和三角形叶节点合计 457,201 个顶点，按上述规则得到 839,832 个三角形。独立于 actor 表的 TAG0 未计入。另对三车早期货斗版和 V45 主流中的车体共检查 252 个 SH 根，其中 84 个为压缩网格。以上计数仅描述样本，解析器不以它们推断任意形状和 R 行的一一对应关系。

合成测试无需交接包。有本地材料时，将 `SRKIT_P2_HANDOFF` 设为包含 `data` 和 `samples` 的解压目录即可同时复核 9,430 个根。测试仅读取数据文件。

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -B -m unittest discover -s tests -p 'test_havok*.py'
```
