#!/bin/sh
set -eu

cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "找不到 $PYTHON。请安装 Python 3.9 或更高版本，或设置 PYTHON 指向可执行文件。" >&2
    exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    echo "需要 Python 3.9 或更高版本：$($PYTHON --version 2>&1)" >&2
    exit 1
fi

if [ ! -f server_config.json ] && [ -f server_config.example.json ]; then
    cp server_config.example.json server_config.json
fi

exec "$PYTHON" -B server.py "$@"
