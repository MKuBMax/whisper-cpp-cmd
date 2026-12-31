#!/usr/bin/env python3
"""
录音浮窗 - 固定深色表面的本地听写胶囊

- 无边框、非激活（不抢焦点）、高 window level（盖过全屏应用）
- 外观为 40px 高、最大宽度 440px 的单行胶囊，含取消键/五根波形条/预览文字/计时/圆形确认键。
- 固定深色底与浅色文字图标（取自 `ui.theme` 的 PILL_* 令牌，与主窗口同一套语言），
  不随 macOS 深浅外观改变；用亮描边和柔和投影适配各种桌面背景。
- AX 可读插入点时，胶囊显示在光标旁；AX 不公开焦点时，仅在内存中比较前台窗口截图的像素变化来寻找闪烁光标，不做 OCR、不保存截图。
- 预览文字右对齐并在左侧渐隐，保留最新文字；空预览显示 muted 状态文案。
- show/hide 带 ease-out 淡入淡出（出场轻微下移 6px）；系统开“减弱动态效果”时直接就位
- 五根波形条随实时电平平滑变化
- 60Hz 刷新：从 audio_source 读 RMS 算电平 + 累计录音时长

命名约定：以 `_` 结尾的方法 = ObjC selector（tick:/setLevel:/_finishHide: 等，由
NSTimer/performSelector/Cocoa 调用）；其余内部辅助方法用驼峰、不以 `_` 结尾，
避免被 PyObjC 误解析为 selector。
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from typing import Callable, NamedTuple, Optional

import AppKit
import ApplicationServices
import CoreFoundation
import Quartz

import objc
from Foundation import NSObject, NSMakeRect, NSMakeSize, NSColor
from Quartz import (
    CAMediaTimingFunction, CABasicAnimation, CGColorCreateGenericRGB,
    CAGradientLayer,
)

from ui import motion, theme


logger = logging.getLogger(__name__)

_WIDTH = 172
_HEIGHT = 40  # 胶囊：圆角等于半高
_PILL_WIDTH = 440
_PILL_HEIGHT = 40
_SCREEN_GUTTER = 16
_MARGIN_BOTTOM = 12  # 底部停靠边距
_TICK_INTERVAL = 1.0 / 60.0  # UI 刷新间隔（60fps）

# 柔和投影帮助深色胶囊从各种桌面背景上分离。
_LEGIBILITY_SHADOW_CG = CGColorCreateGenericRGB(0.0, 0.0, 0.0, 1.0)
_LEGIBILITY_SHADOW_OPACITY = 0.55
_LEGIBILITY_SHADOW_RADIUS = 2.5
_LEGIBILITY_SHADOW_OFFSET = (0.0, -1.0)
# 文字与图标用固定浅色，取自共用调色板，不随系统外观变化。
_FIXED_INK_PRIMARY = theme.tint(theme.PILL_INK)
_FIXED_INK_SECONDARY = theme.tint(theme.PILL_INK_SECONDARY)
_PILL_SURFACE = theme.cg(theme.PILL_FILL)
_PILL_EDGE = theme.cg(theme.PILL_BORDER)
_PILL_CONFIRM = theme.cg(theme.PILL_CONFIRM_FILL)
_PILL_CONFIRM_INK = theme.tint(theme.PILL_CONFIRM_INK)
# 转写等待态：确认键转成哑光底加次级图标，表示暂不可点。
_PILL_DISABLED = theme.cg(theme.lighten(theme.PILL_FILL, 0.14))

# show/hide 动画
_EASE_OUT = CAMediaTimingFunction.functionWithName_("easeOut")
_EASE_IN_OUT = CAMediaTimingFunction.functionWithName_("easeInEaseOut")
_SHOW_DURATION = 0.18
_HIDE_DURATION = 0.18
_HIDE_FINISH_DELAY = 0.20  # 略大于 _HIDE_DURATION，确保 alpha 已落 0 再 orderOut
_SHOW_LIFT = 6.0  # 出场起点相对 home 下移量（动画时上浮）

# 跟随鼠标：浮窗定位在鼠标上方（底部距鼠标光标高度），避免遮挡鼠标所指内容
_FOLLOW_GAP = 16
_CARET_GAP = 12
_AX_QUERY_TIMEOUT = 0.05
_AX_TREE_NODE_LIMIT = 18
_AX_TREE_DEPTH_LIMIT = 5
_ORCA_BUNDLE_ID = "com.stablyai.orca"
_ORCA_DEV_BUNDLE_ID = "com.stablyai.orca.dev"
_ORCA_DEV_BUNDLE_PREFIX = "com.stablyai.orca.dev."
_ORCA_AX_MANUAL_ACCESSIBILITY = "AXManualAccessibility"
_ORCA_AX_QUERY_TIMEOUT = 0.25
_ORCA_AX_TREE_QUERY_TIMEOUT = 0.05
_ORCA_AX_TREE_NODE_LIMIT = 128
_ORCA_AX_TREE_DEPTH_LIMIT = 10
_ORCA_AX_SETTLE_SECONDS = 2.5
_ORCA_AX_REFRESH_SECONDS = 30.0
_ORCA_AX_POLL_INTERVAL = 0.12
_VISUAL_CARET_SAMPLE_COUNT = 11
_VISUAL_CARET_SAMPLE_INTERVAL = 0.08

# 录制红点（呼吸脉冲表示录音中）
_DOT_SIZE = 6.0
_DOT_RED = theme.PILL_DOT

# 红点呼吸
_BREATH_KEY = "breath"
_BREATH_DURATION = 1.2
_BREATH_DIM = 0.35

# 五根短波形条保留原 44px 布局宽度，分别显示最近音频的五个时间片。
_WAVE_WIDTH = 44.0
_WAVE_BAR_COUNT = 5
_WAVE_BAR_WIDTH = 3.0
_WAVE_BAR_GAP = 4.0
_WAVE_BAR_MIN_HEIGHT = 2.5
_WAVE_BAR_MAX_HEIGHT = 22.0

# 电平 -> 柱高映射：对数区间覆盖安静近讲音量，同时保留静音余量。
_LEVEL_DB_FLOOR = -55.0  # rms≈0.0018，底噪及以下归零
_LEVEL_DB_CEIL = -20.0  # rms=0.1，强近讲声音接近顶满

# 电平平滑时间常数（attack 快上、decay 慢下）
_ATTACK_TAU = 0.05
_DECAY_TAU = 0.14


def rms_to_bar_level(rms: float) -> float:
    """RMS -> 0..1 柱高显示电平（dB 对数域映射）。

    取 -55dB 到 -20dB 以覆盖安静近讲；0.7 次方抬高中低电平的可见变化。
    """
    if rms <= 0.0:
        return 0.0
    db = 20.0 * math.log10(rms)
    norm = (db - _LEVEL_DB_FLOOR) / (_LEVEL_DB_CEIL - _LEVEL_DB_FLOOR)
    norm = 0.0 if norm < 0.0 else (1.0 if norm > 1.0 else norm)
    return norm ** 0.7


def follow_frame(mouse_x, mouse_y, gap, width, height, screens):
    """计算「跟随鼠标」浮窗左下角全局坐标 (left, bottom)。

    纯函数（不碰 Cocoa 类型），便于单测。screens 为可迭代元组序列：
    (fx, fy, fw, fh, vfx, vfy, vfw, vfh)，前 4 个=full frame 找鼠标所在屏，
    后 4 个=visibleFrame 用来夹紧（避开 Dock/菜单栏）。浮窗定位在鼠标上方居中。
    """
    # 选 full frame 包含鼠标点的屏幕，无则取第 0 个
    target = None
    screens = list(screens)
    for s in screens:
        fx, fy, fw, fh = s[0], s[1], s[2], s[3]
        if fx <= mouse_x <= fx + fw and fy <= mouse_y <= fy + fh:
            target = s
            break
    if target is None and screens:
        target = screens[0]
    if target is None:
        # 无任何屏幕信息：以鼠标点为基准不夹紧
        return (mouse_x - width / 2.0, mouse_y + gap)

    vfx, vfy, vfw, vfh = target[4], target[5], target[6], target[7]
    desired_left = mouse_x - width / 2.0
    desired_bottom = mouse_y + gap
    # 仅当浮窗小于可见区才夹紧；否则贴可见区左下角（避免 min>max 反转）
    if width <= vfw:
        left = min(max(desired_left, vfx), vfx + vfw - width)
    else:
        left = vfx
    if height <= vfh:
        bottom = min(max(desired_bottom, vfy), vfy + vfh - height)
    else:
        bottom = vfy
    return (left, bottom)


def caret_overlay_frame(caret_x, caret_bottom, caret_height, gap, width, height, screens):
    """将胶囊放在插入点右下方；空间不足时翻转或夹紧到可见屏幕内。"""
    center_y = caret_bottom + caret_height / 2.0
    screens = list(screens)
    target = None
    for screen in screens:
        fx, fy, fw, fh = screen[:4]
        if fx <= caret_x <= fx + fw and fy <= center_y <= fy + fh:
            target = screen
            break
    if target is None:
        return None if screens else (caret_x + gap, caret_bottom - gap - height)

    vfx, vfy, vfw, vfh = target[4:8]
    right_left = caret_x + gap
    left_left = caret_x - gap - width
    right_room = vfx + vfw - right_left
    left_room = caret_x - gap - vfx
    if width > vfw:
        left = vfx
    elif right_room >= width:
        left = right_left
    elif left_room >= width:
        left = left_left
    else:
        desired_left = right_left if right_room >= left_room else left_left
        left = min(max(desired_left, vfx), vfx + vfw - width)

    if height > vfh:
        bottom = vfy
    else:
        # AppKit 的 Y 轴向上：把胶囊顶部留在光标底边下方，避免压住光标
        # 所在的文字；屏幕底部空间不足时优先翻到文字上方。
        screen_top = vfy + vfh
        below_room = max(0.0, caret_bottom - gap - vfy)
        above_room = max(0.0, screen_top - caret_bottom - caret_height - gap)
        if below_room >= height:
            bottom = caret_bottom - gap - height
        elif above_room >= height:
            bottom = caret_bottom + caret_height + gap
        elif below_room >= above_room:
            bottom = vfy
        else:
            bottom = screen_top - height
    return (left, bottom)


def _ax_copy_attribute(element, attribute):
    status, value = _ax_copy_attribute_result(element, attribute)
    return value if status == ApplicationServices.kAXErrorSuccess else None


def _ax_copy_attribute_result(element, attribute):
    status, value = ApplicationServices.AXUIElementCopyAttributeValue(
        element, attribute, None
    )
    return status, value


def _ax_array_items(value):
    """PyObjC returns NSArray proxies, which do not pass isinstance(list/tuple)."""
    if value is None or isinstance(value, (str, bytes)):
        return []
    try:
        return list(value)
    except (TypeError, ValueError):
        return []


def _is_orca_bundle_id(bundle_id):
    bundle_id = str(bundle_id or "")
    return (
        bundle_id == _ORCA_BUNDLE_ID
        or bundle_id == _ORCA_DEV_BUNDLE_ID
        or bundle_id.startswith(_ORCA_DEV_BUNDLE_PREFIX)
    )


def _ax_decode_value(value, value_type):
    if value is None or ApplicationServices.AXValueGetType(value) != value_type:
        return None
    ok, decoded = ApplicationServices.AXValueGetValue(value, value_type, None)
    return decoded if ok else None


def _ax_pair(value, first, second):
    try:
        return float(getattr(value, first)), float(getattr(value, second))
    except (AttributeError, TypeError, ValueError):
        try:
            return float(value[0]), float(value[1])
        except (IndexError, TypeError, ValueError):
            return None


def _valid_ax_caret(rect, field_rect):
    if rect is None:
        return False
    x, y, width, height = rect
    fx, fy, fw, fh = field_rect
    if not all(math.isfinite(value) for value in rect + field_rect):
        return False
    if width < 0 or width > 4 or height < 4 or height > 200:
        return False
    center_x = x + width / 2.0
    center_y = y + height / 2.0
    return (
        fx - 24 <= center_x <= fx + fw + 24
        and fy - 24 <= center_y <= fy + fh + 24
    )


class _CaretAnchor(NamedTuple):
    caret_rect: Optional[tuple]
    field_rect: tuple
    role: str
    source: str


def _ax_set_timeout(element, timeout=None):
    if element is not None:
        try:
            ApplicationServices.AXUIElementSetMessagingTimeout(
                element, _AX_QUERY_TIMEOUT if timeout is None else float(timeout)
            )
        except Exception:
            pass


def _ax_element_frame(element):
    position = _ax_decode_value(
        _ax_copy_attribute(element, ApplicationServices.kAXPositionAttribute),
        ApplicationServices.kAXValueCGPointType,
    )
    size = _ax_decode_value(
        _ax_copy_attribute(element, ApplicationServices.kAXSizeAttribute),
        ApplicationServices.kAXValueCGSizeType,
    )
    origin = _ax_pair(position, "x", "y")
    dimensions = _ax_pair(size, "width", "height")
    if origin is None or dimensions is None:
        return None
    rect = (*origin, *dimensions)
    if not all(math.isfinite(value) for value in rect):
        return None
    if rect[2] <= 0 or rect[3] <= 0 or rect[2] > 10000 or rect[3] > 5000:
        return None
    return rect


def _ax_rect_from_value(value):
    decoded = _ax_decode_value(value, ApplicationServices.kAXValueCGRectType)
    if decoded is None:
        return None
    origin = _ax_pair(decoded.origin, "x", "y")
    dimensions = _ax_pair(decoded.size, "width", "height")
    return (*origin, *dimensions) if origin is not None and dimensions is not None else None


def _ax_parameterized_rect(element, attribute, parameter):
    try:
        status, value = ApplicationServices.AXUIElementCopyParameterizedAttributeValue(
            element, attribute, parameter, None
        )
    except Exception:
        return None
    if status != ApplicationServices.kAXErrorSuccess:
        return None
    return _ax_rect_from_value(value)


def _ax_range_caret(element, field_rect):
    selected_range = _ax_copy_attribute(
        element, ApplicationServices.kAXSelectedTextRangeAttribute
    )
    decoded_range = _ax_decode_value(
        selected_range, ApplicationServices.kAXValueCFRangeType
    )
    if decoded_range is None:
        return None
    location, length = int(decoded_range[0]), int(decoded_range[1])
    if location < 0 or length < 0:
        return None
    caret_index = location + length
    caret_range = ApplicationServices.AXValueCreate(
        ApplicationServices.kAXValueCFRangeType,
        CoreFoundation.CFRange(caret_index, 0),
    )
    caret_rect = _ax_parameterized_rect(
        element, ApplicationServices.kAXBoundsForRangeParameterizedAttribute,
        caret_range,
    )
    if _valid_ax_caret(caret_rect, field_rect):
        return caret_rect, "range"

    # Some native controls return a zero or misplaced rectangle for an empty
    # range. The preceding glyph's bounds still identifies the insertion edge.
    if caret_index > 0:
        previous_range = ApplicationServices.AXValueCreate(
            ApplicationServices.kAXValueCFRangeType,
            CoreFoundation.CFRange(caret_index - 1, 1),
        )
        previous_rect = _ax_parameterized_rect(
            element, ApplicationServices.kAXBoundsForRangeParameterizedAttribute,
            previous_range,
        )
        if previous_rect is not None:
            edge_rect = (
                previous_rect[0] + previous_rect[2], previous_rect[1],
                1.0, previous_rect[3],
            )
            if _valid_ax_caret(edge_rect, field_rect):
                return edge_rect, "previous-glyph"
    return None


def _ax_text_marker_caret(element, field_rect):
    """Chromium/Electron path: their standard range bounds can be bogus."""
    marker_attribute = getattr(
        ApplicationServices, "kAXSelectedTextMarkerRangeAttribute",
        "AXSelectedTextMarkerRange",
    )
    bounds_attribute = getattr(
        ApplicationServices, "kAXBoundsForTextMarkerRangeParameterizedAttribute",
        "AXBoundsForTextMarkerRange",
    )
    status, marker_range = _ax_copy_attribute_result(element, marker_attribute)
    if status != ApplicationServices.kAXErrorSuccess or marker_range is None:
        return None
    rect = _ax_parameterized_rect(element, bounds_attribute, marker_range)
    if _valid_ax_caret(rect, field_rect):
        return rect
    return None


def _ax_is_editable_text(element):
    _ax_set_timeout(element)
    role = _ax_copy_attribute(element, ApplicationServices.kAXRoleAttribute)
    role_name = str(role) if role is not None else ""
    if role_name not in {"AXTextField", "AXTextArea", "AXComboBox"}:
        return False, role_name
    subrole = _ax_copy_attribute(element, ApplicationServices.kAXSubroleAttribute)
    if str(subrole) == str(ApplicationServices.kAXSecureTextFieldSubrole):
        return False, role_name
    return True, role_name


def _ax_find_editable_descendant(
    root, *, node_limit=None, depth_limit=None, timeout=None,
):
    """Find the focused editor when an app reports its window/container as focused."""
    if root is None:
        return None
    node_limit = _AX_TREE_NODE_LIMIT if node_limit is None else int(node_limit)
    depth_limit = _AX_TREE_DEPTH_LIMIT if depth_limit is None else int(depth_limit)
    queue = [(root, 0)]
    visited = []
    candidates = []
    while queue and len(visited) < node_limit:
        element, depth = queue.pop(0)
        if any(element == seen for seen in visited):
            continue
        visited.append(element)
        _ax_set_timeout(element, timeout)
        editable, role = _ax_is_editable_text(element)
        if editable:
            focused = _ax_copy_attribute(
                element, ApplicationServices.kAXFocusedAttribute
            )
            has_range = _ax_copy_attribute(
                element, ApplicationServices.kAXSelectedTextRangeAttribute
            ) is not None
            candidates.append((element, role, bool(focused), has_range))
            continue
        if depth >= depth_limit:
            continue
        children = _ax_copy_attribute(
            element, ApplicationServices.kAXChildrenAttribute
        )
        queue.extend(
            (child, depth + 1) for child in _ax_array_items(children)
            if child is not None
        )

    focused_candidates = [item for item in candidates if item[2]]
    if len(focused_candidates) == 1:
        return focused_candidates[0][0], focused_candidates[0][1]
    if not focused_candidates and len(candidates) == 1:
        return candidates[0][0], candidates[0][1]
    # Without a focused marker, a selected range narrows the candidates while
    # avoiding guesses among several inactive text fields in the same window.
    ranged_candidates = [item for item in candidates if item[3]]
    if len(ranged_candidates) == 1:
        return ranged_candidates[0][0], ranged_candidates[0][1]
    return None


def _ax_focused_web_text_container(element):
    """Chromium can expose its focused contenteditable as AXGroup/AXWebArea."""
    if element is None:
        return False, ""
    role = _ax_copy_attribute(element, ApplicationServices.kAXRoleAttribute)
    role_name = str(role) if role is not None else ""
    if role_name not in {"AXGroup", "AXWebArea"}:
        return False, role_name
    subrole = _ax_copy_attribute(element, ApplicationServices.kAXSubroleAttribute)
    if str(subrole) == str(ApplicationServices.kAXSecureTextFieldSubrole):
        return False, role_name
    selected_range = _ax_decode_value(
        _ax_copy_attribute(element, ApplicationServices.kAXSelectedTextRangeAttribute),
        ApplicationServices.kAXValueCFRangeType,
    )
    marker_attribute = getattr(
        ApplicationServices, "kAXSelectedTextMarkerRangeAttribute",
        "AXSelectedTextMarkerRange",
    )
    marker_range = _ax_copy_attribute(element, marker_attribute)
    if selected_range is not None or marker_range is not None:
        return True, role_name
    return False, role_name


def _ax_frontmost_text_element(expected_pid=None, *, expanded=False, log_failure=True):
    """Some apps have a focused window but leave AXFocusedUIElement empty."""
    try:
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        pid = int(app.processIdentifier())
        if expected_pid is not None and pid != int(expected_pid):
            return None
        bundle_id = str(app.bundleIdentifier() or "")
        is_orca = _is_orca_bundle_id(bundle_id)
        app_element = ApplicationServices.AXUIElementCreateApplication(
            pid
        )
        timeout = _ORCA_AX_QUERY_TIMEOUT if is_orca else None
        _ax_set_timeout(app_element, timeout)
        focused = _ax_copy_attribute(
            app_element, ApplicationServices.kAXFocusedUIElementAttribute
        )
        if focused is not None:
            editable, role = _ax_is_editable_text(focused)
            if not editable and expanded and is_orca:
                editable, role = _ax_focused_web_text_container(focused)
            if editable:
                return focused, role
        window = _ax_copy_attribute(
            app_element, ApplicationServices.kAXFocusedWindowAttribute
        )
        if window is None:
            windows = _ax_copy_attribute(
                app_element, ApplicationServices.kAXWindowsAttribute
            )
            windows = _ax_array_items(windows)
            if windows:
                window = windows[0]
        _ax_set_timeout(window, timeout)
        found = _ax_find_editable_descendant(
            window,
            node_limit=_ORCA_AX_TREE_NODE_LIMIT if expanded and is_orca else None,
            depth_limit=_ORCA_AX_TREE_DEPTH_LIMIT if expanded and is_orca else None,
            timeout=_ORCA_AX_TREE_QUERY_TIMEOUT if expanded and is_orca else timeout,
        )
        if found is None:
            if log_failure:
                logger.info("输入光标 AX 窗口树没有文本控件：pid=%s", pid)
            return None
        return found
    except Exception as exc:
        if log_failure:
            logger.info("输入光标 AX 前台窗口查询失败：%s", type(exc).__name__)
        return None


def _visual_caret_window_target():
    """Return frontmost app's largest normal window, without reading its title."""
    launch_token = 0.0
    try:
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        pid = int(app.processIdentifier())
        if pid == os.getpid():
            return None
        bundle_id = str(app.bundleIdentifier() or "")
        launch_date = app.launchDate()
        if launch_date is not None:
            launch_token = float(launch_date.timeIntervalSince1970())
        has_screen_capture = bool(Quartz.CGPreflightScreenCaptureAccess())
        if not has_screen_capture:
            logger.info("输入光标视觉定位不可用：当前进程未获屏幕录制授权")
            if not _is_orca_bundle_id(bundle_id):
                return None
        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID
        ) or []
        candidates = []
        for item in windows:
            if int(item.get(Quartz.kCGWindowOwnerPID, -1)) != pid:
                continue
            if int(item.get(Quartz.kCGWindowLayer, -1)) != 0:
                continue
            bounds = item.get(Quartz.kCGWindowBounds) or {}
            x, y = float(bounds.get("X", 0)), float(bounds.get("Y", 0))
            width = float(bounds.get("Width", 0))
            height = float(bounds.get("Height", 0))
            window_id = int(item.get(Quartz.kCGWindowNumber, 0))
            if window_id <= 0 or width < 200 or height < 120:
                continue
            candidates.append((width * height, window_id, (x, y, width, height)))
        if not candidates:
            if _is_orca_bundle_id(bundle_id):
                # AX caret lookup does not need Screen Recording permission.
                return pid, 0, None, bundle_id, launch_token
            logger.info("输入光标视觉定位未找到前台窗口：pid=%s", pid)
            return None
        # CGWindowList is front-to-back; for the same app, prefer its largest
        # normal window while keeping that order as the tie breaker.
        candidates.sort(key=lambda item: item[0], reverse=True)
        _area, window_id, bounds = candidates[0]
        return pid, window_id, bounds, bundle_id, launch_token
    except Exception as exc:
        if 'pid' in locals() and _is_orca_bundle_id(locals().get("bundle_id")):
            logger.info("ORCA 输入光标目标窗口查询失败：继续使用 AX：%s", type(exc).__name__)
            return int(pid), 0, None, str(bundle_id), launch_token
        logger.info("输入光标视觉定位窗口查询失败：%s", type(exc).__name__)
        return None


