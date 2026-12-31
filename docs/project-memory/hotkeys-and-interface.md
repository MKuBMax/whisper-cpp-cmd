# 快捷键与主窗口界面

2026-12-30

## 可录制快捷键

- 默认仍是右 Command。设置页可以录制单键、修饰键组合，也可以继续使用左/右 Command、Option、Shift、Control 单键和 F13/F14。
- 配置兼容旧预设键名；新组合按 macOS 虚拟键码保存为 `custom:<keycode>:<modifiers>`，修饰键按 Control、Option、Shift、Command 的顺序规范化。组合键用物理键码保存，切换输入法后不会改绑到另一颗物理键。
- 录制控件接收 AppKit `keyDown` 与 `flagsChanged`；Esc 取消。自定义组合的监听由现有 `pynput` 全局监听器匹配 Quartz modifier flags，不另加全局监听库。
- 录制窗口活动时暂停全局听写热键匹配，避免录入包含当前快捷键的组合时意外开始录音；录入完成或取消后立刻恢复。
- 按住组合开始录音，松开主键结束；如果主键仍按着时先松开必需修饰键，释放看门狗会发现组合已不完整并结束同一次录音。
- 与系统保留快捷键相同的组合可能同时触发系统动作；设置页提示用户改用其他组合。本项目不维护不完整的系统快捷键冲突名单。

## 主窗口与 Liquid Glass

- 主窗口继续使用单一原生 AppKit 窗口；功能分为听写、系统权限、输入偏好、记录与维护四个侧栏页。
- 2026-12-30 用户选定深色玻璃方向，并要求自定义选择控件。主窗口固定使用 Dark Aqua 外观，文字使用语义色；侧栏选中项、选择卡、分组面板和选项浮层用原生 `NSVisualEffectView` 玻璃材质。
- 模型、麦克风、识别语言和中文输出由带图标与当前值的自定义选择卡打开暗色 `NSPopover`。浮层用左侧当前值摘要、右侧两列选项卡展示选择状态；模型下载/加载仍保留独立动作入口。选项走原控制器已有的模型、设备和语言设置方法。不要退回标准 `NSPopUpButton` 或普通单列菜单。
- 玻璃不覆盖长文本或录音浮窗；权限、快捷键、术语表、听写记录、更新与诊断入口仍在主窗口中。

## 主窗口布局约定（2026-12-30 重排）

用户指出侧栏只有第一项有选中框、页面内部布局混乱，重排时固化以下规则：

- 尺寸与配色令牌集中在 `ui/dashboard_window.py` 顶部（窗口 880×620、侧栏 204、内容列 624、卡片间距 14、行高、`ACCENT`/`CARD_FILL`/`HAIRLINE` 等）。页面用 `_CardStack` 自上而下取卡片矩形，不要在新代码里手写绝对 y 坐标。
- 选中框、悬浮底和胶囊背景一律由 `_register_chrome` + `_set_chrome_mode`/`_repaint_chrome` 在状态变化时重画。**不要在构建时按索引把颜色写死**：那正是旧实现里只有第一行显示选中框的原因。
- 悬停由 tracking area 回调窗口的 `mouseEntered:`/`mouseExited:`；选中态优先于悬停态，未注册的视图收到回调直接忽略。
- 分隔线用 `_add_separator` 画的 1pt 自绘 hairline，不要用 `NSBox` 分隔符——它在玻璃卡片上几乎看不见。
- 行内右侧动作统一走 `_chip`（quiet/primary）；一行放多个按钮时游标必须按按钮宽度递增，否则按钮会重叠。
- 图标加文字统一由 `_text_with_symbol` 手工排版：先 `sizeToFit` 量文字宽度，再把“图标 + 7pt 间距 + 文字”整组居中（左对齐场景从左边起排）。**不要用 `NSButton` 自带的 image + title**：它把图标钉在前边缘、标题单独居中，中间会裂开一大段空白。chip 的可见文字和图标不在按钮上，改文案要走 `_set_chip_title`（`refresh` 里的“暂停监听/恢复监听”、“更改…/取消”就是例子）。
- 权限行右侧是一个状态胶囊（状态点 + 文案 + 可点动作），不再并排放“已允许”文字和按钮两份信息。
- `tests/test_dashboard_layout.py` 钉住：四页能构建、子视图不越出内容列、切页时选中框跟着移动、悬停回调不报错。改布局后先跑这个测试再启 DEV。

## 手感层（2026-12-31，按 apple-design 重做交互反馈）

