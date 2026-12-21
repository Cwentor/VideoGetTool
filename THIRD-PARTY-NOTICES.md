# 第三方归属与许可证说明

## v0.3.0 许可证迁移说明

本项目自 **v0.3.0** 起，开源协议由 **MIT** 切换为 **Apache License 2.0**。
完整迁移说明、与上游参考项目的协议兼容性分析以及变更清单见
[`docs/compliance/v0.3.0-license-migration.md`](docs/compliance/v0.3.0-license-migration.md)。

要点：

- v0.3.0 之前（含 v0.1.x、v0.2.x）的发布版本继续遵循 MIT 协议；本说明仅适用于 v0.3.0 起。
- 本项目在调研阶段参考的 [`Evil0ctal/Douyin_TikTok_Download_API`](https://github.com/Evil0ctal/Douyin_TikTok_Download_API) 本身就是 Apache-2.0，与本项目新协议完全兼容，无新增协议冲突。
- 切换为 Apache-2.0 增加了**显式专利授权条款**（Apache-2.0 §3），对贡献者与下游使用者都更有保护。

## 参考项目

本项目在公开 API 调研、功能设计和签名原理分析阶段参考了 [`Evil0ctal/Douyin_TikTok_Download_API`](https://github.com/Evil0ctal/Douyin_TikTok_Download_API)。该项目仓库页面声明使用 [Apache License 2.0 (Apache-2.0)](https://www.apache.org/licenses/LICENSE-2.0)。

本项目的参考范围是公开的设计思路、接口事实和公开原理分析。经当前仓库静态审查，本项目未直接复制其源代码，未将该项目作为运行时依赖，未导入其包，未复制其源代码目录，也未 vendoring 其源代码。`tests/data/abogus_browser_vectors.json` 仅收录公开测试夹具中的 3 组平台输出向量（Apache-2.0），用于协议兼容性验证。本说明不表示上游作者对本项目提供授权、审阅或背书。

## 许可证边界

本仓库 `LICENSE` 中的 Apache License 2.0 许可证仅适用于VideoGetTool Contributors 创作并拥有相应权利的本项目内容，不会把实际包含的第三方内容重新标记为本项目内容。若未来确认某个文件、测试数据或其他分发内容实际来自第三方，将在对应位置保留来源、版权和原许可证要求后再进行分发。

本文件随项目源码和发布包一并分发。许可证信息是工程归属记录，不构成针对具体代码相似性的法律意见；如需进行正式许可或著作权判断，应基于具体来源和司法辖区咨询专业人士。

## v0.4.0 B 站（Bilibili）支持合规说明

### 参考项目

B 站模块在 API 调研与设计阶段参考了以下开源项目：

- **[bilibili-API-collect](https://github.com/SocialSisterYi/bilibili-API-collect)**（已归档）：B 站 API 接口文档，Apache-2.0。本项目参考其公开的 API 端点文档，未复制其代码。
- **[bilix](https://github.com/HFrost0/bilix)**（MIT）：B 站视频下载工具。本项目参考其 DASH 合并思路，但未直接复制其代码或将其作为运行时依赖。

### 合规注意事项

1. **版权内容**：下载的 B 站视频仅限个人学习、研究、收藏使用，不得用于二次分发或商业用途。
2. **大会员内容**：1080P+ 及以上画质需要大会员 Cookie，工具不主动破解或绕过会员限制。
3. **平台规则**：用户应遵守 B 站用户协议，控制请求频率，避免对平台造成压力。
4. **ffmpeg 依赖**：B 站 DASH 合并需要 ffmpeg（GPL），用户需自行安装或提供路径。ffmpeg 是独立的运行时依赖，不属于本项目分发内容。
