# fnOS 内存定时清理（memclean）

飞牛 fnOS 非官方第三方应用：**按计划释放 Linux 页缓存 / 目录缓存**，并支持**在指定时间段内定时重启 NAS**。
适配 ARM64（如 RK3566 等瑞芯微 RK3xxx 设备）与 x86，包内无原生二进制。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/mc1805163319/fnos-memclean/actions/workflows/ci.yml/badge.svg)](https://github.com/mc1805163319/fnos-memclean/actions/workflows/ci.yml)
![AI generated](https://img.shields.io/badge/code-AI%20generated-orange)
![platform](https://img.shields.io/badge/platform-ARM64%20%7C%20x86-lightgrey)

> [!IMPORTANT]
> **本项目由 AI 生成**：代码、界面与文档均由 AI 助手生成，仅做过语法检查、接口自测与页面渲染检查，**没有在真实飞牛设备上完成安装 / 重启的端到端验证**。
> 应用以 **root** 运行，且「定时重启」会重启整台 NAS。**作者不对安装、使用或分发本软件造成的任何直接或间接损失负责**（包括但不限于数据丢失、系统故障、服务中断）。
> 请先阅读 [DISCLAIMER.md](DISCLAIMER.md) 再决定是否使用。**不同意就不要装。**

![面板预览](screenshots/preview-light.png)

<details>
<summary>深色模式 / 手机窄屏预览</summary>

![深色模式](screenshots/preview-dark.png)

<img src="screenshots/preview-mobile.png" width="380" alt="手机窄屏">
</details>

---

## 简介

- **不依赖任何运行时应用**：纯 Python 3 标准库，单进程同时负责定时调度与本地 Web 面板，没有 npm / pip 依赖。
- **走飞牛统一网关**：服务只监听 `target/app.sock`（Unix Socket），由网关转发，**不监听任何网络端口**。
- **与官方无关**：个人 / 社区项目，未获得飞牛官方认可或背书。

当前版本：`1.1.0`

## 功能

### 内存缓存清理

| 能力 | 说明 |
| --- | --- |
| 定时清理 | 按设定间隔（5 ~ 10080 分钟）自动执行 |
| 阈值触发 | 仅在内存占用高于阈值时才清理（也可改为「每次到点都清理」） |
| 手动清理 | 面板点「立即清理」 |
| 清理级别 | 写入 `/proc/sys/vm/drop_caches` 的值：`1` 页缓存 / `2` 目录项与 inode / `3` 全部 |
| 高级选项 | 内存压缩（`compact_memory`）、回收交换分区（`swapoff/swapon`，带可用内存保护）、启动后清理一次 |
| 运行记录 | 最近 200 条清理记录 + 可翻阅的运行日志 |

### 定时重启

| 能力 | 说明 |
| --- | --- |
| 开关 | 一个总开关，关闭后完全不触发 |
| 重启时间段 | 选择时间段（如 `03:00 ~ 05:00`），每天在该段内**随机取一个时刻**重启一次 |
| 兜底保护 | 系统启动不足 10 分钟时跳过本次，避免重启风暴；命令失败会记录并顺延到下一个时间段 |
| 记录 | 面板显示下次重启时间与倒计时、上次重启结果 |

> 时间段内随机：避免每次卡在同一秒、多台设备同时重启。结束时间早于开始时间（如 `23:00 ~ 01:00`）按跨天处理。

## 安装

1. 到仓库的 **Releases** 页面下载 `memclean.fpk`（或按下文自行构建）。
2. 应用中心 → **手动安装** → 选择该文件。
3. 安装向导里可以顺手设置清理间隔与阈值（可全部保持默认，之后在面板改）。
4. 从桌面图标或应用中心打开「内存定时清理」。

> **签名**：仓库产出的包通常是用 `fnpack build --nosign` 生成的未签名本地包，安装时 fnOS 可能给出提示。
> 自用无妨；分发给别人或上架前请用开发者证书签名（见「构建」）。

打开地址为 `http://<NAS>:5666/app/memclean`（走飞牛统一网关，需先登录 NAS）。

## 使用说明

面板由五张卡片组成：

1. **内存概览**：环形图把内存分成「应用占用 / 系统缓存 / 空闲」，并显示 Swap 使用情况。
2. **清理计划**：距下次清理的倒计时、上次结果、「立即清理」「运行日志」。
3. **清理设置**：自动清理开关、间隔、阈值、触发方式、清理级别、高级选项。
4. **定时重启**：重启开关、时间段、下次重启时间与上次结果。
5. **最近清理记录**：触发方式、结果、占用前后、释放量与说明。

修改后点「保存设置」生效（清理设置与定时重启共用同一份配置，任意一个保存按钮都会一起保存）。
只有 NAS 管理员可以修改设置或执行清理，普通用户只能查看。

### 关于「占用」

- **已用**：`(总内存 - 空闲) / 总内存`，包含可回收的系统缓存 —— 清理后会明显下降的就是这个数字。
- **应用占用**：`(总内存 - 可用) / 总内存`，只统计无法回收的部分。
- 清理释放的是**页缓存与目录缓存**，不会回收正在运行进程占用的内存，也不能“提升性能”。

### 建议参数

| 场景 | 间隔 | 阈值 | 说明 |
| --- | --- | --- | --- |
| 小内存设备（2 GB / 4 GB） | 60 ~ 120 分钟 | 80% | 默认值，够用 |
| 经常跑下载 / Docker | 120 ~ 240 分钟 | 85% | 避免频繁打断磁盘缓存 |
| 只想每天固定清理一次 | 1440 分钟 | 70% | 相当于每天一次 |

不建议把间隔设到 15 分钟以内：内核在需要时本就会自动回收缓存，清理太频繁只会让磁盘反复读。

## 目录与日志

应用安装后（`{n}` 为所选存储空间）：

```text
/var/apps/memclean/
├── target/                     应用文件（server.py、www/、config.default.json）
│   └── app.sock                面板服务监听的 Unix Socket
├── etc/config.json             用户配置（升级时保留）
├── var/
│   ├── memclean.log            运行日志（超过 1 MB 自动截断保留末尾 400 行）
│   ├── service.log             服务进程标准输出（启动异常先看这里）
│   ├── history.json            清理记录
│   ├── reboot-history.json     重启记录
│   └── reboot-state.json       重启计划标记（防止同一时间段重复重启）
├── cmd/                        生命周期脚本
└── wizard/                     安装向导
```

配置文件是普通 JSON，可以直接改（约 1 秒内自动生效）。卸载应用会先停止服务、清理 Socket。

## 构建

工程目录 `memclean/` 就是完整的 fpk 源码目录：

```powershell
# Windows（PowerShell 7 用 pwsh，系统自带 5.1 用 powershell）
pwsh -File build.ps1              # 生成未签名本地包
pwsh -File build.ps1 -Sign        # 使用已导入的开发者证书签名

powershell -ExecutionPolicy Bypass -File build.ps1   # 没有 pwsh 时
```

```bash
# Linux / macOS
fnpack build --nosign --directory memclean
```

需要官方 [fnpack](https://developer.fnnas.com/docs/cli/fnpack/)。仓库不提交这个 5 MB 的可执行文件，
请自行下载对应平台版本放到 `tools/fnpack.exe`（Windows）或放进 `PATH`。

签名前先导入证书：`fnpack cert import -key developer.key -crt developer.crt`，详见官方「应用签名」文档。
打包产物为仓库根目录下的 `memclean.fpk`。

> [!TIP]
> 改完 `cmd/` 下的脚本请确认仍是 **LF** 换行。仓库带有 `.gitattributes`（`eol=lf`）来避免 Windows 下误提交 CRLF，
> 因为 CRLF 会让 bash 脚本在设备上直接报错。

## 工程结构

```text
.
├── memclean/                     fpk 工程（打包时整体作为应用目录）
│   ├── manifest                  应用元数据
│   ├── ICON.PNG / ICON_256.PNG   包图标
│   ├── app/
│   │   ├── server.py             后端：调度 + 清理 + 重启 + HTTP API
│   │   ├── config.default.json   默认配置
│   │   ├── www/                  面板前端（index.html / style.css / app.js）
│   │   └── ui/                   桌面入口配置与入口图标
│   ├── cmd/                      生命周期脚本（main / install_* / upgrade_* / uninstall_*）
│   ├── config/                   privilege（run-as=root）、resource（无共享目录）
│   └── wizard/install            安装向导
├── build.ps1                     一键打包
├── screenshots/                  预览图
├── .github/workflows/ci.yml      语法 / JSON / 换行检查
├── LICENSE                       MIT
└── DISCLAIMER.md                 AI 生成声明与免责声明
```

## 为什么需要 root

写入 `/proc/sys/vm/drop_caches` 与执行 `reboot` 都要求 root，因此 `config/privilege` 使用：

```json
{ "defaults": { "run-as": "root" }, "username": "memclean", "groupname": "memclean" }
```

为控制风险，应用做了这些约束：

- 只监听 `target/app.sock` 这个 Unix Socket，由飞牛统一网关转发，**不监听任何网络端口**；
- 修改类接口（清理、保存配置）都要求网关转发的 `X-Trim-Isadmin: true`；
- 不读写用户文件、不申请共享目录、不下发任何凭证；
- 只用 Python 标准库，无外部依赖、无对外网络请求。

## 常见问题

| 现象 | 排查 |
| --- | --- |
| 面板打不开 / 「服务未响应」 | 看 `var/service.log`；确认系统有 Python 3（`python3 -V`），或在应用中心安装 `python312` 运行时 |
| 应用中心显示「未运行」 | `bash /var/apps/memclean/cmd/main status`，退出码 0 运行中 / 3 未运行 |
| 清理后占用没变化 | 阈值模式下低于阈值会跳过；可释放的缓存本来就少时，释放量接近 0 |
| 提示没有写入权限 | 确认 `config/privilege` 是 `run-as=root` |
| 想确认它到底做了什么 | 传 `MC_DRY_RUN=1` 以模拟模式运行，只记录不写内核 |
| 定时重启没执行 | 开关是否开启、时间段是否有效、系统启动是否不足 10 分钟；看 `var/memclean.log` |

调试用环境变量（正常安装不需要）：

| 变量 | 作用 |
| --- | --- |
| `MC_DRY_RUN=1` | 模拟模式：不写 `drop_caches`、不真的重启 |
| `MC_MEMINFO` | 指定 meminfo 文件路径（默认 `/proc/meminfo`，便于本地调试界面） |
| `MC_PORT` | 不传 `MC_SOCKET` 时监听 `127.0.0.1:<port>` 的普通 TCP 端口（仅本机调试） |

## 安全须知

- 「定时重启」会中断备份、下载、影视播放等任务，请安排好时间。
- 「回收交换分区」在内存吃紧时可能触发 OOM，除非确实需要，否则建议关闭。
- 清理缓存是“即时释放”而不是“优化性能”，请勿设置过密的间隔。

## 许可证与免责

- 代码以 [MIT License](LICENSE) 开源。
- 本项目的代码、界面与文档由 AI 生成，**按“原样”提供，不附带任何担保**；
  使用风险自负，作者与贡献者不承担任何责任，详见 [DISCLAIMER.md](DISCLAIMER.md)。

## English summary

An unofficial fnOS app that periodically drops Linux page/dentry caches (configurable interval + memory-usage
threshold, manual trigger, optional memory compaction and swap reclaim) and can reboot the NAS once per day inside a
chosen time window. Pure Python 3 standard library, single process, exposed only through fnOS's unified gateway over a
Unix socket. Runs as root because `drop_caches` and `reboot` require it.

**AI-generated project, provided AS IS, without warranty of any kind. Use at your own risk.** See
[DISCLAIMER.md](DISCLAIMER.md). Not affiliated with fnnas.
