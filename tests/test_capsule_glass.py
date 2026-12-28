"""录音胶囊回归：固定浅色半透明皮肤，不依赖系统外观材质。"""
import AppKit

import ui.overlay_window as ov


def test_capsule_geometry_grown_for_glass():
    assert ov._WIDTH == 172
    assert ov._HEIGHT == 40


def test_capsule_uses_fixed_layer_backed_skin():
    app = ov.RecordingOverlay.alloc().init()
    try:
        background = app._panel.contentView()
        assert isinstance(background, AppKit.NSView)
        assert not isinstance(background, AppKit.NSGlassEffectView)
        assert background.wantsLayer()
        assert background.layer().cornerRadius() == ov._HEIGHT / 2
        content = background.subviews()[0]
        assert len(content.subviews()) == 4
    finally:
        try:
            app.hide()
        except Exception:
            pass


def test_no_self_drawn_backdrop_pipeline():
    assert not hasattr(ov, "_BackdropBlurView")
    assert not hasattr(ov, "_GlassSkin")
    assert not hasattr(ov.RecordingOverlay, "_updateBackdrop")


def test_capsule_layout_derived_from_size():
    layout = ov.capsule_layout(ov._WIDTH, ov._HEIGHT)
    assert layout.dot.x >= 12
    assert layout.label.x > layout.dot.x + layout.dot.w
    assert layout.wave.x > layout.label.x + layout.label.w
    assert layout.wave.x + layout.wave.w <= ov._WIDTH - 12
    assert layout.status.w == ov._WIDTH - 24


def test_tick_rate_unchanged():
    assert abs(ov._TICK_INTERVAL - 1.0 / 60.0) < 1e-9
