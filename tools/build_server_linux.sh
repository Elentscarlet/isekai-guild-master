#!/bin/sh
# Build a native Linux server (PyInstaller) and package it as a tar.gz.
# Run on Linux: ./tools/build_server_linux.sh [--onefile]
set -eu

ROOT=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

PYTHON=${PYTHON:-python3}
MODE=onedir
if [ "${1:-}" = "--onefile" ]; then
    MODE=onefile
    shift
fi
if [ "${1:-}" = "--onedir" ]; then
    shift
fi
if [ "$#" -gt 0 ]; then
    echo "未知参数: $*" >&2
    echo "用法: $0 [--onedir|--onefile]" >&2
    exit 2
fi

if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "找不到 $PYTHON。请安装 Python 3.9+，或设置 PYTHON 指向可执行文件。" >&2
    exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    echo "需要 Python 3.9 或更高版本：$("$PYTHON" --version 2>&1)" >&2
    exit 1
fi
if ! "$PYTHON" -c 'import PyInstaller' >/dev/null 2>&1; then
    echo "PyInstaller 未安装。请先运行：" >&2
    echo "  $PYTHON -m pip install --user pyinstaller" >&2
    exit 1
fi

if [ "$MODE" = onefile ]; then
    "$PYTHON" -B tools/build_server_package.py
else
    "$PYTHON" -B tools/build_server_package.py --onedir
fi

VERSION=$("$PYTHON" -c 'import json; print(json.load(open("release.json", encoding="utf-8"))["version"])')
NAME="guild-server-linux-elf-$VERSION"
STAGE="dist/$NAME"
rm -rf "$STAGE"
mkdir -p "$STAGE"

if [ "$MODE" = onefile ]; then
    cp "dist/GuildMasterServer" "$STAGE/GuildMasterServer"
else
    cp -a "dist/GuildMasterServer/." "$STAGE/"
fi

cp "guild-server/server_config.example.json" "$STAGE/"

cat > "$STAGE/README-ELF.md" <<'EOF'
# Linux 原生服务端

```sh
./run.sh
```

首次运行前可以复制 `server_config.example.json` 为 `server_config.json`。
默认端口：6677（游戏）、6767（回放）、6680（介绍站）。

安装为 systemd 服务：

```sh
sudo cp -a . /opt/guild-server
sudo cp guild-server-elf.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now guild-server-elf
```
EOF
chmod 644 "$STAGE/README-ELF.md"

cat > "$STAGE/run.sh" <<'EOF'
#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -f server_config.json ] && [ -f server_config.example.json ]; then
    cp server_config.example.json server_config.json
fi
exec ./GuildMasterServer "$@"
EOF
chmod 755 "$STAGE/run.sh"

cat > "$STAGE/guild-server-elf.service" <<'EOF'
[Unit]
Description=Isekai Guild Master TCP server (native)
After=network.target

[Service]
Type=simple
User=guild
Group=guild
WorkingDirectory=/opt/guild-server
ExecStart=/opt/guild-server/GuildMasterServer --host 0.0.0.0 --port 6677 --web-port 6767 --site-port 6680 --replay-dir /var/lib/guild-server/replays
StateDirectory=guild-server
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
EOF
chmod 644 "$STAGE/guild-server-elf.service"

ARCHIVE="dist/$NAME.tar.gz"
rm -f "$ARCHIVE"
tar -czf "$ARCHIVE" -C dist "$NAME"

echo "输出: $STAGE"
echo "压缩包: $ARCHIVE"
if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$ARCHIVE"
fi
