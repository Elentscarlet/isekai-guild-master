# Linux 部署说明

## 直接运行

需要 Python 3.9 或更高版本，不需要 pip 安装任何包。

```sh
tar xzf guild-server-linux-*.tar.gz
cd guild-server
chmod +x start.sh
./start.sh
```

`start.sh` 会：

- 进入脚本所在目录
- 检查 `python3` 版本
- 如果还没有 `server_config.json`，从 `server_config.example.json` 复制一份
- 启动 `server.py`，并把额外参数原样传给它

也可以不用脚本：

```sh
python3 -B server.py --host 0.0.0.0 --port 6677 --web-port 6767 --site-port 6680
```

默认端口：

| 用途 | 端口 |
| --- | --- |
| 游戏 TCP 服务 | 6677 |
| 回放网站 | 6767 |
| 介绍/下载站 | 6680 |

## 配置

编辑 `server_config.json`，或在命令行覆盖：

```sh
./start.sh --host 0.0.0.0 --port 6677 --web-port 6767 --site-port 6680
```

命令行参数优先于配置文件。

## systemd

仓库自带 `guild-server.service`，默认路径：

- 程序目录：`/opt/guild-server`
- 运行用户：`guild`
- 回放目录：`/var/lib/guild-server/replays`

部署示例：

```sh
sudo mkdir -p /opt/guild-server /var/lib/guild-server
sudo cp -a . /opt/guild-server/
sudo useradd --system --home /var/lib/guild-server --shell /usr/sbin/nologin guild || true
sudo chown -R guild:guild /opt/guild-server /var/lib/guild-server
sudo cp guild-server.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now guild-server
sudo systemctl status guild-server
```

查看日志：

```sh
sudo journalctl -u guild-server -f
```

## 防火墙

Ubuntu/Debian（ufw）：

```sh
sudo ufw allow 6677/tcp
sudo ufw allow 6767/tcp
sudo ufw allow 6680/tcp
```

CentOS/RHEL（firewalld）：

```sh
sudo firewall-cmd --permanent --add-port=6677/tcp
sudo firewall-cmd --permanent --add-port=6767/tcp
sudo firewall-cmd --permanent --add-port=6680/tcp
sudo firewall-cmd --reload
```

只在本机测试时，用 `--host 127.0.0.1` 即可，不需要开放防火墙。

## 构建原生 Linux 可执行文件

以下步骤适用于从仓库源码构建；如果你只使用本压缩包，直接运行 `./start.sh` 即可。

Linux 可执行文件必须在 Linux 上构建；Windows 的 `GuildMasterServer.exe` 不能在 Linux 运行。

在 Linux 上安装 PyInstaller：

```sh
python3 -m pip install --user pyinstaller
```

然后进入仓库根目录运行脚本：

```sh
sh tools/build_server_linux.sh
```

默认构建 `--onedir` 版本，并自动打包成：

```text
dist/guild-server-linux-elf-<版本>.tar.gz
```

压缩包内包含：

- `GuildMasterServer`
- `_internal/`
- `run.sh`
- `server_config.example.json`
- `README-LINUX.md`
- `guild-server-elf.service`

单文件版本：

```sh
sh tools/build_server_linux.sh --onefile
```

单文件首次启动会自解压到临时目录；服务器部署建议使用默认的 `--onedir`。

如果只想在 Windows 上生成含 `server.py` 的 Linux 源码包，可以双击或运行：

```bat
package-server-linux.bat
```

它等价于：

```bat
python -B tools/build_server_package.py --linux-tar
```
