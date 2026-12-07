# ChatGPT Remote · 鸿蒙

在 ChatGPTnx 2.0.0 的「远程连接」页选择入口并生成二维码。打开鸿蒙端的「连接电脑」后用系统扫码，也可以粘贴同一条配对链接。Wi-Fi 配对使用二维码内的该电脑证书，公网中继和 Tailscale 使用各自的 HTTPS 入口与配对票据。

鸿蒙端通过原生 /v1 接口读取会话与模型、订阅消息增量、发送和停止任务。输入、文件与照片选择、扫码及配对凭据分别使用 ArkUI、系统选择器、Scan Kit 和 Asset Store。

以 DevEco Studio 打开本目录，选择 default 产品与 entry 模块。工程使用 HarmonyOS API 24 兼容范围和 26.0.0 SDK。设备测试使用本地调试签名。
