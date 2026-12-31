"""手感层单测：spring 参数换算、可打断动画和系统辅助设置降级。"""

import AppKit
import pytest

from ui import motion


def _layer_backed_view(rect=(0, 0, 40, 20)):
    view = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(*rect))
    view.setWantsLayer_(True)
    return view


def test_default_spring_is_critically_damped():
    """apple-design 默认临界阻尼：不回弹；只有带惯性的手势才给回弹。"""
    calm = motion.spring("position", (0, 0), (10, 0))
    flick = motion.spring("position", (0, 0), (10, 0),
                          damping_ratio=motion.MOMENTUM_DAMPING)
    assert calm.keyPath() == "position"
    assert calm.damping() > flick.damping()
    # CASpringAnimation 要物理系数 c = 2ζ√(km)，不是比率本身。
    expected = 2.0 * motion.DAMPING * (calm.stiffness() * calm.mass()) ** 0.5
    assert calm.damping() == pytest.approx(expected)


def test_response_maps_to_stiffness():
    """response 越小越跟手：刚度随 1/response² 增长。"""
    slow = motion.spring("position", (0, 0), (10, 0), response=0.5)
    fast = motion.spring("position", (0, 0), (10, 0), response=0.2)
    assert fast.stiffness() > slow.stiffness()
    assert fast.settlingDuration() < slow.settlingDuration()


def test_slide_lands_the_model_frame_and_animates_the_render():
    """模型 frame 立即到位，动画只负责渲染；动画丢了也不会错位。"""
    view = _layer_backed_view()
    target = AppKit.NSMakeRect(20, 60, 40, 20)
    motion.slide(view, target)
    assert view.frame().origin.y == 60
    assert "cmdtalk-slide" in (view.layer().animationKeys() or ())


def test_slide_from_an_explicit_offset_keeps_the_frame():
    """浮入只偏移渲染层，布局 frame 始终是正确值。"""
    view = _layer_backed_view((10, 24, 624, 480))
    motion.lift(view, view.frame(), offset=(0.0, -8.0))
    assert view.frame().origin == (10, 24)
    assert "cmdtalk-slide" in (view.layer().animationKeys() or ())


def test_fade_in_starts_from_one_and_is_skipped_when_already_visible():
    view = _layer_backed_view()
    motion.fade_in(view)
    assert view.alphaValue() == 1.0
    assert view.layer().animationKeys() is None

    view.setAlphaValue_(0.0)
    motion.fade_in(view)
    assert view.alphaValue() == 1.0
    assert "cmdtalk-fade" in (view.layer().animationKeys() or ())


def test_surface_solidifies_and_deepens():
    """降低透明度把面做实；增强对比度只提亮已有描边。"""
    fill = (1.0, 1.0, 1.0, 0.05)
    bare = (0.0, 0.0, 0.0, 0.0)
    assert motion.surface(fill, bare) == (fill, bare)

    bumped_fill, bumped_border = motion.surface(fill, (1.0, 1.0, 1.0, 0.11))
    assert bumped_fill[3] == 0.05
    assert bumped_border[3] == 0.11

    monkey = _Prefs(reduce_transparency=True)
    original = motion.preferences
    motion.preferences = lambda: monkey
    try:
        solid, untouched = motion.surface(fill, (1.0, 1.0, 1.0, 0.11))
        assert solid[3] == 0.19
        assert untouched[3] == 0.11
        assert motion.surface((0.22, 0.80, 0.84), bare)[0][3] == 1.0
    finally:
        motion.preferences = original

    motion.preferences = lambda: _Prefs(increase_contrast=True)
    try:
        _, loud = motion.surface(fill, (1.0, 1.0, 1.0, 0.11))
        assert loud[3] == 0.33
        assert motion.surface(fill, bare)[1][3] == 0.0
    finally:
        motion.preferences = original


class _Prefs:
    def __init__(self, reduce_motion=False, reduce_transparency=False,
                 increase_contrast=False):
        self.reduce_motion = reduce_motion
        self.reduce_transparency = reduce_transparency
        self.increase_contrast = increase_contrast


def test_preferences_read_the_workspace_live():
    """用户在系统设置里改完就要生效，所以每次都现读，不缓存。"""
    prefs = motion.preferences()
    assert isinstance(prefs.reduce_motion, bool)
    assert isinstance(prefs.reduce_transparency, bool)
    assert isinstance(prefs.increase_contrast, bool)