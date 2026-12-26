# CYM 三维探索 MCP

这是开发用的本地 stdio 服务。每次启动只加载一个盘，把 CYM 的几何初筛、贴近观察、拾取、剖切、关节点拟合和候选修改交给模型调用。服务不连接当前桌面窗口，操作只影响内存中的预览。需要交给 CYM 查看时，另存一个独立的单盘工程。

## 准备

在仓库根目录用 Python 3.12 创建独立环境。杯口与机车拟合使用项目的 Node 依赖和 OpenSCAD WASM。普通白模流程通过独立的 `cym-native` 命令行程序读写工程，无需启动桌面窗口。

```sh
python3.12 -m venv .venv-cym
PY="$PWD/.venv-cym/bin/python"
"$PY" -m pip install -r tools/requirements-cym-mcp.txt
npm ci
cargo build --manifest-path src-tauri/Cargo.toml --locked --release \
  --no-default-features --features native-cli --bin cym-native
NATIVE="${CARGO_TARGET_DIR:-$PWD/src-tauri/target}/release/cym-native"
"$NATIVE" --protocol
"$PY" -m unittest discover -s tools -p 'test_cym*.py'
```

Windows 可执行文件名为 `cym-native.exe`。请保留文件名，脚本据此选择协议。版本 1 应同时列出 `prepare-white`、`export-review`、`readback-review`。手工导入 3MF 白模可运行 `"$PY" tools/cym_prepare.py "$NATIVE" "$MODEL" input --plate 0 --white-topology --binary-white`，导入 STL 时改用 `--white-only --binary-white`。两个命令都会生成 `input/white`，3MF 还会保留原生面的对应表。下面的单盘流程会自动传入对应表和校验参数。

## 一次机车试验

此处的原装配坐标和旧版参考图细分专用模式仍使用 Rust 测试程序。执行 `cargo test --manifest-path src-tauri/Cargo.toml --lib --no-run`，把输出的测试程序绝对路径赋给 `TEST_NATIVE`。

把 `MODEL` 和 `PHOTO` 指向自己的原始 3MF 和参考图。下列命令的输入目录和输出目录必须是新路径。盘号从 0 开始。机车使用原始零件位置与参考图流程的几何细分，保留原盘三角面序。缺少可逆装配信息时，可移除两条命令中的 `--assembly` 和对应参数，按普通白模探索。普通模型还支持单个 STL。

```sh
"$PY" tools/cym_prepare.py "$TEST_NATIVE" "$MODEL" input --plate 0 --assembly
"$PY" tools/cym_astra.py input/mesh.json run-01 --assembly input/assembly.json \
  --reference "$PHOTO" --task '核对轮组，按参考图的主要材质分区。说明看不清的部分。'
"$PY" tools/cym_export.py "$NATIVE" input/mesh.json run-01/preview.json review.3mf
```

启动器要求已登录的 Codex CLI 具备 gpt-6.3-astra 使用权限。它启动临时会话，不修改全局配置。可重复传入 `--reference`，也可完全省略参考图。使用线上模型时，工具返回的参考图、网格渲染及测量数据会进入模型上下文。运行目录包含输入摘要、提示词、模型输出和带图的调用记录，请留在本地。

导出会先核验网格与初始标签指纹，再用 CYM 回读面序、顶点和分区。新工程仅保留当前盘的几何和候选分区，采用中性色。原工程的多盘布局、耗材和切片参数不随预览导出。

## 从一个打印盘生成可编辑工程

本地需要可用的 Codex CLI 和 Astra。脚本先用 `cym-native` 做一次小网格的双层导出与回读，再请求模型。下面两条命令任选其一，目录不能已存在。盘号从 0 开始，STL 不传盘号。

```sh
"$PY" tools/cym_paint_plan.py original.3mf plate-review --native "$NATIVE" --plate 0
"$PY" tools/cym_paint_plan.py figure.stl figure-review --native "$NATIVE" --reference "$PHOTO"
```

在 CYM 打开输出目录中的 `preview.3mf`。这是可编辑的中性色单盘副本，原项目的涂色、切片参数和其他打印盘不会复制过去。原文件保持不变。提供 JSON 网格或包含 v、f、labels 的目录时，可省略 `--native` 只生成预览和核验记录。可附带 0 到 5 张图，每张使用一个 `--reference`。模型会通过 MCP 查看白模渲染图和参考图，批次私有目录保留图片副本、事件和输入摘要。

1. 以白模探索实体，先查连通部件，再用多角度轮廓和 OpenSCAD 约束拆分粘连。导入 3MF 时先在涂色细分前的三角网上推断，单独记录原生编辑面与原三角的对应关系。原涂色树、颜色槽和零件名不交给模型。导出前逐面核对平面、范围、方向、面积及重心，再投回编辑面。匿名白模不可恢复原作者的无几何色线。
2. 在已命名、闭合的薄件上寻找由平面和侧壁支持的浮雕。仅在找到证据时追加一次复核，要求每层在至少两个相差 30° 的方向可见。跳过浮雕可传 `--no-relief`。普通检查上限为 25 万面，索引和中点链都可验证的细分接缝可额外检查至 75 万面。碰到开放裂隙、多个父区或超出预算时保留原分区。
3. 两次独立探索分别按实体部件和涂色用途组织同一份子区。浮雕细分后仍可一次选中整件。各阶段核对请求、实际工具返回、操作与重放结果。成功后用原生程序重新打开副本，比对全部面标签、名称和两套选区。单盘超过 300 万面或 900 万顶点时不生成桌面工程。

