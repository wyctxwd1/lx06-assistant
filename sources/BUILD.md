# ARM64 组件与来源

这份试用包面向本人的 LX06 和 Linux ARM64 主机。构建在临时的 macOS 工作目录及 Debian 12 ARM64 容器完成。主路由不需要编译环境。以下命令只在独立的构建目录使用，不会替换主机程序。

## Go 控制端和音箱端

`assistant` 是本次应用的 Go 源码。用 Go 1.27.5 构建，包含语音、家庭设备、会话传输和回归测试。Python 代码随程序直接提供。

```sh
cd assistant
go test ./...
go vet ./...
export CGO_ENABLED=0 GOOS=linux GOARCH=arm64
go build -trimpath -ldflags='-s -w' -o ../lx06-core-linux-arm64 .
go build -trimpath -ldflags='-s -w' -o ../lx06-route ./voicewatch
```

米家命令行来自 [Lewin671/mijia-go](https://github.com/Lewin671/mijia-go/tree/a3483e75c077b1e8f69924dd5b413f65b16a0b8b)，单独进程调用，未修改源代码。保留了命令和内部包、Go 模块校验、上游来源声明和许可证。其二维码库来自 [skip2/go-qrcode](https://github.com/skip2/go-qrcode/tree/da1b6568686e)。使用原模块可执行 `go mod verify`、`go test ./...`，再以相同目标执行 `go build -trimpath -ldflags='-s -w' -o ../mijia-linux-arm64 ./cmd/mijia`。版本信息以随附 go.mod、go.sum 和哈希清单为准。

## 本地语音前端

`native` 目录负责回声处理、人声活动判断和语音片段转换。每 20 毫秒输入 320 对小端有符号 32 位通道和。输出包含 8 字节特征头及 320 个 float32 采样。`--mono` 只为已经过判句的短语做归一化和单声道转换。静默自检不会连接音箱或请求外部接口。

### 构建输入

- 人声检测使用 [silero-vad-c](https://github.com/nipponjo/silero-vad-c/tree/c5550995f1c3a1a6deec8410b1792c444dc49608) 的 16 kHz ARM NEON 路径。MIT 许可随源码和 NOTICES 提供。对两个 SIMD 循环计算向量边界时的写法做了等价修改，便于 GCC 12 静态检查。只用本地 [Silero](https://github.com/snakers4/silero-vad) 文件转出的 16 kHz 系数。输入 ONNX 的 SHA-256 是 `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`。在独立构建环境安装 onnx 后，使用 `python export16.py silero_vad.onnx silero16.f32` 可重建同一参数文件。主机不需要 ONNX Runtime。窗口和起止判断参考 [sherpa-onnx v1.13.8](https://github.com/k2-fsa/sherpa-onnx/tree/v1.13.8/sherpa-onnx/csrc)。
- `profile.f32` 由两组 768 个设备回声响应系数组成，分别对应这次测到的响应与原有校准。使用小端 float32。它不包含语音片段。构建不重新测量这台小爱。
- [WebRTC VAD](https://pypi.org/project/webrtcvad-wheels/2.0.14.post1/) 源码发行包的 cbits/webrtc，原始包 SHA-256 为 `c740e93d24b5d0d7ecdd5548c43e37e2c88564826e869c861d5e3fa7f1cee7ff`。
- 编译工具为 Debian bookworm ARM64 的 GCC 12、libspeexdsp-dev 1.2.1-1 与 libkissfft-dev 131.1.0-4.1~deb12u1。静态链接的 KissFFT 库取自 [Sherpa ONNX 发布包](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v1.13.8) `sherpa-onnx-v1.13.8-linux-aarch64-static-lib.tar.bz2`，压缩包 SHA-256 为 `77983e3cf29aa60f2e531d249dbd01d15596530550c8db2e9e02fc6a655da6bb`。仅取其中 `libkissfft-float.a`，本库 SHA-256 为 `7ce169176a75b5345788c26fcec34e53b06d64657d9b5d0b1bea51896706a216`。

在 native 的干净副本中运行。将上面的静态库放在当前目录。下列构建与随包代码已经核对。

```sh
(
  cd webrtc/cbits
  gcc -O2 -fPIC -DWEBRTC_POSIX -I. -c $(find webrtc -name '*.c')
  ar rcs ../../libvad.a ./*.o
)
gcc -std=c11 -O2 -Wall -Werror -fdata-sections -ffunction-sections \
  -DSILERO_VAD_ENABLE_NEON=1 -c silero/silero_vad.c -o net.o
g++ -Wall -Werror -Isilero -Iwebrtc/cbits -std=c++17 -O3 -DNDEBUG \
  -static-libgcc -static-libstdc++ -ffunction-sections -fdata-sections \
  -Wl,--gc-sections -o lx06-speech cloud.cc frontend.cc clean.cc net.o \
  libkissfft-float.a libvad.a /usr/lib/aarch64-linux-gnu/libspeexdsp.a \
  -ldl -lpthread -lm
strip lx06-speech
```

## 私有运行环境

`portable.py` 记录构建阶段如何从 Debian bookworm-slim 的 CPython 标准库和已验证的软件包抽取所使用的文件。仅在临时构建系统运行，依赖已有的 /tmp/sshclient 提取目录、debs 目录、系统库和发行版元数据。不是路由器安装脚本。Debian 原始包清单、许可和来源见 NOTICES/runtime。输入摘要见 deb.inputs。上游源码可按包名和版本从 [Debian Sources](https://sources.debian.org/) 和 [Debian Snapshot](https://snapshot.debian.org/) 取得。

目录内的动态加载器通过 --library-path 仅为这些程序加载同包共享库，不改变固件加载器或系统目录。运输包没有保留 Python 缓存、用户目录或私有配置。运行环境没有自动更新，长期部署前须重新核验运行库、SSH 与厂商接口的版本。
