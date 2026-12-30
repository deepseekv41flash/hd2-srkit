---
name: hd2-resource-modding
description: |
  制作、迁移或排查《绝地潜兵 2》Helldivers 2 的模型与材质类 Mod。用于 HD2SDK / srkit 的武器、护甲、背包、挂点、独立 Physics、碰撞体、LOD、权重、UV、LUT、DDS、共享材质反查、独立材质与贴图变体、通道打包、贴图换色、网格替换和资源补丁分包、管理器选项清单。Lua 玩法、声音和普通 Blender 建模另行处理。
---

# HD2 资源 Mod 开发

先确认要改的部件、可见范围和原始资产。用户只要求定位或分析时，交付依据和影响范围即可。制作任务优先在独立工作区执行，保留用户原件。按目标读取下列文档。

| 当前工作 | 加载的参考 |
|---|---|
| 武器替换、瞄具或弹匣错位、远近切换、体型与接缝 | [模型与绑定](references/models.md) |
| 碰撞叠加、物理节点、车辆参数、形状创建、新 ID 与联合打包 | [Physics 与 Havok](references/physics.md) |
| 换色、法线、透明、发光、LUT、烘焙、DDS 写回 | [材质与贴图](references/materials.md) |
| 选 SDK 版本、定位资源、网格交换、模型不可见 | [工具与检查流程](references/workflow.md) |
| 生成补丁、复用贴图、变体互斥、管理器清单 | [打包与交付](references/packaging.md) |

## 决定编辑方式

- 改已有顶点位置、逐顶点 UV 或贴图引用，用 srkit 的工作区编辑命令。简单变换和同布局 DDS 替换无需 Blender。检查 `srkit --version` 与相关子命令帮助。使用源码时从仓库根目录运行 `python -m srkit`。本版技能与 srkit 0.8.0 配套。若只安装了技能，先定位 [srkit 源码及 docs](https://github.com/deepseekv41flash/hd2-srkit)。
- 在已有分段内增删顶点和面、拆 UV 接缝或同步重建多个已有 LOD，使用 srkit 0.6 的 `mesh rebuild`。移动挂点用 `transform set-position`。先读[模板与挂点检查](references/models.md)。
- 新分段、换骨架、新 LOD 层、SDK 材质预设或专用着色器，使用匹配版本的 HD2SDK-CommunityEdition 和 Blender。导入目标原版模板，分开保存 SDK 与 srkit 的交换文件。
- 判断是修改某个实例、某个材质槽还是全部使用者。先查引用范围再决定换引用、替换像素或创建独立变体。保留未涉及的 LOD、体型、部件和映射。仅改部分使用者时，优先检查 srkit 0.5 的[独立材质变体](references/materials.md)和[最小补丁](references/packaging.md)。

## 操作与验收

1. 记录源包名、资源类型、FileID、网格序号、LOD、材质槽、目标贴图的当前值。只解包必要条目。未编辑时用 `verify` 与源包比对。
2. 用 srkit 0.4 的 `unit dependencies` 追踪槽位和贴图，用 `resource references` 反查共享使用者。先读[查询范围和歧义处理](references/workflow.md)。跨 LOD 对照用 `mesh lod-report`。需要本地 JSON 的配色提示或使用旧版时，按需运行 [inspect_unit.py](scripts/inspect_unit.py)。参数为 Unit 目录或 `resource.json`。把其他包的 `resources` 目录通过可重复的 `--resources` 传入。它只读本地 JSON，报告分段、UV、槽、已解析材质和重复使用的贴图。`slots[].uses` 是网格和分段序号对。`resolved=false` 只表示当前范围未唯一解析。`shared_textures` 只含此 Unit 已识别的引用，不能推断游戏中没有其他使用者。
3. 使用 `--json` 读取结构化结果，检查退出码、目标、预期差异和警告。确认变更符合任务后，用同一组约束加 `--apply` 应用工作区编辑。写回会改变源指纹，后续操作重新导出。保留备份，使用新目录打包并复读。
4. 管理器 V1 清单使用 [check_manifest.py](scripts/check_manifest.py) 核对 JSON 和实际路径。清单只描述分发与选项。它与 srkit 工作区元数据用途不同。
5. 交付时说清影响的资源、原版数据保留情况、已验证步骤、仍需实机观察的现象。区分离线复读、Blender 预览和游戏内验证。没有用户要求时不部署到游戏目录。

基础来源为 [HD2 Modding Wiki 开发入口](https://boxofbiscuits97.github.io/HD2-Modding-Wiki/dev/overview.html) 及各参考文档内的专题页。以实际安装版本、归档结构和可重现的检查结果为准。
