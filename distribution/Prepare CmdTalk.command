#!/bin/zsh

set -euo pipefail

APP_DATA_DIR="$HOME/Library/Application Support/CmdTalk"
MODEL_DIR="$APP_DATA_DIR/models"

mkdir -p "$MODEL_DIR"
open "$MODEL_DIR"

echo
echo "模型目录已打开："
echo "$MODEL_DIR"
echo
echo "模型和 Hugging Face 缓存保存在这个目录。请双击 CmdTalk.app，在“听写”页的模型下拉菜单中选择“下载 Whisper Turbo…”。"
echo "按回车关闭此窗口。"
read -r