def _capture_window_pixels(window_id, bounds=None):
    try:
        if bounds is None:
            image = Quartz.CGWindowListCreateImage(
                Quartz.CGRectNull,
                Quartz.kCGWindowListOptionIncludingWindow,
                int(window_id),
                Quartz.kCGWindowImageBoundsIgnoreFraming
                | Quartz.kCGWindowImageNominalResolution,
            )
        else:
            # A caret can be drawn by the system insertion-indicator service,
            # outside the app's own window surface. Capture the composited
            # screen crop for this window so that separate caret layers appear.
            image = Quartz.CGWindowListCreateImage(
                Quartz.CGRectMake(*bounds),
                Quartz.kCGWindowListOptionOnScreenOnly,
                Quartz.kCGNullWindowID,
                Quartz.kCGWindowImageBoundsIgnoreFraming
                | Quartz.kCGWindowImageNominalResolution,
            )
        if image is None or Quartz.CGImageGetBitsPerPixel(image) != 32:
            return None
        width = int(Quartz.CGImageGetWidth(image))
        height = int(Quartz.CGImageGetHeight(image))
        row_bytes = int(Quartz.CGImageGetBytesPerRow(image))
        data = bytes(Quartz.CGDataProviderCopyData(
            Quartz.CGImageGetDataProvider(image)
        ))
        if width <= 0 or height <= 0 or len(data) < row_bytes * height:
            return None
        return width, height, row_bytes, data
    except Exception:
        return None


