"""One native window for setup, readiness and everyday preferences."""
import time
import AppKit
import objc
from Foundation import NSObject, NSTimer, NSBundle
from core.model_download import RECOMMENDED_MODEL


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
        self._model_popup_signature = None
        self._page_views = []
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
    def _label(self, title, x, y, w, h=22, size=13, secondary=False, parent=None):
        label = AppKit.NSTextField.labelWithString_(title)
        label.setFrame_(AppKit.NSMakeRect(x, y, w, h))
        label.setFont_(AppKit.NSFont.systemFontOfSize_(size))
        label.setTextColor_(AppKit.NSColor.secondaryLabelColor() if secondary else AppKit.NSColor.labelColor())
        (parent or self.window.contentView()).addSubview_(label)
        return label

    @objc.python_method
    def _button(self, title, action, x, y, w=110, parent=None):
        button = AppKit.NSButton.buttonWithTitle_target_action_(title, self, action)
        button.setFrame_(AppKit.NSMakeRect(x, y, w, 30))
        (parent or self.window.contentView()).addSubview_(button)
        return button

    @objc.python_method
    def _build_window(self):
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 620, 660),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setTitle_(self.app._permissions().identity["name"])
        self.window.setReleasedWhenClosed_(False)
        self.window.setDelegate_(self)
        self.window.center()

        content = self.window.contentView()
        self._label("说完，就输入。", 32, 595, 490, 40, 28)
        self._instruction = self._label("按住右 Command 说话，松开后自动输入。", 34, 562, 490, size=14)
        self._status = self._label("正在检查…", 34, 525, 550, 22, 13)

        self._page_selector = AppKit.NSSegmentedControl.alloc().initWithFrame_(
            AppKit.NSMakeRect(24, 478, 572, 30)
        )
        self._page_selector.setSegmentCount_(4)
        for index, title in enumerate(("听写", "系统权限", "输入偏好", "记录与维护")):
            self._page_selector.setLabel_forSegment_(title, index)
        self._page_selector.setTrackingMode_(AppKit.NSSegmentSwitchTrackingSelectOne)
        self._page_selector.setSelectedSegment_(0)
        self._page_selector.setTarget_(self)
        self._page_selector.setAction_("selectPage:")
        content.addSubview_(self._page_selector)

        self._page_views = [
            AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(20, 55, 580, 410))
            for _ in range(4)
        ]
        for index, page in enumerate(self._page_views):
            page.setHidden_(index != 0)
            content.addSubview_(page)

        self._build_dictation_page(self._page_views[0])
        self._build_permissions_page(self._page_views[1])
        self._build_preferences_page(self._page_views[2])
        self._build_tools_page(self._page_views[3])

        self._button("退出 CmdTalk", "quitApp:", 340, 15, 120)
        self._button("关闭窗口", "close:", 478, 15, 112).setKeyEquivalent_("\r")

    @objc.python_method
    def _build_dictation_page(self, page):
        self._label("语音模型", 12, 382, 300, size=15, parent=page)
        self._model = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            AppKit.NSMakeRect(10, 341, 556, 30), False
        )
        self._model.setTarget_(self)
        self._model.setAction_("selectModel:")
        page.addSubview_(self._model)
        self._model_detail = self._label("首次下载后完全离线", 12, 310, 556, secondary=True, parent=page)
        self._button("打开模型文件夹", "openModelsFolder:", 10, 270, 150, parent=page)
        self._reload = self._button("重新加载", "reloadModel:", 174, 270, 130, parent=page)

        self._label("听写控制", 12, 208, 260, size=15, parent=page)
        self._copy_result_button = self._button("复制最近结果", "copyLastResult:", 10, 160, 250, parent=page)
        self._pause_button = self._button("暂停监听", "togglePause:", 278, 160, 250, parent=page)
        self._label("没有输入光标时，识别结果会复制到剪贴板。", 12, 110, 550, size=12, secondary=True, parent=page)

    @objc.python_method
    def _build_permissions_page(self, page):
        identity = self.app._permissions().identity
        self._label("系统权限", 12, 382, 300, size=15, parent=page)
        self._label(f"当前应用：{identity['name']}", 12, 356, 550, secondary=True, parent=page)
        rows = (("microphone", "麦克风 · 必需", 322),
                ("accessibility", "辅助功能 · 必需", 290),
                ("input_monitoring", "输入监控 · 可选", 258),
                ("screen_capture", "屏幕与系统音频 · 可选", 226))
        for key, title, y in rows:
            self._label(title, 12, y + 4, 292, size=13, parent=page)
            self._permission_status_labels[key] = self._label("检查中", 318, y + 6, 105, size=12, secondary=True, parent=page)
            button = self._button("检查中…", "openPermission:", 432, y, 136, parent=page)
            button.setEnabled_(False)
            button.setIdentifier_(key)
            self._permission_buttons[key] = button
        self._permission_hint = self._label(
            "麦克风用于录音；辅助功能用于快捷键和自动输入。DEV 与正式版分别授权。",
            12, 192, 556, 30, size=11, secondary=True, parent=page
        )
        self._button("定位当前 App", "revealApp:", 10, 148, 130, parent=page)
        self._button("重新检查", "refreshPermissions:", 154, 148, 120, parent=page)

    @objc.python_method
    def _add_popup(self, page, title, action, x, label_y, width):
        self._label(title, x, label_y, width, size=12, parent=page)
        popup = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            AppKit.NSMakeRect(x, label_y - 32, width, 28), False
        )
        popup.setTarget_(self)
        popup.setAction_(action)
        page.addSubview_(popup)
        return popup

    @objc.python_method
    def _add_checkbox(self, page, title, action, x, y, width):
        checkbox = AppKit.NSButton.checkboxWithTitle_target_action_(title, self, action)
        checkbox.setFrame_(AppKit.NSMakeRect(x, y, width, 25))
        page.addSubview_(checkbox)
        return checkbox

    @objc.python_method
    def _build_preferences_page(self, page):
        self._label("输入偏好", 12, 382, 300, size=15, parent=page)
        self._microphone_popup = self._add_popup(page, "麦克风", "selectMicrophone:", 12, 342, 264)
        self._language_popup = self._add_popup(page, "识别语言", "selectLanguage:", 296, 342, 272)
        self._script_popup = self._add_popup(page, "中文输出", "selectChineseScript:", 12, 275, 264)
        self._hotkey_popup = self._add_popup(page, "录音快捷键", "selectHotkey:", 296, 275, 272)

        self._login_checkbox = self._add_checkbox(page, "登录时启动", "toggleLoginAtStartup:", 12, 211, 264)
        self._dock_checkbox = self._add_checkbox(page, "在 Dock 显示", "toggleShowInDock:", 296, 211, 272)
        self._overlay_checkbox = self._add_checkbox(page, "显示录音浮窗", "toggleOverlay:", 12, 178, 264)
        self._ref_cancel_checkbox = self._add_checkbox(page, "系统音频参考消除", "toggleRefCancel:", 296, 178, 272)

        self._label("术语表", 12, 124, 300, size=13, parent=page)
        self._button("编辑术语表…", "editGlossary:", 10, 80, 136, parent=page)
        self._button("应用术语表", "reloadGlossary:", 158, 80, 136, parent=page)
        self._label("修改术语后，点“应用术语表”重新加载当前模型。", 12, 41, 550, size=11, secondary=True, parent=page)

    @objc.python_method
    def _build_tools_page(self, page):
        self._label("记录与维护", 12, 382, 300, size=15, parent=page)
        self._label("查看本机听写记录和应用状态。", 12, 356, 550, secondary=True, parent=page)
        self._label("记录", 12, 310, 300, size=13, parent=page)
        self._button("统计面板…", "showStats:", 10, 268, 250, parent=page)
        self._button("最近语音记录", "showAudioArchive:", 278, 268, 250, parent=page)
        self._label("应用维护", 12, 198, 300, size=13, parent=page)
        self._button("检查更新…", "checkForUpdates:", 10, 156, 250, parent=page)
        self._button("导出诊断报告…", "exportDiagnostic:", 278, 156, 250, parent=page)
        self._label("统计、音频归档和诊断报告保存在本机。", 12, 103, 550, size=12, secondary=True, parent=page)

    @objc.python_method
    def _sync_popup(self, popup, options):
        options = list(options or [])
        desired = [(str(item.get("title", "")), item.get("value")) for item in options]
        current = [
            (str(popup.itemAtIndex_(index).title()), popup.itemAtIndex_(index).representedObject())
            for index in range(popup.numberOfItems())
        ]
        if current != desired:
            popup.removeAllItems()
            for title, value in desired:
                popup.addItemWithTitle_(title)
                popup.itemAtIndex_(popup.numberOfItems() - 1).setRepresentedObject_(value)
        selected = next(
            (index for index, item in enumerate(options) if item.get("selected")),
            0 if options else None,
        )
        if selected is not None:
            popup.selectItemAtIndex_(selected)
        popup.setEnabled_(bool(options))

    @objc.python_method
    def _sync_model_popup(self, names, selected_model, downloader_active):
        names = sorted(names)
        if downloader_active:
            action_title = "取消模型下载"
        elif self.app.settings.model_exists(RECOMMENDED_MODEL):
            action_title = "加载 Whisper Turbo"
        else:
            action_title = "下载 Whisper Turbo…"
        signature = (tuple(names), action_title)
        if signature != self._model_popup_signature:
            self._model.removeAllItems()
            if names:
                for name in names:
                    self._model.addItemWithTitle_(name)
                    self._model.itemAtIndex_(self._model.numberOfItems() - 1).setRepresentedObject_(name)
            else:
                self._model.addItemWithTitle_("尚未下载模型")
                self._model.itemAtIndex_(0).setEnabled_(False)
            self._model.menu().addItem_(AppKit.NSMenuItem.separatorItem())
            action_item = self._model.menu().addItemWithTitle_action_keyEquivalent_(
                action_title, None, ""
            )
            action_item.setRepresentedObject_("__recommended_model_action__")
            action_item.setEnabled_(True)
            self._model_popup_signature = signature

        if selected_model in names:
            self._model.selectItemWithTitle_(selected_model)
        elif not names:
            self._model.selectItemWithTitle_("尚未下载模型")
        elif self._model.selectedItem() is None or self._model.selectedItem().title() not in names:
            self._model.selectItemAtIndex_(0)

    @objc.python_method
    def _set_checkbox(self, checkbox, enabled):
        checkbox.setState_(
            AppKit.NSControlStateValueOn if enabled else AppKit.NSControlStateValueOff
        )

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
        self._model_names = names
        busy = getattr(self.app, "_pipeline_transitioning", False)
        active = self.app._state in {"recording", "processing"}
        downloader = self.app._model_download
        self._sync_model_popup(names, settings.current_model, downloader.active)
        self._model.setEnabled_(not busy and not active)
        self._reload.setEnabled_(bool(names) and not busy and not active and not downloader.active)
        self._copy_result_button.setEnabled_(bool(getattr(self.app, "_last_transcript", "")))
        self._pause_button.setTitle_("恢复监听" if self.app._paused else "暂停监听")

        self._sync_popup(self._microphone_popup, self.app._get_available_microphones())
        self._sync_popup(self._language_popup, self.app._get_language_options())
        self._sync_popup(self._script_popup, self.app._get_chinese_script_options())
        self._sync_popup(self._hotkey_popup, self.app._get_hotkey_options())
        for popup in (self._microphone_popup, self._language_popup, self._script_popup, self._hotkey_popup):
            popup.setEnabled_(not busy and not active and popup.numberOfItems() > 0)

        login_item = getattr(self.app.status_bar, "login_at_startup_item", None)
        login_enabled = bool(
            login_item is not None
            and login_item.state() == AppKit.NSControlStateValueOn
        )
        self._set_checkbox(self._login_checkbox, login_enabled)
        self._set_checkbox(self._dock_checkbox, bool(settings.show_in_dock))
        self._set_checkbox(self._overlay_checkbox, bool(settings.show_overlay))
        self._set_checkbox(self._ref_cancel_checkbox, bool(settings.ref_cancel))
        self._ref_cancel_checkbox.setEnabled_(not busy and not active)

        pipeline = self.app.pipeline
        model_ready = bool(pipeline and pipeline.is_initialized and not self.app._model_setup_required)
        microphone_capture = self.app.get_microphone_capture_readiness()
        if downloader.message:
            self._model_detail.setStringValue_(downloader.message)
        elif model_ready:
            self._model_detail.setStringValue_(f"{settings.current_model} · MLX 本地识别")
        else:
            self._model_detail.setStringValue_("请先将 MLX 模型放入模型文件夹")
        if busy:
            state = "正在加载模型…"
        elif not model_ready:
            state = "从模型菜单下载或选择模型，即可开始使用"
        elif (permission_issue := self.app.get_required_permission_issue(permissions)):
            state = permission_issue
        elif microphone_capture["status"] == "preparing":
            state = "正在准备麦克风输入…"
        elif microphone_capture["status"] == "unavailable":
            state = "麦克风权限已允许，但音频输入设备未就绪"
        elif not self.app._keyboard_listener_is_healthy():
            state = "辅助功能已允许，但快捷键监听器未就绪"
        else:
            state = {"recording": "正在听你说话…", "processing": "正在识别…", "paused": "已暂停 · 在听写页恢复", "error": "上次录音未完成，请重试"}.get(self.app._state, "已就绪 · 随时按住快捷键开始")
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

    def selectPage_(self, sender):
        selected = int(sender.selectedSegment())
        for index, page in enumerate(self._page_views):
            page.setHidden_(index != selected)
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

    def selectModel_(self, sender):
        item = sender.selectedItem()
        value = item.representedObject() if item is not None else None
        if value == "__recommended_model_action__":
            if self.app._model_download.active:
                self.app._model_download.cancel()
            else:
                self.app.download_recommended_model()
            self.refresh()
            return
        name = str(value or sender.titleOfSelectedItem())
        if name in self._model_names:
            self.app.load_model_async(name)

    def _selected_value(self, sender):
        item = sender.selectedItem()
        return item.representedObject() if item is not None else None

    def selectMicrophone_(self, sender):
        value = self._selected_value(sender)
        self.app.select_microphone(None if value == "__default__" else str(value))
        self.refresh()

    def selectLanguage_(self, sender):
        value = self._selected_value(sender)
        if value is not None:
            self.app.select_language(str(value))
        self.refresh()

    def selectChineseScript_(self, sender):
        value = self._selected_value(sender)
        if value is not None:
            self.app.select_chinese_script(str(value))
        self.refresh()

    def selectHotkey_(self, sender):
        value = self._selected_value(sender)
        if value is not None:
            self.app.select_hotkey(str(value))
        self.refresh()

    def toggleLoginAtStartup_(self, sender):
        self.app.toggle_login_at_startup()

    def toggleShowInDock_(self, sender):
        self.app.toggle_show_in_dock()
        self.refresh()

    def toggleOverlay_(self, sender):
        self.app.toggle_overlay()
        self.refresh()

    def toggleRefCancel_(self, sender):
        self.app.toggle_ref_cancel()
        self.refresh()

    def editGlossary_(self, sender):
        self.app.edit_glossary()

    def reloadGlossary_(self, sender):
        self.app.reload_glossary()

    def reloadModel_(self, sender):
        name = self.app.settings.current_model
        if name not in self._model_names and self._model_names:
            name = self._model_names[0]
        self.app.load_model_async(name, force=True)

    def openModelsFolder_(self, sender):
        self.app.open_models_folder()

    def copyLastResult_(self, sender):
        self.app.copy_last_result()

    def togglePause_(self, sender):
        self.app.toggle_pause()
        self.refresh()

    def showStats_(self, sender):
        self.app.show_stats()

    def checkForUpdates_(self, sender):
        self.app.check_for_updates()

    def exportDiagnostic_(self, sender):
        self.app.export_diagnostic_report()

    def showAudioArchive_(self, sender):
        menu = self.app.status_bar.audio_archive_submenu
        event = AppKit.NSApplication.sharedApplication().currentEvent()
        if event is not None:
            AppKit.NSMenu.popUpContextMenu_withEvent_forView_(menu, event, self.window.contentView())
        else:
            frame = sender.frame()
            point = AppKit.NSMakePoint(frame.origin.x, frame.origin.y + frame.size.height)
            menu.popUpMenuPositioningItem_atLocation_inView_(None, point, self.window.contentView())

    def quitApp_(self, sender):
        self.app.shutdown()

    def inputMonitoring_(self, sender):
        self.app.check_input_monitoring_permission()

    def showPreferences_(self, sender):
        if self.window is None:
            self.show()
        self._page_selector.setSelectedSegment_(2)
        self.selectPage_(self._page_selector)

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
