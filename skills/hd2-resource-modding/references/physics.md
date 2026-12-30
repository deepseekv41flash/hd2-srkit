# srkit 0.8 独立 Physics 与静态模型检视

优先保存构建、包、类型、FileID、行号和摘要。原车、早期前置框、V45 应分开目录。前置框模板配原车 Unit，V45 配同版本 Unit。无明确来源的二进制不做推断性写入。CLI 默认预览，写入后检查有效载荷，保留 JSON 备份与二进制源文件。

## 先看形状和坐标

1. 用 `physics inspect PHYSICS --unit UNIT --json` 检查有效摘要和节点匹配。旧 raw 工作区可检视，编辑请正常解包。`physics shapes PHYSICS --body B --json` 提取局部实例树，`physics colliders PHYSICS --unit UNIT --lod 0 --json` 计算模型空间矩阵与包围盒。`.phys` 和 `.newphys` 可以直接检视。独立 `.unit` 需要显式提供可信 `--unit-id`，查看可见网格需解包 Unit 和 GPU。
2. 用 `physics preview PHYSICS --unit UNIT --colliders --mesh N -o NEW.png` 或 .blend。可指定 `--body B`。省略 `--colliders` 返回旧版节点诊断。Havok LOD 槽与 Unit 网格序号独立。`--materials GLOBAL.bin` 可填充已知材料。保留 `skipped` 和未分配的行，不能将压缩网格当作已解析。球和胶囊含半径，凸包和盒只显示内核。
3. 用 B 的唯一非零节点名哈希定位 Unit。按行向量顺序，从内至外逐级乘实例矩阵，最后乘节点累计矩阵。R 行可能重复描述同次变换，不再乘一次。不能用哈希匹配推断动画或撞击事件。可见网格改变后应重新做静态叠加检查。

## 选择写入方式

- `physics vehicle PHYSICS --json` 查询九种已知布局。确认 verified_profile、editable、field、slot、offset、旧值及当前 toc_sha256。`physics set-vehicle PHYSICS --field KEY --slot N --offset OFFSET --expect OLD --value NEW --sha256 SHA --json` 逐槽操作。不能用一只轮子覆盖整组。原命令 `set-mass` 仅支持三种 FRV 原版轮廓。
- 兼容的同文件单 R 形状可 `physics transplant PHYSICS --body B --child 0 --donor-body D --donor-child 0 --sha256 SHA --json`。直接球、胶囊的实验性 `physics resize PHYSICS --body B --child 0 --radius R [--length L] --sha256 SHA --json` 保留 SH 键。胶囊长度取两个中心的间距。不得把这一入口套用到原生盒体。
- `physics forge PHYSICS --recipe FILE --sha256 SHA --json` 使用匹配的三车前置框模板。append 同时重写 B0 底盘前段并附加 8 凸子体的新 B。核对 chassis、cargo 和变长偏移。自定义子体保留模板键、根质量和压缩惯量。禁止将 V45 与早期模板混用。
- 复核每个参数和实际变化后，在相同命令加 `--apply`。resize 和 forge 必须再加 `--expect-plan DIGEST`。重读 inspect 和 colliders，复核摘要、非目标数据和新增告警。不要直接编辑 layout、原始 toc.bin 或未知材质和过滤字段。

## 打包

只覆盖 Physics 时可单独解包目标行再普通 pack。联合覆盖用 `physics pack PHYSICS --unit UNIT [--bones BONES] [--state-machine STATE] --name NAME -o NEW_DIR --json`。依赖按 Unit 头键确认，M-103 可引用 M-102。另需实验性克隆时才加 `--clone-key KEY --inventory DATA`。新 ID 保留高 32 位，选中的依赖会跟随重映射，未选中的继续外部引用。检查冲突范围与动画 ID，复核后再加 `--expect-plan DIGEST --apply`。新 ID 没有自动加载入口。

分别报告离线复读、游戏加载、外观、动画和碰撞。参考仓库 `docs/physics-plus.md`、`docs/physics-handoff.md`、`docs/physics-forge.md` 和 `docs/physics-blender.md`。
