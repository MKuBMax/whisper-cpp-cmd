"""One native window for setup, readiness and everyday preferences."""
import time
import AppKit
import objc
from Foundation import NSObject, NSTimer, NSBundle


class DashboardWindowController(NSObject):
    def initWithApp_(self, app):
        self = objc.super(DashboardWindowController, self).init()
        if self is None:
            return None
        self.app = app
        self.window = None
        self._permission_status_labels = {}
        self._permission_buttons = {}
        self._model_names = []
        self._permission_timer = None
        self._permission_request_result = None
        self._permission_request_result_expires_at = None
        return self

    @objc.python_method
    def show(self):
        if self.window is None:
            self._build_window()
        self.app.refresh_accessibility_permission_status()
        self.refresh()
        if self._permission_timer is None:
            self._permission_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                2.0, self, "pollPermissions:", None, True)
        self.window.makeKeyAndOrderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    @objc.python_method
    def _label(self, title, x, y, w, h=22, size=13, secondary=False):
        label = AppKit.NSTextField.labelWithString_(title)
        label.setFrame_(AppKit.NSMakeRect(x, y, w, h))
        label.setFont_(AppKit.NSFont.systemFontOfSize_(size))
        label.setTextColor_(AppKit.NSColor.secondaryLabelColor() if secondary else AppKit.NSColor.labelColor())
        self.window.contentView().addSubview_(label)
        return label

    @objc.python_method
    def _button(self, title, action, x, y, w=110):
        button = AppKit.NSButton.buttonWithTitle_target_action_(title, self, action)
        button.setFrame_(AppKit.NSMakeRect(x, y, w, 30))
        self.window.contentView().addSubview_(button)
        return button

    @objc.python_method
    def _build_window(self):
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 620, 760),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setTitle_(self.app._permissions().identity["name"])
        self.window.setReleasedWhenClosed_(False)
        self.window.setDelegate_(self)
        self.window.center()
        self._label("说完，就输入。", 32, 695, 490, 40, 30)
        self._instruction = self._label("按住右 Command 说话，松开后自动输入。", 34, 662, 490, size=14)
        self._label("没有输入光标时，文字会复制到剪贴板并提示你。", 34, 636, 490, secondary=True)
        self._status = self._label("正在检查…", 34, 592, 490, 28, 16)
        self._label("语音模型", 34, 548, 300, size=15)
        self._model = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(AppKit.NSMakeRect(32, 509, 310, 30), False)
        self._model.setTarget_(self)
        self._model.setAction_("selectModel:")
        self.window.contentView().addSubview_(self._model)
        self._download_button = self._button("下载推荐模型", "downloadModel:", 350, 509, 176)
        self._model_detail = self._label("Turbo · 约 600 MB · 下载后完全离线", 34, 480, 490, secondary=True)
        self._button("打开模型文件夹", "openModelsFolder:", 30, 444, 145)
        self._reload = self._button("重新加载", "reloadModel:", 182, 444)
        identity = self.app._permissions().identity
        self._label("系统权限", 34, 402, 300, size=15)
        self._label(f"请授权当前应用：{identity['name']}", 34, 371, 550, secondary=True)
        rows = (("microphone", "麦克风 · 必需", "录音用于本地识别", 322),
                ("accessibility", "辅助功能 · 必需", "全局快捷键与自动输入", 268),
                ("input_monitoring", "输入监控 · 可选", "快捷键异常时可单独授权", 214),
                ("screen_capture", "屏幕与系统音频 · 可选", "仅采集系统声音，用于消除扬声器串音", 160))
        for key, title, detail, y in rows:
            self._label(title, 34, y + 15, 225)
            self._label(detail, 34, y - 7, 330, size=11, secondary=True)
            self._permission_status_labels[key] = self._label("检查中", 350, y + 9, 125, size=12, secondary=True)
            button = self._button("检查中…", "openPermission:", 478, y + 3, 112)
            button.setEnabled_(False)
            button.setIdentifier_(key)
            self._permission_buttons[key] = button
        self._permission_hint = self._label("DEV 与正式版分别授权；只需为当前应用操作。", 34, 116, 550, size=12, secondary=True)
        self._button("定位当前 App", "revealApp:", 30, 78, 130)
        self._button("重新检查", "refreshPermissions:", 167, 78, 110)
        self._label("若系统开关已开但仍未检测到，请移除旧条目，再添加当前 App。", 34, 53, 550, size=11, secondary=True)
        self._button("输入偏好…", "showPreferences:", 30, 15, 135)
        self._button("关闭窗口", "close:", 478, 15, 112).setKeyEquivalent_("\r")

    @objc.python_method
    def refresh(self):
        if self.window is None:
            return
        settings = self.app.settings
        hotkeys = {o["value"]: o["title"] for o in self.app._get_hotkey_options()}
        self._instruction.setStringValue_(f"按住{hotkeys.get(settings.hotkey, chr(8984))} 说话，松开后自动输入。")
        permissions = self.app.get_permission_details()
        self._last_permission_snapshot = {
            key: state.status for key, state in permissions.items()
        }
        self.update_permission_status(permissions)
        names = sorted(settings.list_available_models())
        if names != self._model_names or self._model.numberOfItems() == 0:
            self._model_names = names
            self._model.removeAllItems()
            self._model.addItemsWithTitles_(names or ["尚未下载模型"])
        if settings.current_model in names:
            self._model.selectItemWithTitle_(settings.current_model)
        busy = getattr(self.app, "_pipeline_transitioning", False)
        active = self.app._state in {"recording", "processing"}
        downloader = self.app._model_download
        self._model.setEnabled_(bool(names) and not busy and not active)
        self._reload.setEnabled_(bool(names) and not busy and not active and not downloader.active)
        self._download_button.setTitle_("取消下载" if downloader.active else "下载推荐模型")
        self._download_button.setEnabled_(downloader.active or (not busy and not active))
        pipeline = self.app.pipeline
        model_ready = bool(pipeline and pipeline.is_initialized and not self.app._model_setup_required)
        microphone_capture = self.app.get_microphone_capture_readiness()
        if downloader.message:
            self._model_detail.setStringValue_(downloader.message)
        elif model_ready:
            self._model_detail.setStringValue_(f"{settings.current_model} · 本地识别")
        else:
            self._model_detail.setStringValue_("Turbo · 约 600 MB · 下载后完全离线")
        if busy:
            state = "正在加载模型…"
        elif not model_ready:
            state = "下载或选择一个模型，即可开始设置"
        elif (permission_issue := self.app.get_required_permission_issue(permissions)):
            state = permission_issue
        elif microphone_capture["status"] == "preparing":
            state = "正在准备麦克风输入…"
        elif microphone_capture["status"] == "unavailable":
            state = "麦克风权限已允许，但音频输入设备未就绪"
        elif not self.app._keyboard_listener_is_healthy():
            state = "辅助功能已允许，但快捷键监听器未就绪"
        else:
            state = {"recording": "正在听你说话…", "processing": "正在识别…", "paused": "已暂停，可从菜单栏恢复", "error": "上次录音未完成，请重试"}.get(self.app._state, "已就绪 · 随时按住快捷键开始")
        self._status.setStringValue_(state)

    @objc.python_method
    def update_permission_status(self, statuses):
        details = statuses or self.app.get_permission_details()
        for key, label in self._permission_status_labels.items():
            state = details[key]
            label.setStringValue_(state.label)
            button = self._permission_buttons[key]
            button.setTitle_(state.action_for(key))
            button.setEnabled_(state.status not in {"granted", "waiting", "restricted"})
        if getattr(self.app, "_sysref_start_failed", False):
            hint = "系统参考采集未启动；授权后请重新检查，必要时重启当前 App。"
        elif self.app.settings.ref_cancel and not details["screen_capture"].granted:
            hint = "系统参考消除待授权；普通听写可用。授权后返回此页检查。"
        else:
            hint = "DEV 与正式版分别授权；只需为当前应用操作。"
        result = self._permission_request_result
        if result is not None:
            current_state = details.get(result.permission)
            if (current_state is None
                    or (result.outcome in {"already_granted", "granted"}
                        and not current_state.granted)):
                self._permission_request_result = None
                self._permission_request_result_expires_at = None
            else:
                was_pending = result.pending
                result = result.with_latest_state(current_state)
                now = time.monotonic()
                if was_pending and not result.pending:
                    self._permission_request_result_expires_at = now + 8.0
                expires_at = self._permission_request_result_expires_at
                if not result.pending and expires_at is not None and now >= expires_at:
                    self._permission_request_result = None
                    self._permission_request_result_expires_at = None
                else:
                    self._permission_request_result = result
                    hint = result.message
        self._permission_hint.setStringValue_(hint)

    @objc.python_method
    def show_permission_request_result(self, result):
        self._permission_request_result = result
        self._permission_request_result_expires_at = (
            None if result.pending else time.monotonic() + 8.0
        )
        if self.window is not None and self.window.isVisible():
            self.refresh()

    def openPermission_(self, sender):
        self.app.request_permission(str(sender.identifier()))

    def refreshPermissions_(self, sender):
        self.app._sysref_start_failed = False
        self.app.refresh_accessibility_permission_status()

    def pollPermissions_(self, sender):
        if self.window is None or not self.window.isVisible():
            return
        statuses = self.app.get_permission_status()
        if statuses != getattr(self, "_last_permission_snapshot", None):
            self.app.refresh_accessibility_permission_status()
        self.refresh()

    def revealApp_(self, sender):
        path = self.app._permissions().identity["path"]
        AppKit.NSWorkspace.sharedWorkspace().selectFile_inFileViewerRootedAtPath_(path, "")

    def downloadModel_(self, sender):
        if self.app._model_download.active:
            self.app._model_download.cancel()
        else:
            self.app.download_recommended_model()
        self.refresh()

    def selectModel_(self, sender):
        self.app.load_model_async(str(sender.titleOfSelectedItem()))

    def reloadModel_(self, sender):
        name = self.app.settings.current_model
        if name not in self._model_names and self._model_names:
            name = self._model_names[0]
        self.app.load_model_async(name, force=True)

    def openModelsFolder_(self, sender):
        self.app.open_models_folder()

    def inputMonitoring_(self, sender):
        self.app.check_input_monitoring_permission()

    def showPreferences_(self, sender):
        menu = self.app.status_bar.preferences_menu
        menu.popUpMenuPositioningItem_atLocation_inView_(None, AppKit.NSMakePoint(34, 62), self.window.contentView())

    def close_(self, sender):
        if self.window is None:
            return
        # ``performClose_`` can be ignored for a non-document utility window
        # when the app is a menu-bar accessory. Explicitly order it out so the
        # window never traps the user in onboarding, while the app keeps
        # running in the menu bar/Dock.
        self.window.orderOut_(None)
        self.windowWillClose_(None)

    def cancelOperation_(self, sender):
        self.close_(sender)

    def windowWillClose_(self, notification):
        if self._permission_timer is not None:
            self._permission_timer.invalidate()
            self._permission_timer = None
        self.app.settings.onboarding_completed = True
        self.app.settings.save()