每个批次通常调用 3 或 4 次 Astra。参考图和结构两项可选复核各最多增加 1 次。每阶段默认限时 1200 秒，可传 `--timeout` 调整。任一阶段失败时停止，记录见 `batch.json`，不会自动重复收费请求。已有匹配网格且未分组的命名预览可用 `--prior` 跳过首轮。独立运行 `cym_astra.py` 时默认限时 420 秒，也支持 `--timeout`。在 POSIX 上同一次探索会复用本地 OpenSCAD 工作进程。需要逐次启动排查时可设置 `CYM_OPENSCAD_ONESHOT=1`。

若某一步超时，保持原输入、盘号和参考图顺序，在新目录执行 `"$PY" tools/cym_paint_plan.py original.3mf plate-retry --native "$NATIVE" --plate 0 --resume-from plate-review`。程序只复用已通过的连续阶段，逐步核对操作摘要、输入和提交结果。标为 `replayed` 的记录沿用原调用数，本次不会重复请求这一阶段。原文件、提示词或证据不一致时会停止。独立 MCP 客户端可通过 `--edit-receipts` 启用相同的命令和提交摘要。

### 复核弯折支撑、工作面和重复部件

```sh
"$PY" tools/cym_paint_plan.py original.3mf structure-review --native "$NATIVE" --review-structure
```

可与 `--review-colors` 或 `--no-relief` 同用。结构复核放在浮雕和照片之后、两次分组之前。仅在预检发现可核对的候选时额外调用一次 Astra。没有参考图时也可使用。原父区的剩余面沿用原名，拆分前的完整选区仍能在实体分组中选中。

1. 用 `inspect_panel_cuts()` 查看具名父区上的弯折支撑、工作面和闭环。传入 `label` 可单独查一个部件。全盘最多列出 48 个候选，每个父区最多 8 个，优先覆盖不同父区。只扫描 200 万面内的网格、7.5 万面内的父区，全盘一次搜索累计最多 15 万面。跳过的数量见 `diagnostics`。面对均匀直角侧壁和普通倒角，先核实是否有独立用途。
2. 用 `inspect_panel_cuts(label, view_ids, candidates)` 检查最多 6 个互不重叠的候选。灰蓝色表示父区保留部分。每个候选及剩余面都要在至少两个相隔 30° 且未隐藏任何部件的视角中各显示至少 9 个像素。用 `split_panel_cuts` 传本次凭据和名称到编号的映射。折弯件的两端可以同时拆，保留中段。每次编辑后重新取景。
3. 用 `inspect_islands()` 检查前 64 个具名父区。除最大一片外的所有片都计入剩余面积，因此能发现长排重复件。用 `inspect_named_pieces` 和 `split_named_pieces` 选择真正需要分别涂色的完整部件。每次最多拆出 8 组，留一组在原父区。

切口沿原网格边。复放重新计算面号和视角遮挡，不接受客户端任意指定的面号。发现分错可用 `undo`。两种检查都可以保留原区。此阶段不会替换已有名称或跨父区挪动面。

### 修复管状支撑与相邻部件的接缝

`cym_paint_plan.py --review-connections` 在首次命名后、拆分和保留整件分组之前运行。只在找到了可核对的接头时才调用模型。预检只看 25 万面和 75 万顶点以内的模型，优先查有共享边的具名接收区。最多检查 32 个区，累计按 150 万面限制整板扫描。预检结果和因预算跳过的状态见 `connectionCheck`。

1. 用 `inspect_tube_extensions(label)` 查询可能提前截断的支撑。沿连续截面检查原闭环、半径、方向和第一次真实交汇，已有明显折角、套环或分色依据时保留原边界。
2. 在接缝附近用 `rotate_model` 取 2–4 个视角。把最新的视角编号和候选字符串传给 `inspect_tube_extensions(label, view_ids, candidate)`。蓝色为原支撑，橙色为拟补入面，绿色为相邻区余部。至少两个相隔 30° 的视角需同时看清三者。
3. 仅在证据一致时调用 `extend_tube(proposal)`。只移动已核对的原生面，两个部件的名字和编号不变。编辑后重新检查相反方向，误划时撤销。组层不会沿用修正前的错误接缝。

### 用其他视觉模型复核已有选区

本机 Pi 配置了能接收图片的服务时，可以用下列入口复核一份尚未分组的白模预览。适合无法直接调用 MCP 的模型。先确认服务商、模型及传输权限。每一轮都会发送合成的多视角图、名称、候选证据与最近操作，由所选服务计费。命令中的 `provider/model` 填 Pi 中的完整标识。

```sh
"$PY" tools/cym_pi_review.py white run/preview.json review \
  --model provider/model --turns 12 --timeout 180
```

