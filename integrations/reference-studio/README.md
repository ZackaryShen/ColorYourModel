# 参考图与 AI 分区窗口

当前 UI 分支的图片投影直接使用 `src/components/Reference/Studio.tsx`。参考图分区、候选区复核和 OpenSCAD 局部改形的窗口接线放在 `vision-ui.patch`，在具备对应算法的工作树里应用。主应用不会显示未接通的按钮。

## 接入已有算法分支

在临时集成工作树中操作，保留开发中的算法分支。先合入本 UI 分支或复制以下四个公共文件。

- `src/components/WorkspaceIcon.tsx`
- `src/components/Reference/Studio.tsx`
- `src/components/Reference/Studio.test.tsx`
- `src/components/Reference/studio.css`

在包含 `ReferenceDialog.tsx` 的仓库根目录执行以下命令。若只复制了公共文件，将补丁路径换成这个目录的绝对路径。

```sh
git apply --check --whitespace=error integrations/reference-studio/vision-ui.patch
git apply integrations/reference-studio/vision-ui.patch
./node_modules/.bin/tsc --noEmit
./node_modules/.bin/vitest run src/components/Reference
```

独立预览包的 `Integration/reference-studio.patch` 已经包含四个公共文件，可在仅有算法的工作树中单独使用。两份补丁任选一份。检查失败时先对照当前的对话框组件和接口处理差异，避免覆盖新逻辑。

## 验收

- 从参考图辅助分区进入，先用白模检查本地几何区。选择以编号和面数显示，确认前只改变预览。缩小窗口后，选区列表可滚动，底部确认仍可用。
- 白模结果排在侧栏首位。对支持装配视图的凹腔样件，可勾选几何区，再定位内壁。点选期间可用底部取消或 Esc 退出，保留先前勾选。候选区重叠时阻止确认，取消重叠项后检查实际提交与预览一致。
- 导入参考图，打开原图进行缩放、平移和复位。按 Esc 先回到工作区，保留当前选择。添加无效图片、取消上传、重试失败均保留可恢复的结果。
- 在视觉服务设置检查配置入口和返回焦点。调用外部服务沿用算法分支原有的提供方、授权和发送行为。验证窗口无需配置密钥。
- 在局部改形中检查选点、复核、切换模式和返回修改。深浅主题、中文和英文以及减少动效都需要复验。

接线以 `feature/vision-reference-segmentation` 的 `ac7731d08511` 快照做过独立构建。主仓开关、Rust 算法、凭据和网络请求实现均由算法分支维护。
