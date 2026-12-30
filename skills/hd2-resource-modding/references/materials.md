# HD2 材质、贴图与烘焙

## 先定位受影响的资源

1. 在已解包的工作区用 `srkit mesh inspect UNIT --json` 找目标 LOD 和分段的 `material_slot_id`。用 `srkit unit inspect UNIT --json` 匹配 `materials[].slot_id`，找到材质 FileID。检查其他分段或资源是否共用这个材质或贴图，避免局部换色波及其他部件。
2. 用 `srkit material inspect MAT --json` 查看父材质、模板与 `textures[]`。下表的数字指 SDK 预设节点序号。srkit 的 `--slot` 读取 `textures[].slot`，来自 IR 的 `textures[].unknown`。不要将节点序号、数组下标、Unit 材质槽当成贴图槽键。模板或通道无法确认时，核对原版节点与贴图，保留未知数据。
3. 局部换色先查脚本的 `visual_parameters`、`name_hint` 与原材质的 `shader_variables`。关注 `AlbedoColor`、`EmissiveColor`、`EmissiveIntensity` 和 `UseUvForColoring` 等实际存在的参数。同一张共享贴图可以搭配多组独立色值，也可能只是占位。核实目标颜色来自材质、纹理、发光遮罩还是 LUT，再选择编辑层级。名称与示意色只作线索。跨 LOD 按槽 ID 追踪，同一个零件的分段序号可能改变。
4. 若只需复用其他贴图，先确认目标 ID 可解析且用途兼容。若要改像素，先确认同一 ID 的其他使用者都应受影响。创建全新模板或更换着色器时使用匹配版本的 SDK。

## 独立材质变体

`shared_textures` 也收录同材质多槽复用，分别反查纹理与材质。所有使用者都需要相同变化时，可直接改已有资源。仅改某 Unit 的部分槽时，优先用 srkit 0.5 从结构化解包资源创建独立工作区。先检查这些槽在该 Unit 各 LOD 的所有使用位置。

```text
srkit variant create UNIT --slot UNIT_SLOT --expect MAT_ID --material MAT_DIR --namespace AUTHOR/SKIN --index BASE.sqlite -o FRESH --json
```

同包内的材质可省略 `--material`。仅改参数时复用原图。如果要改像素，在上面的预检命令加 `--texture TEX_SLOT TEX_DIR`，同包也可写成 `--texture TEX_SLOT -`。从 `material inspect` 取纹理槽键。相同源纹理的多个选中槽会共用一个新 ID，未选槽保留旧引用。重复 `--slot` 只能选择当前引用同一材质的 Unit 槽。给不同外观分配不同的稳定命名空间。

确认 `plan.remaps`、`plan.dependencies`、`warnings` 和使用的索引范围。添加 `--expect-plan PLAN_SHA256 --apply` 执行相同命令。根据 `plan.resources` 中 `role=clone` 的 `directory` 在 FRESH 下找到副本，再编辑现有参数或替换同布局 DDS。只有 `material clone` 或 `texture clone` 的独立副本还需另行绑定使用者。换着色器模板、改变几何分段或拆开同槽的不同 LOD 时需另行处理。打包前按[最小补丁检查](packaging.md)核对。

## 根据效果选择预设

先看 [SDK 材质总览](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/overview.html)。表中的四元组按 RGBA 顺序，白为满值，黑为零。以下约定仅用于对应预设。

