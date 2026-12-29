# srkit 0.8 物理几何工作流

先看[社区资料复核](physics-handoff.md)。下文用 `$p` 指代独立 Physics 工作区目录，用 `$u` 指代同一构建的 Unit 工作区目录。`$handoff` 是用户自行提供的解压目录。各写入命令默认只预览，保留原始二进制和带摘要的 JSON 备份。`inspect` 读取重放操作后的有效结构。原有的 [0.7 工作流](physics.md) 和原始工作区仍然可用。

## 模型空间与形状树

```powershell
python -m srkit physics shapes $p --body 0 --json
$scene = python -m srkit physics colliders $p --unit $u --lod 0 --json | ConvertFrom-Json
if (-not $scene.ok) { throw ($scene.errors -join ' ') }
$scene.counts
$scene.skipped
$scene.instances | Select-Object path, node_index, r_index, kind, bounds
python -m srkit physics preview $p --unit $u --colliders --mesh 8 -o .\colliders.png
```

`shapes` 产生[局部树](havok-shapes.md)，`colliders` 选择一个 Havok LOD 槽并输出模型空间矩阵和 AABB。`--lod` 取 0 到 7，和 Unit 网格编号独立。`--body` 可限定 actor。`--materials FILE` 可选，读取外部全局 Havok 属性表。`preview --colliders` 生成[叠加检视](physics-blender.md)，没有网格时仍可检查形状。三种命令都可以直接读取 `.phys` 或 `.newphys`。如果只持有一份常驻 `.unit`，需要提供其可靠的 `--unit-id`，此时没有可供渲染的 GPU 网格。

```powershell
$sample = Join-Path $handoff 'samples\frv\0_cc21c7ffd3ebefb9'
$mat = Join-Path $handoff 'samples\global_havok.bin'
python -m srkit physics colliders "$sample.newphys" --unit "$sample.unit" --unit-id 0xCC21C7FFD3EBEFB9 --body 40 --materials $mat --json
```

用 B 的节点哈希匹配完整 Unit 树，仅接受唯一的非零结果。行向量顺序为 `p × 最内层实例 × … × 最外层实例 × 节点累计矩阵`。R 矩阵用于交叉核查和材质归属，不再乘一次。缺失或多义的节点、非单位的 SH 根行、不支持的实例和压缩网格会进 `skipped`。没有唯一 R 匹配时保留实例并留空相应行、材料、过滤信息。球和胶囊的范围包含半径，凸包和盒显示内核，未外扩凸半径。图中可见网格使用静态变换，无实时蒙皮、动力学和碰撞求解。

## 车辆字段

```powershell
$v = python -m srkit physics vehicle $p --json | ConvertFrom-Json
if (-not $v.ok) { throw ($v.errors -join ' ') }
$v.wheels
$v.fields.front_grip
$slot = $v.fields.front_grip.slots[0]
$edit = @('physics','set-vehicle',$p,'--field','front_grip','--slot',0,
          '--offset',$slot.offset,'--expect',$slot.value,'--value',($slot.value+0.125),
          '--sha256',$v.toc_sha256,'--json')
python -m srkit @edit
```

上述为 FRV 示例，其他车型以查询结果为准。检查 `editable`、车轮顺序、旧值、目标范围和摘要后再复用参数加 `--apply`。`slot` 从零开始，每次只改一个 float32。确认同组其他槽没有变化。最大转速需高于或等于怠速和最佳转速。字段语义来自样本对照，数值合法不代表游戏一定能正常工作。

VRW、VRE、VRT、VRS、VRB、VRA、VRV、VRD 分别通过 VR 子目录定位。当前支持 9 种样本布局，开放已核验的质量、质心 Z、最大扭矩、最大转速、抓地、轮位 Z 和制动槽。其他字段可读。对允许槽归零后，整个载荷摘要必须匹配。非原版模板可能只能读取。原 `set-mass` 保留更严格的三车限制。

## 几何创作

