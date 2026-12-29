# 从 DCC 打开 DCC Buddy

Windows 安装版 Desktop 负责注册和卸载协议。插件包不修改默认应用，也不接受任意可执行文件路径。安装后，在 Windows 的“运行”中输入 `dcc-buddy://launch` 即可打开主窗口。如果 Desktop 已在托盘中运行，会显示现有窗口。

在 Maya、Houdini 或 3ds Max 里打开关联面板时，SDK 会先复用本机已运行的服务。若发现文件不存在或连接被拒绝，且本机有匹配的 Desktop 协议处理程序，面板会从工作线程发出类似以下请求。

```text
dcc-buddy://launch?dcc=maya&instanceId=3afabc19-ac34-418b-8b24-d57b211d3caf&dccPid=18436
```

- 关联面板请求后台启动，避免抢走编辑器焦点。首开尚未取得 Core 身份时，下载页面所需的唤醒可以使用无参数地址。无参数地址会显示主窗口。
- 可用的宿主标识为 `maya`、`houdini`、`3dsmax`、`blender` 和 `unreal`。携带身份时，三项必须齐全，UUID 为完整的小写 UUIDv4，PID 为宿主进程的正整数。路径、命令、令牌、未知参数、重复参数都不允许。
- 协议仅用于唤醒。同一进程 5 秒内的成功请求合并。Desktop 只在本地原生通道中校验实际进程、Core 注册和前端摘要。链接不能更改其他窗口的会话、发送消息或授权操作。
- 关闭已连接的 Desktop 后，现有面板会等待用户重新启动 Desktop，重新核实服务与实例。旧的发送、修改和授权不会自动重放。首次未缓存的 Qt 面板在 30 秒内等待页面就绪，可取消或原地重试。

## 不自动启动

将 DCC 启动环境中的 `DCC_BUDDY_LAUNCH_DESKTOP` 设为 `0` 可关闭协议唤醒。独立部署的 `DCC_BUDDY_AUTOSTART=1` 只使用套件中的本地服务。导入插件、运行安装检查、批处理加载和预热命令不会触发协议。

## 面板仍显示等待

核对 Desktop 与 DCC 是否使用同一 Windows 用户、`CUEMESH_HOME`、Gateway 注册目录和相同的前端包摘要。安装器保留由其他程序管理的协议。下面的只读命令可以查看系统当前注册的处理程序。

```powershell
(Get-Item -LiteralPath 'Registry::HKEY_CLASSES_ROOT\dcc-buddy\shell\open\command').GetValue('')
```

命令应为双引号包裹的 Desktop 可执行文件完整路径，后跟 `--protocol "%1"`。找不到该项时可以手动启动 Desktop，或用对应 Windows 安装包修复。无需向公网开放端口。