| 预设 | 节点及判断 |
|---|---|
| [Advanced](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/advanced.html) | 3 用（法线 R、法线 G、AO、粗糙度），4 用灰度金属度，6 用（底色 RGB、发光遮罩）。需要金属和强发光时优先考虑。局部发光需有效遮罩，在材质编辑器设颜色和正强度并保存。全身发亮先查遮罩。 |
| [Basic / Basic+](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/basic.html) | 1 用（金属度、粗糙度、AO、白），2 底色，3 法线。Basic 的 AO 暗部影响环境效果，Basic+ 建议 B 全白。两者均无自发光。Basic+ 可在选择画面显示，武器上需查闪烁。 |
| [Alpha Clip / Alpha Clip+](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/alphaclip.html) | 1 同 Advanced 的节点 3，3 底色。普通版 2 是黑白遮罩，增强版 2 是彩色发光、4 是遮罩。白显示、黑裁掉，适合镂空。增强版亮度查 `TemporaryEmissionRemapRange`。 |
| [Translucent](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/translucent.html) | 玻璃用材质参数 `BaseColor`、`OpacityBase`、`RoughnessBase`。不透明度取 1 仍透光。占位法线可保持原样。 |
| [Original](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/original.html) / [Emissive](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/emissive.html) | 两者无金属度。前者 1 用（黑、粗糙度、AO、白），5 和 9 用平坦法线，6 法线，8 发光，10 底色，其他占位按原预设处理。后者 1 法线、2 发光、3 底色。 |

原版配色和披风参阅 [LUT 入口](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/lut/overview.html)及其[外部指南](https://docs.google.com/document/d/1A_bsjh-wc6nhuxYodRk5LURugD0mQd2kyctkOqZysks/edit)。入口未给出通道表，勿套用上述预设。[SDK 3.13.0](https://github.com/Boxofbiscuits97/HD2SDK-CommunityEdition/releases/tag/v3.13.0) 新增支持枪管发光的 Weapon LUT 预设，先查实际插件版本。仅使用 Legacy Weights 或 3.0 以前的 SDK 时，按原 LOD 核对材质数量和[槽位顺序与权重](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/materials/material-slot-order.html)。srkit 的固定布局网格写回始终保留已有分段与槽。

## 制图和排错

- [贴图约定](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/textures/overview.html)建议新制常规贴图使用边长为 2 的幂的正方形。替换已有 DDS 时按原尺寸。法线用 OpenGL，确认输入为 DirectX 才反转绿色通道。若输入为光泽度则反相得到粗糙度。把 Alpha 用作数据时，保留透明处 RGB，防止预乘或导出清零。
- [烘焙排错](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/textures/texture-baking.html)先查活动 UV 层和目标 UV 是否落在首个 0–1 方格，再检查原图可读取或已打包。srkit 交换文件提供分槽示意色。要烘焙原版外观，先恢复贴图与材质节点。srkit 已在交换时翻转 V，勿重复处理。

## 预览、写回、复读

用 srkit 0.4 先看 `material inspect` 的 `shader_variables`，仅对 `editable=true` 的标量或向量操作。用实际值替换示例中的占位参数。材质的所有使用者都可能受影响。

```text
srkit material set-variable MAT --index N --component I --expect OLD --value NEW --json
srkit texture pack-channels --preset advanced-normal --normal N.png --ao AO.png --roughness R.png -o packed.png --json
srkit texture convert packed.png --reference TEX -o EDITED.dds --json
```

对已确认的 DirectX 法线加 `--directx`，光泽度输入改用 `--gloss`。其他可选预设为 `advanced-color`、`basic`、`basic-plus` 和 `custom`。通道组合需要 Pillow，转换需要 DirectXTex texconv。两者直接创建新文件。用转换结果的 `reference_sha256` 校验原 DDS，再单独预检写回。注意 BC 压缩损失和透明像素的颜色。

以下为引用修改和像素替换两种独立操作。大写参数代表实际文件、资源目录、槽键或 ID。

```text
srkit material set-texture MAT --slot KEY --expect OLD_ID --texture NEW_ID --json
srkit texture inspect TEX --json
srkit texture replace-dds TEX --dds EDITED.dds --sha256 CURRENT_SHA256 --json
```

换图须确认 `replaceable` 为真，取当前 DDS 的完整 `sha256`。保持 DX10 二维 DDS 的尺寸、DXGI 格式、mip 数、数组层数和 Alpha 模式。使用 `texture convert --reference` 可按单层二维目标生成 mip。工具仅同步已确认的 GPU 尾部 mip 副本。核对预览后在目标编辑命令上加 `--apply`，保留所有备份。打包后重新解包，检查引用 ID 或 DDS 哈希及伴随文件。透明、发光、菜单可见性和远近切换需另行验证。