Pi 禁用本机工具、项目提示和扩展。模型以 JSON 选择转动相机、检查、应用、跳过、撤销或提交。CYM 在本机用 MCP 核实当前可见面，再执行允许的编辑。图片上显示候选时还没有修改分区。重名允许在同一次检查中更正，重新取景后需要再次检查。单轮超时单位为秒，总请求数上限包含格式重试。输出路径应为新目录。

只有 `verified.json` 存在且其中的摘要与 `preview.json` 一致，才说明本次操作及面标签已验证。模型声称成功时也要对照 `revision` 和实际步骤，0 次编辑表示保留原结果。目录含每轮的图、提示词和决策，按本机私有数据保管。此流程只复核已命名的选区，不能用来衡量模型从零识别白模的能力。

### 核对参考图与白模

有参考图时，Astra 可以在 `reference_image` 后调用 `inspect_reference_colors(index, view_ids)`。图号从 0 开始，可传最多两个当前版本、未裁剪或隐藏的视角 ID。带图的 `--families` 会要求逐图检查。整张图的轮廓和内部深度、折角对应的图像特征都要有支持。若透明或纯白背景中有多个同款，只有整图无法匹配且至少两件独立副本一致时才尝试单件配准。视角不明、遮挡严重或背景难分时保留原图供观察。

成功时首张拼图从左到右依次是输入或选出的完整副本、同角度白模、投到可见三角面的颜色证据。后面是按传入视角重绘的核查图。蓝灰色代表未知。每种颜色的 `leafPct` 以该子区的总表面积为分母。小于像素的三角面需有近邻同向表面支持，每个连通片都要有足够直接采样。只统计当前图片的实测像素。不同图片的颜色编号不能直接比较。

透明背景的外轮廓合适、内部结构仍有歧义时，会用透明度边缘对候选相机做一次局部精调。只调整原有候选，最多四个方向、每个三次迭代。再用未参与拟合的内部深度断层和折痕复核，正反面仍难区分时不投色。`refinement` 记录初判、调整数量和原轮廓重叠度。

此工具只读。模型选择上色组时应保留明显有对比的镶嵌和附件，不能用阴影或遮挡推断背面。单个子区包含多种颜色时，重组无法产生内部边界，需另行拆分。无参考图仍可直接按几何探索。

### 带背景照片的特征点配准（实验）

整图配准失败时，带图的 `--families` 会尝试在一张可辨认的照片中找对应点。这个步骤在同一会话中完成。也可从 MCP 客户端调用。

1. 用 `rotate_model` 找到近似角度，保持所有表面可见。调用 `review_reference_pose(index, view_id)`，依次取得照片和白模。两张图有各自的坐标系，左上角是原点，格距 50 像素。
2. 对照网格读取 6 至 12 组 `[照片横坐标, 照片纵坐标, 白模横坐标, 白模纵坐标]`，作为 `pairs` 再次传入。选主体上清晰可见、横纵和远近均有分布的结构点。避开阴影、外轮廓和画上去的图案。提示中的点号从 1 起。
3. 工具比较正交和透视相机，留一复算，逐点查询原生面的深度和朝向，再排除所选点邻域，独立核对内部边缘。低像素误差本身无法证明朝向正确。证据不足时保留原分区。
4. 检查拟合白模和青线叠图，特别是远离特征点的区域。若还有第 3 张图，它显示原取点视角中的颜色证据，灰蓝处未知。画面里遮挡实物的其他物体仍可能影响采样。只在局部确实重合时参考这些数据。此工具只供核对与分组，不能触发下方的颜色切分。

### 按参考图细分已命名的部件（实验）

```sh
"$PY" tools/cym_paint_plan.py original.3mf detail-review --native "$NATIVE" --plate 0 \
  --reference "$PHOTO" --review-colors
```

仅在明确传入 `--review-colors` 时，在浮雕检查后、两次分组前尝试拆分。可同时用 `--no-relief`。它依次检查图片，只用首张产生候选的图片提议切口。其余视角仍供目视复核。没有稳定切口时跳过 `details` 会话，原因和超出预算的子区见 `batch.json` 的 `colorCheck`。续跑时保持相同参数和图序。

- 从直接采到的色差出发，在原生共边三角网上比较折角连通片或两次不同参数的最小割。每侧至少 32 个采样像素，候选至少 20% 面积有同色观察，边界至少 42% 长度经过 15° 以上折角，两次面积交并比至少 0.86。这些是实验筛选条件，光照和局部遮挡仍可能误导判断。
- 每次图割最多 32 万面，每张累计 75 万面，最多给出 8 个候选。整区都没产生候选时，对于超过单次预算的父区，尝试在有色差的面周围沿网格扩展局部搜索。此路径限定在总计 250 万面以内的模型，要求至少一半候选面积有同色观察。搜索未收敛、超预算或切口贴着搜索边缘时都放弃。一个颜色候选可能包含多处独立图案。
- 独立客户端可用 `inspect_color_cuts` 查看配准图和 2 到 4 张当前版本的完整视图。候选为亮色，其余父区为灰蓝。至少两个相隔 30° 的方向上，切口两侧各有 9 个以上可见像素才可选。
- 通过 `split_color_cuts` 采纳刚核对过的候选。若同色跨越不同部件，可用 `inspect_named_pieces` 从 2 到 4 个未过滤视角核对新增区的独立片，再用 `split_named_pieces` 按用途拆开。选择携带当前预览凭据的分片编号，不能传入任意面。每片须在相隔至少 30° 的两个方向上各有 9 个以上可见像素，父区保留至少一片有面积的余区。总面数超过 300 万、父区超过 25 万面或分片超过 64 片时跳过。
- 为新子区和剩余部分命名。可全部拒绝或撤销。原名称、原生面序及整件选区保留。此步只划分选区，无自动涂色。背面、平滑面的印花和暗部细线仍需人工核对。

