# 读取并修改材质变量

`material inspect` 会先编码工作区里的材质，再回读每个变量的实际值。编辑前先核对材质 FileID 和引用它的模型。修改同一个材质会影响所有使用它的部件。

## 用离线样例试一次

在仓库根目录打开 PowerShell，选用尚不存在的输出目录。

```powershell
python tests/make_mesh_sample.py variable-sample
python -m srkit unpack variable-sample -o variable-ws
$mat = 'variable-ws/9ba626afa44a3aa3/resources/material_0000000000001003'
python -m srkit material inspect $mat --json
python -m srkit material set-variable $mat --index 1 --component 2 --expect 0.75 --value 0.1 --json
```

检查预览的 `values_before`、`values_after`、`changed_fields` 和 `toc_offset`。这一步的 `applied` 为 `false`，不会产生备份。确认后加 `--apply` 并验证重打包结果。

```powershell
python -m srkit material set-variable $mat --index 1 --component 2 --expect 0.75 --value 0.1 --apply --json
python -m srkit pack variable-ws -o variable-out --json
python -m srkit unpack variable-out -o variable-check
python -m srkit material inspect variable-check/9ba626afa44a3aa3/resources/material_0000000000001003 --json
```

样例的 `shader_variables[1].values` 应为 `[0.25, 0.5, 0.10000000149011612, 1.0]`。若要继续预览整个向量的改动，可以省去 `--component` 并传入完整的旧值和新值。

```powershell
python -m srkit material set-variable $mat --index 1 --expect 0.25 0.5 0.1 1 --value 1 0 1 1 --json
```

## 选择变量和检查风险

- `--index` 使用 `shader_variables` 中从零开始的序号。`--component` 同样从零开始，指定后旧值和新值各传一个数字。
- `--id` 使用变量自己的 32 位 ID，接受十进制或带 `0x` 前缀的 `id_hex`。材质 FileID 和贴图槽各有独立的标识符。
- `--name` 精确匹配名称，区分大小写。`inspect` 和 `set-variable` 均可加 `--hashlists DIR` 读取目录中的 `shadervariables.txt`。名称缺失、重名或与工作区记录冲突时，核实后改用唯一 ID 或序号。
- 三种选择方式只能指定一种。`--expect` 和 `--value` 都按 float32 计算，旧值逐字节比较，区分正零和负零。工具拒绝非有限值、维度错误及无变化的写入。
- 支持单个 float32 标量和 2 至 4 分量向量。遇到数组、未知布局、重叠区间、快照不一致等问题，先检查 `editable` 和 `reason`。`offset` 相对于 `values.bin`，预览里的 `toc_offset` 相对于材质 TOC 数据。

`--apply` 会备份并替换 `resource.json`，在 `backup` 返回备份路径。`values.bin` 和工作区中的 `values_hex` 保留原始快照，编码器根据 `values` 应用改动。工具会核对编码后目标字段之外的全部 TOC 字节及 GPU 和 stream 数据。回读成功只能确认存储结果，变量的用途、取值范围和游戏内效果仍需针对所用 shader 验证。
