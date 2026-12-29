# 用 Blender 核对 Physics 和 Unit 节点

`physics preview` 从同一 FileID 的两份解包资源生成一张 PNG 或一个新的 Blender 场景。适合核对 B、R 记录的节点哈希、检查静态网格相对位置、查看可识别的 SH 局部几何。建议从相同构建、相同包取出资源。游戏中的绑定、动画和碰撞效果仍需实测。

## 生成预览

PowerShell 中用 `$physics` 和 `$unit` 指向对应的资源目录或 `resource.json`。先查看可用的 mesh 序号，按需修改下例的 `$mesh`。未提供 `--mesh` 时只绘制节点和可识别的局部形状。

```powershell
python -m srkit mesh inspect $unit --json
$mesh = 0
$argsView = @('physics', 'preview', $physics, '--unit', $unit, '--mesh', $mesh, '--json')
$view = python -m srkit @argsView -o .\nodes.png | ConvertFrom-Json
if (-not $view.ok) { throw ($view.errors -join ' ') }
$view.counts
$view.warnings
$view.references | Select-Object b_index,r_index,node_index,node_name,world_position,status
$view.shapes | Select-Object b_index,r_index,primitive
python -m srkit @argsView -o .\nodes.blend
```

Blender 可执行文件按 `--blender`、环境变量 `SRKIT_BLENDER`、系统 PATH 中的 `blender` 依次选择。已在 Blender 5.3.1 后台运行验证。srkit 通过独立脚本启动空场景，PNG 使用 Cycles CPU 渲染。两种输出都要求新文件，不修改工作区。旧版 raw Physics 也可用于预览。可加 `--hashlists` 读取名称表。

## 叠加模型空间碰撞体

加 `--colliders` 可查看已解析的静态碰撞几何。默认选择 Havok 的槽 0，用 `--lod 0` 至 `--lod 7` 指定其他槽。此槽号与 Unit 视觉网格编号相互独立。可加 `--body N` 只查看某个 B，或传入 `--materials FILE` 关联本地全局 Havok 材料表。以下示例沿用上文变量。

```powershell
$overlay = python -m srkit @argsView --colliders -o .\colliders.png | ConvertFrom-Json
if (-not $overlay.ok) { throw ($overlay.errors -join ' ') }
$overlay.collider_kinds
$overlay.colliders.skipped
$overlay.colliders.instances | Select-Object path,node_index,r_index,kind,bounds,material_hash
python -m srkit @argsView --colliders --body 0 -o .\body0.blend
```

- 左图使用同一坐标系显示网格与碰撞体。右图仅显示碰撞体在 YZ 平面上的正投影。网格间距按模型单位标注，两图独立取景。右上角分别统计绘制实例与未解析分支，跳过原因见 `colliders.skipped`。省略 `--mesh` 可单独检查碰撞体。
- 青色为凸包，橙色为盒体，紫色为胶囊，红色为球体。盒体和凸包仅绘制原始凸核，未外扩凸半径。胶囊和球体以离散曲面显示。凸包缺少面表时只标记其顶点，数量见 `point_cloud_count`。线框会省略共面三角形之间的边。
- 每个实例的 `matrix` 已包含子形状变换与 Unit 节点的累计变换。渲染器按行向量约定应用一次，并将线性变换烘入顶点以保留非均匀缩放和剪切。对应 R 行不唯一时 `r_index`、材质和过滤字段留空。检视图无法确认游戏中的运动、过滤或碰撞响应。
- 打开叠加模式导出的场景，在 `06  Model-space colliders` 中按实例路径选择对象。物体自定义属性包含 `collider_index`、节点、模型矩阵及可确定的材料信息。`srkit_physics.json` 保留完整记录。F12 重新生成静态诊断图，手工移动物体不会自动更新预先生成的轮廓和投影注释。

## 默认节点图和 JSON

- 橙色菱形标记 B，青色圆环标记 R。`B2.R1` 表示第 2 个 B 下的第 1 个 R，序号从 0 起算。`N15` 表示 Unit 节点 15。标记大小固定为屏幕尺寸，与物理半径无关。
- `counts` 按记录统计，同一节点可能出现多次。只有 `unique` 匹配会生成标记和 `world_position`。哈希为零、未找到、匹配多个节点分别报告为 `zero`、`missing`、`ambiguous`。同位置的标记可能重叠。节点密集时图上省略引线，完整记录见 `references`。
- `--mesh` 读取单个 Unit 网格的全部 section，使用其所属节点 `mesh_node` 的静态变换，不计算蒙皮或动画。位置沿用 Unit 原有轴和单位，参见[节点矩阵说明](transforms.md)。拒绝不一致的变换树及 FileID 不同的输入。
- 右下角的小图最多展示前三个可解码的直接 SH 基元，每个缩略图独立缩放。查看 `shapes[].primitive` 获得源尺寸。球使用球心和半径，胶囊使用两端球心和半径，重合端点按球面绘制。盒体使用已核对的八个顶点，未外扩 `convex_radius`。复合体、未关联的 TAG0 和未知形状不生成替代几何。

## 在 Blender 里检查默认节点图

打开导出的 `.blend`，用 Outliner 展开 Unit 层级。场景包括匹配节点、网格所属节点和它们的祖先。B、R 标记分别挂在实际匹配节点下。Text Editor 的 `srkit_physics.json` 保存引用表和所有可显示的局部形状。按 F12 可重新生成图示。

确认局部几何时，展开默认隐藏的 `06  SH local shapes` 集合，打开眼睛图标并单独查看目标对象。每个对象保留自己的 SH 坐标，未挂接到 Unit 节点。需要对比模型空间位置时请使用上文的 `--colliders` 模式。

此场景仅作诊断。它不含 `mesh import` 或 `mesh rebuild` 所需的可编辑源网格清单，也没有将几何回写为 Havok 数据的入口。
