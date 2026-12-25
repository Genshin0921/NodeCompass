# 节点罗盘 · NodeCompass

节点罗盘是一个 Windows 桌面应用，用来在同一个界面查看 Proxyseller ISP 代理、3X-UI 节点和搬瓦工 VPS。它可以显示流量、续费日期、节点在线状态以及离线 IP 归属地。

## 使用

- 仅使用 IP2Location LITE DB3 在本机查询。请从 [IP2Location 官网](https://www.ip2location.com/database/lite) 下载 DB3 BIN，然后在「系统设置 → 常规 → IP 归属地」导入。仓库和 GitHub 安装包不附带数据库，不需要 IP 定位 API Key。
- 归属地指配置代理地址在数据库里的位置，不是对网站实际看到的出口做测量。IP2Location数据缺失不会阻止其他功能。
- Windows 安装器可选创建桌面快捷方式和登录时自启动；这两项默认勾选，可在安装时取消。

## 中文地名

「系统设置 → 常规 → 管理中文地名」会列出本机查询到的城市。选择「待翻译」可集中补全缺失译名。双击「自定义译名」编辑，清空可恢复内置译名。保存后，ISP 代理和 3X-UI 按国家代码、州省原名、城市原名共同匹配，不影响单条代理的手工地区备注。

可先导出 Excel 模板，编辑最后一列后导入，核对预览后点击「保存译名」。导入跳过空白译名，不接受重复译名行或公式。词表存放于应用数据目录的 `city-names.json`，不记录代理地址和凭证。

## 代理到期提醒

点击总览中的到期统计可直接查看对应代理，ISP 代理页也可按到期范围筛选。按电脑本地日期计算，7 天内含 3 天内和今天到期的代理。缺少到期日的代理只计入总数。

- 今天至 3 天内为红色，4 至 7 天为橙色，已过期为灰色。鼠标悬停日期可查看剩余天数。
- 有临期或已过期代理时，程序运行期间每天最多发送一次 Windows 通知。可在「系统设置 → 常规」关闭，完全退出后不会提醒。通知只包含数量，不会自动续费或扣款。

## 从源码运行

在 Windows x64 上安装 Python 3.12，在项目目录运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -e .
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m proxy_manager
```

应用默认使用 `%LOCALAPPDATA%\ProxyManager`。测试使用临时数据。开发时可通过 `--data-dir` 指定单独的数据目录。

运行 `.\packaging\build.ps1` 可构建 Windows EXE。要制作安装器，安装 Inno Setup（需简体中文语言文件），再运行 `.\packaging\build-installer.ps1 -Compiler` 并提供 `ISCC.exe` 的路径。生成的安装器不包含任何离线 IP 数据库。

NodeCompass uses the IP2Location LITE database for [IP geolocation](https://www.ip2location.com).

美国城市补充译名改编自 [GeoNames](https://www.geonames.org/)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 许可使用。词表筛选美国地名和现行中文别名，按州和城市名称匹配，转换为简体中文，并采用部分常用译名。其余匹配使用用户提供的美国城市译名表。