- 三种 FRV 的前置框使用 [physics forge](physics-forge.md)。按模板重建会同时替换 B0 的底盘前段并追加一个 B。可定义单个或多个凸子体的中心、尺寸、上口尺寸和偏移。没有模板时无法从零恢复对应的复合结构。自定义尺寸沿用模板键、根质量和压缩惯量。
- 兼容的直接球、胶囊可使用 `physics resize`。现成盒体可以[移植](physics-shape.md)。前置框里的长方体可用 forge 生成，未开放任意原生 hknpBoxShape 单轴缩放。
- 输入 `.phys`、`.newphys` 文件只用于读取或模板选择。编辑命令的目标为结构化 Physics 工作区。

```powershell
$before = python -m srkit physics inspect $p --json | ConvertFrom-Json
$edit = @('physics','resize',$p,'--body',13,'--child',0,'--radius',0.34,
          '--length',1.2,'--sha256',$before.toc_sha256,'--json')
$plan = python -m srkit @edit | ConvertFrom-Json
if (-not $plan.ok) { throw ($plan.errors -join ' ') }
$plan.change
$plan.warnings
```

上述尺寸示例针对 `0AB7B92B131C228C` 的 B13 胶囊。`--length` 是两个球心的距离，省略则保留，球体禁止指定。仅接受不同于当前值且单次介于原尺寸一半和两倍之间的输入。写入需将原参数加 `--expect-plan $plan.plan_sha256 --apply`。保持中心、方向、节点和非几何字段，修改 R、SH、尺度缓存、体积、质量和量化惯量。检查读取后的中心、端点和全部变化区间。算法仅覆盖单 R、唯一键、已知布局且变换满足条件的样本。复用原 SH 键可能触发未验证的缓存行为。保留编辑前工作区，用户可随时通过 JSON 备份恢复。

## 联合打包与实验性新 ID

```powershell
$argsPair = @('physics','pack',$p,'--unit',$u,'--bones',$bones,'--state-machine',$state,
              '--clone-key','myproject/vehicle-v1','--inventory',$data,
              '--name','9ba626afa44a3aa3.patch_0','-o','.\pair-new','--json')
$plan = python -m srkit @argsPair | ConvertFrom-Json
if (-not $plan.ok) { throw ($plan.errors -join ' ') }
$plan.clone
$plan.references
$plan.warnings
```

检查输入与输出摘要、依赖和目的地后，使用 `python -m srkit @argsPair --expect-plan $plan.plan_sha256 --apply`。默认不传 `--clone-key` 时为同 ID 覆盖，需同时省略 `--inventory`。Bones 和 State Machine 可选，传入时需与原 Unit 头的实际引用一致。已识别的 SM 层表会额外报告动画 ID。动画资源本身未自动打包。

新 ID 模式将项目键和旧 ID 用于确定低 32 位，保留高 32 位以避免改变已观察到的形状所有者位。检查工作区定义和引用，`--inventory` 可重复，扫描其他归档的资源定义。不进行全局唯一性担保。发现冲突时选用另一个项目键并重新预览。

本模式把选定的资源放到同一新 ID 下，改变 Physics 头内的三处自引用以及显式包含的 Unit 依赖键。未传入的依赖继续使用外部原 ID，其他资源不会被重定向来加载新文件。输出在临时目录复读后才发布。实际加载端的引用改动、SH 键及缓存共享需要独立测试。

## 离线分组与游戏内验收

| 组 | 只改变什么 | 离线检查 | 后续单独记录 |
|---|---|---|---|
| A | 原版同 ID 往返 | 内容摘要和三流长度 | 加载、原版动作和碰撞基线 |
| B | 只换可见网格 | 对照未变的 Physics | 静态穿插、动作及 LOD |
| C | 仅将前置框模板写入 Physics | B0、新 B、NMOD、MR、VR、8 个范围 | 障碍接触、货物承托及前部干涉 |
| D | C 的单个子体尺寸 | 其余子体不变，核对顶点和包围树 | 对比接触边界，排查缓存复用 |
| E | 一个车辆字段槽 | 精确限制 4 字节并验证撤销 | 单变量驾驶响应 |
| F | 仅改资源 ID 和选定的引用 | 冲突、三处自引用、头内依赖、动画清单 | 有独立加载入口后检查新旧资源能否共存 |

以上均为离线工具，不会自动启动游戏或部署。验收记录应注明构建、原文件摘要、变更范围、游戏内实际观察和失败现象。未测项目保持未测。
