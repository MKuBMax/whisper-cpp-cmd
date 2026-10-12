# 重启后的验证

开发模式运行 `bash run_dev_app.sh` 后，不能立刻判断成功；发布模式运行
`ship_app.sh` 或正式版重启后也一样。脚本输出“已启动”只表示已发出启动请求。

必须等待约 10–15 秒，因为 App 启动需要加载模型、构建 pipeline 和启动后端。

DEV 进程验证：

~~~sh
pgrep -fl 'WhisperCppCmdDev.app/Contents/MacOS/WhisperCppCmdDev'
~~~

正式版进程验证：

~~~sh
pgrep -fl '/Applications/WhisperCppCmd.app/Contents/MacOS/WhisperCppCmd'
~~~

两者默认共用日志目录，查看应用日志：

~~~sh
tail -n 80 "$HOME/Library/Application Support/WhisperCppCmd/logs/whisper-cpp-cmd.log"
~~~

启动异常时，查看启动器输出与 Python 异常：

~~~sh
tail -n 80 "$HOME/Library/Application Support/WhisperCppCmd/logs/app-launcher.log"
~~~

以上是默认数据目录；显式设置 `WHISPER_CPP_CMD_DATA_DIR` 时，日志位于该目录的 `logs/` 下。

当前版本的进程应持续存活，应用日志中本次启动的时间段应出现“应用已启动，进入事件循环”；不要把共用日志里旧版本或上次启动的记录当作本次成功。只看到进程短暂存在，或在模型加载完成前检查，都不能算重启成功。
