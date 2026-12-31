# 浮窗材质实验与当前样式

## 历史实验

曾尝试 `NSGlassEffectView` 和不同的内容嵌入方式。探针记录一度显示材质可用，
但真实 app 进程验收结论是系统材质不可用；探针结果不作为当前实现依据。

## 当前外观（2026-12-31 改为深色，与主窗口统一）

用户要求在 apple-design 重做主窗口后，把剩下三个界面也按同一风格重构。录音胶囊
从 2026-12-17 的瓷白底 + 深色文字改成**固定深色底 + 浅色文字**，令牌集中在
`ui/theme.py` 的 `PILL_*`，不在 `ui/overlay_window.py` 里再写颜色。

- 结构没改：仍是单行胶囊，取消键 → 44px 波形区 → 预览文字 → 计时 → 确认键；
  无锚点时宽度 `min(440px, 屏幕可用宽度 - 32px)`，高 40px，圆角 20px。
- 底色 `theme.PILL_FILL`，描边 `PILL_BORDER`（亮描边帮助从深色桌面分离），
  柔和投影 opacity 0.18 → 0.35。确认键用强调色 `PILL_CONFIRM_FILL` 加深色勾；
  转写等待态换成 `PILL_DISABLED` 哑光底加次级图标。
- panel 固定 Dark Aqua：胶囊内部全是固定色，不固定外观会让转写进度圈反色。
- 仍然是自绘不透明底板，**没有**启用系统材质；`tests/test_capsule_glass.py` 继续钉住
  “layer-backed 自绘皮肤、不是 NSGlassEffectView、几何不变”。
- 动画：show/hide 仍是 180ms ease-out（出场下移 6px）；系统开“减弱动态效果”时
  `ui/motion.py` 的偏好为真，直接就位不滑动不淡入。
- 波形、红点、预览渐隐和 generation 防护都未改动。

### 待验收

2026-12-31 改完时用户屏幕已锁定，**深色胶囊还没有在真实 app 里看过**。下一次唤醒后
需要：录一段音看录音态（波形、计时、强调色确认键），松键看结果态，再在浅色和深色
桌面背景下各看一次分离度。验收通过前不要把这一条当成已确认的样式。

历史瓷白版本（2026-12-17）：底色 `#F7F7F5`、深色文字图标、细灰描边，依据是用户提供的
截图与 ORCA `DictationPill` 源码。如果需要退回，只改 `ui/theme.py` 的 `PILL_*` 五个令牌。

对应 ORCA 源码：[`DictationPillShell`](https://github.com/stablyai/orca/blob/main/src/renderer/src/components/dictation/DictationPillShell.tsx)、[`DictationIndicator`](https://github.com/stablyai/orca/blob/main/src/renderer/src/components/dictation/DictationIndicator.tsx)、[`DictationGrapes`](https://github.com/stablyai/orca/blob/main/src/renderer/src/components/dictation/DictationGrapes.tsx)。

## 维护注意

- 当前深色胶囊由 `ui/overlay_window.py` 自绘，颜色一律取 `ui/theme.py`；外观改动仍需在真实 DEV App 中验收。
- 胶囊不用 `ui/chrome.ChromeKit`：它没有 `app._logger`，取消键和确认键是 24px 图标键，
  自己管理状态更直接。