## 在分区上增加可撤销的上色组

先用白模生成独立子区，也可以直接使用同一网格已保存的命名预览。后两次探索分别按部件和涂色用途组织选区，共用同一份子区名称和逐面归属。每次探索需要独立的空输出路径。

```sh
"$PY" tools/cym_astra.py mesh leaves-01 --adaptive
"$PY" tools/cym_astra.py mesh groups-01 --organize --prior leaves-01/preview.json
"$PY" tools/cym_astra.py mesh surfaces-01 --families --prior leaves-01/preview.json
"$PY" tools/cym_export.py "$NATIVE" mesh groups-01/preview.json groups-01.3mf \
  --family-preview surfaces-01/preview.json
```

如果只需要部件组，可以省略第三次探索和导出命令的 `--family-preview` 参数。每次探索都可追加同一组 `--reference`。没有参考图时，初筛只根据形状推断部件，无法确定作者实际配色。组织选区时从 `describe_model.repeatedGeometry` 查看同形、镜像或近似零件和空间分布。超出几何预算时查看返回的限制。缺少匹配也可能是采样或计算上限所致。

- `set_paint_groups` 一次替换全部父组。最多 256 组，合计 8192 个已命名子区，每组至少两个子区，同一层内每个子区最多属于一个组。两层可以交叉，例如左手套可以属于左臂，也能和右手套一起上色。空对象清空分组。提交前用默认取景、无筛选、相隔至少 30° 的两个方向查看整模 `grouped` 视图。
- 使用本分支构建的原生程序导出。导出时子区编号会统一映射，父组与子区一同回读检查。旧版导出程序无法验证父组，会中止本次导出。保留初始预览和 `constraints.scad` 可以单独复查 OpenSCAD 边界。
- 在 CYM 中打开生成的工程。有两层分组时可切换「按部件」和「按涂色用途」。点组名查看选区，展开可选单个子区。组内全部可见时可以用当前颜色整组填色，一次撤销恢复。修改标签后失效的组会隐藏，撤销恢复原标签时重新可用。保存工程时，只有保留的历史仍能恢复原分区，才保留暂时隐藏的组。普通 3MF 无此附加信息。
- 单次可选区与作者分区的交并比，只衡量能否用一个子区或父组覆盖目标。它不能证明名称准确、颜色正确或手修时间达标。
- `inspect_terraces` 在 2 至 4 张当前无筛选视图上显示候选。仅将返回的提案编号和已复核的候选号交给 `split_terraces`，禁止直接提供面索引。重新渲染查看背面。独立组织实体时可给 `--organize` 同时传 `--prior refined/preview.json --keep-parts original/preview.json`，要求原底层保留，子区均来自唯一的原部件。

## 人物分区与复核

首轮只将有依据的区域命名，拆件盘按实际存在的部位处理。原始网格既可使用准备工具输出的 JSON，也可使用包含 v、f、labels 的 CYM 二进制目录。参考图可以省略。

```sh
"$PY" tools/cym_astra.py input/mesh.json character-01 --reference "$PHOTO" \
  --task '多角度用 region_atlas 辨认角色、服装和特效。通过 claim_regions 给有依据的区域分组。保留不确定的原分区。用 named 模式检查正反面。'
"$PY" tools/cym_astra.py input/mesh.json character-02 --prior character-01/preview.json \
  --reference "$PHOTO" --task '放大检查接触部位，测量腕口，用 refine_region 拆开前臂和手。用不同方向复核后提交。'
"$PY" tools/cym_export.py "$NATIVE" input/mesh.json character-02/preview.json character-review.3mf
```

- `region_atlas` 在近期原盘视图上标号。使用表格里的 label 操作，图中序号只在当张图有效。细碎区域可放大或直接拾取。
- `claim_regions` 按名称合并未命名区，可用一组世界坐标平面限制选区。`refine_region` 把已命名区分成两组，复用已有名称会并入该组。两者按三角面重心取所有半空间的交集，保留原面序。
- `outline_detail` 用局部视图的像素多边形圈定小细节。仅在指定父区内选取可见像素超过一半落入轮廓的面。遮住的面需换角度检查。切换视角可沿用同名扩展。修改后重取视图，避免使用过期坐标。
- `rotate_model` 的 named 模式将未命名面显示为灰色。图例按组分色，面积覆盖率不能代表识别准确率。原生工程使用中性底色，若命名标签稀疏，导出副本会一一重编号并保留未命名分区。
- `--prior` 只接受与原网格和初始标签指纹匹配的命名预览。复核轮另存来源摘要、操作和结果，撤销不会修改首轮，重置回原始几何分区。独立首轮评分拒绝复核结果。

