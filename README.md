# 南邮校园网自动连接工具 (school_net_auto_link)

针对南京邮电大学（NJUPT）校园网认证门户（`https://p.njupt.edu.cn/`，Dr.COM ePortal 4.X）的**零依赖** Python 自动登录与以太网接入自动重连工具。

## 特点

- **零第三方依赖**：仅使用 Python 标准库，无需 `pip install`。
- **自动绕过系统代理**：内置 `ProxyHandler({})`，即使开启 Clash / Mihomo / VPN 等系统代理，也能直连校园网认证网关。
- **适配旁路认证模式**：自动配合 `chkstatus`、`online_list` 与 `loadConfig` 检测真实在线状态并动态获取认证参数（支持 `AC999` / `ret_code == 2` 并发容错）。
- **插网线即连（Windows 静默后台）**：基于 Windows 计划任务（`EventID=10000` 网络连接事件 + 用户登录触发），使用 `pythonw.exe` 无黑框静默执行，并自动过滤 VMware / Tailscale / WLAN 等虚拟与无线网卡。

## 环境要求

- **Python**：3.9 及以上（需包含 `pythonw.exe` 用于 Windows 无黑框运行）
- **操作系统**：
  - **Windows 10 / 11**：完整支持手动运行、`--daemon` 守护及 `install_autostart.ps1` 以太网事件自动触发。
  - **Linux / macOS**：可直接使用 `njupt_net.py` 的手动登录、`--status`、`--daemon` 等跨平台功能。

## 快速开始

### 1. 下载仓库

```powershell
git clone https://github.com/plusnb666/school_net_auto_link.git
cd school_net_auto_link
```

### 2. 初始化配置

运行交互式配置向导：

```powershell
python njupt_net.py --init
```

按提示输入学号、密码、运营商、检测间隔及以太网接口名，配置会保存在同目录的 `config.json`（已被 `.gitignore` 忽略，不会被提交到 Git）。

也可手动复制 [config.example.json](config.example.json) 为 `config.json` 并修改。运营商 `isp` 可选值：

| `isp` 值 | 对应运营商 |
| :--- | :--- |
| `""` | 校园网（默认） |
| `"@njxy"` | 中国电信 |
| `"@cmcc"` | 中国移动 |

> 支持通过环境变量临时覆盖配置：`NJUPT_USER`、`NJUPT_PASS`、`NJUPT_ISP`、`NJUPT_ETH_IFACE`。

### 3. 手动测试命令

```powershell
# 单次检测并自动登录
python njupt_net.py

# 查看以太网连接状态与校园网在线状态
python njupt_net.py --status

# 仅在检测到以太网已连接时执行一次自动登录（带短暂重试）
python njupt_net.py --on-ethernet

# 显式指定检测接口（默认使用 config.json 中的 ethernet_interface 或 "以太网"，可填 auto）
python njupt_net.py --on-ethernet --interface auto

# 尝试注销当前登录
python njupt_net.py --logout

# 后台守护模式（默认每 60 秒轮询一次，离线时自动重连）
python njupt_net.py --daemon --interval 30
```

### 4. 配置 Windows 以太网自动触发 + 开机自启

在已生成 `config.json` 后，于仓库目录运行：

```powershell
# 注册计划任务 (NJUPT_AutoNet)
.\install_autostart.ps1

# 若系统禁止运行本地 PowerShell 脚本，可改用：
powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1

# 立即手动触发一次测试
Start-ScheduledTask -TaskName NJUPT_AutoNet

# 卸载计划任务
.\uninstall_autostart.ps1
```

## 工作原理

1. **触发层**：`install_autostart.ps1` 注册计划任务 `NJUPT_AutoNet`，绑定两个触发器，通过 `pythonw.exe` 静默调用 `njupt_net.py --on-ethernet`：
   - **网络连接事件触发**（`Microsoft-Windows-NetworkProfile/Operational`，`EventID=10000`，延迟 3 秒）。
   - **用户登录触发**（`AtLogOn`，延迟 5 秒）。
2. **网卡过滤层**：通过 `netsh interface show interface`（启用 `CREATE_NO_WINDOW`，兼容中英文输出）确认配置的物理以太网接口已连接，避免在 Wi-Fi 或虚拟网卡切换时误触发。
3. **ePortal 认证层**：`NjuptNetClient` 绕过系统代理，依次请求：
   - `GET https://p.njupt.edu.cn/drcom/chkstatus` 获取本机 IP / VLAN；
   - `GET https://p.njupt.edu.cn:804/eportal/portal/online_list`（IP 经 Base64 编码）确认旁路模式下的真实在线状态；
   - `GET https://p.njupt.edu.cn:804/eportal/portal/page/loadConfig` 获取动态 `program_index`、`page_index` 与 `account_prefix`；
   - `GET https://p.njupt.edu.cn:804/eportal/portal/login` 提交认证（`wlan_ac_ip` 置空由 ePortal 自动匹配网关）。
4. **容错与日志**：刚插网线未拿到 IP、DNS 未就绪等临时异常会自动重试最多 5 次（间隔 3 秒）；明确的认证失败（如密码错误）立即记录并停止重试。`--on-ethernet` 与 `--daemon` 模式日志写入同目录 `njupt_net.log`（最大 1MB，自动轮转保留 2 份备份）。

## 常见问题排查

- **日志提示 `账号或密码错误(ldap校验)`**  
  请检查 `config.json` 中的 `password` 是否完全正确（**严格区分大小写与末尾标点符号**）以及 `isp` 运营商后缀是否匹配（可在浏览器密码管理器中查看 `p.njupt.edu.cn` 保存的密码）。
- **英文版 Windows 或网卡名称不是 `以太网`**  
  将 `config.json` 中的 `"ethernet_interface"` 改为实际接口名（如 `"Ethernet"`），或设为 `"auto"` 自动匹配物理以太网。
- **PowerShell 提示“在此系统上禁止运行脚本”**  
  使用 `powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1` 运行安装脚本。
- **查看触发与登录记录**  
  打开同目录下的 `njupt_net.log` 即可查看每次触发时间、检测结果和服务端返回值。
- **`--logout` 在旁路模式下可能提示“获取用户在线信息数据为空！”**  
  不影响自动登录与状态检测；如需手动下线，可在浏览器打开 `https://p.njupt.edu.cn/` 点击「注销」。

## 单元测试

```powershell
python -m unittest test_njupt_net.py -v
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