def _blinking_caret_candidate(previous, current, excluded_rect=None, window_bounds=None):
    """Find a narrow, tall pixel-difference run; never OCR or retain the image."""
    if previous is None or current is None:
        return None
    width, height, row_bytes, previous_data = previous
    cur_width, cur_height, cur_row_bytes, current_data = current
    if (width, height, row_bytes) != (cur_width, cur_height, cur_row_bytes):
        return None
    try:
        import numpy as np
        previous_pixels = np.frombuffer(previous_data, dtype=np.uint8).reshape(
            height, row_bytes
        )[:, :width * 4].reshape(height, width, 4)[:, :, :3].astype(np.int16)
        current_pixels = np.frombuffer(current_data, dtype=np.uint8).reshape(
            height, row_bytes
        )[:, :width * 4].reshape(height, width, 4)[:, :, :3].astype(np.int16)
        changed = np.max(np.abs(previous_pixels - current_pixels), axis=2) >= 80
        if excluded_rect is not None and window_bounds is not None:
            scale_x = width / window_bounds[2]
            scale_y = height / window_bounds[3]
            x0 = max(0, int((excluded_rect[0] - window_bounds[0]) * scale_x))
            y0 = max(0, int((excluded_rect[1] - window_bounds[1]) * scale_y))
            x1 = min(width, int(math.ceil(
                (excluded_rect[0] + excluded_rect[2] - window_bounds[0]) * scale_x
            )))
            y1 = min(height, int(math.ceil(
                (excluded_rect[1] + excluded_rect[3] - window_bounds[1]) * scale_y
            )))
            if x1 > x0 and y1 > y0:
                changed[y0:y1, x0:x1] = False
        x_candidates = np.flatnonzero(changed.sum(axis=0) >= 8)
    except Exception:
        return None

    lines = []
    for x in x_candidates:
        ys = np.flatnonzero(changed[:, x])
        if len(ys) > 64:
            continue
        start = prev_y = int(ys[0])
        for y in [int(value) for value in ys[1:]] + [height + 2]:
            if y <= prev_y + 2:
                prev_y = y
                continue
            run_height = prev_y - start + 1
            run_count = int(np.count_nonzero(changed[start:prev_y + 1, x]))
            if 8 <= run_height <= 64 and run_count >= 7:
                lines.append((int(x), start, prev_y, run_count))
            start = prev_y = y
    if not lines:
        return None

    # A Retina caret can occupy two or three adjacent columns. Merge only
    # overlapping vertical runs; unrelated text changes remain separate.
    lines.sort(key=lambda item: (item[1], item[0]))
    clusters = []
    for line in lines:
        x, top, bottom, count = line
        match = next((cluster for cluster in clusters
                      if abs(x - cluster["last_x"]) <= 2
                      and min(bottom, cluster["bottom"]) >= max(top, cluster["top"]) - 2), None)
        if match is None:
            clusters.append({"xs": [x], "top": top, "bottom": bottom,
                             "count": count, "last_x": x})
        else:
            match["xs"].append(x)
            match["top"] = min(match["top"], top)
            match["bottom"] = max(match["bottom"], bottom)
            match["count"] += count
            match["last_x"] = x

    plausible = [cluster for cluster in clusters
                 if 8 <= cluster["bottom"] - cluster["top"] + 1 <= 64
                 and len(set(cluster["xs"])) <= 3
                 and cluster["count"] <= 180]
    if not plausible:
        return None
    # Prefer a thin caret-sized change, then a normal text-line height.
    best = min(plausible, key=lambda c: (
        len(set(c["xs"])), abs((c["bottom"] - c["top"] + 1) - 24), -c["count"]
    ))
    x = sum(set(best["xs"])) / len(set(best["xs"]))
    return x, float(best["top"]), float(best["bottom"] + 1)


def _find_visual_caret(target, cancelled, excluded_rect=None):
    """Poll one foreground window briefly for a blinking insertion bar."""
    _pid, window_id, bounds = target[:3]
    if window_id <= 0 or bounds is None:
        return None
    previous = None
    for _ in range(_VISUAL_CARET_SAMPLE_COUNT):
        if cancelled.is_set():
            return None
        current = _capture_window_pixels(window_id, bounds)
        if current is None:
            return None
        candidate = _blinking_caret_candidate(
            previous, current, excluded_rect=excluded_rect,
            window_bounds=bounds,
        )
        if candidate is not None:
            pixel_x, pixel_top, pixel_bottom = candidate
            pixel_width, pixel_height = current[0], current[1]
            scale_x = bounds[2] / pixel_width
            scale_y = bounds[3] / pixel_height
            return (
                bounds[0] + pixel_x * scale_x,
                bounds[1] + pixel_top * scale_y,
                max(1.0, scale_x),
                max(4.0, (pixel_bottom - pixel_top) * scale_y),
            )
        previous = current
        if cancelled.wait(_VISUAL_CARET_SAMPLE_INTERVAL):
            return None
    return None


