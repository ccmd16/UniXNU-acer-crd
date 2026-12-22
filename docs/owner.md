# Acer CRD 16 GiB 首启包

**停在部署前。** 本包供单台 CRD 验证固件画面、原生 EL1 和日志。没有自动分区入口。未完成下述介质绑定时，直接解压到 ESP 无法挂载根盘或保存 XNU 快照。

## 两种用途

- 只看 GOP 和早期日志时，使用独立空白、已分区 FAT32 外置 USB。完成校验并获得部署授权后，将 esp 目录里的 EFI 文件夹放到该 USB 分区根目录即可。禁止覆盖已有的 EFI。此模式没有根卷，在请求 USB 根盘时预期停止，记录画面与 crd-boot.log 即可。无需系统镜像、私钥或编辑参数。
- 完整模式还会使用 exFAT 上的三个只读系统窗口，并写入独立的 kernel-boot-log.bin。需要适配实际物理区间。请勿将第一个模式的结果当作根盘或内核日志验证。

## 完整模式准备

1. 使用专用、允许清空的外置 USB SSD，建议至少 64 GB，512 字节逻辑扇区，容量小于 2 TiB，支持直接连接下的 USB Mass Storage BOT。仅支持 UAS 的盒子和扩展坞暂不适用。不要接入 thinkplus、旧启动盘或其他存储设备。
2. 先在工作目录核对包的 SHA-256、manifest.json 中的源提交和每个文件的哈希。完整根盘镜像不随 ESP 分发。机主需自备对应 26C5035r 的 OS、SystemOS、App 输入，build-usb-root.py 依据固定 profile 的摘要生成 root-windows.img 并二次读回。
3. 写盘需要单独授权。建议后续由制作工具先预览目标 USB 型号、序列号末四位、容量和布局，再确认一次。必须拒绝 Disk 0、非 USB、系统盘、启动盘、Windows 所在盘、thinkplus、未指定或有歧义的目标。不得修改内部 ESP、BCD、BootOrder。优先使用预先准备好的空白 GPT 外置盘，FAT32 ESP 建议 1 GiB，余下为 exFAT。
4. 后续制作工具应先在 exFAT 上预分配连续的 root-windows.img 和 4,206,592 字节的 kernel-boot-log.bin，核对分区边界、实际文件物理区间和读回散列。两个文件都需按 4 KiB 对齐。用 crd_contract.media_binding 生成独立随机 ID 的日志容器和绑定参数。回读核验后最后发布 EFI 菜单。移动文件、碎片整理或换盘都需重新绑定。保留旧 ESP 和日志备份。无需向机主索取本地解包私钥。

## 获得部署授权且制作完成后的验收

- 固件一次性启动菜单选择外置 ARM64 USB，保留整屏照片和插孔位置。应看到 UniXNU 菜单及 GOP 文本。不要改默认启动项。
- 取回 ESP 下 EFI/UniXNU/crd-boot.log，核对本轮时间、入口 EL、CNTFRQ、GOP 分辨率、格式、stride、帧缓冲范围、内存图及 USB 路由。unresolved-no-handoff 表示控制器路径未确认，此时只能看早期画面和 EFI 日志。
- 看到彩色阶段标记或 XNU 文字，记录最后一行。handoff-attempt 仅说明准备交接。挂载根卷需另查 APFS 窗口、UUID 和根挂载信息。
- 关机后复制 exFAT 的 kernel-boot-log.bin，在副本上运行下方命令。记录序号、panic 和最后阶段。校验失败、序号没变或 USB 未就绪时，保留两份日志与照片，不把旧快照当作本次结果。不要把原始日志公开上传。

```sh
python3 read-crd-boot-log.py kernel-boot-log.bin > kernel.txt
```

Data 和 ISC 的写入仅驻留 RAM。第一轮不考核桌面、输入、亮度、网络、音频、电池或 GPU。Hardware: NOT RUN。
