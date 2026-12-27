# LX06 Assistant

运行在 OpenWrt ARM64 主机上的小爱音箱 Pro 语音助手。小米负责唤醒和识别首句，后续话音由 DeepSeek 转写，DeepSeek Flash 处理对话和工具调用。朗读可选小米原声、海星或暗潮。

这份源码对应 LX06 1.94.41 和 MX8500 上的 0.6 版应用，并包含 LuCI 密钥管理。音箱端需要已授权的 SSH 和匹配的原厂音频文件。没有刷机程序或厂商固件。其他设备及版本未验证。

## 代码入口

| 目录 | 职责 |
| --- | --- |
| `assistant/voice.py`、`lease.py` | 唤醒监听、进程生命周期和音频恢复 |
| `assistant/duplex.py`、`speech_service.py` | 续听、插话、播报和中断恢复 |
| `assistant/agent.py`、`agent_tools.py`、`toolkit.py` | 对话编排、工具声明和执行约束 |
| `sources/assistant` | Go 模型客户端、语音流、只读路由巡检和米家适配 |
| `sources/assistant/voicewatch` | 音箱端事件监听和双向音频 |
| `sources/native` | 人声检测、回声处理和采样转换 |
| `LX06-音频共享` | 指纹检查、临时音频共享与恢复 |
| `openwrt` | procd、LuCI 视图、菜单、rpcd 和 ACL |

新增工具先在 `agent_tools.py` 声明输入和执行方式。把原厂调用放在设备适配层。对有副作用的调用检查本轮用户原话、取消状态、作用范围和回执。至少测试正常命令、否定、改口、重复调用及超时。路由器工具只读，模型不接收管理凭据或任意命令执行入口。

## 验证

```sh
(cd sources/assistant && go test ./... && go vet ./...)
python3 tools/test_keys.py
node --check openwrt/www/luci-static/resources/view/lx06.js
```

Go 模块要求 Go 1.25 或更高版本。已用 Go 1.27.5 验证。密钥测试使用临时目录、随机假值和模拟网络。Mac 的完整离线语音回归需要 Python 3.12、`assistant/requirements.txt`、系统中文语音 Tingting、SpeexDSP、VAD、声学参数及本地测试识别模型。这些非源码资源和 Mac 应用都没有提交。准备好本地测试依赖后在 `assistant` 目录执行 `python -B -m unittest discover`。不要在路由器上跑开发测试。

## 构建与升级

本仓库用于维护已有部署。它不包含可直接刷写或安装的整机镜像。参考 [组件来源与编译](sources/BUILD.md)。`tools/stage.py` 基于自有、受信任的 0.6 运行包重建 Go 控制端和音箱端，更新 Python 源码并生成与新包匹配的启动校验值。运行库、原生 DSP 和第三方程序按 `tools/runtime.sha256` 的清单及摘要复用。改动原生组件时需要先按组件说明重新编译并审核清单。

```sh
python3 tools/stage.py --runtime "$LX06_RUNTIME" --output "$NEW_DIRECTORY" --speaker-ip "$LX06_SPEAKER_IP"
```

运行目录指原 ARM64 解压目录或已有 USB 应用目录的可信副本，不含凭据。输出目录必须是仓库外的新路径，其中含本地地址，不要提交。构建不会登录音箱或修改路由器。仓库中的启动脚本是模板，不能直接覆盖已安装的启动脚本。

在维护窗口停止助手并核实原厂音频已恢复，再备份和切换 USB 上的应用及匹配的启动脚本。保留现有 `/etc/config/lx06` 和 `/etc/lx06`。如果校验或自检失败，恢复上一整套程序和匹配的启动脚本。启动后检查 LuCI 的实际连接状态。无需重启网络。固件升级可能清除自定义文件，升级前要单独妥善备份。

## 配置与隐私

- LuCI 的「服务 → 小爱助手」可启停服务、管理开机启动、选择朗读音色、验证和替换 DeepSeek 密钥。普通设置不会覆盖密钥。音色下次启动生效，密钥下次唤醒生效。
- 密钥验证使用固定 HTTPS 模型列表接口。仅在成功后原子替换，文件权限为 0600。密钥在主路由上以文件保存，拥有 root 权限者可以读取。页面只显示已配置状态。请使用可信的 HTTPS 管理连接。
- 路由器专用 HOME 是 `/etc/lx06`，SSH 私钥、固定主机指纹及模型凭据只在设备本地管理。首次安装需另外配置。禁止提交 UCI 实例、环境文件、诊断日志、账号数据、家庭地址、固件、模型和录音。
- 唤醒后，后续检测到的语音片段和必要上下文会发送给 DeepSeek，可能包括旁人的声音。云端合成会发送朗读文本。请让家人知情，并关注 API 计费。停止服务后清理临时会话。
- 启动及接管前要求至少 224 MiB 可用内存。运行中低于 112 MiB 连续两次或低于 56 MiB 一次将尝试退出。保护随采样生效，无法保证应对瞬时峰值。不要在运行中拔出 U 盘。

提交前建议运行 `gitleaks git . --redact`，并在提交前用 `git diff --cached` 检查暂存内容。第三方代码和许可详见 `NOTICES` 及相应源码目录。
