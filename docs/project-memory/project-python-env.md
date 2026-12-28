# Python 环境

本项目的 pyobjc、pynput、sounddevice、opencc、MLX Audio、MLX 和 pytest 安装在 .venv-arm64，不能假设 Conda base 环境包含这些依赖。

使用项目解释器：

~~~sh
.venv-arm64/bin/python -m pytest
.venv-arm64/bin/python -c "import AppKit, sounddevice, opencc"
~~~

当前环境是 Apple Silicon macOS、Python 3.14，解释器指向 Homebrew 的 python@3.14。MLX Audio 0.6.13 当前依赖 MLX 0.32.4 或更新版本；本项目的已锁定 wheel 需要 macOS 27 或更新版本。

首次准备或更新开发环境时，使用项目解释器安装依赖：

~~~sh
.venv-arm64/bin/python -m pip install -r requirements.txt -r requirements-dev.txt
~~~

全局开发规则可能要求使用 Conda，但本项目的依赖只在 .venv-arm64 中完整可用；运行测试、冒烟检查和项目脚本时以本项目环境为准。

