# GUI 子进程 UTF-8 坑

CmdTalk 是从 LaunchServices 启动的 py2app GUI，通常没有 TTY。在这种环境里，subprocess.run(..., text=True) 的默认解码可能退化为 ASCII。

只要子进程输出包含中文设备名、中文命令行或中文剪贴板内容，就可能触发 UnicodeDecodeError。很多调用被 broad except 吞掉后，会表现为功能静默失效。

## 新增 subprocess 的规则

优先使用：

~~~python
subprocess.run(..., encoding="utf-8", errors="replace")
~~~

或者使用 bytes，并显式调用 decode("utf-8")。

已盘点并修复的重点区域包括 process_guard.py、sysref.py 和 clipboard.py。模型进程把输出重定向到文件的 text=True 不经过 Python 解码，不属于同一风险。

看到 UnicodeDecodeError: 'ascii' codec 时，优先排查真实 GUI 进程，而不是只在终端里复现；终端环境通常无法复现该问题。

## 2026-12-31：正式版模型加载失败（第三方库里的无 encoding 读取）

第一次 ship 后正式版启动就失败：MLX worker 在 `import mlx_audio.stt` 时抛
`UnicodeDecodeError: 'ascii' codec can't decode byte 0xe2 in position 636`。

- 触发点是第三方库：`mlx_audio/registry.py` 的 `_remapping()` 用
  `Path.read_text()`（不带 encoding）读 `mlx_audio/stt/utils.py`，该文件第 636 字节是
  破折号 `\xe2\x80\x94`。我们改不了库里的调用点。
- DEV App 从终端启动带 `LANG=C.UTF-8`，所以一直没暴露；正式版由 LaunchServices
  启动，没有任何 locale 环境变量。

**实测结论（重要）：给内置解释器传环境变量没用。** 用 `env -i` 直接驱动已安装
bundle 的 worker 验证过，`PYTHONUTF8=1`、`LANG=en_US.UTF-8`、`LC_ALL=en_US.UTF-8`
三者都无法让它改用 UTF-8；只有**进程内** `locale.setlocale(locale.LC_CTYPE, ...)`
有效（它改变 `nl_langinfo(CODESET)`，`open()` 和 `read_text()` 的默认编码跟着变）。

修法：`config/runtime_locale.py` 的 `force_utf8_locale()` 做两件事——把当前进程的
LC_CTYPE 设为 UTF-8 locale，并把 `PYTHONUTF8`/`LANG` 写进 `os.environ` 供 mlx worker
和音频 worker 继承（两者都从 `app_bootstrap.py` 进入，所以入口顶部调一次就覆盖）。
`app_bootstrap.py` 和 `main.py` 都在最顶部调用，且必须早于 `app.controller` 导入。

复查方法（不用真录音）：

~~~bash
(printf '%s\n' '{"id":"1","operation":"load","model_path":"/nonexistent"}'; sleep 6) \
  | env -i /Applications/CmdTalk.app/Contents/MacOS/CmdTalk \
      --cmdtalk-mlx-worker --models-dir "$PWD/models"
~~

修好前返回 ascii 解码错误，修好后返回「MLX 模型目录不存在」，说明 import 已经过了。

新增回归：`tests/test_app_bootstrap.py` 钉住 bootstrap 导入时就修正环境，以及
`main.py` 的修正早于 `from app.controller import`。


