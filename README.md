# DSP 音乐工作站

Windows 上的 PySide6 工作站，包含基础 DSP 实验、音乐分频试听、多后端 FIR 对比和 ACG720 控制台。

## 从源码启动

在项目目录打开 PowerShell，使用 Python 3.13 x64、CMake 和 Visual Studio C++ 工具链。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\scripts\build_native.ps1
.\.venv\Scripts\python.exe main.py
```

带 NVIDIA GPU 的主机可以为对应的 CUDA 版本安装 CuPy。例如本机的 CUDA 12 使用下列命令。[CuPy 安装说明](https://docs.cupy.dev/en/stable/install.html)

```powershell
.\.venv\Scripts\python.exe -m pip install cupy-cuda12x
```

## 页面

- **基础 DSP 实验**支持常规三音、近频双音和混叠示例。近频示例对比 128 个实采点、相同记录补零到 1024 点、以及 1024 个实采点。可以调整截止频率、阶数和 FIR 窗函数，并查看滤波前后的波形和频谱。
- **音乐音效**支持 WAV 和内置立体声样例。后台预先完成对齐分频，播放时实时调整增益、独听和静音，原声 A/B 与处理信号同一时钟播放。
- **多后端对比**在相同双精度双声道 FIR 任务上测量 SciPy、C++、远端 MATLAB 和 CUDA。表格同时显示数值误差、重复计算中位数和总耗时。
- **FPGA 控制台**支持 ACG720 模拟板与参考固件。J2 USB-UART 使用 230400 8N1，命令和状态帧按 CRC16 及序号核对。界面提供固件的板载信号源、两档采样率、两组预置三音、观测档位和板载窗。调试使用仿真或 SRAM 加载，Flash 烧写留到交付阶段。

## MATLAB 联调

远端 Windows 项目中放置 DSH 提供的 `matlab/run_fir_job.m`。在多后端页面的 **MATLAB 连接设置** 中填写 SSH 登录地址、远端项目目录和可执行文件。按本机 OpenSSH 配置填写私钥路径、主机密钥记录和主机密钥别名。设置保存在本机 `.matlab-ssh.json`，也可通过 `--matlab-config` 指定路径。

工作站通过 SCP 交换 MAT 文件，通过 SSH 编码命令运行 MATLAB。每次任务有独立的远端目录，MATLAB 以 `-wait -batch` 启动，纯计算计时由 MATLAB 端返回。[MathWorks Windows 启动选项](https://www.mathworks.com/help/matlab/ref/matlabwindows.html)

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

发布产物在 `dist/DSPWorkstation`。解压发布包后打开 `DSPWorkstation.exe`。使用 `-IncludeCuda` 生成带 CUDA 后端的版本。远端 MATLAB 使用另一台电脑上的 MATLAB 安装和当前电脑的 SSH 配置。
