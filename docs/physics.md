# 独立 Physics 工作流

本文记录 0.7 的基础命令。0.8 新增的[形状树、模型叠加、车辆字段、尺寸和新 ID 工作流](physics-plus.md)另有说明。下文的同 ID 约束适用于默认打包，三车质量限制只针对原有的 `set-mass`。

srkit 0.7.0 对 `0x5F7203C8F280DAB8` 注册了独立的 `srkit/physics` 编解码器。读写与联合打包只需要 Python 标准库。导出诊断场景才调用 Blender。所有写入都在工作区或新目录内完成。

## 无需游戏文件的试跑

从源码根目录运行 PowerShell。示例生成一个合成装备箱、四个节点、三种独立形状及测试用依赖。示例不用于游戏，合成资源也不在真实车辆编辑名单内。

```powershell
python tests/make_physics_demo.py demo
$r = 'demo\ws\9ba626afa44a3aa3\resources'
$physics = "$r\physics_0000000000001002"
$unit = "$r\unit_0000000000001002"
$view = python -m srkit physics inspect $physics --unit $unit --json | ConvertFrom-Json
if (-not $view.ok) { throw ($view.errors -join ' ') }
$view.counts
$view.links.counts
$view.layout.bodies[0].children[0].shape
```

应看到 3 个 B、3 个 R、3 个 SH、3 个 TAG0，6 个唯一节点匹配。若安装了 Blender，可用 `python -m srkit physics preview $physics --unit $unit --mesh 0 -o demo\preview.png`。输出改为新文件 `demo\preview.blend` 可保留场景。参见[检视指南](physics-blender.md)。

### 联合打包

```powershell
$bundle = @('physics','pack',$physics,'--unit',$unit,
            '--bones',"$r\bones_0000000000001004",
            '--state-machine',"$r\state_machine_0000000000001006",
            '--name','9ba626afa44a3aa3.patch_0','-o','demo\verified','--json')
$plan = python -m srkit @bundle | ConvertFrom-Json
if (-not $plan.ok) { throw ($plan.errors -join ' ') }
$plan.resources
$plan.references
$plan.warnings
```

核对每项类型、ID、三流摘要、元数据、包名及目标后，用 `python -m srkit @bundle --expect-plan $plan.plan_sha256 --apply` 发布到新目录。`verified=true` 表示复读后的每条资源与输入有效字节及元数据一致。计划过期、目录已存在、矩阵不一致或同一包内存在同类型同 ID 的多个候选时会拒绝。

`physics pack` 只处理已有 Unit 与同 FileID 的 Physics。可选 Bones 和 State Machine 的 ID 必须匹配 Unit 头对应引用。例如构建 27243501 的补给车 `9B2140378640432E` 引用普通 FRV `CC21C7FFD3EBEFB9` 的两项依赖。没有显式提供时保留外部引用。State Machine 只保留原字节。不会递归收集材质、纹理、全部外部资源，或创建一套全新 ID。若只改 Physics，可只解包目标 Physics 行并用普通 `pack` 构建最小覆盖。

## 从实际资源开始

```powershell
python -m srkit unpack $data --package 0bdf199f7ac14f43 --type physics --type unit --id 0xCC21C7FFD3EBEFB9 -o frv
$r = 'frv\0bdf199f7ac14f43\resources'
$physics = "$r\physics_CC21C7FFD3EBEFB9"
$unit = "$r\unit_CC21C7FFD3EBEFB9"
$view = python -m srkit physics inspect $physics --unit $unit --json | ConvertFrom-Json
if (-not $view.ok) { throw ($view.errors -join ' ') }
$view.links.counts
$view.layout.bodies[0] | Select-Object offset, node_hash, mass_offset, mass_candidate
```

`$data` 指向本地归档目录。未指定 `--unit` 时仍可独立检查 Physics。`links` 与 `transform list UNIT --physics PHYSICS` 使用相同匹配规则。零值、未命中及多义匹配不自动绑定。`mass_candidate` 只代表按 float32 读出的字段，不能仅凭位置或者节点名认定物理含义。

