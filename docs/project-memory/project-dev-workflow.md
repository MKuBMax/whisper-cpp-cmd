# 开发与部署流程

## App 位置与查找

| 版本 | App 位置 | 用途 |
| --- | --- | --- |
| DEV 开发版 | `<项目目录>/build/dev/WhisperCppCmdDev.app` | 引用源码的本机开发启动器 |
| 正式版 | `/Applications/WhisperCppCmd.app` | standalone 安装与使用 |

当前本机项目检出对应的 DEV App 完整路径为：

```text
/Users/mkbm/work/app/whisper-cpp-cmd/build/dev/WhisperCppCmdDev.app
```

项目位于其他目录时，以该项目根目录下的 `build/dev/WhisperCppCmdDev.app` 为准。
DEV 启动脚本只生成项目内的 App，不会安装到 `/Applications`，因此在“应用程序”文件夹中找不到 DEV 是正常的。

在项目根目录运行以下命令，可在 Finder 中选中 DEV App：

```sh
open -R build/dev/WhisperCppCmdDev.app
```

也可以在 Finder 按 `⌘⇧G`，输入 App 所在的 `build/dev/` 完整路径。
如果目录或 App 不存在，在开发环境已准备好的前提下，运行 `bash run_dev_app.sh` 重新生成并启动。
`build/dev/` 不提交 Git；`.py2app-build-dev/` 和 `.py2app-dist-dev/` 是脚本生成的构建临时目录，开发入口始终使用 `build/dev/` 中的 App。

## 模式边界

项目有两个互斥工作模式。默认是开发模式。

### 开发模式（默认）

用于改代码、调试和让用户试用。需先准备好项目 `.venv-arm64` 环境，包含 py2app 和运行依赖，详见[Python 环境](project-python-env.md)；启动脚本不负责创建环境。在项目根目录运行：

```sh
bash run_dev_app.sh
```

脚本先通过 `scripts/single_instance.sh` 停掉正式版和旧 DEV，再启动（构建输入变化时才重建；源码改动复用已有 alias 启动器以减少授权身份变化）
`build/dev/WhisperCppCmdDev.app`。正式版与 DEV 同时只跑一个，日常开发统一使用此脚本管理切换与重启。

切回已经安装的正式版时，先退出 DEV，再从“应用程序”打开 `/Applications/WhisperCppCmd.app`；无需重新构建或运行发布脚本。

DEV 使用 py2app alias 模式，直接引用项目源码和项目 `.venv-arm64` 环境；修改源码后重新运行脚本即可加载改动。它依赖当前本机项目及 Python 环境，不作为独立分发包。

DEV 的 bundle id 为 `com.mkbm.whispercppcmd.dev`，显示名称为 `Whisper CPP CMD DEV`；
正式版的 bundle id 为 `com.mkbm.whispercppcmd`。两者系统授权身份独立，首次运行 DEV 时需要为 `WhisperCppCmdDev` 单独允许麦克风和辅助功能权限。

两者默认共用 `~/Library/Application Support/WhisperCppCmd/` 下的 `config.json`、日志和历史，切换版本不会创建第二套默认数据。DEV 中修改配置也会影响正式版；模型和历史的实际路径以配置中的路径为准。

裸 Python 启动（`run_dev.sh`）已下线：无 bundle 权限身份且会与 DEV 双跑抢热键。
测试仍使用 `.venv-arm64/bin/python -m pytest tests/`，无需启动 GUI。
DEV 启动或重启后必须等待 10–15 秒，并按[重启后的验证](restart-verify-process.md)确认当前进程和本次启动的日志。

### 发布模式（需要用户明确授权）

只有用户明确说“准备发布”“发布正式版”或“安装正式版”后，才运行：

```sh
bash ship_app.sh
```

这会构建 standalone 包、替换 `/Applications/WhisperCppCmd.app` 并重启。用户说“继续开发”“试一下”“验证样式/功能”都不构成发布授权。

## 正式版本机安装与审核

进入发布模式并得到用户明确授权后运行：

~~~sh
bash ship_app.sh
~~~

这一步通过 `build_app.sh`/`package_app.sh` 生成 standalone 包，替换 `/Applications/WhisperCppCmd.app` 后启动，用于审核正式安装包。日常功能试用使用 DEV App，不能用发布脚本代替开发重启。

在发布模式下，如果只需要生成 standalone 分发包、不替换当前安装，可运行：

~~~sh
bash build_app.sh
~~~

`restart_app.sh` 仅用于 standalone 正式包，默认目标为 `/Applications/WhisperCppCmd.app`；DEV 重启使用 `bash run_dev_app.sh`。

## 提交阶段

代码提交、合并或重启不会自动进入发布模式。除非用户明确授权发布，否则继续使用开发模式。

纯文档或非代码改动，例如 AGENTS.md、README 和本目录记忆文档，不需要 ship。

## 纪律

代码改动完成后在开发模式让用户审核；用户明确准备发布后才 ship。发布重启后等待 10–15 秒，再检查进程和日志。

## standalone 发布

正式分发使用仓库根目录的 `VERSION` 和项目 `.venv-arm64/bin/python`，通过
`bash package_app.sh` 生成 Apple Silicon standalone zip。默认使用 ad hoc
签名；配置 `WHISPER_CPP_CMD_SIGNING_IDENTITY`、
`WHISPER_CPP_CMD_NOTARY_PROFILE` 和 `WHISPER_CPP_CMD_NOTARIZE=true` 后才提交
Developer ID notarization。更新 helper 位于 App 的 `Contents/Resources/update_app.sh`，
只在 standalone 包中运行，并在当前 App 退出后执行替换和失败回滚。