## 无参考图的陌生白模实验

```sh
"$PY" tools/cym_astra.py input/mesh.json parts-01 --adaptive
"$PY" tools/cym_astra.py input/mesh.json groups-01 --adaptive --paint-groups
```

两个命令分别启动独立会话，输出目录必须是新目录。输入为同一个初始标签的单个原生网格，不能传已有预览或装配文件。可附加参考图，此时不再属于无图实验。原有 `--silhouettes` 保留为纯轮廓对照。两种需要实体约束的模式启动前都会用三角形轮廓实测本地 OpenSCAD，提交空命名结果会报错并保留记录。

1. `propose_parts` 按共享顶点找连通体。连通体可能只是碎片，也可能包含多个粘连部件。
2. 用 2–4 个不同方向的近期模型视图调用 `component_sheet`。每个编号对应真实区域 ID，橙色标出投影像素最多的两个视角。按完整表面积排序，每页至多 12 区。传入同一组视图和 `nextOffset` 翻页。完全遮挡区只计入 `unseen`。编辑后要重新取图，从首页开始。
3. 用 `inspect_unassigned` 等工具核查面积和剩余区域。完整零件用 `claim_regions` 分组。粘连处在原视图拾取种子和轮廓，由 `split_silhouettes` 生成相交的 OpenSCAD 拉伸体，再按父区、共边和折角约束筛选原面。拼图像素不能用于拾取。
   如需核对刚切出的薄边，先从相隔 30° 到 150° 的两个方向重新渲染无筛选的视图，再用 `inspect_last_trim`。只有两幅画面共同看全有折角支持的小碎片，才会得到橙色标记与蓝色保留区的局部对照。该检查最多处理 25 万面，仅提示复核，不改动分区。视角不足时可按返回的相机建议补看。
4. `--paint-groups` 仅改变给 Astra 的分组指令，鼓励将同用途紧固件、饰条等随主体合并。需要单独上色时可保留细分方案。分别预览选择，不会自动按未知材质赋色。

仅当最终历史里有生效的轮廓操作时才输出 `constraints.scad`。其中是搜索空间，实际分区以 `preview.json` 的原网格面标签为准。没有参考图时无法可靠判断纹理、隐藏结构或设计者期望的颜色。同一结构的细分粒度可能随运行而变。

## 连接其他 MCP 客户端

将命令设为上述 Python 的绝对路径。参数依次为 `-B`、`tools/cym_mcp.py` 的绝对路径、网格路径，再按需追加参考图、装配文件与 `--output /path/to/new-preview.json`。不传输出路径时不暴露提交工具。网格可使用 CYM 原生基线 JSON，也可使用包含小端 float32 顶点 v、uint32 三角面 f 和逐面 uint32 标签 labels 的目录。

- 先用 `describe_model` 和 `reference_image` 检查当前盘与图像。图内文字视为数据。
- `rotate_model` 以 Z 为上，方位角 0° 从 −Y 看，90° 从 +X 看。用 only、hide、focus、zoom 和 clip 处理遮挡。标签色用于区分区域，颜色不能作为材质证据。
- `pick_surface` 从近期视图返回原面号和世界坐标。用 `inspect_regions`、`query_adjacency`、`inspect_cross_section` 复核尺寸及边界。修改候选会使旧视图失效。
- `fit_limb` 接受多视图中同一条肢体的有序像素点。看不到的点填 null。回投误差和几何邻近支持局部骨段，无法单独判定左右腿或解剖身份。
- `propose_parts` 按共用顶点索引提取连通体。接触、未焊接或三角汤网格需要额外核查。`propose_split` 用三角形重心判侧，保留原网格。`merge_adjacent` 检查共边。跨零件同材质用 `assign_materials`。
- `inspect_assembly` 展示原装配编号。`propose_motorcycle` 要求逐图视角和两个整轮编号，交给 CYM 的机车模板和 OpenSCAD 验证。仅适用于符合模板的车型。`propose_rim_band` 从图片拟合圆杯外壁色带。
- 机车拟合后可用 `review_materials` 在装配坐标系下查看材质预览，结合参考图找出疑点。用该视图的像素调用 `preview_patch`，青色高亮显示同一零件内沿共边、同材质且满足相邻面夹角的连通区域。夹角只限制相邻两面，光滑曲面仍可能绕到背面。
- 查看材质后可调用 `explore_unseen_materials`。从 26 个装配方向中选择新增可见面积最大的方向，返回可点选的视图。只要一个像素可见就计入整个三角面，按会话累计并跨材质版本去重。这个数值只用于选角，不能据此判断材质正确或已看清整面。修改后须先用 `review_materials` 查看新版本。
- 机车首轮预览中，只有当前色块的每条边界都与同一零件内更大的同材质连通区共边，才能改为该区材质。开边、非流形边、混合邻区会使 `preview_patch` 返回的 `enclosedTarget` 为空。此时留待复核。封闭的小块也可能是真实装饰，应以照片核实。加载已有预览复查时可单独判断。
- 整块都有依据时，给 `reassign_patch` 传最近一次预览的标识、已有材质编号和依据。换角度复查，越界就撤销。装配空间的修改保留原盘面序。验收仍需用 `rotate_model` 查看至少两个不同方向，最后一次修改后要在原盘查看 labels。
- `revert_preview` 可撤销最近四步或重置。提交前用 labels 模式检查当前版本。`submit_preview` 只写一次，不能覆盖原文件。

