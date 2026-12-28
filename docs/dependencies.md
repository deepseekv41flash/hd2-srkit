# 从 Unit 找到贴图，再反查影响范围

先用 `unit dependencies` 追踪部件和材质槽，再用 `resource references` 确认目标材质或贴图还有哪些使用者。这些命令只读源文件。索引读取归档 TOC 或工作区的当前数据，不需要 Blender、贴图像素或 GPU 网格缓冲。

## 不依赖游戏的示例

在仓库根目录的 PowerShell 运行，使用新的目录和文件名。合成装备箱有三个槽引用同一材质。该材质引用的示例贴图 ID 没有随包提供，依然可以查到反向引用。

```powershell
python tests/make_mesh_sample.py dep-sample
python -m srkit resource index dep-sample -o case.sqlite --json
python -m srkit unit dependencies case.sqlite --id 0x1002 --summary --json
python -m srkit resource references case.sqlite --type texture --id 0xABCDEF0123456789 --json
python -m srkit unpack dep-sample -o dep-ws
$unit = 'dep-ws/9ba626afa44a3aa3/resources/unit_0000000000001002'
python -m srkit unit dependencies $unit --json
python -m srkit mesh lod-report $unit --json
```

反查返回一条材质到纹理的记录，以及三条 Unit 到材质的记录。设置 `--direct` 只看第一跳。在此例中，三条 Unit 记录的 `slot` 分别是 119、120、121。实际使用的网格、分段和 LOD 存放在 `sections`。

## 查询当前游戏版本

```powershell
# $data 是游戏 data 文件夹，$unitId、$textureId 为带 0x 前缀的字符串
python -m srkit resource index $data -o hd2.sqlite --json
python -m srkit unit dependencies hd2.sqlite --id $unitId --summary --json
python -m srkit resource references hd2.sqlite --type texture --id $textureId --summary --json
# 已确定来源包时，单独对照此包的实际数据
python -m srkit unit dependencies $data --package $pkg --id $unitId --json
# 将当前 Unit 的兄弟资源和另外一个工作区放在同一范围内
python -m srkit unit dependencies $unit --include $otherWs --json
```

- 归档、单包、工作区、包目录、`resources` 文件夹可以直接查询。传入单个 Unit 目录或其 `resource.json` 时自动读 FileID，按所属包的 `package.json` 扫描，忽略未登记的备份文件夹。独立资源目录没有包清单时才枚举兄弟条目。要查工作区的其他包，请传工作区根目录和 `--id`。资源 ID 可用十进制或 `0x`，JSON 中按字符串保存。
- 直接查询会临时建索引。重复查询建议用 `resource index`。快照固定在创建时的扫描范围，保存了本地路径。游戏更新或工作区编辑后，请另建新文件。旧快照不会自动刷新，也不能追加 `--include` 或 `--package`。输出路径已存在时拒绝覆盖。
- 扫描时可以重复指定 `--package` 限定主来源中的包名，或重复指定 `--include` 增加其他扫描目录。多个来源作并集处理，没有补丁加载顺序推断。为了复核某个来源，可单独查询那个包。原始归档和编辑后的工作区同时加入时，同一资源可能有多份定义。

## 给 agent 的判读规则

1. 先看 `ok`、`scan_complete`、`truncated` 和 `scan.sources`。退出码 0 表示请求范围内执行成功。1 表示扫描有失败或命中条数上限，部分索引仍可查询，检查 `scan.failed` 与前 25 条 `scan.errors`。2 表示参数、输入或快照错误。默认上限 2,000 条原始关系，可用 `--limit N` 增大至 1,000,000。先限制条数再生成摘要。
2. `nodes` 以类型和 FileID 共同标识资源。Unit、骨架和状态机可以同 ID。定义总数见 `definition_count`，默认最多展示 10 个位置。多处定义标为 `ambiguous`，指向候选集合，不代表内容相同或游戏最终加载哪一份。未找到定义标为 `not_in_scope`，只说明本次输入没有对应资源。
3. `edges` 始终按资源内实际指向保留 `source` 和 `target`。无论正反查，`depth` 代表距查询目标的跳数。默认返回来源包、路径和定义序号。加 `--summary` 后合并相同关系，`occurrences` 为出现次数，`example_package` 和节点的位置仅举一例。需要核查来源时去掉此参数。
4. Unit 的 `material` 关系按槽保存使用位置。空 `sections` 表示材质表有记录且本次未找到使用它的网格分段。材质的 `texture` 关系使用另一套槽键。`shared_textures` 基于已返回边中不同的材质 ID 和纹理槽组合计算，同一材质的两个槽也会计入。另查材质的使用者，才能判断改色是否会影响多个 Unit。
5. 支持 Unit 的材质表、骨架、几何组和状态机，以及材质的纹理表和父模板。未定类型的头部字段单列为 `unknown`，模板单列为 `material_template`，零引用略过。没有扫描任意二进制字段，也不解析其他类型内的隐藏引用。空结果不能证明某资源可以删除。

后续可查看[跨 LOD 检查](lod-report.md)、[材质变量](material-variables.md)、[通道组合](channel-packing.md)、[贴图转换](texture-convert.md)和[同布局写回](surfaces.md)。

正查另看 `slot_issues`。它列出分段实际使用、但有零个或多个非零材质绑定的槽。索引统计 `scan.slot_issues` 覆盖整个来源范围。此类情况需要复核原始数据，查询仍可成功。反查按实际记录的绑定列出所有候选，对涉及的 Unit 再单独正查。
