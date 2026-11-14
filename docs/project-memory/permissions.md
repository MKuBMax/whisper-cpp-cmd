# 权限状态与授权流程（2026-11-15）

## 结构与边界

- `app/permissions.py` 的 `PermissionManager` 负责当前进程的系统查询、请求去重、等待超时和系统设置入口。授权状态每次从系统读取，不写入共用 config。
- 控制器只协调热键监听器恢复、菜单、设置页及常驻 sysref；设置页和菜单使用同一组查询。
- 麦克风、辅助功能是听写所需权限。输入监控单独展示为可选：当前 pynput listen-only event tap 在辅助功能授权后能工作。监听器是否真正建立另行检查，不能把线程存活或系统设置开关等同于可用。
- 屏幕与系统音频权限只用于系统参考消除。未确认授权时不启动 sysref helper，不在启动或按键路径隐式申请。用户点击权限行后由 App 请求。授权可用后仍维持常驻采集、按键只切段，音频算法与子进程隔离不变。
- 原生 API 出错显示“无法确认”，不声称“已拒绝”。屏幕录制 preflight 只能区分可用与未确认，不据此推断用户曾拒绝。
- 麦克风请求异步回调保留 PyObjC block metadata；屏幕权限请求放后台线程，保持 AppKit 主循环响应。IOHIDRequestAccess 不同步阻塞主线程。
- 设置页可见时每两秒静默刷新；只有权限变化时才触发监听器协调，不能每次轮询都拆建 event tap。返回应用、打开菜单也重新检查。
- sysref 启动失败后停止自动重试，页面提示重新检查或重启。主动重新检查或切换参考消除开关可重试。

## DEV / 标准版与签名

两者 bundle id、系统授权分别独立；共用配置不意味着共用权限。页面显示当前 App 名称并提供定位当前 App 的操作，修复时只处理该 App 的条目。

`run_dev_app.sh` 在 setup_dev.py、bootstrap、版本、图标和 Python/py2app 环境未变时复用已有 alias 启动器，只重启加载源码。构建指纹保存在 DEV App 内；需要变更启动器时才重建，减少 TCC 身份变化。

正式包目前仍是 ad hoc 签名。权限系统重构不能保证 macOS 在二进制替换后保留旧授权；不能伪造授权、篡改 TCC 数据库或启动时自动 reset。系统开关已开但当前进程仍未授权时，提示用户移除旧条目并添加当前 App；必要时重启。长期分发稳定身份需使用稳定签名证书。

## 参考实现

本次阅读的是以下固定提交，借鉴状态划分与交互流程，未引入其框架或复制整套实现：

- [VoiceInk OnboardingPermissionController](https://github.com/Beingpax/VoiceInk/blob/b5d1be9a7c7377dd059f37bb3e0f791b802d4001/VoiceInk/Features/Onboarding/State/OnboardingPermissionController.swift)：逐项请求、必需/可选、原生 preflight、拒绝后设置入口、授权后刷新。
- [Handy usePermissions](https://github.com/cjpais/Handy/blob/aca8985190c3ad7f361d8a80cb30f179513ed690/src/components/onboarding/usePermissions.ts)：等待状态、超时重试、授权后的输入初始化。
- [Handy #1618](https://github.com/cjpais/Handy/issues/1618)：更新后旧授权条目失效、引导窗口被系统弹窗遮挡的报告。问题报告是经验线索，不作为系统行为保证。

## 验收

自动测试覆盖静默检测、拒绝/未知/等待、请求去重、设置打开不等于授权、可选权限与热键恢复、helper 授权门槛、轮询不反复重建监听。

真实 DEV 测试由用户完成：拒绝/允许后返回页面、开关已开但旧身份失效、右 Command 连续两次听写、扬声器播放人声时参考消除两次录音。只有用户测试确认并授权后更新标准版。