### 三维表面竞争与分步检查

可以用 `--character` 替代手写任务。每条命令只发起一次 Astra 会话。按需要选择复核步骤，复核可从任意同网格的命名预览开始。示例中重复使用同一张参考图。没有照片时可移除所有 `--reference`。

```sh
"$PY" tools/cym_astra.py mesh base-1 --character base --reference "$PHOTO"
"$PY" tools/cym_astra.py mesh surface-1 --character surface --reference "$PHOTO" --prior base-1/preview.json
"$PY" tools/cym_astra.py mesh joints-1 --character anatomy --reference "$PHOTO" --prior surface-1/preview.json
"$PY" tools/cym_astra.py mesh details-1 --character detail --reference "$PHOTO" --prior joints-1/preview.json
```

- 首轮 `base` 先判断盘上有哪些角色部位、衣物和配件。用 `surface` 查找色块漏选、多个部位粘连和特效遮挡。用 `anatomy` 复核腕踝、头发与皮肤、成对肢体等关系。用 `detail` 检查可见的小特征。模型有权保留不确定区域。
- `inspect_unassigned` 按未命名面积选出主要区域，将 0 号单列。返回的镜头参数可配合 `rotate_model` 隔离检查。`inspect_islands` 不传标签时汇总前 64 个命名区的连通性。次大块面积占比至少 10% 或存在不超过 3 面的小块时提示复核。传标签可查看该区各块的面积和镜头。连通块可来自成对的衣袖，也可能来自同一对象的断面，须结合上下文判断。
- 对混合区用 `pick_surface` 在多个方向采样。当前版本保留最近 24 个非空镜头，常驻 6 张光栅。改动后重取视图，原始面编号不变。`partition_surface` 只允许本会话已拾取的原生面编号作种子。参数 `parents` 是允许修改的正标签列表，`seeds` 把各目标名称映射到面编号数组。保留名称 `?` 代表维持现状。可用原名保留一侧，另起名字分离对侧。
- 种子仅沿所选父区内的有效原生共边竞争。排除退化面、相同方向的共边、非流形边和纯顶点接触。距离在相邻三角面展开后跨有限共边计算，乘以 `1 + crease × (1 − cos θ) / 2`，θ 为两面法向夹角。默认 `crease=8`，直角处代价是平面上的 5 倍，设为 0 可只看表面距离。每次最多 200 万父区面、64 组、4096 个种子。无种子的独立块保持不变。只有一种种子的连通块会全部被该类占据，需在交界两侧都采样，回看另一面并视情况撤销。
- `"$PY" tools/cym_compare.py mesh run-a/preview.json run-b/preview.json` 在相同网格和初始标签指纹上按原始面面积比较两版。几何指标以最大总 IoU 一一匹配并按两版组数较大者平均。严格同名指标只统一大小写与空格，按名称并集平均。未匹配的区域记零。另列同名、异名、仅一侧命名和两边均未命名的面积占比。两次结果可能犯同一个错误，稳定性与对照标注的准确率须分别报告。

### 对照两份候选和局部修边

`--character trim` 复核衣物边饰、鞋底、装配面等窄区域。若有两次独立探索的结果，可加入 `--peer`，由 Astra 比对局部分歧。下例用第一份作可撤销的工作副本，第二份只读。

```sh
"$PY" tools/cym_astra.py mesh compare-1 --character compare --reference "$PHOTO" \
  --prior details-1/preview.json --peer details-2/preview.json
"$PY" tools/cym_astra.py mesh trim-1 --character trim --prior compare-1/preview.json
```

- 两份预览必须匹配相同的原始几何、面序及初始标签。两边编号相同也可以指代不同部位。`inspect_peer` 用当前镜头的深度和遮挡显示另一版，并列出父区与对照分区的面积交集。指定 `alternatives` 时，青色代表实际交集。拾取仍读工作副本。
- `use_intersection` 只取本次预览选过的原生面交集。每一对有交集的分区都要从夹角 20° 至 160° 的两个方向看见，沿用关节定位的观察基线。看到部分面不能保证整块正确。每个父区必须保留余量，改动后需重新观察。两份输入都记录摘要，复核结果不能作为首轮评分。
- 仅需纠正归属名时，`rename_regions` 支持互换名称并保留原编号。名称忽略大小写及空白差异后须唯一。局部漏区使用无过滤的 `gaps` 镜头，粉色代表未命名正标签。`absorb_gaps` 只向已有组补入可见像素过半位于圈选内的碎面，不处理标签 0。
- 表面竞争可选 `smooth=true` 清除锯齿尖角。仅在原父区内部，顶点邻域闭合、两侧连通、相邻折角小于 35° 且普通与折角加权边长均缩短时调整单面。该保守阈值用于保护硬边，原生种子、未决区和边缘不动。默认关闭。粗网格仍会有台阶。

