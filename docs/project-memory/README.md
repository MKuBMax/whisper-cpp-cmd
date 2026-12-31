# CmdTalk 项目记忆

这是从 Claude Code 项目 memory 迁移到仓库的长期项目背景，初次整理于 2026-08-15；开发与部署说明于 2026-09-30 同步更新。

## 怎么使用

- [AGENTS.md](../../AGENTS.md) 保存每次开发都必须遵守的短规则。
- 本目录保存决策背景、实测数据和维护注意事项；涉及某个领域时读取对应专题，不需要每次展开所有历史。
- 代码、测试和用户最新确认优先于记忆文档。发现记忆过期时，先以当前实现为准，再更新文档。
- 不把完整 Claude 或 Codex 会话历史复制进仓库；这里只保留可复用的项目知识。

## 项目概览

- [项目概览与架构](project-overview.md)
- [Python 环境](project-python-env.md)
- [路线图与明确不做项](project-roadmap.md)
- [开发与部署流程](project-dev-workflow.md)
- [重启后的验证](restart-verify-process.md)

开发/发布模式边界以 [开发与部署流程](project-dev-workflow.md) 为准：默认在项目根目录运行 `bash run_dev_app.sh`，构建并启动 `build/dev/CmdTalkDev.app`，不会安装到“应用程序”；`run_dev.sh` 已下线。只有用户明确授权发布时才运行 `ship_app.sh`，替换 `/Applications/CmdTalk.app`。

- [系统权限与授权流程](permissions.md)：当前 App 身份、逐项授权、可选权限、DEV 启动器复用与签名限制。
- [快捷键与主窗口界面](hotkeys-and-interface.md)：自定义按键录制、全局按下/松开匹配，AppKit Liquid Glass 导航分层，以及主窗口/统计面板/录音胶囊共用的 `ui.theme` + `ui.chrome` 界面语言。
- [听写统计面板](stats-window.md)：统计窗口的数据源、表格结构和 2026-12-31 重排后的布局。

## 已验证的工程决策

- [剪贴板：NSPasteboard 优先](clipboard-nspasteboard-preference.md)
- [PyObjC GUI 的 signal pump](pyobjc-signal-pump.md)
- [音频卡死根因：僵尸 AudioUnit](hang-root-cause-zombie-audiounit.md)
- [音频自愈策略对比](audio-strategy-github-comparison.md)
- [音频自愈系统维护禁区](audio-self-healing-maintenance.md)
- [扬声器音乐串扰与系统音频参考消除](music-bleed-ref-cancel.md)（关键方案：常驻采集 + 频点相干，维护禁区）
- [最近识别音频归档](audio-archive.md)：保留最近 10 次交给识别管线的音频和结果，供长语音问题分析
- [MLX Audio 推理引擎](mlx-audio-migration.md)：当前模型格式、常驻 worker、Silero VAD、下载和超时自愈边界
- [听写可观测性](perf-observability.md)：perf.jsonl 扩展字段、失败原因枚举、分段耗时与统计面板；含去重和字段同步禁区
- [ORCA 与本项目音频处理对比](orca-audio-processing-comparison.md)：历史记录，描述当时的 whisper.cpp 引擎；当前实现见 [MLX Audio 推理引擎](mlx-audio-migration.md)
- [GUI 子进程 UTF-8 坑](gui-subprocess-ascii-decode-trap.md)
- [浮窗材质实验与当前样式](overlay-glass-experiments.md)
- [输入光标定位](caret-positioning.md)：AX 正常时读插入点；AX 树不含编辑区时使用本机屏幕合成裁剪的像素差分检测闪烁光标。
- [录音中的实时转写预览](live-transcription-preview.md)：本地按停顿提交短句预览，松键后仍以完整录音的最终识别为准；系统参考消除开启时跳过未经消除的实时预览。

## 产品方向

- [产品灵感与路线修正](product-inspiration-roadmap.md)


## 当前产品收敛

- [2026-09-05 简约体验审计与重构](simple-experience-audit.md)：最新用户目标、已确认缺陷、修复范围与验收边界；优先于旧欢迎页、仪表盘和常驻胶囊方案。
- [简约体验重构后续待办](../REFACTOR_TODO.md)：当前交接状态、未完成的真机验收、界面打磨与交付收尾。
