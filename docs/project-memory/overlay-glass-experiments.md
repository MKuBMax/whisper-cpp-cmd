# 浮窗材质实验与当前样式

## 历史实验

曾尝试 `NSGlassEffectView` 和不同的内容嵌入方式。探针记录一度显示材质可用，
但真实 app 进程验收结论是系统材质不可用；探针结果不作为当前实现依据。

## 当前外观

2026-12-17 初版按用户提供的截图及 ORCA `DictationPill` 源码调整录音浮窗。经用户
反馈后选择 A 方案微调：保留原胶囊尺寸和控件布局，使用固定瓷白配色，并以五根波形条
替换九颗点。上面的 `NSGlassEffectView` 结论保留为历史验收记录，不描述当前录音胶囊。

- 无锚点时胶囊宽度为 `min(440px, 屏幕可用宽度 - 32px)`，高度 40px，圆角 20px。
- 继续使用单行布局：取消键、44px 波形区、弹性预览文字、36px 计时和确认键；胶囊高度和控件密度保持原样。
- 预览文字靠右，超出时左侧渐隐，保持最新文字可见；无文字时显示 muted 状态提示。
- 底色固定为瓷白 `#F7F7F5`，文字和图标使用固定深色，不使用随系统外观变化的语义颜色；细灰描边与柔和投影帮助其在深色桌面上分离。
- 五根短波形条保留 44px 布局槽位，分别对应最近 180ms 音频里的五段 RMS，并平滑追随每段电平；录音点为红色，确认键为黑底白勾。
- 使用自绘固定色底板，不启用系统材质。底板为不透明填充，确保桌面主题和背景不改变胶囊底色；动画为 180ms ease-out，出现时从下方 6px 移入。
- 外观改动仍需在 DEV 真机验收；探针通过不算数。

对应 ORCA 源码：[`DictationPillShell`](https://github.com/stablyai/orca/blob/main/src/renderer/src/components/dictation/DictationPillShell.tsx)、[`DictationIndicator`](https://github.com/stablyai/orca/blob/main/src/renderer/src/components/dictation/DictationIndicator.tsx)、[`DictationGrapes`](https://github.com/stablyai/orca/blob/main/src/renderer/src/components/dictation/DictationGrapes.tsx)。

## 维护注意

- 当前白色胶囊由 `ui/overlay_window.py` 自绘；外观改动仍需在真实 DEV App 中验收。