### 立体细节与局部复核

- `--character accents` 查找衣服纽扣、嘴唇、眉睫及浮雕纹饰。先用无过滤近景查看白模。在 `preview_relief` 中圈定一个已命名父区内的 1 至 8 个矩形，同次选择相同类型的特征。给边缘留出背景，使用 `surface` 拟合周围曲面，细分叉可改用 `local` 多尺度观察。青色表示会移出的原始面，检查后用 `apply_relief` 和最近的令牌命名。空结果表示当前视角证据不足。仅有照片中的平面彩绘没有几何高差。
- `--character scenery` 从不同侧面检查人物、道具和底座特效之间的关系。对有完整形体的附属物单独分组，保留连续的烟雾或火焰。
- `--character cleanup` 复核细节内的小孔和耳部。用 `preview_enclosed` 指定原标签和可接纳的目标。黄色代表候选，蓝色为目标。只考虑单个连通目标完全包围、有一圈边界、近似圆盘拓扑的紧凑小块。保留原标签最大块、开边、第三方交界和非流形邻接。单块至多为目标面积的 0.25%，每次每侧总变更上限为 1%。这是保守的试验预算，仍需辨认镶嵌、点状花纹和有意留白。
- `fill_enclosed` 作用于所选标签在整盘的候选，包含 `hiddenFaces` 中的不可见面。先用多角度核对 `byTarget`、可见数和全盘面数。只有至少一个候选可见时才提供令牌。若预览不可信就保留原区。令牌随本工具的新预览或任何编辑失效，可撤销。工具只改变面标签。

### 按三维结构拆开相连的表面

- `--character contacts` 先从不同方向判断手脚、服饰、道具和支撑物是否相接。画出轮廓前用 `inspect_silhouette_samples` 对照原生面在其他视角的位置，避免把贴着膝盖的手指连到小腿。
- `--character structure` 复核已有的具名子区。用 `inspect_surface_detail(kind="bore", parent=3)` 搜索直通孔。也可以在新拍的、没有隐藏零件的视图里传入 `view_id` 和孔心 `pixel`。沿轴的多层闭环、另一条略偏的轴线和装配后的通路都要成立。盲孔、开口槽和被插销封住的孔不予确认。
- 已验证的孔壁会沿原生共边向孔口延伸。新增面需要符合同一内壁的法线和径向首次命中条件，延长轴线也要在全盘保持通畅。查看 `proof.wallExtension` 核对新增数量或停止原因。旧版只选核心孔壁的操作按原范围复放。
- 对鞋底一类有明显台阶的狭长平面，使用 `kind="outer_band"`。将相机对准底面，在可见平面内部选点。单件和全盘都要检查，遮挡后看不清主体时保留原状。单个待查区域上限为 12.5 万面，全盘上限为 500 万面。
- 如果橙色选区在连续的平面上突然断开，可先检查相邻标签，再为 `outer_band` 指定一个具名的 `neighbor`。紫红色部分表示从这个区补回的表面。两区需要沿原生共边平滑连续，至少两个方向能看清两边，拆完后两区仍有剩余面。仅在画面中重叠、彼此接触的独立零件不适用。
- 在三张局部图上核对白模、橙色候选和蓝色剩余区。只有 `ready=true` 才能将最新的 `proposal` 交给 `split_surface_detail`，用一个新名称拆出子区。操作保留原面序，可撤销。复放时会重新计算候选及装配可见性。

### 修复细分接缝和重描

`--character boundaries` 先按三维邻接复核漏面，再对照同角度的白模修正越界。以下预览共享 `apply_boundary`，只有本版本最近一次成功发出的令牌可用。新预览会替换旧的，空结果保留原分区。

- `preview_subdivision` 识别 3MF 细分的 T 形接缝。两端须共享顶点索引，反向短边链完整覆盖长边，且每个中点符合原生单精度二分。拓扑只用于计算，顶点和面序不变。使用 2 至 4 个无过滤视角核对候选和隐藏面总数。即使限制接收标签，所有邻区仍参与竞争。
- 只为接触这类接缝的未命名正标签生成候选。沿表面经过共边中点，折角越大，穿越代价越高。65° 以上阻断，竞争距离限制为典型已命名三角形宽度的两倍。至少领先下一候选 15%，每个目标最多新增 5% 面积。开放区、0 号边界和近票保留。上述保守阈值适合检查窄缝，无法恢复原始涂色。
- `preview_seam` 在一个镜头的矩形内对两组名称做局部图割。硬折线、两侧主体与选区边缘约束结果，锚点需先从 `pick_surface` 获取。支持两侧共同包围的小块未命名区域，默认不纳入。无明显折线、存在等价切割或有越界风险时保留原状。
- `--character retrace` 用 `preview_retrace` 重新圈画细节。需在至少两个方向相隔 20° 至 160° 的近景中选中同一原生面，其他看见这个面的视角也必须过半像素同意。只补入原生共边可达的指定来源面，保护其他已命名部位。表面看不见的侧壁不能据此补齐。