### 车辆质量候选

```powershell
if (-not $view.can_set_mass) { throw '未识别车辆模板' }
$edit = @('physics','set-mass',$physics,'--body',0,'--offset','0x120',
          '--expect',3000,'--mass',3990,'--sha256',$view.toc_sha256,'--json')
$preview = python -m srkit @edit | ConvertFrom-Json
if (-not $preview.ok) { throw ($preview.errors -join ' ') }
$preview.change
```

核对原值、写入值和目标区间后才运行 `python -m srkit @edit --apply`。再用 inspect 比对 `toc_sha256` 和预览摘要。只接受正、有限、可表示的 float32，拒绝舍入后无变化的输入。工具不推断游戏能接受的质量范围。以下三份样本将该字段还原到表内原值后，整个 TOC 的 SHA-256 必须命中已知版本。其余字节变化会禁用此功能。

| FileID | 车型 | B 序号 | TOC 偏移 | 样本原值 |
|---|---|---:|---:|---:|
| `CC21C7FFD3EBEFB9` | 普通 | 0 | `0x120` | 3000 |
| `9B2140378640432E` | 补给 | 0 | `0x130` | 2500 |
| `2D85BFE3D8717FE5` | 火焰 | 0 | `0x120` | 7500 |

[同型模板移植](physics-shape.md)使用独立的校验条件。不会写入节点哈希、过滤标志、材质、分组或未知行为参数。

## 数据与恢复

- 解包按表读取 B、R、SH 和嵌套 [Havok TAG0](havok.md)。偏移为 TOC 内绝对字节位置，`end` 指向区间后的第一个字节。文件和类型 ID 使用十进制字符串，节点哈希以 8 位十六进制显示。同一包内重复资源目录追加 `__rowN`，N 为零基行号。
- `resource.json` 的 `layout` 是原始快照。三流文件和快照需与源摘要一致。`edits` 按次序重放，每项检查写入前摘要和条件。`physics inspect` 返回重放后的有效布局。为防误用，不能直接修改快照，缺失非空流会阻止打包。
- `--apply` 写入前保存带摘要的 `resource.json.*.bak`，复读验证编辑内容。要回滚，请确认后续改动已另存，将所选备份恢复为同目录的 `resource.json` 并重新 inspect。原始 `toc.bin` 无需恢复。
- 未知外壳或保留块回退为 raw，无法安全解析的已知损坏结构由解包器记录错误并保留原始流。旧 raw 工作区若结构可读，仍可 inspect 或作图。编辑前请用当前版本正常解包。普通 `pack` 仍按原来的 raw 约定处理手工修改的原始字节，不能提供结构化编辑保护。

## 可选全量离线回归

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -B tests/audit_physics.py --data $data --build 27243501 --out current.json
python -B tests/audit_physics.py --sweep $sweep --build 26088801 --out previous.json
```

`$sweep` 为按 16 位十六进制 ID 分目录的 `physics_*.toc.bin` 历史缓存。每次各选一个源和新报告文件。按 FileID 和 TOC SHA-256 去重，实际经过 JSON 序列化、反序列化和编码检查。独立核对 TAG0 数量，保留异常和模板锚点。两批样本无附加流，审计器遇到非空附加流会停止，合成用例另测 GPU 和 stream 保留。

| 构建 | 输入行 | 唯一载荷逐字节一致 | B / R | TAG0 | 未直接关联 |
|---|---:|---:|---:|---:|---:|
| 26088801 历史缓存 | 4,839 | 4,839 | 9,172 / 29,037 | 14,802 | 5,630 |
| 27243501 本机归档 | 37,850 | 4,901 | 9,430 / 30,147 | 15,438 | 6,008 |

本次结果覆盖离线结构、有效载荷和打包复读。原版或补丁能否在特定游戏版本加载、形状随动、碰撞响应和驾驶变化须单独测试。
