# Switch Cheat Table（Noexes/sys-botbase/Emu）
![DeviceTag](https://img.shields.io/badge/Device-Switch-red.svg) [![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/) ![License](https://img.shields.io/badge/License-GPLv3-blue.svg) ![Github latest downloads](https://img.shields.io/github/downloads/Ruimusume/SwitchCheat-Table/total.svg)<br>

用 Python + tkinter 写的 Windows 客户端；<br>
通过 **[Noexes](https://github.com/tomvita/Noexes)** 和 **[sys-botbase](https://github.com/olliz0r/sys-botbase)** TCP 端口直连 Switch，同时也支持模拟器GDB方式直连；<br>
在 PC 上支持给实机和模拟器编辑使用金手指，交互尽量贴近 [Cheat Engine](https://github.com/cheat-engine/cheat-engine/)；<br>
单文件、零第三方依赖。

<div align="center"><img src="https://github.com/Ruimusume/SwitchCheat-Table/blob/main/LOGO.png?raw=true" /></div>

> [!CAUTION]
Switch用的CT表工具，提供了像CT表那样的功能，更加贴近PC修改器的交互

**Switch Cheat Table不仅只是开关金手指代码那么简单,比CE功能还要顺手，任意制作自己的Switch金手指功能表吧~**
<div align="center"><img src="https://github.com/Ruimusume/SwitchCheat-Table/blob/main/Swirch Cheats Table.png?raw=true" /></div>

# py运行所需库
UI相关<br>
``pip install Pillow``

## 致谢

这个工具是站在别人肩膀上做出来的，特别感谢：

- **[tomvita](https://github.com/tomvita)** — Breeze / Breeze Studio / EdiZon SE / Noexes fork 的作者。
  本项目的指针搜索思路（jump back、按层回溯、Offset Num / Range / last_range）、金手指代码格式、
  PC 端与脚本化的交互方式，都直接受他这些工具的启发；
  `breeze_studio` 里的 Python 实现也是我重要的对照资料。
- **[mdbell](https://github.com/mdbell)** — JNoExsClient / Noexes 原作者。本项目的协议实现（READ / QUERY_MULTI / 0x19 DumpPtr 等）
  来自对其开源客户端与服务端源码的阅读和真机抓包验证。
- **[Takumi4685](https://github.com/Takumi4685)** — PointerSearcher 指针回溯算法的工程参考。
- **Atmosphere / dmnt** 团队与文档：[金手指代码类型表](https://github.com/Atmosphere-NX/Atmosphere/blob/master/docs/features/cheats.md)、cheat 加载流程等。
