# 用已验证的 FRV 模板构建复合碰撞体

`physics forge` 面向社区交接包内的三种 FRV 早期货斗样本。仅用于离线结构实验。输入为独立 Physics 工作区，输出沿用同一车辆 ID。它只处理碰撞数据，不生成可见网格、装备、动画或新 Unit。源码、测试和示例配方不随附车辆数据。

## 两种操作

| `body` | 需要的当前输入 | 修改范围 |
|---|---|---|
| `"append"` | 指纹匹配的原版 Physics 和同车的 `.newphys` | 用供体底盘替换 B0 的前段，为货斗让位。在 AR 末尾追加一个含 8 个凸子体的新 B，调整区间和表项。然后按 `parts` 生成选定的子形状 |
| 最后一个 B 的整数序号 | 与早期货斗样本逐字节一致的 Physics | 仅按 `parts` 修改货斗的既有子形状。保留 B0 |

`append` 同时改变底盘碰撞。若不能接受该项改动，请勿应用。`parts=[]` 只在 `append` 时有效，可作为重建对照。原版和货斗版的完整 SHA-256 均须命中已知版本。V45、其他车、已改质量的资源和自定义过尺寸的版本均不匹配。多处尺寸调整请放在同一份配方中，继续试验时从原始备份重做。

| 原版 FileID | 交接包 `samples/frv` 下的模板 | 货斗 B | 原版 → 货斗版字节数 |
|---|---|---:|---:|
| `CC21C7FFD3EBEFB9` | `0_cc21c7ffd3ebefb9.newphys` | 40 | 264208 → 299440 |
| `9B2140378640432E` | `1_9b2140378640432e.newphys` | 45 | 307504 → 342736 |
| `2D85BFE3D8717FE5` | `2_2d85bfe3d8717fe5.newphys` | 39 | 282064 → 317776 |

### 配方

把下面的 JSON 保存为 UTF-8 的 `cargo.json`。`template` 指向使用者本机的样本文件，可填绝对路径或相对于配方目录的路径。请使用从可信来源获得的本地文件。

```json
{
  "body": "append",
  "template": "samples/frv/0_cc21c7ffd3ebefb9.newphys",
  "parts": [
    {"index": 0, "center": [0, 1.80, 0.10], "size": [1.70, 1.10, 0.04]},
    {"index": 5, "center": [0, 1.25, 1.00], "size": [1.60, 0.20, 0.35],
     "top_size": [1.60, 0.10], "top_offset": [0, -0.04]}
  ]
}
```

- `index` 对应货斗内一个既有子形状槽，范围 0 到 7，同一配方内不可重复。保留未选择的子形状。
- `center` 是上下底面中心的中点，使用货斗 B 的局部坐标，顺序为 XYZ。`size` 依次为底面 X 全宽、Y 全长、高度。全部为外部尺寸。省略后两项可选参数会生成矩形盒状凸包。
- `top_size` 指定顶面 XY 全长。`top_offset` 给出从底面中心到顶面中心的 XY 位移。可生成斜棱柱或收放不同的棱台。局部几何沿子实例原有基向量生成。
- 各输入分量须是有限数值，工具将其约束在 ±64 内。尺寸须大于两倍预设凸半径 0.006，内缩后仍须形成六个有效面。尺寸范围只用于本编辑器的数值检查。
- 已有原始货斗版可把 `body` 换成表中对应的整数，并删除 `template`。所有几何约束保持一致。

### 预览、应用与复查

`$physics` 为新解包的目标 Physics 资源目录。此处先用 PowerShell 查看计划。

```powershell
$view = python -m srkit physics inspect $physics --json | ConvertFrom-Json
if (-not $view.ok) { throw ($view.errors -join ' ') }
$cmd = @('physics','forge',$physics,'--recipe','cargo.json','--sha256',$view.toc_sha256,'--json')
$plan = python -m srkit @cmd | ConvertFrom-Json
if (-not $plan.ok) { throw ($plan.errors -join ' ') }
$plan.change.chassis
$plan.change.cargo
$plan.change.parts
$plan.warnings
```

核对 `chassis.replaced`、区间长度、模板摘要、子体序号及范围后，以相同参数加 `--expect-plan` 和 `--apply` 才会修改工作区。

```powershell
$done = python -m srkit @cmd --expect-plan $plan.plan_sha256 --apply | ConvertFrom-Json
if (-not $done.ok) { throw ($done.errors -join ' ') }
$again = python -m srkit physics inspect $physics --json | ConvertFrom-Json
if (-not $again.ok -or $again.toc_sha256 -ne $plan.toc_sha256) { throw '摘要复核失败' }
python -m srkit physics shapes $physics --body $plan.change.body --json
```

工作区保留原始 `toc.bin`。`resource.json` 保存参数和两个必要模板片段，重放时不再读取供体路径。保存或分享工作区时须留意这些片段含有本地样本字节。恢复时用 `$done.backup` 中的备份替换此次修改的 `resource.json`，再检查输入摘要。

## 验证范围与局限

- 仅从供体取出重建后的 B0 前段和末尾货斗 B。重写原始 AR 目录、资源长度、MR/VR 偏移。保留原始导航 NMOD、其余 B 和后续区段。先验证未自定义的整份重建数据与参考摘要一致，再执行几何编辑。三车基准均已通过逐字节对照。
- 尺寸更新覆盖 R 和 Havok 实例平移、六个支撑平面、八个内缩顶点、子形状的质量和体积标量、四通道包围树、包围盒和半径。保持原有面索引、实例顺序、ITEM 和 PTCH 引用。写后通过独立形状树读取，检查 8 个顶点、12 个三角形、实例位置和范围。
- M-104 的实例旋转与 R 存在约 0.000529 的矩阵元素差异。新形状的包围计算保留并使用实际 Havok 实例基向量。不能据此断定 R 与实例在游戏中逐项等价。
- 子质量标量沿用交接样本的 `10 × 外部体积` 约定。复合根的质量属性、压缩惯量、SH 键及其他不明缓存沿用供体。尚未验证缓存刷新、碰撞载荷、层过滤、货物承托或前部重叠。此编辑器不提供通用 Havok 烘焙，离线成功也不代表已通过游戏内测试。

### 可选回归

将 `SRKIT_P2_HANDOFF` 设为解压后包含 `samples` 的目录，使用 `python -B -m unittest discover -s tests -p 'test_physics_forge.py'`。测试只读样本，在内存中还原三个参考输出、生成定制几何、对照目录和包围树，并验证错误输入拒绝路径。
