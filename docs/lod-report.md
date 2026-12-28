# 跨 LOD 检查

`mesh lod-report` 在解包的 Unit 目录上只读运行，无需 Blender。它列出每个网格与材质分段的用途线索，便于修改前定位部件、修改后复核影响范围。可传目录或目录内的 `resource.json`。

```powershell
python -m srkit mesh lod-report $unit --json
python -m srkit mesh lod-report $readback --reference $original --json
```

## 如何选网格

1. `levels` 按 `lod_index` 排序，列出各层的 `mesh_indices`。`meshes` 保留原数组顺序。要编辑最高精度网格，先查 LOD 0 对应的 `mesh_index`，再用这个序号执行 `mesh export`。没有 LOD 0 或同层有多个网格时，先单独确认各网格的作用。
2. `slots` 按实际使用的材质槽给出候选材质 FileID 和使用它的网格、LOD、分段。`section_index_varies` 提醒同一槽出现在多个分段位置。跨 LOD 用槽和几何共同定位。槽可以复用，同一分段序号也可能改用其他槽。
3. `sections` 中的 `num_vertices` 是声明范围，`vertices` 才是索引实际引用的顶点数。多个分段可以共享整段顶点范围。网格级 `vertices` 按流内顶点编号去重，`triangles` 汇总各段索引三元组的数量。`bounds.min/max/size` 是引用顶点在网格局部坐标中的轴对齐包围盒，未应用骨架或 `transform_index` 对应的场景变换。
4. `transitions` 比较相邻的、单网格且非负的 LOD。`added_slots`、`dropped_slots` 标出槽的增减，`reasons` 说明需要注意的差异。负数标记和多网格层不猜测对应关系。

| 信号 | 检查重点 |
|---|---|
| `slot_reordered` | 槽集合及出现次数一致，但分段顺序改变。按槽重新匹配。 |
| `disjoint_slots` | 两层没有共用材质槽。对比轮廓、材质和变换，确认是否同一部件。 |
| `triangle_count_increase` | LOD 序号增加后面数反而增加。检查是否进入另一组网格或附件。 |
| `uv_count_change` | 对照原来的贴图与材质用途，保留各层原有 UV 数量。 |
| `lod_gap` | 数值不连续。核实原始资产是否本就跳号。 |

[HD2 Wiki 的 LOD 特例](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/weapon%20modding/lod-dependant-units.html)包括单独存放的弹药和弹夹模型。报告不能仅凭差异判断功能，也不能证明自动覆盖其他层是安全的。需要时按 `mesh_index` 分别运行 `mesh preview` 核实。`mesh import` 仍只编辑所选网格。

## 缺失数据与版本对比

- `ok` 表示报告成功生成。使用 `--no-gpu` 解包、只有外部几何或未知版本时，仍可读取元数据。此时看 `warnings` 与 `geometry_complete`，实际顶点数和包围盒可能为 `null`。本地 GPU 大小不符、索引越界等错误返回非零退出码。报告不代替 `unit validate` 的结构检查。
- `--reference` 接受同 FileID 的原始 Unit。`comparison` 按原数组序号列出改变的字段以及新增、删除的尾部位置。若 `mesh_id` 也改变，先核对网格是否重排。`slots_changed` 包括绑定关系和使用位置的变化。
- `geometry_sha256` 依分段顺序计算各段索引与被引用的整条顶点记录，涵盖 UV 等属性，跳过未引用的顶点和缓冲区间隙。因此可以看到包围盒不变的内部顶点改动。它不覆盖骨架、材质内容或整个 Unit。对比两端的 `geometry_complete`，缺少几何信息时不能据此确认网格相同。
