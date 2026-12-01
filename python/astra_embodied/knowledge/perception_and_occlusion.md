# 多视角感知与遮挡处理手册

> 四段式：适用条件 / 标准操作规程 / 典型误用负例 / 验证边界。

## 1. 适用条件（conditions）

- 三视角虚拟相机：`cam_head`（主视角）、`cam_left_wrist` / `cam_right_wrist`（腕部微距）。
- 图像 high=640×480、low=320×240，RGB；world map 提供逐像素世界坐标（cam_head）。

## 2. 标准操作规程（procedure）

1. **on-demand 视觉节流**：默认不回传图像；仅当决策依赖视觉时调用 `robo.show(camera)`，本轮反馈才附带该相机图像。禁止每轮全量多视角拉图。
2. `locate(text)` 返回 `found / ambiguous / candidates / center_xyz / grasp_yaw`：
   - `ambiguous=True` 时**不得猜测**：细化描述（颜色/编号/数字）或换腕部视角复核。
   - `found=False` 时换视角或扩大描述，不得编造坐标。
3. 遮挡处理：主视角被遮挡时，用腕部相机补测；接触前坐标一律视为**过时**，接触后必须重新定位。
4. 需要精确 3D 时用 `back_project(row, col, camera)`（深度反投影，SENSOR_VERIFIED），不要让 VLM 裸猜像素坐标。

## 3. 典型误用负例（misuse）

- ❌ 每轮无差别回传三视角图像：token 爆炸且多数图像与决策无关（PyRUA 实测 on-demand 可省约 65% 输入 token）。
- ❌ 多实例歧义下直接抓"最像的那个"：可能抓错目标并触发非目标移位违例。
- ❌ 把 `locate` 的 VISUAL_ESTIMATE 当作抓取成功的充分条件：必须再以夹爪回执确认。

## 4. 验证边界（verificationBoundary）

- Tier 1 的感知由几何真值驱动（含歧义/缺失模拟），不含真实图像噪声与光照退化；视觉模型的像素精度需另行实测。
- 图像仅作证据留痕与高层语义决策；义务闭合不接受纯视觉自评。
