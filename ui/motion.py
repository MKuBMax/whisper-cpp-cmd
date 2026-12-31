"""手感层：把 apple-design 的原则落到 AppKit。

原则来源是 [emilkowalski/skills](https://github.com/emilkowalski/skills) 里的
apple-design skill——它把 WWDC《Designing Fluid Interfaces》《The Details of UI
Typography》翻译成了 Web API。本项目是原生 AppKit，只取能直接落地的四条：

1. 反馈发生在按下那一刻，不等松手（pressed 态由调用方绘制）。
2. 动画从**当前呈现值**起算，随时能被下一次输入打断，不会跳到目标值再重播。
3. 用户能碰到的东西用 spring；默认临界阻尼不回弹，只有带惯性的手势才给回弹。
4. 系统打开“减弱动态效果 / 降低透明度 / 增强对比度”时降级播放，而不是照原样动画。

这里只放跨窗口复用的原语和令牌；具体哪个控件怎么动仍写在界面代码里。
"""
from __future__ import annotations

import math

import AppKit
import Quartz
from Foundation import NSValue

# apple-design 的默认手感：临界阻尼（不回弹）、0.3-0.4s 响应。
RESPONSE = 0.34
DAMPING = 1.0
# 只有手势本身带惯性（甩动、拖拽释放）时才允许的回弹。
MOMENTUM_DAMPING = 0.8
FADE = 0.16
# 减弱动态效果时保留的短交叉淡入：只留有助于理解的透明度变化。
FADE_REDUCED = 0.12
PAGE_LIFT = 8.0

SLIDE_KEY = "cmdtalk-slide"
FADE_KEY = "cmdtalk-fade"

# 临界阻尼阶跃响应在 t = 5.5/ω₀ 时到达约 98%，用它把 apple-design 的
# “damping ratio + response”换算成 CASpringAnimation 的物理参数。
_SETTLE_OVER_OMEGA = 5.5


class Preferences:
    """系统辅助设置快照。每次调用 ``preferences()`` 都现读，用户在系统设置里
    改完不需要重启 App；调用方不要把这个快照长期缓存。"""

    def __init__(self, workspace):
        self.reduce_motion = bool(workspace.accessibilityDisplayShouldReduceMotion())
        self.reduce_transparency = bool(workspace.accessibilityDisplayShouldReduceTransparency())
        self.increase_contrast = bool(workspace.accessibilityDisplayShouldIncreaseContrast())


def preferences() -> Preferences:
    return Preferences(AppKit.NSWorkspace.sharedWorkspace())


def _alpha(color):
    """配色令牌允许 (r, g, b) 和 (r, g, b, a) 两种写法。"""
    return color[3] if len(color) > 3 else 1.0


def surface(fill, border):
    """降低透明度时把玻璃面做实，增强对比度时把已有描边提亮。

    只在描边本来就存在时加对比度：``BARE`` 描边要保持 0 宽，否则自绘的行背景
    会在离开悬停后留下一圈边。
    """
    prefs = preferences()
    if prefs.reduce_transparency and _alpha(fill) > 0:
        fill = (fill[0], fill[1], fill[2], min(1.0, _alpha(fill) + 0.14))
    if prefs.increase_contrast and _alpha(border) > 0:
        border = (border[0], border[1], border[2], min(1.0, _alpha(border) + 0.22))
    return fill, border


def _presentation(layer):
    """有动画在跑时读呈现层，否则读模型层——这是“从当前值起算”的依据。"""
    presented = layer.presentationLayer()
    return presented if presented is not None else layer


def _point(value):
    return (float(value.x), float(value.y))


def _anchor_position(layer, rect):
    anchor_x, anchor_y = layer.anchorPoint()
    size = layer.bounds().size
    return (rect.origin.x + rect.size.width * anchor_x,
            rect.origin.y + rect.size.height * anchor_y)


def spring(key_path, start, end, damping_ratio=DAMPING, response=RESPONSE):
    """按 apple-design 的 damping ratio + response 造一个 spring 动画。

    CASpringAnimation 要的是物理系数，不是比率：c = 2ζ√(km)。
    """
    omega = _SETTLE_OVER_OMEGA / response
    mass = 1.0
    stiffness = mass * omega * omega
    animation = Quartz.CASpringAnimation.animationWithKeyPath_(key_path)
    animation.setFromValue_(NSValue.valueWithPoint_(start))
    animation.setToValue_(NSValue.valueWithPoint_(end))
    animation.setMass_(mass)
    animation.setStiffness_(stiffness)
    animation.setDamping_(2.0 * damping_ratio * math.sqrt(stiffness * mass))
    return animation


def slide(view, rect, start=None, damping_ratio=DAMPING, response=RESPONSE,
          key=SLIDE_KEY):
    """把视图弹到 ``rect``。

    模型 frame 先落地，动画只负责渲染：动画被打断或丢失时视图仍停在正确位置。
    ``start`` 缺省取当前呈现位置，所以中途改目标不会先跳回上一个目标。
    """
    layer = view.layer()
    end = _anchor_position(layer, rect)
    origin = _point(_presentation(layer).position()) if start is None else tuple(start)
    view.setFrame_(rect)
    if origin == end:
        return
    layer.addAnimation_forKey_(spring("position", origin, end, damping_ratio, response), key)


def lift(view, rect, offset=(0.0, -PAGE_LIFT), response=RESPONSE, key=SLIDE_KEY):
    """从偏移处浮入 ``rect``：只有渲染层偏移，视图 frame 始终是正确的布局值。"""
    layer = view.layer()
    end = _anchor_position(layer, rect)
    view.setFrame_(rect)
    layer.addAnimation_forKey_(
        spring("position", (end[0] + offset[0], end[1] + offset[1]), end,
               DAMPING, response), key)


def fade_in(view, duration=FADE, key=FADE_KEY):
    """不透明度淡入到 1；起点取当前呈现值，重复触发不会闪回 0。"""
    layer = view.layer()
    start = float(_presentation(layer).opacity())
    view.setAlphaValue_(1.0)
    if abs(start - 1.0) < 0.01:
        return
    animation = Quartz.CABasicAnimation.animationWithKeyPath_("opacity")
    animation.setFromValue_(start)
    animation.setToValue_(1.0)
    animation.setDuration_(duration)
    animation.setTimingFunction_(
        Quartz.CAMediaTimingFunction.functionWithName_(
            Quartz.kCAMediaTimingFunctionEaseOut))
    layer.addAnimation_forKey_(animation, key)