# 补丁与管理器选项

## 区分三个文件

- srkit 工作区根目录的 `manifest.json` 记录源归档和包清单。各包的 `package.json` 决定 `pack` 实际收录的条目。它们用于构建和复读。
- 可供管理器读取的 V1 清单是分发目录中的另一份 JSON。它记录 Mod 身份、选项、图片和相对目录。不要覆盖工作区的清单，也不要把工作区本身作为补丁发布。

## 最小补丁检查

提到 `variant.json` 时，它是 srkit 0.5 变体工作区的计划清单，记录目标 Unit、克隆 ID、引用改写与外部依赖。保留生成的计划、根清单和包清单，不打包这些 JSON。仅改参数通常需要两条资源，额外克隆一张贴图需要三条。检查 `dependencies.included` 和 `external`。独立副本、共享基础包和互斥外观分开核对。

```text
srkit variant inspect FRESH --index BASE.sqlite --require-resolved --json
srkit variant pack FRESH --index BASE.sqlite --require-resolved --expect-state STATE_SHA256 -o OUT --json
```

在 `inspect` 核对 `changed` 和 `plan.remaps`。后者描述初始引用改写。前者记录创建后发生的有效变化。将 `state_sha256` 传给打包。每次显式传入游戏及同时启用的其他 Mod 的最新索引，避免带入此次新 ID 自身。严格模式检查已识别的直接外部依赖是否有定义。多包同 ID 时单独核对生效来源。无索引时只做本地检查并说明范围。仅分发 `patch.files` 中的文件，在新目录重新解包确认槽、材质变量和像素摘要。补丁仍属于原 Unit 的替换，同 ID 的其他 Unit 补丁可能覆盖它。

若合成练习包有意省略引用的资源，可先比对改前和改后的外部清单，确认未引入额外缺项。只在这类离线练习中可保留样例索引并省略 `--require-resolved`，记录缺项和检查范围。正式分发前仍需核对实际使用的原版及其他依赖包。

## 选择补丁内容

目标是只覆盖预期的资源。用单独的工作区选择明确的包、类型和 FileID。`pack` 会打包工作区列出的条目，即使该项未发生变化。先用 `list` 和 `package.json` 核对数量，区别原版已有引用与补丁新增依赖。

按 [Wiki 术语](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/terms.html) 和 [SDK 设置](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/sdk%20functions/settings.html)，SDK 常用基包前缀 `9ba626afa44a3aa3`。这不代表所有原始资源都在该归档内。若项目已有补丁命名或管理器约定，按实际目标选用。写出的主文件及同名 `.gpu_resources`、`.stream` 伴随文件应作为一组保留，是否存在伴随数据要看实际条目。

```powershell
& $kit pack $ws --package $pkg --name $patchName -o $freshOut --json
if ($LASTEXITCODE) { throw 'Pack failed' }
& $kit list $freshOut --json
& $kit check $freshOut --type unit --type material --type texture --limit 0 --json -
& $kit unpack $freshOut -o $readback
```

`$patchName` 取已确定的完整补丁名，`--name` 每次仅用于一个包。输出与复读分别使用新目录。核对实际类型、ID、条目数和伴随数据。`check` 做重新编码比较。验证用户的具体改动需要从 `$readback` 重新检查槽、顶点或文件哈希。若在编辑后的工作区运行 `verify`，与源数据不同会得到非零退出码，需确认差异仅在目标资源且没有解析失败或缺失源文件。

## 多个皮肤或多套替换

按[拆分补丁指南](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/misc/separating-patches.html)，复用贴图的多个网格可共用一份材质与贴图补丁。SDK 路径先确认共享补丁只保留所需材质与贴图，再在单独补丁保存网格，检查 `Autosave Mesh Materials` 避免又带入重复资源。srkit 路径按资源划分工作区。

为每个可选组合列出同时生效的目录。检查该组合中是否有多个定义写入同一对 `(type_id, file_id)`，共享依赖是否齐全。互斥方案之间重复目标 ID 可以合理，共同启用的补丁重复覆盖同一 ID 需确认优先级。还要核对生成新贴图 ID 后，所有材质是否引用了最终写出的值。

## V1 清单

如需制作管理器分发包，按 [Wiki 的 V1 说明](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/misc/manifest.html) 在独立目录生成严格 JSON。保留已有项目 GUID，新项目可用 Python `uuid.uuid4()` 生成一次并存档。数字 `Version` 指清单格式版本。文件与目录路径相对包根，示例代码中的尾逗号不可写入 JSON。

- 无选项时使用 `Version`、`Guid`、`Name`、`Description`，按需附 `IconPath`。
- 独立可选项放进 `Options`。选项填写名称、说明、`Image` 与 `Include`，后者是目录数组。共用依赖可以在同一数组中列出，例如 `["SharedSurfaces","Body/Blue"]`。
- 同一部件的互斥外观放进该项的 `SubOptions`。仅分组的父项可省略 `Include`，在每个子项列出完整所需目录。逐个试算每一条分支能否独立选用。

```powershell
python "$skill/scripts/check_manifest.py" $managerManifest
```

使用解压后的清单路径，父目录就是分发根目录。脚本检查 Wiki 描述的 V1 子集、严格 JSON、GUID 形式、相对路径及文件和目录是否存在。`ok` 不能证明 GUID 全局唯一、图片格式正确、补丁依赖无冲突或管理器成功加载。打包后在新目录解压再复检一次，只分发目标文件。