def focused_text_caret_bounds(expected_pid=None, *, log_failure=True):
    """只读取焦点角色、选区范围和几何边界，不读取任何输入文本。"""
    try:
        if not ApplicationServices.AXIsProcessTrusted():
            if log_failure:
                logger.info("输入光标 AX 查询不可用：当前进程未获辅助功能授权")
            return None

        frontmost_app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if frontmost_app is None:
            return None
        frontmost_pid = int(frontmost_app.processIdentifier())
        if expected_pid is not None and frontmost_pid != int(expected_pid):
            return None
        bundle_id = str(frontmost_app.bundleIdentifier() or "")
        is_orca = _is_orca_bundle_id(bundle_id)

        system_wide = None
        focus_status = ApplicationServices.kAXErrorNoValue
        if is_orca or expected_pid is not None:
            # Chromium/Electron may return -25204 from the system-wide root.
            # Query Orca's application element, which can expose its focused
            # web editor even when AXFocusedApplication is missing globally.
            found = _ax_frontmost_text_element(
                expected_pid=frontmost_pid,
                expanded=is_orca,
                log_failure=log_failure,
            )
            if found is None:
                return None
            focused, role = found
            editable = True
        else:
            system_wide = ApplicationServices.AXUIElementCreateSystemWide()
            # Without a timeout, asking for the focused control can hang or
            # return kAXErrorCannotComplete.
            _ax_set_timeout(system_wide)
            focus_status, focused = _ax_copy_attribute_result(
                system_wide, ApplicationServices.kAXFocusedUIElementAttribute
            )
            if focused is None:
                # Some apps expose a focused window but omit the focused editor.
                found = _ax_frontmost_text_element(log_failure=log_failure)
                if found is None:
                    if log_failure:
                        logger.info("输入光标 AX 查询未取得焦点控件：status=%s", focus_status)
                    return None
                focused, role = found
                editable = True
            else:
                editable, role = _ax_is_editable_text(focused)

        if not editable:
            focused_subrole = _ax_copy_attribute(
                focused, ApplicationServices.kAXSubroleAttribute
            )
            if str(focused_subrole) == str(ApplicationServices.kAXSecureTextFieldSubrole):
                if log_failure:
                    logger.info("输入光标 AX 拒绝安全文本控件：role=%s", role or "unknown")
                return None
            # Resolve the focused window through the app when focus is reported
            # as AXWindow/AXWebArea instead of the actual text input.
            focused_app = (
                _ax_copy_attribute(
                    system_wide, ApplicationServices.kAXFocusedApplicationAttribute
                ) if system_wide is not None else None
            )
            _ax_set_timeout(focused_app)
            focused_window = (
                _ax_copy_attribute(
                    focused_app, ApplicationServices.kAXFocusedWindowAttribute
                ) if focused_app is not None else None
            )
            _ax_set_timeout(focused_window)
            search_root = focused if role not in {"AXApplication", "AXSystemWide"} else focused_window
            found = _ax_find_editable_descendant(search_root)
            if found is None and focused_window is not None and focused_window != search_root:
                found = _ax_find_editable_descendant(focused_window)
            if found is None:
                if log_failure:
                    logger.info("输入光标 AX 未找到聚焦文本控件：focused_role=%s", role or "unknown")
                return None
            focused, role = found

        subrole = _ax_copy_attribute(focused, ApplicationServices.kAXSubroleAttribute)
        if str(subrole) == str(ApplicationServices.kAXSecureTextFieldSubrole):
            if log_failure:
                logger.info("输入光标 AX 拒绝安全文本控件：role=%s", role)
            return None

        field_rect = _ax_element_frame(focused)
        if field_rect is None:
            if log_failure:
                logger.info("输入光标 AX 控件缺少有效屏幕范围：role=%s", role)
            return None

        range_result = _ax_range_caret(focused, field_rect)
        if range_result is not None:
            caret_rect, source = range_result
            if log_failure:
                logger.info("输入光标 AX 定位成功：source=%s role=%s", source, role)
            return _CaretAnchor(caret_rect, field_rect, role, source)

        marker_rect = _ax_text_marker_caret(focused, field_rect)
        if marker_rect is not None:
            if log_failure:
                logger.info("输入光标 AX 定位成功：source=text-marker role=%s", role)
            return _CaretAnchor(marker_rect, field_rect, role, "text-marker")

        if is_orca:
            if role in {"AXGroup", "AXWebArea"}:
                child = _ax_find_editable_descendant(
                    focused,
                    node_limit=_ORCA_AX_TREE_NODE_LIMIT,
                    depth_limit=_ORCA_AX_TREE_DEPTH_LIMIT,
                    timeout=_ORCA_AX_TREE_QUERY_TIMEOUT,
                )
                if child is not None:
                    child_element, child_role = child
                    child_rect = _ax_element_frame(child_element)
                    if child_rect is not None:
                        child_range = _ax_range_caret(child_element, child_rect)
                        if child_range is not None:
                            child_caret, child_source = child_range
                            if log_failure:
                                logger.info(
                                    "输入光标 AX 定位成功：source=%s role=%s",
                                    child_source, child_role,
                                )
                            return _CaretAnchor(
                                child_caret, child_rect, child_role, child_source,
                            )
                        child_marker = _ax_text_marker_caret(child_element, child_rect)
                        if child_marker is not None:
                            if log_failure:
                                logger.info(
                                    "输入光标 AX 定位成功：source=text-marker role=%s",
                                    child_role,
                                )
                            return _CaretAnchor(
                                child_marker, child_rect, child_role, "text-marker",
                            )
            # An AXWebArea rectangle is not the insertion point. Do not pretend
            # its lower-right corner is an exact caret; use visual/fallback.
            if log_failure:
                logger.info("输入光标 ORCA AX 缺少精确插入点：role=%s", role)
            return None

        # The input itself is still a useful anchor when a host app does not
        # publish caret geometry; the caller places the pill at its lower-right.
        if log_failure:
            logger.info("输入光标 AX 使用控件范围降级：role=%s", role)
        return _CaretAnchor(None, field_rect, role, "field-edge")
    except Exception as exc:
        if log_failure:
            logger.info("输入光标 AX 查询失败：%s", type(exc).__name__)
        return None


class _Rect(NamedTuple):
    x: float
    y: float
    w: float
    h: float


class CapsuleLayout(NamedTuple):
    dot: _Rect
    label: _Rect
    wave: _Rect
    status: _Rect


def capsule_layout(width: float, height: float) -> CapsuleLayout:
    """由宽高推导胶囊内点位；纯函数便于单测。"""
    pad_x = 16.0
    dot = _Rect(pad_x, (height - _DOT_SIZE) / 2.0, _DOT_SIZE, _DOT_SIZE)
    label_w, label_h = 44.0, 18.0
    label = _Rect(dot.x + dot.w + 8.0, (height - label_h) / 2.0, label_w, label_h)
    wave_h = height - 18.0
    wave = _Rect(width - pad_x - _WAVE_WIDTH, (height - wave_h) / 2.0,
                 _WAVE_WIDTH, min(24.0, wave_h))
    status = _Rect(12.0, (height - label_h) / 2.0, width - 24.0, label_h)
    return CapsuleLayout(dot=dot, label=label, wave=wave, status=status)


def _makeAttributedString(text: str, attrs: dict) -> AppKit.NSAttributedString:
    """构造富文本（模块级辅助，避开 NSObject 子类方法须为 selector 的 PyObjC 约束）。"""
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(text, attrs)


class _WaveformView(AppKit.NSView):
    """五根短竖条随当前电平变化，保留紧凑的单行波形显示。"""

    def init(self):
        self = objc.super(_WaveformView, self).init()
        if self is None:
            return None
        self._target = [0.0] * _WAVE_BAR_COUNT
        self._smoothed = [0.0] * _WAVE_BAR_COUNT
        return self

    def setLevel_(self, level: float):
        """兼容单值调用：把一个电平写入所有柱子的目标值。"""
        value = 0.0 if level < 0.0 else (1.0 if level > 1.0 else level)
        self._target = [value] * _WAVE_BAR_COUNT

    def setLevels_(self, levels):
        """按时间顺序设置每根柱子的 0..1 目标电平。"""
        try:
            values = list(levels)
        except TypeError:
            values = [0.0] * _WAVE_BAR_COUNT
        values = values[-_WAVE_BAR_COUNT:]
        if len(values) < _WAVE_BAR_COUNT:
            values = [0.0] * (_WAVE_BAR_COUNT - len(values)) + values
        self._target = [
            0.0 if value < 0.0 else (1.0 if value > 1.0 else float(value))
            for value in values
        ]

    def updateSmooth(self):
        """每 tick 调一次：让波形条平滑追随当前 RMS 电平。"""
        for index, target in enumerate(self._target):
            tau = _ATTACK_TAU if self._smoothed[index] < target else _DECAY_TAU
            a = 1.0 - math.exp(-_TICK_INTERVAL / tau)
            self._smoothed[index] += (target - self._smoothed[index]) * a
        self.setNeedsDisplay_(True)

    def resetSmooth(self):
        self._target = [0.0] * _WAVE_BAR_COUNT
        self._smoothed = [0.0] * _WAVE_BAR_COUNT
        self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        bounds = self.bounds()
        _FIXED_INK_PRIMARY.colorWithAlphaComponent_(0.82).set()
        total_width = (
            _WAVE_BAR_COUNT * _WAVE_BAR_WIDTH
            + (_WAVE_BAR_COUNT - 1) * _WAVE_BAR_GAP
        )
        left = bounds.origin.x + (bounds.size.width - total_width) / 2.0
        for index, level in enumerate(self._smoothed):
            bar_height = _WAVE_BAR_MIN_HEIGHT + level * (
                _WAVE_BAR_MAX_HEIGHT - _WAVE_BAR_MIN_HEIGHT
            )
            x = left + index * (_WAVE_BAR_WIDTH + _WAVE_BAR_GAP)
            y = bounds.origin.y + (bounds.size.height - bar_height) / 2.0
            AppKit.NSBezierPath.bezierPathWithRect_(
                NSMakeRect(x, y, _WAVE_BAR_WIDTH, bar_height)
            ).fill()


