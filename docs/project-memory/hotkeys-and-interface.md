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

## 参考

- Apple [Materials HIG](https://developer.apple.com/design/human-interface-guidelines/materials)：Liquid Glass 用于导航和控制层，不铺满内容层。
- Apple [NSGlassEffectView](https://developer.apple.com/documentation/appkit/nsglasseffectview)：AppKit 26 起提供的动态玻璃容器。
- GitHub [ShortcutRecorder](https://github.com/Kentzo/ShortcutRecorder)：参考其把快捷键录制控件、快捷键数据和 key-up/key-down 全局动作分开的方式。本项目保留当前 PyObjC/pynput 架构，不引入其 Objective-C 框架依赖。
