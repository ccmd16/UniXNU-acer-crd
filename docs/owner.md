# Acer CRD 16 GiB 首启指南

适用机型为 Qualcomm CRD 工程机，X1E-78-100、BOE0A92，固件 D0.40.01.05。本版尚没有实机结果。**首轮建议只测画面和 EFI 日志**，保留原厂固件设置。不要在装有 Windows 的磁盘、内置 NVMe、thinkplus 或任何已有启动盘上试用。

## 下载和核对

下载 Release 的 `Acer-CRD-Stage1.zip` 和同名 `.sha256`。在 PowerShell 中运行 `Get-FileHash .\Acer-CRD-Stage1.zip -Algorithm SHA256`，与校验文件核对后解压。无需私钥。GitHub Actions 的原始 ESP 构建包另有一层 ZIP，机主使用 Release 版即可。

## 第一次只测亮机

1. 获得写盘授权后，准备一只**独立、空白、已经分区的 FAT32 USB 盘**，建议至少 1 GiB 可用。拔掉其他外接存储，不经扩展坞直连。若有 EFI、Windows 或其他文件，换一只空盘。不要清空或覆盖原盘。
2. 将解压目录下 `esp` 里的 **EFI 文件夹**复制到该 USB 分区根目录。检查路径为 `EFI\BOOT\BOOTAA64.EFI` 和 `EFI\UniXNU\acer-crd.tag`。也可以用下节的 Windows 工具校验后复制，两种方法选一种。
3. 安全弹出，接到 CRD。由机主从固件的一次性启动菜单选外置 ARM64 USB，不改默认引导项。若固件拒绝加载，保留原样并拍照。
4. 拍下菜单、底部色块和最后一屏可读文字。关机后取回 FAT32 上的 `EFI\UniXNU\crd-boot.log`。这一轮没有根盘绑定，若执行到存储阶段，预期会停在 `CRD diagnostic stop: USB root not bound`，可能显示为 panic。此模式不会生成内核持久化快照。

## Windows 工具

在解压目录打开管理员 PowerShell。以下用字母 E 和 X 举例，请换成已经核对过的专用外置盘分区字母。**下列两条预览命令只选一种**。普通预览不复制文件。系统策略不允许脚本时，请保留策略，可按上节手动做最小验证。

```powershell
# 单个空白 FAT32 分区
.\Prepare-CrdUsb.ps1 -EspLetter E

# 完整模式，需要先按下节准备好同一块外置盘
.\Prepare-CrdUsb.ps1 -EspLetter E -DataLetter X
```

预览显示型号、容量、序列号末位、盘符及 TargetToken。逐项确认，获得授权后，在原命令后追加 `-Apply -TargetToken 预览显示的值` 才会复制。工具不做格式化、分区或 BCD 修改。若标识不一致、脚本报错或中途掉线，停止操作，保留输出。不要手填物理扇区。工具只接受首次制作的专用介质，不会自动覆盖旧版本。

## 需要根卷与内核日志时

- 使用独立、已准备好 GPT 的外置 USB SSD，建议至少 64 GB，512 字节逻辑扇区，小于 2 TiB，支持 USB Mass Storage BOT。建议 1 GiB 空白 FAT32 ESP 和剩余空间的 exFAT 分区。只支持 UAS 的盒子暂不适用。完整模式需要两个已经能访问的盘符。
- 机主自备匹配 26C5035r 的三个系统卷。若已有匹配的 `root-windows.img`，可直接复用该文件的独立副本。请勿使用其他机型的启动盘。ZIP 内含固定摘要与根卷打包工具，不含这些大型系统镜像。
- 从三个已准备好的输入生成镜像时，用 Python 3.11+，在普通工作目录准备 `plain/141-22233-021.dmg`、`plain/141-22145-021.dmg` 和 `restore/141-22106-021.dmg`。从解压目录运行 `python build-usb-root.py 工作目录 profile.toml --capacity-bytes 目标数据分区可用字节数`。程序会校验输入并读回输出。
- 把 `root-windows.img` 复制到空白 exFAT 根目录。再使用上节完整模式预览。工具要求镜像与日志文件各自连续并按 4 KiB 对齐，核对 OS、SystemOS、App 三个窗口，创建独立的 `kernel-boot-log.bin`，绑定实际盘容量、物理区间和随机标识，读回后发布 EFI。之后不要移动、整理、替换这些文件或跨盘复制菜单。Data 和 ISC 写入只驻留 RAM。

## 回传什么

| 观察 | 要保留的证据 |
|---|---|
| 菜单前就停住 | 整屏照片、使用的 USB 插孔、盘和转接器型号 |
| 菜单可见 | `crd-boot.log` 的本次起始时间、EL、CNTFRQ、GOP 模式、格式、stride、显存范围、内存图及 USB 路由 |
| 右下绿色方块 | 仅代表进入 DarwinEnter。后续多色标记或 XNU 正文才能支持已进入内核的判断 |
| USB 显示 `unresolved-no-handoff` | 控制器路径未确认，不会接管 xHCI。保留日志的 `boot-path`、`USB host` 行和照片 |
| 完整模式 | 关机后复制 exFAT 根目录下的 `kernel-boot-log.bin`。核对新序号、CRC、panic 和最后阶段。另查 APFS 卷 UUID 和根挂载信息，`11 Root storage returned` 只表示启动函数返回 |

把日志副本放到解压目录，与脚本同级。运行 `.\Read-CrdLog.ps1 -OutputName kernel.txt`，或运行 `python read-crd-boot-log.py kernel-boot-log.bin > kernel.txt`。若 USB 尚未就绪或没有有效的新快照，优先看 EFI 日志和照片。原始日志请私下交给调试者。第一轮不考核桌面、输入、亮度、网络、音频、电池或 GPU。