class RecordingOverlay(NSObject):
    """录音浮窗控制器（NSObject 以便作 NSTimer / performSelector target）。"""

    def init(self):
        self = objc.super(RecordingOverlay, self).init()
        if self is None:
            return None
        self._level_provider: Callable[[], object] = lambda: (0.0,) * _WAVE_BAR_COUNT
        self._panel: Optional[AppKit.NSPanel] = None
        self._label: Optional[AppKit.NSTextField] = None
        self._status_label: Optional[AppKit.NSTextField] = None
        self._preview_label: Optional[AppKit.NSTextField] = None
        self._record_group: Optional[AppKit.NSView] = None
        self._status_container: Optional[AppKit.NSView] = None
        self._cancel_button = None
        self._finish_button = None
        self._finish_spinner = None
        self._finish_spinner_container = None
        self._cancel_handler: Optional[Callable[[], None]] = None
        self._finish_handler: Optional[Callable[[], None]] = None
        self._expanded = False
        self._preview_text = ""
        self._preview_generation = 0
        self._status_generation: int = 0
        self._mode: str = "recording"  # recording | status
        self._wave: Optional[_WaveformView] = None
        self._dot: Optional[AppKit.NSView] = None
        self._timer: Optional[AppKit.NSTimer] = None
        self._start: float = 0.0
        self._home_frame = NSMakeRect(0, 0, _WIDTH, _HEIGHT)
        self._visible: bool = False
        self._animating_out: bool = False
        self._label_attrs: Optional[dict] = None
        self._background: Optional[AppKit.NSView] = None
        self._preview_mask = None
        self._follow_mouse: bool = False  # 跟随鼠标（菜单勾选）
        self._caret_frame = None
        self._visual_caret_cancel = None
        self._visual_caret_lookup_id = 0
        self._visual_caret_positions = {}  # 当前进程内按前台应用 PID 缓存，不落盘
        self._orca_ax_lock = threading.Lock()
        self._orca_ax_states = {}
        self._expanded_width = _PILL_WIDTH
        self._build()
        return self

    def setLevelProvider_(self, provider: Callable[[], float]):
        self._level_provider = provider

    def _build(self):
        self._home_frame = self._computeHomeFrame()
        content_rect = self._home_frame

        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            content_rect,
            AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        panel.setLevel_(AppKit.NSScreenSaverWindowLevel)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        # 胶囊内部全是固定色，面板也固定深色，避免系统外观把转写进度圈反色。
        panel.setAppearance_(
            AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua))
        # 阴影由胶囊底板绘制，避免 panel 默认矩形阴影。
        panel.setHasShadow_(False)
        panel.setHidesOnDeactivate_(False)
        panel.setMovable_(False)
        panel.setReleasedWhenClosed_(False)
        panel.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
        )

        # 固定深色表面和浅色文字，避免 macOS 外观切换时动态系统颜色失去对比。
        background = AppKit.NSView.alloc().initWithFrame_(
            NSMakeRect(0, 0, _WIDTH, _HEIGHT))
        background.setWantsLayer_(True)
        background_layer = background.layer()
        background_layer.setBackgroundColor_(_PILL_SURFACE)
        background_layer.setCornerRadius_(_HEIGHT / 2.0)
        background_layer.setBorderWidth_(1.0)
        background_layer.setBorderColor_(_PILL_EDGE)
        background_layer.setShadowColor_(_LEGIBILITY_SHADOW_CG)
        background_layer.setShadowOpacity_(0.35)
        background_layer.setShadowRadius_(24.0)
        background_layer.setShadowOffset_(NSMakeSize(0.0, -10.0))
        background.setAutoresizingMask_(
            AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        self._background = background
        content = AppKit.NSView.alloc().initWithFrame_(background.bounds())
        content.setAutoresizingMask_(
            AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        layout = capsule_layout(_WIDTH, _HEIGHT)

        # 左侧控制组：录音胶囊使用 24px 取消键；紧凑状态提示仍复用红点。
        record_group = AppKit.NSView.alloc().initWithFrame_(background.bounds())
        record_group.setAutoresizingMask_(AppKit.NSViewHeightSizable)

        # 录制红点（layer-backed 以承载呼吸动画）
        dot = AppKit.NSView.alloc().initWithFrame_(
            NSMakeRect(layout.dot.x, layout.dot.y, layout.dot.w, layout.dot.h)
        )
        dot.setWantsLayer_(True)
        dot_layer = dot.layer()
        r, g, b, _alpha = _DOT_RED
        dot_layer.setBackgroundColor_(CGColorCreateGenericRGB(r, g, b, 1.0))
        dot_layer.setCornerRadius_(_DOT_SIZE / 2.0)
        # 软阴影：在亮背景上也能看出红点边界（呼吸动画作用于 layer opacity）
        dot_layer.setShadowColor_(_LEGIBILITY_SHADOW_CG)
        dot_layer.setShadowOpacity_(_LEGIBILITY_SHADOW_OPACITY)
        dot_layer.setShadowRadius_(_LEGIBILITY_SHADOW_RADIUS)
        dot_layer.setShadowOffset_(_LEGIBILITY_SHADOW_OFFSET)
        record_group.addSubview_(dot)

        cancel_button = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 24, 24))
        cancel_button.setAttributedTitle_(_makeAttributedString("×", {
            AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_(14.0),
            AppKit.NSForegroundColorAttributeName: _FIXED_INK_SECONDARY,
        }))
        cancel_button.setBordered_(False)
        cancel_button.setButtonType_(AppKit.NSButtonTypeMomentaryPushIn)
        cancel_button.setFocusRingType_(AppKit.NSFocusRingTypeNone)
        cancel_button.setTarget_(self)
        cancel_button.setAction_("cancelClicked:")
        cancel_button.setHidden_(True)
        record_group.addSubview_(cancel_button)

        # 右侧计时使用 12px 等宽数字，避免秒数变化引发布局抖动。
        label = AppKit.NSTextField.alloc().initWithFrame_(
            NSMakeRect(layout.label.x, layout.label.y, layout.label.w, layout.label.h)
        )
        label.setEditable_(False)
        label.setSelectable_(False)
        label.setBezeled_(False)
        label.setDrawsBackground_(False)
        self._label = label  # _updateLabelText 依赖
        self._label_attrs = self._buildLabelAttrs()
        self._label.setAttributedStringValue_(_makeAttributedString("0:00", self._label_attrs))

        # 迷你波形（右侧贴边）
        wave = _WaveformView.alloc().init()
        wave.setWantsLayer_(True)
        wave.setFrame_(NSMakeRect(0, 0, _WAVE_WIDTH, 24))

        # 状态与预览文字放进一个容器；录音时显示识别预览，松键后显示最终状态。
        status_container = AppKit.NSView.alloc().initWithFrame_(background.bounds())
        status_container.setAutoresizingMask_(
            AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable
        )
        status_label = AppKit.NSTextField.alloc().initWithFrame_(
            NSMakeRect(layout.status.x, layout.status.y,
                       layout.status.w, layout.status.h)
        )
        status_label.setEditable_(False)
        status_label.setSelectable_(False)
        status_label.setBezeled_(False)
        status_label.setDrawsBackground_(False)
        status_label.setAlignment_(AppKit.NSTextAlignmentLeft)
        status_label.setTextColor_(_FIXED_INK_SECONDARY)
        status_label.setFont_(AppKit.NSFont.systemFontOfSize_(13.0))
        status_label.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        status_label.setStringValue_("正在聆听…")
        status_label.setHidden_(False)

        preview_label = AppKit.NSTextField.alloc().initWithFrame_(NSMakeRect(0, 0, 1, 1))
        preview_label.setEditable_(False)
        preview_label.setSelectable_(False)
        preview_label.setBezeled_(False)
        preview_label.setDrawsBackground_(False)
        preview_label.setAlignment_(AppKit.NSTextAlignmentRight)
        preview_label.setLineBreakMode_(AppKit.NSLineBreakByTruncatingHead)
        preview_label.setTextColor_(_FIXED_INK_PRIMARY)
        preview_label.setFont_(AppKit.NSFont.systemFontOfSize_(13.0))
        preview_label.setWantsLayer_(True)
        preview_mask = CAGradientLayer.layer()
        preview_mask.setStartPoint_((0.0, 0.5))
        preview_mask.setEndPoint_((1.0, 0.5))
        preview_mask.setColors_([
            CGColorCreateGenericRGB(0.0, 0.0, 0.0, 0.0),
            CGColorCreateGenericRGB(0.0, 0.0, 0.0, 1.0),
            CGColorCreateGenericRGB(0.0, 0.0, 0.0, 1.0),
        ])
        preview_mask.setLocations_([0.0, 0.09, 1.0])
        preview_label.layer().setMask_(preview_mask)
        self._preview_mask = preview_mask
        preview_label.setHidden_(True)

        finish_button = AppKit.NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 24, 24))
        finish_button.setAttributedTitle_(_makeAttributedString("✓", {
            AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(14.0, 0.5),
            AppKit.NSForegroundColorAttributeName: _PILL_CONFIRM_INK,
        }))
        finish_button.setBordered_(False)
        finish_button.setButtonType_(AppKit.NSButtonTypeMomentaryPushIn)
        finish_button.setFocusRingType_(AppKit.NSFocusRingTypeNone)
        finish_button.setWantsLayer_(True)
        finish_button.layer().setBackgroundColor_(_PILL_CONFIRM)
        finish_button.layer().setCornerRadius_(12.0)
        finish_button.setTarget_(self)
        finish_button.setAction_("finishClicked:")
        finish_button.setHidden_(True)

        finish_spinner = AppKit.NSProgressIndicator.alloc().initWithFrame_(
            NSMakeRect(5, 5, 14, 14)
        )
        finish_spinner.setStyle_(AppKit.NSProgressIndicatorStyleSpinning)
        finish_spinner.setControlSize_(AppKit.NSControlSizeSmall)
        finish_spinner.setIndeterminate_(True)
        finish_spinner.setDisplayedWhenStopped_(False)
        finish_spinner_container = AppKit.NSView.alloc().initWithFrame_(
            NSMakeRect(0, 0, 24, 24)
        )
        finish_spinner_container.setWantsLayer_(True)
        finish_spinner_container.layer().setBackgroundColor_(_PILL_DISABLED)
        finish_spinner_container.layer().setCornerRadius_(12.0)
        finish_spinner_container.addSubview_(finish_spinner)
        finish_spinner_container.setHidden_(True)

        status_container.addSubview_(status_label)
        status_container.addSubview_(preview_label)
        status_container.addSubview_(finish_button)
        status_container.addSubview_(finish_spinner_container)

        content.addSubview_(record_group)
        content.addSubview_(label)
        content.addSubview_(status_container)
        content.addSubview_(wave)
        background.addSubview_(content)
        panel.setContentView_(background)

        self._panel = panel
        self._record_group = record_group
        self._label = label
        self._status_container = status_container
        self._status_label = status_label
        self._preview_label = preview_label
        self._cancel_button = cancel_button
        self._finish_button = finish_button
        self._finish_spinner = finish_spinner
        self._finish_spinner_container = finish_spinner_container
        self._wave = wave
        self._dot = dot
        self._applyLayout(_WIDTH, _HEIGHT)
        logger.info("录音浮窗已构建：%sx%s max-width=%s（固定深色胶囊）",
                    _WIDTH, _HEIGHT, _PILL_WIDTH)

    @objc.python_method
    def _computeHomeFrame(self, width=None, height=None):
        """按屏幕可用区底部居中定位，不压住 Dock。"""
        width = float(width or (self._expanded_width if self._expanded else _WIDTH))
        height = float(height or _PILL_HEIGHT)
        screen = AppKit.NSScreen.mainScreen()
        if screen is not None:
            f = screen.visibleFrame()
            x = f.origin.x + (f.size.width - width) / 2.0
            y = f.origin.y + _MARGIN_BOTTOM
        else:
            x = (1440.0 - width) / 2.0
            y = _MARGIN_BOTTOM
        return NSMakeRect(x, y, width, height)

    @objc.python_method
    def _mouseFollowFrame(self, width=None, height=None):
        """计算跟随鼠标的 frame：鼠标上方居中，夹紧到鼠标所在屏的可见区。"""
        try:
            loc = AppKit.NSEvent.mouseLocation()
        except Exception:
            return self._home_frame
        width = float(width or (self._expanded_width if self._expanded else _WIDTH))
        height = float(height or _PILL_HEIGHT)
        screens = []
        for s in AppKit.NSScreen.screens() or []:
            f = s.frame()
            v = s.visibleFrame()
            screens.append((f.origin.x, f.origin.y, f.size.width, f.size.height,
                            v.origin.x, v.origin.y, v.size.width, v.size.height))
        left, bottom = follow_frame(loc.x, loc.y, _FOLLOW_GAP, width, height, screens)
        return NSMakeRect(left, bottom, width, height)

    @objc.python_method
    def _computeCaretFrame(self, width=None, height=None):
        """读取当前文本插入点，并换算为 AppKit 屏幕坐标。"""
        anchor = focused_text_caret_bounds()
        if anchor is None:
            return None

        bounds = anchor.caret_rect
        if bounds is None:
            # AX can expose an editable field without its caret. Keep the pill
            # near the likely insertion area instead of dropping to screen bottom.
            fx, fy, fw, fh = anchor.field_rect
            caret_height = min(18.0, fh)
            ax_x = fx + max(2.0, fw - 8.0)
            ax_y = fy + max(0.0, fh - caret_height - 2.0)
            ax_height = caret_height
        else:
            ax_x, ax_y, _ax_width, ax_height = bounds
        return self._computeCaretFrameFromAXBounds(
            (ax_x, ax_y, 1.0, ax_height), width, height
        )

    @objc.python_method
    def _computeCaretFrameFromAXBounds(self, bounds, width=None, height=None):
        """Convert global AX top-left coordinates into a panel frame."""
        primary = AppKit.NSScreen.mainScreen()
        if bounds is None or primary is None:
            return None
        ax_x, ax_y, _ax_width, ax_height = bounds
        primary_frame = primary.frame()
        # AX 使用主屏左上为原点、Y 向下；AppKit 使用主屏左下为原点、Y 向上。
        cocoa_x = primary_frame.origin.x + ax_x
        cocoa_bottom = (
            primary_frame.origin.y + primary_frame.size.height - ax_y - ax_height
        )
        screens = []
        for screen in AppKit.NSScreen.screens() or []:
            frame = screen.frame()
            visible = screen.visibleFrame()
            screens.append((
                frame.origin.x, frame.origin.y, frame.size.width, frame.size.height,
                visible.origin.x, visible.origin.y, visible.size.width, visible.size.height,
            ))
        width = float(width or (self._expanded_width if self._expanded else _WIDTH))
        height = float(height or _PILL_HEIGHT)
        placement = caret_overlay_frame(
            cocoa_x, cocoa_bottom, ax_height, _CARET_GAP, width, height, screens
        )
        if placement is None:
            return None
        return NSMakeRect(placement[0], placement[1], width, height)

    @objc.python_method
    def _ensureOrcaAccessibility(self, pid, launch_token=0.0):
        """Enable Chromium's full AX tree once per Orca process, then at most every 30 s."""
        pid = int(pid)
        launch_token = float(launch_token or 0.0)
        state_key = (pid, launch_token)
        now = time.monotonic()
        with self._orca_ax_lock:
            state = self._orca_ax_states.get(state_key)
            if state is not None and (
                state["in_progress"]
                or (state["enabled"] and now - state["requested_at"] < _ORCA_AX_REFRESH_SECONDS)
            ):
                return state

            state = {
                "ready": threading.Event(),
                "in_progress": True,
                "enabled": False,
                "requested_at": 0.0,
                "request_started": now,
            }
            # Avoid carrying a successful request over to a restarted process
            # if macOS happens to reuse its PID.
            for old_key in tuple(self._orca_ax_states):
                if old_key[0] == pid and old_key != state_key:
                    self._orca_ax_states.pop(old_key, None)
            self._orca_ax_states[state_key] = state

        def request_mode():
            app_element = ApplicationServices.AXUIElementCreateApplication(pid)
            _ax_set_timeout(app_element, _ORCA_AX_QUERY_TIMEOUT)
            try:
                settable_status, settable = ApplicationServices.AXUIElementIsAttributeSettable(
                    app_element, _ORCA_AX_MANUAL_ACCESSIBILITY, None
                )
                if (settable_status != ApplicationServices.kAXErrorSuccess
                        or not settable):
                    logger.info(
                        "ORCA 输入光标 AX 模式不可启用：pid=%s status=%s settable=%s",
                        pid, settable_status, bool(settable),
                    )
                    return
                status = ApplicationServices.AXUIElementSetAttributeValue(
                    app_element,
                    _ORCA_AX_MANUAL_ACCESSIBILITY,
                    CoreFoundation.kCFBooleanTrue,
                )
                if status != ApplicationServices.kAXErrorSuccess:
                    logger.info("ORCA 输入光标 AX 模式请求失败：pid=%s status=%s", pid, status)
                    return
                state["enabled"] = True
                state["requested_at"] = time.monotonic()
                logger.info(
                    "ORCA 输入光标已请求完整 AX 树：pid=%s settle_ms=%s",
                    pid, int(_ORCA_AX_SETTLE_SECONDS * 1000),
                )
                # Chromium switches renderer accessibility asynchronously.
                time.sleep(_ORCA_AX_SETTLE_SECONDS)
            except Exception as exc:
                logger.info("ORCA 输入光标 AX 模式请求异常：pid=%s error=%s", pid, type(exc).__name__)
            finally:
                state["in_progress"] = False
                state["ready"].set()

        threading.Thread(
            target=request_mode, name=f"OrcaAXEnable-{pid}", daemon=True,
        ).start()
        return state

    @objc.python_method
    def _startVisualCaretLookup(self, generation, target):
        if self._visual_caret_cancel is not None:
            self._visual_caret_cancel.set()
        self._visual_caret_lookup_id += 1
        lookup_id = self._visual_caret_lookup_id
        cancelled = threading.Event()
        self._visual_caret_cancel = cancelled
        pid = int(target[0])
        bundle_id = str(target[3]) if len(target) > 3 else ""
        launch_token = float(target[4]) if len(target) > 4 else 0.0
        is_orca = _is_orca_bundle_id(bundle_id)
        orca_state = self._ensureOrcaAccessibility(pid, launch_token) if is_orca else None
        excluded_rect = None
        primary = AppKit.NSScreen.mainScreen()
        if self._panel is not None and primary is not None:
            panel_frame = self._panel.frame()
            primary_frame = primary.frame()
            margin = 14.0
            excluded_rect = (
                panel_frame.origin.x - primary_frame.origin.x - margin,
                primary_frame.origin.y + primary_frame.size.height
                - panel_frame.origin.y - panel_frame.size.height - margin,
                panel_frame.size.width + margin * 2,
                panel_frame.size.height + margin * 2,
            )

        def lookup():
            started = time.monotonic()
            bounds = None
            source = ""

            def find_orca_ax_until(deadline):
                while not cancelled.is_set() and time.monotonic() < deadline:
                    anchor = focused_text_caret_bounds(expected_pid=pid, log_failure=False)
                    if anchor is not None and anchor.caret_rect is not None:
                        return anchor.caret_rect, f"orca-app-ax:{anchor.source}"
                    cancelled.wait(min(
                        _ORCA_AX_POLL_INTERVAL,
                        max(0.0, deadline - time.monotonic()),
                    ))
                return None, ""

            if is_orca:
                # If this process already has an established full tree, query
                # immediately. On first contact, wait until Chromium's async
                # transition completes instead of traversing its shallow tree.
                if orca_state is not None and orca_state["ready"].is_set():
                    anchor = focused_text_caret_bounds(expected_pid=pid, log_failure=False)
                    if anchor is not None and anchor.caret_rect is not None:
                        bounds = anchor.caret_rect
                        source = f"orca-app-ax:{anchor.source}"

                # The compositor path remains a quick fallback while Chromium
                # builds the full AX tree after the one-time request.
                if bounds is None and not cancelled.is_set():
                    bounds = _find_visual_caret(target, cancelled, excluded_rect)
                    if bounds is not None:
                        source = "screen-crop-pixel-diff"

                if (bounds is None and not cancelled.is_set() and orca_state is not None
                        and orca_state["in_progress"]):
                    ready_at = orca_state["request_started"] + _ORCA_AX_SETTLE_SECONDS + 0.25
                    cancelled.wait(max(0.0, ready_at - time.monotonic()))

                if (bounds is None and not cancelled.is_set() and orca_state is not None
                        and orca_state["ready"].is_set()):
                    bounds, source = find_orca_ax_until(time.monotonic() + 1.5)
            else:
                bounds = _find_visual_caret(target, cancelled, excluded_rect)
                if bounds is not None:
                    source = "screen-crop-pixel-diff"

            if cancelled.is_set():
                return
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if bounds is None:
                logger.info(
                    "输入光标定位未取得精确位置：bundle_id=%s pid=%s elapsed_ms=%s",
                    bundle_id, pid, elapsed_ms,
                )
            else:
                logger.info(
                    "输入光标定位得到候选坐标：source=%s pid=%s elapsed_ms=%s",
                    source, pid, elapsed_ms,
                )
            payload = {
                "generation": int(generation),
                "lookup_id": lookup_id,
                "pid": pid,
                "launch_token": launch_token,
                "bounds": bounds,
                "source": source,
            }
            try:
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "finishVisualCaretLookup:", payload, False
                )
            except Exception as exc:
                logger.debug("提交视觉光标定位结果失败：%s", type(exc).__name__)

        threading.Thread(target=lookup, name="VisualCaretLookup", daemon=True).start()

    def finishVisualCaretLookup_(self, payload):
        """Refine the already visible pill after visual lookup completes."""
        if not isinstance(payload, dict):
            return
        try:
            generation = int(payload.get("generation", -1))
            lookup_id = int(payload.get("lookup_id", -1))
            pid = int(payload.get("pid", -1))
            launch_token = float(payload.get("launch_token", 0.0))
            source = str(payload.get("source", "unknown"))
            raw_bounds = payload.get("bounds")
            bounds = tuple(float(value) for value in raw_bounds) if raw_bounds else ()
        except (TypeError, ValueError):
            return
        if (generation != self._preview_generation
                or lookup_id != self._visual_caret_lookup_id):
            return
        if (self._mode not in {"recording", "processing"}
                or self._animating_out or not self._visible):
            return
        self._visual_caret_cancel = None
        if len(bounds) == 4:
            frame = self._computeCaretFrameFromAXBounds(
                bounds,
                self._expanded_width if self._expanded else _WIDTH,
                _PILL_HEIGHT,
            )
            if frame is not None:
                self._visual_caret_positions[(pid, launch_token)] = bounds
                self._caret_frame = frame
                self._home_frame = frame
                if self._panel is not None:
                    self._panel.setFrame_display_(frame, True)
                logger.info(
                    "输入光标校正已应用：source=%s pid=%s x=%.1f y=%.1f",
                    source, pid, frame.origin.x, frame.origin.y,
                )
            else:
                logger.info("输入光标候选坐标无法换算到屏幕：source=%s pid=%s", source, pid)

    def setFollowMouse_(self, enabled):
        """菜单勾选「跟随鼠标」。录音中途切换时立即 snap，避免卡在旧位置。"""
        self._follow_mouse = bool(enabled)
        if self._panel is not None and self._visible and not self._animating_out:
            target = self._mouseFollowFrame() if self._follow_mouse else self._home_frame
            self._panel.setFrame_display_(target, False)

    def setCancelHandler_(self, handler):
        self._cancel_handler = handler

    def setFinishHandler_(self, handler):
        self._finish_handler = handler

    def setPreviewGeneration_(self, generation):
        try:
            self._preview_generation = int(generation)
        except (TypeError, ValueError):
            self._preview_generation = -1

    def cancelClicked_(self, _sender):
        handler = self._cancel_handler
        if self._mode == "recording" and callable(handler):
            handler()

    def finishClicked_(self, _sender):
        handler = self._finish_handler
        if self._mode == "recording" and callable(handler):
            handler()

    def setPreviewText_(self, text, generation=0):
        """Update the committed speech preview without activating the panel."""
        try:
            generation = int(generation)
        except (TypeError, ValueError):
            generation = -1
        if generation != self._preview_generation or self._mode not in {"recording", "processing"}:
            return
        self._preview_text = str(text or "").strip()
        status = "正在识别…" if self._mode == "processing" else "正在聆听…"
        self._showLiveText(self._preview_text, status)

    @objc.python_method
    def _showLiveText(self, transcript, status):
        """有词时右对齐显示预览；无词时显示状态提示。"""
        has_transcript = bool(str(transcript or "").strip())
        if self._preview_label is not None:
            if has_transcript:
                self._preview_label.setStringValue_(str(transcript))
            self._preview_label.setHidden_(not has_transcript)
        if self._status_label is not None:
            if not has_transcript:
                self._status_label.setStringValue_(str(status or ""))
            self._status_label.setHidden_(has_transcript)

    @objc.python_method
    def _pillWidthForScreen(self):
        """胶囊宽度为 440px 与屏幕可用宽度减 32px 的较小值。"""
        screen = AppKit.NSScreen.mainScreen()
        if screen is None:
            return float(_PILL_WIDTH)
        available = float(screen.visibleFrame().size.width) - 2.0 * _SCREEN_GUTTER
        return min(float(_PILL_WIDTH), max(float(_WIDTH + 1), available))

    @objc.python_method
    def _setExpanded(self, expanded):
        expanded = bool(expanded)
        target_width = self._pillWidthForScreen() if expanded else float(_WIDTH)
        if self._expanded == expanded and (
                not expanded or abs(target_width - self._expanded_width) < 0.5):
            return
        self._expanded = expanded
        if expanded:
            self._expanded_width = target_width
        width = target_width
        height = _PILL_HEIGHT if expanded else _HEIGHT
        self._home_frame = self._computeHomeFrame(width, height)
        if self._panel is not None:
            frame = self._mouseFollowFrame(width, height) if self._follow_mouse else self._home_frame
            self._panel.setFrame_display_(frame, False)
        if self._background is not None and self._background.layer() is not None:
            self._background.layer().setCornerRadius_(height / 2.0)
        self._applyLayout(width, height)

    @objc.python_method
    def _applyLayout(self, width, height):
        """按当前 8px pad/gap 和固定 24/44/36/24px 元素排版。"""
        if not all((self._record_group, self._dot, self._label, self._status_container, self._wave)):
            return
        if width <= _WIDTH:
            layout = capsule_layout(width, height)
            self._record_group.setFrame_(NSMakeRect(0, 0, 48, height))
            self._dot.setFrame_(NSMakeRect(layout.dot.x, layout.dot.y, layout.dot.w, layout.dot.h))
            self._cancel_button.setHidden_(True)
            self._label.setFrame_(NSMakeRect(layout.label.x, layout.label.y, layout.label.w, layout.label.h))
            self._wave.setFrame_(NSMakeRect(layout.wave.x, layout.wave.y,
                                            layout.wave.w, layout.wave.h))
            self._status_container.setFrame_(NSMakeRect(12, 0, width - 24, height))
            self._status_label.setFrame_(NSMakeRect(0, (height - 18) / 2, width - 24, 18))
            self._status_label.setAlignment_(AppKit.NSTextAlignmentCenter)
            self._preview_label.setFrame_(NSMakeRect(0, (height - 18) / 2, width - 24, 18))
            self._finish_button.setHidden_(True)
        else:
            self._record_group.setFrame_(NSMakeRect(0, 0, 32, height))
            self._cancel_button.setFrame_(NSMakeRect(8, (height - 24) / 2, 24, 24))
            self._dot.setHidden_(True)
            self._wave.setFrame_(NSMakeRect(40, (height - 24) / 2,
                                            _WAVE_WIDTH, 24))
            self._status_container.setFrame_(NSMakeRect(0, 0, width, height))
            text_width = max(1.0, width - 176.0)
            text_frame = NSMakeRect(92, (height - 24) / 2, text_width, 24)
            if self._mode == "status":
                self._status_label.setFrame_(NSMakeRect(8, (height - 20) / 2,
                                                       max(1.0, width - 16), 20))
                self._status_label.setAlignment_(AppKit.NSTextAlignmentCenter)
            else:
                self._status_label.setFrame_(text_frame)
                self._status_label.setAlignment_(AppKit.NSTextAlignmentLeft)
            self._preview_label.setFrame_(text_frame)
            self._label.setFrame_(NSMakeRect(width - 76, (height - 18) / 2, 36, 18))
            self._finish_button.setFrame_(NSMakeRect(width - 32,
                                                     (height - 24) / 2, 24, 24))
            self._finish_spinner_container.setFrame_(NSMakeRect(width - 32,
                                                                (height - 24) / 2, 24, 24))
            live_controls = self._mode in {"recording", "processing"}
            self._cancel_button.setHidden_(not live_controls)
            self._finish_button.setHidden_(not live_controls)
            self._preview_mask.setFrame_(self._preview_label.bounds())
            fade_stop = min(1.0, 24.0 / text_width)
            self._preview_mask.setLocations_([0.0, fade_stop, 1.0])

    def _buildLabelAttrs(self) -> dict:
        """固定深灰色的 12px 等宽计时数字，右对齐。"""
        if hasattr(AppKit.NSFont, "monospacedDigitSystemFontOfSize_weight_"):
            font = AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(12.0, 0.0)
        else:  # pragma: no cover - 老系统兜底
            font = AppKit.NSFont.systemFontOfSize_(12.0)
        para = AppKit.NSMutableParagraphStyle.alloc().init()
        para.setAlignment_(AppKit.NSRightTextAlignment)
        return {
            AppKit.NSFontAttributeName: font,
            AppKit.NSForegroundColorAttributeName: _FIXED_INK_SECONDARY,
            AppKit.NSParagraphStyleAttributeName: para,
        }

    @objc.python_method
    def _setFinishButtonProcessing(self, processing):
        """转写等待态把确认键换成哑光底的不可点状态。"""
        if self._finish_button is None:
            return
        if processing:
            self._finish_button.layer().setBackgroundColor_(_PILL_DISABLED)
            title_color = _FIXED_INK_SECONDARY
            self._finish_button.setEnabled_(False)
        else:
            self._finish_button.layer().setBackgroundColor_(_PILL_CONFIRM)
            title_color = _PILL_CONFIRM_INK
            self._finish_button.setEnabled_(True)
        self._finish_button.setAttributedTitle_(_makeAttributedString("✓", {
            AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_weight_(14.0, 0.5),
            AppKit.NSForegroundColorAttributeName: title_color,
        }))

    # ---------------- 显示 / 隐藏（带 ease-out 动画 + 防重入） ----------------

    def _enter_recording_mode(self):
        """录音态展示电平、实时文本、计时和完成/取消操作。"""
        self._mode = "recording"
        self._stopFinishSpinner()
        self._applyLayout(self._expanded_width if self._expanded else _WIDTH, _PILL_HEIGHT)
        if self._dot is not None:
            self._dot.setHidden_(self._expanded)
        if self._label is not None:
            self._label.setHidden_(False)
        if self._wave is not None:
            self._wave.setHidden_(False)
        self._showLiveText(self._preview_text, "正在聆听…")
        if self._cancel_button is not None:
            self._cancel_button.setHidden_(not self._expanded)
        if self._finish_button is not None:
            self._finish_button.setHidden_(not self._expanded)
            self._setFinishButtonProcessing(False)
        self._stopBreath()
        if not self._expanded:
            self._startBreath()

    def _enter_processing_mode(self, text: str):
        """停录后保持预览胶囊展开，直到最终识别结果到达。"""
        self._mode = "processing"
        self._stopFinishSpinner()
        self._stopBreath()
        self._stopTimer()
        if self._dot is not None:
            self._dot.setHidden_(True)
        if self._label is not None:
            self._label.setHidden_(False)
        if self._wave is not None:
            self._wave.setHidden_(False)
            self._wave.resetSmooth()
        self._showLiveText(self._preview_text, str(text or "正在识别…"))
        self._setExpanded(True)
        self._applyLayout(self._expanded_width, _PILL_HEIGHT)
        if self._cancel_button is not None:
            self._cancel_button.setHidden_(False)
        if self._finish_button is not None:
            self._finish_button.setHidden_(False)
            self._setFinishButtonProcessing(True)
        self._startBreath(self._wave)
        self.performSelector_withObject_afterDelay_(
            "showFinishSpinner:", None, 0.20,
        )

    def showFinishSpinner_(self, _sender):
        """结束动作持续 200ms 后，把确认键切换为加载动画。"""
        if self._mode != "processing" or self._finish_spinner is None:
            return
        self._finish_button.setHidden_(True)
        self._finish_spinner_container.setHidden_(False)
        self._finish_spinner.startAnimation_(None)

    @objc.python_method
    def _stopFinishSpinner(self):
        if self._finish_spinner is None:
            return
        self._finish_spinner.stopAnimation_(None)
        self._finish_spinner_container.setHidden_(True)

    def _enter_status_mode(self, text: str, *, expanded: bool = False):
        """切状态态：隐藏录音元素，居中显示提示语。红点呼吸和波形 tick 一并停掉。"""
        self._mode = "status"
        self._stopFinishSpinner()
        self._stopBreath()
        self._stopTimer()
        if self._dot is not None:
            self._dot.setHidden_(True)
        if self._label is not None:
            self._label.setHidden_(True)
        if self._wave is not None:
            self._wave.setHidden_(True)
        value = str(text or "")
        if self._status_label is not None:
            self._status_label.setStringValue_(value)
            self._status_label.setHidden_(False)
        if self._preview_label is not None:
            self._preview_label.setHidden_(True)
        if self._cancel_button is not None:
            self._cancel_button.setHidden_(True)
        if self._finish_button is not None:
            self._finish_button.setHidden_(True)
        self._setExpanded(expanded)
        self._applyLayout(
            self._expanded_width if expanded else _WIDTH,
            _PILL_HEIGHT if expanded else _HEIGHT,
        )

    @objc.python_method
    def _presentPanel(self):
        """出场动画共用：录音态和状态态走同一条显示路径。"""
        if self._panel is None:
            return
        if self._visible:
            # 已可见（静止或正在淡入）。若正卡在淡出中途，把 alpha 平滑拉回 1。
            if self._panel.alphaValue() < 0.999:
                self._panel.animator().setAlphaValue_(1.0)
            return
        p = self._panel
        home = self._home_frame
        if motion.preferences().reduce_motion:
            # 减弱动态效果：不滑动、不淡入，直接就位。
            p.setAlphaValue_(1.0)
            p.setFrame_display_(home, False)
            p.orderFront_(None)
            self._visible = True
            return
        p.setAlphaValue_(0.0)
        if self._follow_mouse:
            start_frame = self._mouseFollowFrame()
        else:
            start_frame = AppKit.NSOffsetRect(home, 0, -_SHOW_LIFT)
        p.setFrame_display_(start_frame, False)
        p.orderFront_(None)
        AppKit.NSAnimationContext.beginGrouping()
        ctx = AppKit.NSAnimationContext.currentContext()
        ctx.setDuration_(_SHOW_DURATION)
        ctx.setTimingFunction_(_EASE_OUT)
        anim = p.animator()
        anim.setAlphaValue_(1.0)
        if not self._follow_mouse:
            anim.setFrame_display_(home, False)
        AppKit.NSAnimationContext.endGrouping()
        self._visible = True

    def show(self):
        if self._panel is None:
            return
        if self._visual_caret_cancel is not None:
            self._visual_caret_cancel.set()
            self._visual_caret_cancel = None
        self._visual_caret_lookup_id += 1
        self._status_generation = self._preview_generation
        self._preview_text = ""
        self._caret_frame = None
        visual_target = None
        self._setExpanded(True)
        self._enter_recording_mode()
        # ORCA 的 Chromium AX 树查询必须异步进行；避免查询树时拖慢按键响应。
        self._home_frame = self._computeHomeFrame()
        if not self._follow_mouse:
            frontmost_app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            is_orca = frontmost_app is not None and _is_orca_bundle_id(
                frontmost_app.bundleIdentifier()
            )
            if is_orca:
                visual_target = _visual_caret_window_target()
            else:
                # 优先锚定当前文本插入点；目标应用只公开控件范围时锚在输入框右下侧。
                self._caret_frame = self._computeCaretFrame(
                    self._expanded_width, _PILL_HEIGHT,
                )
                if self._caret_frame is not None:
                    self._home_frame = self._caret_frame
                else:
                    visual_target = _visual_caret_window_target()
        # 取消任何挂起的淡出收尾（show 打断 hide）
        NSObject.cancelPreviousPerformRequestsWithTarget_(self)
        self._animating_out = False

        self._start = time.monotonic()
        if self._wave is not None:
            self._wave.resetSmooth()
        if self._label is not None:
            self._label.setStringValue_("0:00")
        self._startTimer()
        if visual_target is not None:
            pid, _window_id, window_bounds = visual_target[:3]
            launch_token = float(visual_target[4]) if len(visual_target) > 4 else 0.0
            cache_key = (pid, launch_token)
            cached_bounds = self._visual_caret_positions.get(cache_key)
            initial_frame = None
            if cached_bounds is not None and window_bounds is not None:
                x, y, _width, _height = cached_bounds
                wx, wy, ww, wh = window_bounds
                if wx - 12 <= x <= wx + ww + 12 and wy - 16 <= y <= wy + wh + 16:
                    initial_frame = self._computeCaretFrameFromAXBounds(
                        cached_bounds, self._expanded_width, _PILL_HEIGHT,
                    )
            if initial_frame is None:
                initial_frame = self._computeHomeFrame(
                    self._expanded_width, _PILL_HEIGHT,
                )
                initial_source = "bottom-center"
            else:
                initial_source = "cache"
            self._caret_frame = initial_frame
            self._home_frame = initial_frame
            logger.info(
                "输入光标浮窗即时锚点：source=%s pid=%s",
                initial_source, pid,
            )
            # Use the cached caret or bottom-center fallback immediately. The
            # composited-crop detector excludes the panel while refining it.
            if self._visible:
                self._panel.setFrame_display_(initial_frame, False)
            self._presentPanel()
            self._startVisualCaretLookup(self._preview_generation, visual_target)
        else:
            self._presentPanel()

    def show_status(self, text, timeout=1.0, generation=0):
        """单胶囊状态提示：复用录音 panel 显示提示语，timeout 秒后自动 hide。

        generation 是 controller 的 _capsule_generation 快照：定时到点时若代次
        已变（新一轮录音开始），直接丢弃，杜绝旧结果定时误杀新胶囊。
        timeout=None 表示常驻（转写中）。"""
        self._caret_frame = None
        self._show_status(text, timeout, generation, expanded=False)

    def show_result_status(self, text, timeout=1.3, generation=0):
        """Keep the long pill for the final dictation result, then hide it."""
        self._show_status(text, timeout, generation, expanded=True)

    def _show_status(self, text, timeout, generation, *, expanded):
        if self._panel is None:
            return
        if self._visual_caret_cancel is not None:
            self._visual_caret_cancel.set()
            self._visual_caret_cancel = None
        self._visual_caret_lookup_id += 1
        try:
            self._status_generation = int(generation)
        except (TypeError, ValueError):
            self._status_generation = -1
        self._preview_generation = self._status_generation
        self._enter_status_mode(text, expanded=expanded)
        self._home_frame = (
            self._caret_frame if expanded and self._caret_frame is not None
            else self._computeHomeFrame()
        )
        NSObject.cancelPreviousPerformRequestsWithTarget_(self)
        self._animating_out = False
        self._presentPanel()
        if timeout is not None:
            self.performSelector_withObject_afterDelay_("hideStatus:", generation, timeout)

    def show_processing(self, text, generation=0):
        """Show finalization in the same expanded pill used for live preview."""
        if self._panel is None:
            return
        try:
            self._status_generation = int(generation)
        except (TypeError, ValueError):
            self._status_generation = -1
        self._preview_generation = self._status_generation
        self._enter_processing_mode(text)
        self._home_frame = self._caret_frame or self._computeHomeFrame()
        NSObject.cancelPreviousPerformRequestsWithTarget_(self)
        self._animating_out = False
        self._presentPanel()

    def hideStatus_(self, generation):
        # 定时熄灭只在同代次结果态生效：新一轮录音已开始则丢弃，避免旧定时杀新胶囊。
        try:
            generation = int(generation)
        except (TypeError, ValueError):
            generation = -1
        if generation != getattr(self, "_status_generation", 0):
            return
        if self._mode != "status":
            return
        self.hide()

    def hide(self):
        if self._panel is None:
            return
        if self._visual_caret_cancel is not None:
            self._visual_caret_cancel.set()
            self._visual_caret_cancel = None
        self._visual_caret_lookup_id += 1
        self._caret_frame = None
        self._stopFinishSpinner()
        self._stopBreath()
        self._stopTimer()
        NSObject.cancelPreviousPerformRequestsWithTarget_(self)

        if not self._visible or self._animating_out:
            # 不可见 / 已在淡出：直接兜底收掉，避免动画堆叠
            self._forceHide()
            return

        self._animating_out = True
        p = self._panel
        if motion.preferences().reduce_motion:
            # 减弱动态效果：不淡出，直接收掉。
            self._finishHide_(None)
            return
        AppKit.NSAnimationContext.beginGrouping()
        ctx = AppKit.NSAnimationContext.currentContext()
        ctx.setDuration_(_HIDE_DURATION)
        ctx.setTimingFunction_(_EASE_OUT)
        p.animator().setAlphaValue_(0.0)
        AppKit.NSAnimationContext.endGrouping()

        # NSAnimationContext 的 completionHandler 在 PyObjC 下不可靠，改用延时调度
        self.performSelector_withObject_afterDelay_(
            "_finishHide:", None, _HIDE_FINISH_DELAY
        )

    def _finishHide_(self, _sender):
        # 期间被 show 打断（_animating_out 已被清零）则不收尾
        if not self._animating_out:
            return
        if self._panel is not None:
            self._panel.orderOut_(None)
            self._panel.setAlphaValue_(1.0)
        self._animating_out = False
        self._visible = False

    def _forceHide(self):
        """兜底：连按 / 异常时直接隐藏，不留半透明残影。"""
        if self._panel is not None:
            self._panel.orderOut_(None)
            self._panel.setAlphaValue_(1.0)
        self._animating_out = False
        self._visible = False

    # ---------------- 红点呼吸 ----------------

    def _startBreath(self, view=None):
        view = view or self._dot
        if view is None or view.layer() is None:
            return
        layer = view.layer()
        if layer.animationForKey_(_BREATH_KEY) is not None:
            return  # 已在跑
        breath = CABasicAnimation.animationWithKeyPath_("opacity")
        pulse = view is self._wave
        breath.setDuration_(2.0 if pulse else _BREATH_DURATION)
        breath.setFromValue_(1.0)
        breath.setToValue_(0.5 if pulse else _BREATH_DIM)
        breath.setAutoreverses_(True)
        breath.setRepeatCount_(float("inf"))
        breath.setTimingFunction_(_EASE_IN_OUT)
        layer.addAnimation_forKey_(breath, _BREATH_KEY)

    def _stopBreath(self):
        for view in (self._dot, self._wave):
            if view is None or view.layer() is None:
                continue
            view.layer().removeAnimationForKey_(_BREATH_KEY)
            view.layer().setOpacity_(1.0)

    # ---------------- 定时刷新 ----------------

    def _startTimer(self):
        if self._timer is not None:
            self._timer.invalidate()
        self._timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            _TICK_INTERVAL, self, "tick:", None, True
        )

    def _stopTimer(self):
        if self._timer is not None:
            self._timer.invalidate()
            self._timer = None

    def tick_(self, _sender):
        if self._panel is None:
            return
        # 跟随鼠标：每 tick 把浮窗挪到鼠标上方（tick 在主线程，与 show 的 alpha 动画互不干扰）
        if self._follow_mouse and self._visible and not self._animating_out:
            self._panel.setFrame_display_(self._mouseFollowFrame(), False)
        try:
            levels = self._level_provider() or (0.0,) * _WAVE_BAR_COUNT
            levels = [rms_to_bar_level(float(rms or 0.0)) for rms in levels]
        except Exception as e:
            logger.warning("电平读取失败：%r", e)
            levels = [0.0] * _WAVE_BAR_COUNT
        if self._wave is not None:
            self._wave.setLevels_(levels)
            self._wave.updateSmooth()
        if self._label is not None:
            elapsed = max(0.0, time.monotonic() - self._start)
            mins = int(elapsed) // 60
            secs = int(elapsed) % 60
            self._label.setAttributedStringValue_(
                _makeAttributedString(f"{mins}:{secs:02d}", self._label_attrs)
            )
