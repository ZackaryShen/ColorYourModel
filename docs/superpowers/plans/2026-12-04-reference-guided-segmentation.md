# 参考图辅助分区本地实现

设计见 ../specs/2026-12-04-reference-guided-segmentation-design.html。使用现有 React/Three.js、Rust 与 Tauri，在独立工作树开发。实验入口默认关闭，预览和应用分别绑定当前盘、网格版本及候选。

- [x] 在 commands/reference.rs 实现 begin_reference 和 apply_reference_regions。后者接受 tabId、revision 和 regions（name、faceIndices），校验面、隐藏状态、重叠，作为一个可撤销操作写入；接入统一 segment/mesh 刷新。用重复应用、撤销和冲突用例验证。
- [x] 在 commands/vision.rs 与 src/components/Reference/vision.ts 实现兼容端点的真实视觉探测、参考及白模视图分析和结构校验。通过请求替身验证图片输入、能力失败和无效结果。
- [x] 在 src/components/Reference/ReferenceDialog.tsx 及同目录实现真实模型的可见面预览、单侧定位与修边、应用选区。验证位置和轮廓改动、遮挡、取消、盘切换。开发入口由 App 挂载，实验开关位于偏好设置。
- [x] 在 band.worker.ts、band.ts 及 BandDialog.tsx 接入受限 OpenSCAD 色带模板、模板生成的选区和共享写入。比较本地杯体外壁与内壁结果。
- [x] 运行 Vitest、tsc、Rust 回归和本地打包，复制独立 app 供检阅，记录未实测的服务或样本。

## 本地试用版的取舍

- OpenSCAD 使用随应用打包的 WebAssembly，在后台 worker 中运行固定色带模板。三处杯沿点定义试拟合圆，再以杯沿下方截面的多方向采样检查圆度，外壁点提供缺口方向和连通起点。
- 眼圈边界在原网格上选面。预览与确认共用同一批面 ID，粗网格会呈折线。跨细分的拓扑撤销和工程历史回读留待后续验证。
- 本地暗色提取适合近正面、背景干净的参考图。单凭几何凸起可能把额头当成眼睛，因此本地路线请用户确认眼位；视觉路线可以给出自动锚点。
- 真实视觉模型的跨款识别效果仍待实测。本次用回环 HTTP 测过两张图片传输、随机视觉探测、响应格式、鉴权失败与过期响应。配置中的密钥只在本次应用进程内使用。
