# Acer CRD · 固件与主线对照

本次样机的基板为 Qualcomm CRD，系统族为 SCP_HAMOA，固件为 Insyde D0.40.01.05，ACPI OEM 表标识包含 QCOMEDK2。采集时 Secure Boot 为关。机主提供的 Acer 名称用作项目标识。已核对 X1E-78-100、Adreno X1-85 和 16 GiB 物理内存。以下结果来自离线档案，尚未启动这份内核。

## 交叉核验

[脱敏摘要](../hardware/crd.json) 中地址均为十进制整数。下文用十六进制标明地址，区间右端不包含在内。Linux 对照固定到 v6.18 的 [x1e80100-crd.dts](https://github.com/torvalds/linux/blob/v6.18/arch/arm64/boot/dts/qcom/x1e80100-crd.dts)、[x1e80100.dtsi](https://github.com/torvalds/linux/blob/v6.18/arch/arm64/boot/dts/qcom/x1e80100.dtsi) 和 [x1-crd.dtsi](https://github.com/torvalds/linux/blob/v6.18/arch/arm64/boot/dts/qcom/x1-crd.dtsi)。三份文件的 SHA-256 在脚本和摘要中都有记录。

| 子系统 | 采集证据与核验结果 | 阶段一的处理 |
|---|---|---|
| DRAM | SMBIOS Type 17 报 16384 MiB，Type 19 扩展范围为 `[0x80000000, 0x480000000)`。Type 20 旧式地址从 0 起，与 Type 19 基址有出入。Windows 可见 16,488,628,224 字节，Linux 仅预置基址。 | 物理容量与分配权限分开。只依照 EFI 内存映射划分可接管页，保留固件、载荷和显示占用。 |
| CPU 与 GIC | MADT 的 12 个有效 GICC 与 Linux MPIDR 列表一致。3 簇，每簇 4 核。GICD `0x17000000`，GICR `0x17080000` 起，步长 `0x40000`，ITS `0x17040000`。MADT 版本字段为 4，Linux 使用 GICv3 编程模型。FADT ARM_BOOT_ARCH 为 1。 | PSCI 走 SMC。实际 EL、在线 CPU 和时钟频率需要运行时确认。 |
| 定时器 | GTDT 的安全 EL1、非安全 EL1、虚拟 EL1、EL2 GSIV 分别为 29、30、27、26。与 Linux 对应 PPI 编号加 16 一致。GTDT 标志均为 4，表示电平、高有效、常开，Linux 写为低有效。 | 保留极性差异，首启核对 tick、调度和超时是否推进。[ACPI 6.5 表 5.118](https://uefi.org/specs/ACPI/6.5/05_ACPI_Software_Programming_Model.html#generic-timer-description-table-gtdt) |
| SMMU | IORT 的 APPS `0x15000000`、Adreno `0x03da0000`、PCIe `0x15400000` 与 Linux 对应。前两者分别核对全局及上下文 IRQ 共 97、26 项，PCIe 核对 3 项。 | 这些表描述拓扑，不能据此确定固件给某个 SID 分配的运行时上下文、IOVA 或 DMA 权限。 |
| 显示 | BOE0A92 的两个基础块 DTD 都是 2560×1600，总时序 2720×1650。538.56 MHz 对应 120 Hz，403.92 MHz 对应 90 Hz。384 字节文件只有 256 字节为 EDID 声明长度，尾部 128 字节全零。Linux 公版声明 Samsung 屏。 | 不按面板 DTD 切换模式。看固件实际 GOP 宽高、像素格式、步幅及显存范围。 |
| 调试口 | SPCR、DBG2、DSDT UARD 指向 `0x894000`。SPCR GSIV 为 386，DSDT、Windows 和 Linux uart21 均为 845。 | 不凭 SPCR 初始化串口。 |

## USB 根盘候选

同一 MMIO 基址关联 DSDT、Windows 分配记录和 Linux DWC3，按 ACPI 全名解析 IORT 输出引用。GSIV 为 DSDT 中首个主机中断，对照 Linux SPI 加 32。双角色端口的 Windows 记录只列父设备 MMIO，DBG2 另行核对这三组地址。ACPI 资源长度为 `0xfffff`，Linux DWC3 核心窗口为 `0xcd00`，两者的范围含义不同。

| ACPI | MMIO | GSIV | IORT SID | Linux 节点与 SID | 一致性 |
|---|---|---|---|---|---|
| URS0.USB0 | `0x0a600000` | 387 | `0x1420` | usb_1_ss0_dwc3 · `0x1420` | 一致 |
| URS1.USB1 | `0x0a800000` | 389 | `0x1460` | usb_1_ss1_dwc3 · `0x1460` | 一致 |
| URS2.USB2 | `0x0a000000` | 385 | `0x14a0` | usb_1_ss2_dwc3 · `0x14a0` | 一致 |
| USB3 | `0x0a400000` | 339 | `0x14e0` | usb_mp_dwc3 · `0x1400` | 冲突 |
| USB4 | `0x0a200000` | 272 | 无同名节点 | usb_2_dwc3 · `0x14e0` | 缺失 |

`dma_match` 仅表示 IORT SID、目标 APPS SMMU 与 Linux 静态声明相符。物理插孔与控制器的对应关系尚未实测。不能从端口编号断定左右位置、已接入的盘或实际 DMA 是否可用。后两项应保持未启用。

## 输入差异

DSDT 的 ECKB 和 TCPD 经 Windows 的 ACPI 路径与 hidi2c 驱动记录确认。它们都挂在 I2C1，MMIO `0xb80000`，GSIV 405，对应 Linux i2c0。Windows IRQ 为逻辑分配，GIO0 引脚编码也保留原值。

| HID | I²C 地址 | 速率 | GIO0 原值 | Windows IRQ | Linux 公版 |
|---|---|---|---|---|---|
| QTEC0001 | `0x3a` | 400 kHz | `0x0180` | 32796 | `0x3a`，TLMM 67 |
| QTEC0002 | `0x2c` | 400 kHz | `0x0380` | 32797 | `0x15`，TLMM 3 |

阶段一只保存清单。不能将 GIO0 原值或 Windows IRQ 直接写成 TLMM 编号。后续需要实测中断来源、HID 描述符和电源依赖。

## 复跑

在仓库根目录使用 Python 3.11 或更高版本。公开检查仅需要摘要、板级源文件和合成测试数据。

```sh
python3 tools/probe_crd.py --check
python3 -m unittest discover -s tests -p 'test_probe*.py' -v
```

完整比对另需本机采集目录、上述三个 Linux 文件原始 LF 字节和 ACPICA iasl（本次 20230628）。`CAPTURE` 指向含 `summary.txt` 的目录，`QCOM_DTS` 指向三个文件所在目录。脚本只对临时副本反编译，不执行 AML 方法。

```sh
python3 tools/probe_crd.py --check --capture "$CAPTURE" --linux "$QCOM_DTS"
```

如 iasl 未加入 PATH，可指定 `--iasl /absolute/path/to/iasl`。完整比对会重新生成内存中的摘要并逐字节比较。只有明确传入 `--write` 替代 `--check` 才会重写仓库内的摘要。不要把原始采集、反编译输出、设备实例路径或本机引导配置放入仓库、CI 和交付包。
