# 手机端动效参考与验收

记录日期：2026-12-07。本文区分实际播放的官方演示、静态参考、平台规范和本项目自行选择的参数。实现入口是 [mobile.css](../WindowsAgent/web/mobile.css)；最终数值与行为以代码及真机验收为准。

## 1. 已播放的官方视频

OpenAI 于 2026-12-02 发布的 [Bringing dots to more people in ChatGPT](https://openai.com/index/bringing-dots-to-more-people-in-chatgpt/) 嵌入了 **“Walkthrough of the updated dot experience in ChatGPT”**。浏览器中的视频标题为 **“vnext-demo from OpenAI”**，实际时长约 20.8 秒。

[直接打开公开视频播放器](https://player.vimeo.com/video/1251844848?h=283ef70927&autoplay=0&muted=1&loop=1&controls=0&autopause=0&background=0)。官方文章是确认出处的入口；播放器链接仅方便定位和回看，没有把视频打包进仓库。

研究时已实际播放、暂停并查看画面。**下表时间是视频播放位置，不是动画持续时间**；未进行逐帧测速，也未测得官方弹簧、缓动曲线、触觉反馈或帧率参数。

| 视频位置 | 实际观察 | 参考范围 |
| --- | --- | --- |
| 约 3.48 秒 | Home、建议卡片、底部输入框和 Home / Dot / More 导航 | 布局与状态，不是单独动画的测量 |
| 约 5.21 秒及随后播放片段 | 较高的圆角输入面板与键盘显示；发送后消息进入对话，输入框收成短胶囊，键盘退出 | 输入、发送、收起之间的连续变化 |
| 约 11.50 秒 | Dot 对话中展开编辑区域，键盘显示 | 会话内重新编辑时的空间关系 |
| 约 12.83 秒 | 已发送消息及回复，短胶囊输入框与底部导航重新显示 | 编辑态结束后的布局恢复 |
| 约 17.57 秒 | More 两列工具卡、搜索和选中导航胶囊 | 页面与选中态；单帧不足以证明卡片重排或弹簧动画 |

优先参考输入框、键盘、消息和底部导航的衔接。不能据此声称已观察到长按菜单的完整过渡、侧滑返回曲线或所有弹层的进出方向。该公开演示主要覆盖 Dot / Home / More，**不覆盖 Work 的全部任务、审批、队列与远程连接动作**，也不能证明本项目已连接真实桌面运行时。

## 2. 静态参考能说明什么

用户提供的 8 张最新手机界面截图用于对照排版、圆角、留白、按钮位置及不同状态。它们不能证明转场方向、时长、弹簧回弹、触觉反馈或键盘联动；仓库不复制、打包这些原截图。

[OpenAI 新版手机端操作说明](https://help.openai.com/en/articles/20001723-using-the-new-experience-in-the-chatgpt-mobile-app) 提供导航、侧栏、输入框内模型入口、长按工具固定到底部导航等操作依据。该页面主要是文字和截图，不作为动效时序的实测证据。不同账号、平台和发布批次可能出现不同布局，验收需记录当时的应用与系统版本。

本项目只呈现已经接入的功能，不为匹配截图增加没有后端能力的工具按钮。产品范围见 [MOBILE-V3-DESIGN.md](MOBILE-V3-DESIGN.md)。

## 3. 平台规范及其用途

| 一手资料 | 可采用的原则 | 不应据此推断 |
| --- | --- | --- |
| [Apple HIG：Motion](https://developer.apple.com/design/human-interface-guidelines/motion)（[官方 Markdown](https://developer.apple.com/design/human-interface-guidelines/motion.md)） | 反馈简短、准确，符合手势预期；允许用户取消动画，避免频繁操作反复等待 | Apple 或 ChatGPT 为这些控件规定了统一的毫秒数 |
| [Material 3：Motion](https://m3.material.io/styles/motion) | 当前指南采用 spring physics，区分 expressive 与较少弹跳的 standard；空间运动与颜色、透明度变化分别处理，支持中断及重新定位 | 网页照搬一组固定 easing 就等同于最新版 Material 或 ChatGPT |
| [MDN：prefers-reduced-motion](https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@media/prefers-reduced-motion) | 响应系统减少动态效果偏好；去掉非必要位移、缩放后仍清楚表达状态 | 所有用户都应接受同样的动态效果 |
| [MDN：VisualViewport](https://developer.mozilla.org/en-US/docs/Web/API/VisualViewport) | 键盘可能缩小可见视口而不改变布局视口；结合实际尺寸及 resize / scroll 事件处理输入区 | 可以用固定键盘高度或固定延时适配所有手机 |

这些是实现原则。没有证据说明官方 ChatGPT 网页或原生应用采用了本项目同一套技术。

## 4. 本项目动效初始值

以下是本项目选定的工程起点，**不是从官方演示测出的参数**。记录时的 CSS 已包含这些值；后续调优以 [mobile.css](../WindowsAgent/web/mobile.css) 为准，文档不作为第二份配置。

| 场景 | 本项目初始值 | 目的 |
| --- | --- | --- |
| 按钮反馈 | 140 ms；按压缩放由 CSS 控制 | 即时确认触摸，不等待动画完成才响应 |
| 输入框形态变化 | 260 ms；`cubic-bezier(.2,.8,.2,1)` | 连续展开、收起，避免输入控件重新挂载造成焦点或光标跳动 |
| 抽屉与底部弹层 | 进入 260 ms、退出 180 ms | 表达层级与返回关系，并允许快速连续操作 |
| 减少动态效果 | 关闭动画和过渡，使用直接状态变化 | 保留操作反馈及信息完整性 |

键盘位置跟随实际可见区域，不能仅靠上述 260 ms 动画猜测键盘进度。流式文本及时更新，不给每个 delta 添加独立进场动画；收到回执、等待确认和任务完成仍应依据真实连接状态分别表达。

## 5. Windows + 手机真机验收

浏览器预览和合成数据用于检查界面，不能替代真实 Windows 桌面附着、手机键盘、手势或性能验收。以下项目仍需在目标 Windows 版本、ChatGPT 版本和真实手机上执行并记录：

- 记录 Windows / ChatGPT、手机系统、浏览器或应用壳版本，以及测试的是预览、窗口控制还是原生连接。
- 在 iOS Safari 与 Android Chrome 检查打开/关闭键盘、多行输入、输入法候选栏、旋转与安全区；输入框不能被遮挡，光标不能跳动。
- 连续打开、关闭弹层和侧栏，快速切换会话；动画结束后不残留遮罩、焦点锁或不可点击区域。
- 检查当前实际提供的滚动和手势；尚未实现的拖拽或侧滑返回不能因外观相似而宣称已支持。
- 回复流入时向上阅读历史，确认不会强制滚回底部；回到底部后仍能跟随新内容。
- 开启系统“减少动态效果”，确认操作、状态和审批内容仍然可见且可用。
- 用真机录屏分别观察输入响应、转场流畅度和服务端首个增量到达时间；不要把界面动画耗时、网络延迟和模型生成延迟混为一个指标。

只有完成这些检查，才能描述具体设备上的键盘联动、手势行为和流畅度。现有公开视频与本地浏览器检查不构成这部分验收结果。
