# UniXNU · Acer / Qualcomm CRD

X1E-78-100、Adreno X1-85、16 GiB、BOE0A92 工程机的独立板级工程。阶段一目标为原厂 ARM64 UEFI、原生 EL1、4 KiB 页、GOP 文本和可取回的外接 USB 日志。Hardware: NOT RUN。

- [固件与主线差异](docs/hardware.md) · [脱敏采集摘要](hardware/crd.json) · [机主准备和首启验收](docs/owner.md)
- [构建流程](.github/workflows/stage1-kernel.yml) · [板级设置](board.toml) · [移植记录](porting.toml)

DRAM 范围来自 SMBIOS Type 19。DarwinBoot 通过固件内存描述符管理 6 GiB 启动窗口及排除区。只导出 GIC 中断控制器，保留固件显示模式，不启用 DPU、GPU、输入或电源驱动。USB 驱动只使用可确认的直连启动路径。固件退出后的 DMA 可用性仍需实测。

## 获取机主版

从 [Releases](https://github.com/ccmd16/UniXNU-acer-crd/releases) 下载普通 ZIP 和 SHA-256 校验文件。首轮只需专用的空白 FAT32 USB 分区和 `esp/EFI` 文件夹。绑定完整 USB 根盘后才会保存 XNU 快照。Windows 制作工具默认仅预览，不负责分区或格式化。实机日志请勿公开上传。

## 复核

在设备目录使用 Python 3.11+ 和 clang。完整 macOS 构建由 Actions 执行。

```sh
python3 tools/probe_crd.py --check
python3 -m unittest discover -s tests
clang -std=c11 -O2 -Wall -Wextra -Werror -Ipackage/crd-usb tests/crd-usb.c package/crd-usb/xhci.c package/crd-usb/usb_msc.c -o /tmp/test-crd-usb
/tmp/test-crd-usb
```

公开 CI 提供普通 ZIP、SHA-256 和构建报告。包内不含整盘镜像。机主可直接使用 FAT32 外置盘做 GOP 诊断。完整 USB 根盘模式需按实际介质绑定。写盘和设备绑定另行授权。

在打过补丁的 DarwinBoot 目录和生成的 ADT 准备好后，运行 `python3 tests/check-darwinboot.py DarwinBoot目录 kernel.macho.adt`。此测试用合成 EFI 环境调用实际 GOP 与 ADT 解析器，覆盖错误的行跨度、越界显存、BltOnly 模式、内存空洞和时钟替换。

### 打包复核

[机主版工作流](.github/workflows/owner.yml) 接受已成功的构建 run ID。它只允许内核构建以来的文档、测试和打包工具改动，默认仅产出 ZIP。勾选 publish 后创建独立预发布版本。运行 `tests/test-owner-prep.ps1` 在临时目录中模拟 USB 准备流程。运行 `python3 tools/verify-esp.py 构建包.zip --source 构建提交完整SHA --owner Acer-CRD-Stage1.zip` 复核 Actions 产物，并附上 Windows 工具与机主说明。机主版记录独立的打包提交，保留构建的 EFI、内核、ADT 和载荷原始字节。

## 源码依据

基于 [UniXNU 6f346bb4](https://github.com/ccmd16/UniXNU/tree/6f346bb4616a5e04e97f7d8fbc5d6a301fb2e7f4)，复用并改写 [X1E 早期 USB 与 XNU 补丁](https://github.com/ccmd16/UniXNU-yoga-slim7x/tree/9b49c6c1bedfb1e7a3dbeaf8654850f666b4bf84) 与 [控制台换行补丁](https://github.com/ccmd16/UniXNU-yoga-slim7x/tree/ff7aa8e)。编译使用固定的 sm8750 配置源和 sheng 存储接口，板级拓扑独立提供。上游文件保留原署名及许可证，Apple 源码和系统输入按各自条款使用。
