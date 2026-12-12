# DSH Gen 3 验收

这组脚本只在新建的独立目录里启动测试宿主。使用 Windows、PowerShell 7、Node.js 24 和已安装的 DeepSeek Harness 0.2.2-rc.5。CLI 和预设包都用绝对路径，测试目录必须尚不存在。包从本地 tgz 离线安装。测试控制插件只加载在这次独立启动里，生产预设的打包清单排除了本目录。控制插件通过真实会话的工具执行器发起请求，不接入语言模型。

从此目录调用脚本。以下 PowerShell 变量分别表示旧版和新版的 CLI、预设包、全曲文档与 [CLI/MCP 验收](../../../../docs/gen3.md) 的输出目录。

```powershell
./reproduce.ps1 -OldCli $oldCli -OldPreset $oldTgz -Cli $newCli -NewPreset $newTgz -NewRoot $upgradeRoot
./reproduce.ps1 -Cli $newCli -NewPreset $newTgz -SourceDocument $source -Stage $results -NewRoot $songRoot
```

- 升级用例从 `0.1.7-local.1` 安装到 `0.3.0-local.1`。检查旧会话、普通和歌曲预设、受限预设切换、读写边界、过大响应、重开后的历史和录音事件采纳。
- 全曲用例在同一会话从普通预设切换到歌曲制作预设，两次修订逐项对照 CLI 和 MCP，再导入末版的便携快照，另建工程把目标音高改回去，核对前一个工程历史不变。
- 结果保存在两个新目录各自的 `delivery/receipts` 中。全曲用例会创建素材副本和私有工程，仅在本机保留。不要提交到源码仓库。

测试只覆盖安装、预设切换、真实工具调用和本地工程读写。模型生成、真人听感、桌面端的自由对话和 FL 原生导出需分别验收。