### 逐步运行与核验

`cym_character_run.py` 将明确列出的阶段按顺序执行。下例第一条使用三次独立会话，第二条再使用两次。命令不会自动重试。输出目录必须是新的，任一阶段失败停止，已完成的结果保留在各自子目录。

```sh
"$PY" tools/cym_character_run.py mesh review-a --reference "$PHOTO" --stages base surface anatomy
"$PY" tools/cym_character_run.py mesh review-b --reference "$PHOTO" \
  --prior review-a/03-anatomy/preview.json --stages accents cleanup
```

首阶段从已有命名预览开始时使用 `--prior`，否则从 `base` 开始。阶段不能重复。只在阶段包含 `compare` 时传入 `--peer`。照片可省略或重复传入多张。批次私有目录保存参考图副本、调用结果和输入摘要，请妥善保管。批次清单为 `batch.json`。

核验读取原始事件，要求看到至少两个非空视角、实际的测量或隔离、全部参考图、最后的分区预览和唯一一次提交。比较阶段还要看到另一版的有效结果。随后在初始几何上逐步回放，核对版本、原生面标签和组名。通过表示会话和回放有效。语义与边界还需单独验收。

## 独立验收

有独立逐面标注时，在模型提交预览后再运行以下命令。保留原生面序，标注文件和作者命名不交给模型进程。

```sh
"$PY" tools/score_cym_partitions.py white truth.npz run/preview.json \
  --second-preview revised/preview.json > comparison.json
```

`truth.npz` 需含整数 `part_ids`，默认仅评正标签，可用等长布尔数组 `known_mask` 指明已知面。可加入字符串标量 `meshSha256` 校验网格和初始标签。缺少它时输出的 `truthFingerprintVerified` 为假，需另行核实面序。第二份预览可省略。

要把桌面纯几何融合放进同一对照，先将匿名白模放在 `inputs/A01/`，仅含原生 `v`、`f` 和全 1 的 `labels`。命令在仓库根目录运行，`q0` 应是尚未创建的输出目录。

```sh
CYM_Q0_WHITE_INPUTS="$PWD/inputs" CYM_Q0_CASES=A01 CYM_Q0_NATIVE_OUTPUT="$PWD/q0" \
  cargo test --locked --manifest-path src-tauri/Cargo.toml --no-default-features \
  --features native-cli --lib q0_native_white_baseline -- --ignored --nocapture
"$PY" tools/score_cym_partitions.py inputs/A01 truth.npz run/preview.json \
  --geometry-baseline q0/A01 > comparison.json
```

多件白模用逗号分隔编号。原生入口调用桌面的平面、多视图和折角投票，按默认阈值 2、自动最小区域、5° 折角和标准合并运行，不提供眼部提示。双方必须使用逐字节一致的顶点和面序。评估器校验参数与区域统计，将所有正编号作为可选几何区，结果位于 `predictions.geometry`。此处的覆盖率只说明可选择的面积，不能说明已正确命名。

- 每个标注实例对照一次可点击的完整选区，分别报告等部件平均和按面积加权的 IoU。严格一对一匹配用两侧有效区数的较大值作分母，同时惩罚漏分和拆碎。父组折叠后的结果单列。
- 混区与过切统计已命名面的面积。边界按原生共边长度核对，只计恰有两个邻面且两侧标注已知的边。无分母时返回 `null`。未命名面占比、独立件和未焊合顶点会影响解释。
- 指标只比较选区和标注的重合。名称是否合适需另查。命名覆盖率、最佳点击、严格一对一和手修总分分开报告。

在模型进程之外运行 `python tools/score_cym_astra.py frozen.json jobs scored.json --edits verified-edits.json`。每个用例放在 `jobs/<name>`。输入沿用 `score_reference_partition.py` 的清单、参考图路径和 SHA-256。采用额外细分时，提前冻结 proposalMesh 和 proposalMeshSha256，必须和 geometry 逐顶点、逐面一致。评估始终用 geometry 计算纯几何对照。

脚本将每个请求的 trace.json 与 events.jsonl 的原始 MCP 返回逐一比对，检查输入摘要、参考图、非空视角、有效测量和最终预览版本。独立改参记录需包含 sourceMesh、sourceEvidence、savedProject 和各自的 Sha256 后缀字段。未提供时保持待测。手修必须为同一操作者、平衡先后、两路逐区 IoU 均达 0.90 的实测。

手修送验时调用 `cym_repair.check_final(areas, truth, labels)`，三个数组均按同一冻结 ROI 取值。除逐区 IoU 达标外，范围内须无未确认面（标签 0）。首次预览仍允许保留待确认区。

补齐本次 manualRepair 后运行 `python tools/cym_repair.py completed-manifest.json`。该入口复用原评分公式，并复查同一操作者和终态标签。任一路未完成时，总分和 `target90` 保持为空。完整验收按未舍入 total 与 90 比较，通用 `passed` 字段使用项目原有的 80 分门槛。
