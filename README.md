# UniXNU · Acer / Qualcomm CRD

X1E-78-100、Adreno X1-85、16 GiB、BOE0A92 工程机的独立板级工程。阶段一目标为原厂 ARM64 UEFI、原生 EL1、4 KiB 页、GOP 文本和可取回的外接 USB 日志。Hardware: NOT RUN。

- [固件与主线差异](docs/hardware.md) · [脱敏采集摘要](hardware/crd.json) · [机主准备和首启验收](docs/owner.md)
- [构建流程](.github/workflows/stage1-kernel.yml) · [板级设置](board.toml) · [移植记录](porting.toml)

DRAM 范围来自 SMBIOS Type 19。DarwinBoot 通过固件内存描述符管理 6 GiB 启动窗口及排除区。只导出 GIC 中断控制器，保留固件显示模式，不启用 DPU、GPU、输入或电源驱动。USB 驱动只使用可确认的直连启动路径。固件退出后的 DMA 可用性仍需实测。

## 复核

在设备目录使用 Python 3.11+ 和 clang。完整 macOS 构建由 Actions 执行。

```sh
python3 tools/probe_crd.py --check
python3 -m unittest discover -s tests
clang -std=c11 -O2 -Wall -Wextra -Werror -Ipackage/crd-usb tests/crd-usb.c package/crd-usb/xhci.c package/crd-usb/usb_msc.c -o /tmp/test-crd-usb
/tmp/test-crd-usb
```

公开 CI 上传经接收方证书加密的 ESP 包、校验清单和构建报告。收包私钥仅保留在接收方本机。其他构建者应在自己的分支替换 .github/recipient.crt。不得提交私钥、原始采集、系统镜像或实机日志。包内不含整盘镜像。写盘和设备绑定另行授权。

## 源码依据

基于 [UniXNU 6f346bb4](https://github.com/ccmd16/UniXNU/tree/6f346bb4616a5e04e97f7d8fbc5d6a301fb2e7f4)，复用并改写 [X1E 早期 USB 与 XNU 补丁](https://github.com/ccmd16/UniXNU-yoga-slim7x/tree/9b49c6c1bedfb1e7a3dbeaf8654850f666b4bf84) 与 [控制台换行补丁](https://github.com/ccmd16/UniXNU-yoga-slim7x/tree/ff7aa8e)。编译使用固定的 sm8750 配置源和 sheng 存储接口，板级拓扑独立提供。上游文件保留原署名及许可证，Apple 源码和系统输入按各自条款使用。
