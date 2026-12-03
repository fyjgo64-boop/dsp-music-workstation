# DSP 音乐工作站

Windows 上的 PySide6 工作站，沿用 SpectraLab 初版的实时调音与分析布局，支持多轨音乐制作、基础 DSP 实验，以及 C++、原生 CUDA、本机 MATLAB 和 ACG720 四种计算后端。

界面采用 Qt 软件绘制，页头和导航使用非线性过渡。C++、本机 MATLAB 和 ACG720 控制端可在没有独立显卡的 PC 上运行。

在左侧「计算后端」选择 C++、CUDA、MATLAB 或 FPGA。发生器、示波器、DSP 实验、调音台、分频试听和音乐工作室共用同一套控制和工程。实时 FIR、分频、工作室主输出和离线渲染调用所选后端。音频设备、录音、MIDI、工程编辑及 VST3 插件由同一台 PC 上的工作站管理。已开始的录音、播放和导出使用启动任务时的后端。

## 从源码启动

在项目目录打开 PowerShell，使用 Python 3.13 x64、CMake 和 Visual Studio C++ 工具链。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\scripts\build_native.ps1
.\.venv\Scripts\python.exe main.py
```

带 NVIDIA GPU 的主机可使用系统 CUDA Toolkit 编译原生 `.cu` 库。使用 CUDA Toolkit 12.4 和 MSVC 14.44 的开发环境可用 `-AllowNewMSVC`。GPU 库随 Windows CUDA 版发布，运行时需要 NVIDIA 驱动。[NVIDIA Windows 安装文档](https://docs.nvidia.com/cuda/cuda-installation-guide-microsoft-windows/)

```powershell
.\scripts\build_cuda.ps1
```

## 页面

- **数字调音台**按 SpectraLab 初版提供 80 Hz 至 12 kHz 六段推子、均衡预设、IIR 峰值均衡、1025 抽头线性相位 FIR、A/B 试听、WAV 导出、时域、4096 点 FFT、瀑布图和输入输出 RMS。FIR 文件试听补偿 512 样点群时延，调整系数时对处理信号交叉淡化。
- **音乐工作室**支持音频与 MIDI 多轨编曲，片段拖拽、分割、修剪、淡化、循环、录音 Take、钢琴卷帘、节拍器、增益与声像自动化、总线和发送、内置效果链及 VST3 效果器加载。主输出波形直接显示音频输出缓冲区。工程文件 `.dspproj` 与同名 `.media` 文件夹一起移动。导出支持分轨 WAV、混音 WAV/FLAC、Standard MIDI，以及通过 FFmpeg 按目标 LUFS 制作母带。
- **实时仪器**使用统一的 50 kSa/s 信号发生器和双通道采集。触发源可选 CH A 和 CH B，支持边沿、窗口、正负脉宽和矮脉冲，可调迟滞、触发释抑和预触发位置。自动、正常、单次与自由扫描对应不同采集行为，CSV 中的触发点为时间零。
- **基础 DSP 实验**连续采集常规三音、近频双音、混叠示例或 XeLaTeX 公式信号，实时显示滤波前后波形和频谱。长窗、实采和补零频谱取自同一采样时间线。
- **音乐音效**支持 WAV、立体声样例和 XeLaTeX 波形。后台完成对齐分频，播放时实时调整增益、独听和静音。输入与监听输出波形来自同一段播放数据。
- **多后端对比**使用同一组双声道 FIR 数据测量 C++、本机 MATLAB、CUDA 和 FPGA，可用 SciPy 作为参考。表格显示数值误差、重复计算中位数和总耗时，波形按采样时钟回放实际对照结果。
- **FPGA 控制台**支持 ACG720 模拟板与原参考固件。参考固件的 J2 USB-UART 使用 230400 8N1，界面提供两档采样率、两组预置三音和观测档位。使用本工作站的 Flash 固件时，在左侧「计算后端」选择「ACG720 · FPGA」，然后在「实时仪器」连接 J2 对应的 COM 口。

## XeLaTeX 数学公式

在「实时仪器 → 波形 → XeLaTeX 公式」选择公式发生器，再点「编辑 XeLaTeX 公式」。DSP 实验、数字调音台、分频试听和多后端对比也可输入公式。音乐工作室的「轨道 → 插入 XeLaTeX 波形」会在播放头位置生成可编辑音频片段。

`t` 是从零开始的秒数，`n` 是样点序号，`fs` 是采样率，`A` 是幅值，`f` 是基频。软件实时仪器在相邻数据块间维持连续的 `t` 和 `n`，编辑并应用新公式时重新计时。

```latex
\[x(t)=A\sin(2\pi f t)+\frac{A}{3}\sin(6\pi f t)\]
```

支持 `\frac`、幂、数学函数、隐式乘法和 `cases` 分段。应用在本机解析数学表达式并直接生成实数数组。

## ACG720 HDMI1 实板

Gowin 工程位于 `fpga/acg720_scope.gprj`。面向 GW5AT-LV138PG484AC1/I0 的 RTL 在板上生成波形、做低通和触发采集。HDMI1 使用这块 7 英寸屏的 EDID 首选时序，以 1024×600、50.25 MHz 像素时钟、约 59.82 Hz 刷新率渲染双通道波形和触发位置。显示输出走 DDR 发送，J2 串口回传控制与两路采样。电脑工作站使用「实时仪器 → ACG720 · FPGA」。

```powershell
.\scripts\build_fpga.ps1 -GowinShell 'C:\Gowin\IDE\bin\gw_sh.exe'
.\scripts\load_fpga_sram.ps1 -Programmer 'C:\Gowin\Programmer\bin\programmer_cli.exe'
```

调试用 SRAM 脚本。交付时使用 `scripts/load_fpga_flash.ps1 -Programmer <programmer_cli.exe> -Location <JTAG位置>` 写入并校验板载 SPI Flash 的启动区。CH A 是板上发生器输出，CH B 是板上低通输出。J2 每帧回传 512 列中的 128 个点，PC 时轴按回传点间距显示。

FPGA 公式以 `1/f` 秒为周期。PC 将该区间采成 1024 点，经 J2 上传，板上在校验通过后切换到新波表，并以 50 kSa/s 连续输出、采集和触发。

FPGA 音频与仪器共用 J2 USB 串口。此版本使用 2,000,000 baud，PC 会识别 CH340 串口。FPGA 做定点 PCM 增益、频谱乘法和滤波参数校准。播放时 PC 保持声卡采样时钟，串口传输混音控制参数和 FIR 系数，离线处理与仪器实验可发送完整数据块。

基础原型设计参考 Logic Pro、Ableton Live 和 REAPER 的通用录音、编曲和混音流程。[Logic Pro 用户指南](https://support.apple.com/guide/logicpro/welcome-lgcpe355f8be/mac) · [Ableton Live 工作流](https://www.ableton.com/en/live-manual/12/live-concepts/) · [REAPER 功能](https://www.reaper.fm/about.php)

## MATLAB 联调

「MATLAB · 本机」会查找运行工作站的电脑上的 MATLAB，并以本机进程执行。可从侧栏的「本机 MATLAB 路径」选择安装目录中的 `bin/matlab.exe`。安装在 `D:\Program Files\MATLAB\R2025b` 的版本可自动识别。测试包包含 MATLAB 脚本，实时仪器和音频处理使用本机回环连接。

如需原有的 SSH 批量对照，在「多后端对比」选择「MATLAB · SSH」。用该页的 MATLAB 连接设置填写 SSH 登录地址、远端项目目录和可执行文件。设置保存在本机 `.matlab-ssh.json`，也可通过 `--matlab-config` 指定路径。

工作站通过 SCP 交换 MAT 文件，通过 SSH 编码命令运行 MATLAB。每次任务有独立的远端目录，MATLAB 以 `-wait -batch` 启动，纯计算计时由 MATLAB 端返回。[MathWorks Windows 启动选项](https://www.mathworks.com/help/matlab/ref/matlabwindows.html)

本机 MATLAB 实时仪器运行 `matlab/run_scope_stream.m`。MATLAB 一次启动后持续接收发生器参数或每批 1024 个公式样点，计算结果通过本机回环返回。

| 请求字段 | 含义 |
| --- | --- |
| `protocol_version`、`case_id` | 协议版本 1 与输入身份 |
| `x`、`h` | 样本 × 声道的双精度矩阵与双精度 FIR 系数向量 |
| `fs`、`repeats` | 采样率和定时重复次数 |

请求兼容 MAT v5 和 v7。v7 响应回传 `protocol_version`、`case_id`、`y`、`compute_ms` 和 `device`，也可带 `status` 和 `compute_seconds`。按列因果滤波、初始状态为零，输出保持输入形状。MATLAB 失败时批处理返回非零退出码。通过页面里的 **导出 MAT 请求** 和 **导入 MAT 结果** 可手动交接同一任务。

## 验证与发布

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\scripts\build_windows.ps1
```

发布产物在 `dist/DSPWorkstation`。解压发布包后打开 `Start-DSPWorkstation.cmd`，保持同目录的 `_internal` 和 `matlab` 文件夹完整。启动入口会在这台电脑上为工作站启动本机 MATLAB。使用 `-IncludeCuda` 生成带 CUDA 后端的版本。换电脑后可选择本机 MATLAB，或把 ACG720 的 J2 USB 串口接到该电脑并选择 FPGA。
