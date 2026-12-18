# 输入光标定位

## 已查明的限制

2026-12-17 用户在微信中试用时，日志记录前台应用为 `com.tencent.xinWeChat`，
系统级 `AXFocusedUIElement` 返回 `-25212`（`kAXErrorNoValue`）。辅助功能权限已授权。
用 `AXUIElementCreateApplication(pid)` 检查后，微信应用树只有一个窗口和菜单栏；主窗口
的子项只有三个窗口控制按钮，没有聊天编辑区或文本插入点。因此增加 AX 属性查询本身
无法获得微信输入光标。

[WeChat-MCP issue #8](https://github.com/BiboyQG/WeChat-MCP/issues/8) 记录了相同的
WeChat 4.x AX 树缺失；其后续处理改为对单个窗口截图并在本机做视觉分析。

ORCA 有另一个独立限制：它的输入区运行在 Chromium 渲染进程中，默认 AX 树可能只
包含窗口和标题栏按钮。此时系统级 `AXFocusedUIElement` 会返回 `-25204`，不能据此断定
ORCA 没有焦点；对 ORCA 的应用 AX 根查询可能返回 `AXGroup`/`AXTextArea`，其中包含选区
范围。ORCA 上游已采用 `AXManualAccessibility` 让 Chromium 异步建立完整 AX 树，首次请求
后等待 2.5 秒，并限制为每 30 秒最多再请求一次；每次重请求都会重置 Chromium 的切换计时。
完整辅助树会增加渲染器在 DOM 更新时的开销，也会开启 Electron 的辅助技术模式，因此本项目
只对 `com.stablyai.orca` 和 ORCA 的开发版 bundle ID 使用该开关，不对其他 Electron 应用开启。

上游依据：[ORCA #42652](https://github.com/stablyai/orca/pull/42652)、
[ORCA #23233](https://github.com/stablyai/orca/issues/23233)。

## 当前实现

- 先尝试 AX 选区边界、Chromium text marker 和输入框范围；焦点控件为空时，也从前台应用
  的焦点窗口继续搜索可访问文本控件。
- ORCA 走应用级 `AXFocusedUIElement`，不依赖会返回 `-25204` 的系统级焦点接口；PyObjC 的
  `NSArray` 通过可迭代转换后遍历。仅 ORCA 扩展 AX 树搜索深度。按下时异步请求 Chromium
  完整 AX 树，等待约 2.5 秒；同一 ORCA 进程最多每 30 秒重新请求一次。查询只读取角色、
  选区范围和屏幕几何，不读取文本内容。若 ORCA 只提供输入框范围而没有插入点几何，不把
  输入框边缘冒充光标位置，继续尝试像素差分，最后保留底部居中回退。
- AX 树没有文本控件时，只捕获前台窗口对应的屏幕合成裁剪区，在内存中比较相邻帧
  的像素变化，尝试找出闪烁的细竖线；合成截图可包含由系统单独绘制的插入光标层。
  浮窗自己的区域会从差分中屏蔽。此路径不做 OCR、不保存截图、不上传图像。
- 视觉定位在后台线程运行；AX 无坐标时，按下后立即在同一前台进程上一次成功的光标
  坐标显示；该进程还没有可用缓存时，立即显示在主屏幕中下方，再由屏幕合成像素差分
  校正位置。坐标缓存只在当前 App 进程内按前台应用 PID 和启动时间保存，不写盘。
- 获取到光标坐标后，胶囊锚在光标右下方，胶囊上沿与光标下沿保留间距，避免遮住正在
  输入的字符；屏幕底部空间不足时优先翻到光标上方，最后再夹紧到可见区域。
- ORCA 的 AX 路径不依赖屏幕录制权限；若 AX 与视觉路径都没有精确坐标，浮窗留在缓存
  坐标或屏幕底部居中，不延迟出现。

代码位于 `ui/overlay_window.py`。浮窗运行时会记录即时锚点来源（`cache` 或
`bottom-center`）、最终定位来源（`orca-app-ax:*` 或 `screen-crop-pixel-diff`）及校正是否
成功应用到屏幕坐标。
