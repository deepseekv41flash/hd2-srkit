# 为独立材质和贴图分配 FileID

替换已有 Unit 时保留该 Unit 的 FileID。想让材质或贴图副本独立生效，需要为副本分配新的非零 64 位 FileID，并把选定槽的引用切到新值。只生成数字不会创建资源或修改引用。

## 生成或预检

以下 PowerShell 示例使用已有的[依赖索引](dependencies.md)。如需从多个 Mod 和游戏本体排除冲突，分别生成快照并重复指定 `--index`。

```powershell
$index = '.\hd2.sqlite'
$mat = python -m srkit resource new-id --type material --key 'demo/amber/v1' --index $index --json | ConvertFrom-Json
if (!$mat.ok) { throw ($mat.errors -join ', ') }
$mat.id
python -m srkit resource new-id --type texture --key 'demo/amber/v1' --index $index --reserve $mat.id --json
```

- `--id 0x1234ABCD` 指定待检查的值，支持十进制或带 `0x` 的十六进制。仍要提供 `--key` 作为记录，指定值不受键影响。两种模式都要求 1 到 18446744073709551615 之间的整数。JSON 返回的 `id` 是十六进制字符串，`file_id` 为十进制字符串，全程保留精度。
- 生成规则是对 `srkit/variant/v1/{type}/{key}` 的 UTF-8 字节运行 srkit 的 MurmurHash64A。类型、大小写、空格和 Unicode 字符都会影响结果。建议键包含作者或项目、外观、资源用途和稳定的版本号。分配过程不使用本机路径或当前时间。
- 变体创建命令会构造包含命名空间、根资源和已选槽等信息的复合键。需要独立复算时，取对应资源记录中的 `allocation_key` 原文和 `type`。若当时指定了显式 ID，则用 `--id` 检查原值。
- 命令只读，跨次调用没有全局登记表。用可重复的 `--reserve` 排除项目已用、尚未加入索引的值。若发生碰撞，请更换键或指定其他 ID。命令会返回非零退出码，不自动换号。

## 怎样判断检查范围

`scope.indexes` 列出实际使用的快照、扫描来源、包数和条目统计。每份快照须无扫描失败，且记录数与扫描报告一致。重复提供指向相同文件的路径仅计算一次。检查按数字排除全部已索引类型中的定义和引用，包括只在材质表中出现、没有对应纹理定义的 ID。这样可以避免副本被其他尚未解析的引用意外命中。

单独运行 `resource new-id` 时若省略 `--index`，仅检查 `--reserve` 并返回警告。成功只说明在这些输入中未发现冲突。当前索引仅覆盖支持的资源类型和引用字段，未登记的 Mod、未扫描的包、游戏更新后新增的资源仍可能使用相同数字。变更后请用新的索引复核。
