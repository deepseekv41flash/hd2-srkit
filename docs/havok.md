# Physics 内的 Havok TAG0

以下描述基础 TAG0 摘要接口。0.8 提供独立的[形状图遍历](havok-shapes.md)，可以进一步得到复合实例、LOD 槽位和凸包面索引。

`srkit.resources.havok.inspect_tagfile(blob, start, end)` 读取一个边界已知的 TAG0。起点包含大端长度字，终点是该块之后第一个字节。返回偏移统一相对于 Physics 的 TOC 开头。读取不需要 Blender 或外部 Havok SDK。

## 从 R 到根对象

1. `PR  ` 中的两个小端偏移给出 AR 和其上界。沿 AR 和 B 的相对偏移表划出 B、R 的半开区间。`R+0x88` 是 SH 长度，`R+0x8C` 是相对位置，均为零表示本记录没有直接指针。当前支持的位置是 `R+0x90`。
2. SH 中 `+8`、`+12` 指向内部块及其大小，要求值为 `0x20` 和 `SH长度 - 0x20`。TAG0 块的大端长度、标记和嵌套表必须落在父区间内。不允许跨越下一条 R 或 B 读取。
3. 对 `SDKV 20190100` 检查 DATA、TYPE、INDX。TYPE 反射信息给出对象类型、成员位置、继承关系和数组目标。ITEM 给出 DATA 范围及计数，PTCH 指向对象内引用槽。检查索引、类型、长度、重叠和引用范围。第 0 项是空槽，统计排除空槽。第 1 个非空对象在 DATA 开头。
4. 仅对匹配布局的根对象读取局部形状。遇到未知 SDK、反射布局或根类型，报告 `status=unsupported` 和原因。已知结构出现越界或矛盾时报错。`status=parsed` 表示已按支持范围读完，不保证有可视几何。

## 读取范围

| 根类型 | 结果 |
|---|---|
| `hknpSphereShape` | 单个中心和半径 |
| `hknpCapsuleShape` | 两个端点和半径。保留重合端点，移植会拒绝退化轴 |
| `hknpBoxShape` | 有向盒的中心、轴、凸核半长和顶点。8 个顶点由轴、中心和半长交叉核对。单列 `convex_radius` |
| `hknpConvexShape` | 顶点数量、局部最小和最大值、凸半径。无三角面推断 |
| `hknpCompoundShape`、`hknpLodShape`、`hknpCompressedMeshShape`、`hkGeometry`、`hkaiPlaneVolume` | 目录、根类型、对象计数和索引检查。保留原始字节 |

对四类凸形根，先由反射和重定位表确认 `hknpShape.convexRadius` 和 `hknpConvexShape.hull.vertices`，再读取对应 `hkFloat3` 数组。`shape` 只在可识别的直接基元上出现，其他记录为 null。对象计数不能确定复合形状子项和 R 的对应顺序。不能从节点哈希计算形状到 Unit 的变换。

## 额外 TAG0

当前构建 27243501 的 4,901 份不同 Physics 中有 15,438 个 TAG0。9,430 个直接来自 R。对已知 SH 之外的区间，仅将头、长度和范围成立的候选交给读取器。另有 6,008 个，分为 1,986 个 `hkGeometry`、3,972 个 `hkaiPlaneVolume` 和 50 个 `hknpConvexShape`。历史 26088801 对应 1,860、3,720、50 个。它们保存在 `unlinked_tagfiles`，不参与节点绑定或形状移植。

两个构建中每个 B 都恰有最后一个 R 指向 SH。该 SH 的 `hknpShapeMassProperties` 对象数恰好等于该 B 的 R 数。测试脚本单独统计违反这两项观察的样本。未来构建需要重新验证。

返回[工作流](physics.md)或查看[模板移植约束](physics-shape.md)。