参考 [emilkowalski/skills](https://github.com/emilkowalski/skills) 的 `apple-design` skill（WWDC《Designing Fluid Interfaces》《The Details of UI Typography》的 Web 翻译）。它是 Web 向的，本项目只取能落到 AppKit 的原则；CSS/Pointer Events 那部分代码不搬。共用原语和令牌在 `ui/motion.py`，单测见 `tests/test_motion.py`。

- **反馈发生在按下那一刻。** 每种自绘控件都有 `pressed` 态，优先级 pressed > selected > hover > normal。透明无边框 `NSButton` 不会自己画按下状态，所以用 `NSEvent.addLocalMonitorForEventsMatchingMask_handler_` 的本地监听反查指针下的控件，只重画、不拦截事件；按住后拖出控件即取消。浮层自成一个窗口，坐标必须按事件自己的 `event.window()` 换算。
- **选中竖条只有一条**（`_nav_indicator`），在行间用 spring 滑动，不再每行一条 `setHidden` 切换。它必须在行背景之后加入侧栏，否则选中态填充会盖住它；起点直接用第一行的 `bar_y`，否则首次显示会多一段滑动。
- **动画从当前呈现值起算**：`ui/motion.py` 读 `layer.presentationLayer()`，模型值（frame/alpha）先落地再挂动画，动画被打断或丢失时控件仍停在正确位置。切页是“下方 8pt 浮入 + 淡入”，只偏移渲染层，布局 frame 不变。
- **spring 默认临界阻尼不回弹**：apple-design 给的是 damping ratio + response，`CASpringAnimation` 要物理系数，按 `c = 2ζ√(km)`、`ω₀ = 5.5/response` 换算。只有带惯性的手势才用 `MOMENTUM_DAMPING`。
- **系统辅助设置要降级播放**，且每次都现读不缓存：减弱动态效果去掉滑动和 spring，只留 `FADE_REDUCED` 的短交叉淡入；降低透明度把玻璃面做实（`motion.surface` 抬 alpha）；增强对比度只提亮**已存在**的描边，`BARE` 描边必须保持 0 宽。
- **字距按字号走**：`TRACKING_DISPLAY`（21pt 页面标题）、`TRACKING_TITLE`（16pt 侧栏标题）收紧，`TRACKING_KICKER`（9-10pt 小标签）放松，正文接近 0。改字距要走 `_set_text`/`_track`：`setStringValue_` 会把属性串换回默认字距。
- **不叠半透明**：浮层本身是玻璃面，里面的选项卡改成实色底板，不再铺浅色半透明（文字会在变化背景上失去可读性）。浮层竖线也走 `_add_separator` 那种自绘 hairline，不用 `NSBox`。
- 浮层控件是 transient chrome，每次 `openChoice_` 前从 `_chrome_styles`/`_chrome_modes`/`_chrome_painted` 清掉，否则每次打开都 leaks 一批已销毁窗口的控件。

2026-12-31 已在真实 DEV App 中验收：四个页面能切换、选中竖条落到正确行、本地鼠标监听确实收到 leftMouseDown/Up（AXPress 走的是无障碍动作，不产生鼠标事件，验证按下反馈要用坐标点击）。

## 共用界面语言（2026-12-31 抽出）

三个界面（主窗口、统计面板、录音胶囊）现在共用同一套定义，改配色只改一个地方：

- `ui/theme.py`：配色、材质、字距、窗口外观的**唯一定义处**。窗口的 Dark Aqua 和底色
  过 `theme.style_window(window, title)`；派生 hover/pressed 用 `theme.lighten`。
- `ui/motion.py`：手感层（spring、可打断动画、系统辅助设置降级）。
- `ui/chrome.py`：`ChromeKit` 混入类，提供 `_label`/`_card`/`_chip`/`_row`/`_chrome`、
  字距标签和按下反馈；`CardStack` 自上而下发放卡片矩形。

用法上的硬约束：**ObjC 会调用的 selector 必须写在控制器自己类体里**。PyObjC 只为
ObjC 子类直接定义的方法生成 selector，混入类里的 `mouseEntered:` 不会被导出，所以两个
窗口各自保留两行转发：

```python
class StatsWindowController(NSObject, ChromeKit):
    def mouseEntered_(self, sender):
        self._chrome_entered(sender)
```

录音胶囊**不用** `ChromeKit`：它没有 `app._logger`，控件也都是自绘图层。

## 参考

- Apple [Materials HIG](https://developer.apple.com/design/human-interface-guidelines/materials)：Liquid Glass 用于导航和控制层，不铺满内容层。
- [emilkowalski/skills](https://github.com/emilkowalski/skills) 的 `apple-design` skill：本次手感层和字距规则的来源（Web 向，只取原则）。
- Apple [NSGlassEffectView](https://developer.apple.com/documentation/appkit/nsglasseffectview)：AppKit 26 起提供的动态玻璃容器。
- GitHub [ShortcutRecorder](https://github.com/Kentzo/ShortcutRecorder)：参考其把快捷键录制控件、快捷键数据和 key-up/key-down 全局动作分开的方式。本项目保留当前 PyObjC/pynput 架构，不引入其 Objective-C 框架依赖。
