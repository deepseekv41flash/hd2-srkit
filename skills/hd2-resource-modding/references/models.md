# 武器与护甲模型

## 先选编辑路径

1. 用 `srkit mesh inspect UNIT --json` 记录每个网格的 `mesh_index`、`lod_index`、`stream_index`、`transform_index` 和材质分段。结合各网格的预览确认零件用途。索引 0 未必指向 LOD 0。用 `srkit mesh lod-report UNIT --json` 查 `levels`、`slots` 与 `transitions`。按槽 ID 跟踪换序。面数上升、槽完全不同、UV 层数变化时先查看几何，避免只凭 LOD 判断部件。改后用 `--reference ORIGINAL_UNIT` 复核。
2. 对现有网格做局部形变或修改逐顶点 UV，走 srkit 的 `mesh export`、`mesh validate --reference UNIT`、`mesh import`。一次处理一个网格。写回后重新导出下一项，避免使用旧指纹。需要固定接口时，给校验和导入都传 `--anchors`，按导出分段的局部顶点编号指定容差。
3. 改现有分段拓扑，先按下面的 0.6 流程重建。换骨架、建立新骨槽、增设 LOD 或迁移整套装备时，使用 HD2SDK 的原版模板。保留角色姿态预览和关节测试。

网格变形和挂点移动不会自动重建碰撞体。遇到独立 Physics，请先读[节点与形状联检](physics.md)。

## srkit 0.6 的模板与挂点检查

- 选择 `mesh export UNIT --mesh N -o edit.blend` 或 JSON。保持原分段、材质槽、UV 层和原始指纹。Blender 中将修改器应用到原对象。新点的整数属性 `srkit_vertex_index` 可能默认为 0 或经插值。用 `mesh rebuild UNIT edit.blend --mesh N --save-document review.json --json` 预览。检查每段 `template_indices` 和新顶点的实际来源，尤其是接缝、硬甲与活动件。
- JSON 的 `template_indices` 在同一段内按新顶点顺序填写原顶点编号。权重、骨索引和颜色按模板继承。只有支持的四分量布局允许调整原有非零骨槽。默认继承法线和切线，需要时单独验证 `--shading normals` 或 `--shading tangent-space`。查看 `docs/rebuild-vertices.md`。
- 同一 Unit 多网格用 `--also INDEX FILE` 合并预览，所有输入来自同一版。核对分段、LOD、包围范围、模板距离和告警，再以相同参数加 `--expect-plan DIGEST --apply` 写入，去掉仅预览可用的 `--save-document`。保留两份备份，新目录打包复读。原 LOD 表、包围元数据和独立 Physics 没有重建。
- 用 `transform list UNIT --name attach_muzzle --json` 查看父子和局部、世界位置。可加 `--physics PHYSICS` 对照同 ID 的节点哈希。用 `transform set-position UNIT --index N --expect X Y Z --position X Y Z --expect-hash HASH --sha256 SHA --json` 预览局部位移及子树影响，复核后加 `--apply`。不能用该命令证明真实动作或碰撞已正确联动。

## 武器

**先查零件和 LOD。** 仅静态部件导入后看不到时，检查 SDK 的 `Import Static Meshes`。若某些 LOD 单独存储附件，关闭自动 LOD，逐个区分枪身和附件。Wiki 示例中，P-4 的 0–8 是枪体，9–10 有弹药，AC-8 背包的 10 和 15 有弹夹。只将枪身外观应用于对应网格。每级沿用目标原有的 `BoneInfoIndex`、`MeshInfoIndex` 和原点。数字仅适用于示例，以当前归档为准。若切换视角后外观还原或弹药消失，先查这里。[LOD 特例](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/weapon%20modding/lod-dependant-units.html)

**试装与动画。** 以右手握把为基准对齐，检查枪托与身体间距。教程用 `boss` 整体赋权做临时试装。正式版按原网格顶点组区分固定件与活动件。直线往复部件先检查权重，绕轴转动的部件还要核对枢轴。附件漂移时查 `attach_muzzle`、`attach_underbarrel`、瞄具相关骨骼及局部朝向。左手偏位时查 `IK_left` 的朝向和手臂可达距离。确认 Armature 修改器指向实际编辑的骨架。[武器替换](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/weapon%20modding/weapon-replacement.html)

**弹匣错位。** 预览换弹时保持两套独立骨架，在弹匣骨架上添加 `Child Of` 约束，目标为武器骨架的 `attach_mag`。检查局部轴向后再校正旋转。这个约束用于预览。若实际弹匣几何需要平移，在 SDK 编辑模式改动弹匣顶点，移除补丁中旧的弹匣条目并重新保存目标 Unit。[弹匣对齐](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/animation/aligningmagazines.html)

## 护甲

- **体型与共享资源。** 头盔和护甲分属不同归档。先按目标体型区分 Brawny/Stocky 与 Lean/Slim，逐件记录 Unit ID。缺标签时可叠加原模型比对尺寸。检查颈腰连接件、肩甲、配饰是否独立，是否被另一体型或其他套装共用。修改共享 ID 前说明连带影响。[身体部件](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/armor%20modding/body-parts.html)
- **切分与权重。** 将已绑定模型对齐 HD2 的 A 姿势，保留未切分副本。按左右臂、躯干、腰和左右腿规划分块，在相邻两块共用骨骼能完全控制的区域切分。接缝两侧赋同一根骨骼 1.0 权重。布料弯曲区可渐变，硬甲片按刚性件处理。上臂扭曲时检查肩部扭转骨，教程称呼有差异，按导入骨架和动作确认实际对应关系。[护甲替换](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/armor%20modding/armor-replacement.html) · [骨架说明](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/armor%20modding/anatomy.html)
- **接缝排查。** 运动时裂开先查接缝权重。静态明暗断层可由未切分副本传递面角自定义法线。若仍有针孔，尝试让边环向相邻件内部轻微延伸，随后复查法线。逐件复制目标 HD2 属性与原点，使用合并法前对齐 UV 层名。若有多余部件叠穿，先确认共享关系。SDK 教程在副本上将待隐藏件合并至一个顶点，避免零顶点保存失败，此方法需要改变拓扑。
- **套装 A 外观迁到 B。** 可按 Wiki 从 Super Destroyer Interior 2 查找玩家骨架 Unit `5556372446766824087`，先在当前归档复核。用它驱动目标 B 的部件，保留 B 的属性和原点，换入 A 的几何，按 B 的 ID 保存。若 A 使用原版材质，确认 A 的材质已随补丁保存。逐件核对体型、材质依赖和残留的原版网格。[护甲互换](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/armor%20modding/armor-swapping.html)

离线报告中列出已覆盖的 Unit、LOD、体型和未验证项。实机验收应区分第一与第三人称、远近切换、换弹、瞄准、表情动作和穿模。仅在实际完成相应测试后报告通过。
