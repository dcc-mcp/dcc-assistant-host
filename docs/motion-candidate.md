# DCC Buddy · 原生宿主离线候选包

默认构建包含 Blender 和 Unreal。指定本地源码目录可加入 Maya、Houdini、3ds Max。候选包不含服务、DCC、AuroraView 适配器及原生库、授权信息或已编译的 UE 插件。需要兼容的 Desktop 和宿主运行环境。正式仓库的 `bundle.PIN`、`_ASSETS` 和 `integration-lock.json` 仍指向原审核版本。

[候选锁](../motion-candidate.lock.json) 固定 [dcc-assistant #7](https://github.com/dcc-mcp/dcc-assistant/pull/7) 合并提交 `6cda65821e51718340f15c61282113864c4d2141`、Git 树、依赖锁、Artwork 来源与 110 项文件摘要。Web 的 `0.1.0` 沿用源码声明，候选包没有对应的线上发布声明。旧锁的提交 `4ffb0219b993012e86cd180c9955167a1ae3ffde` 仍可复建原 11 项 ZIP。

本地 Windows 复建使用 Node 24.11.1、npm 11.17.0 和 Vite 6.4.6。从固定提交导出干净源码，按其 `package-lock.json` 准备依赖，依次运行 `npm test`、`npm run build`、`npm run archive`。只接受下表所列的精确产物。[Actions 构建](https://github.com/dcc-mcp/dcc-assistant/actions/runs/48965643915) 的内层 ZIP 摘要为 `e853e5f5399ffc5a6592918bebf0cbd9870525ff045bec11e27660c05819a2e0`，其中 5 个 JS 文件和 HTML 入口与本机结果存在差异。它没有加入本地候选的授权集合。

## 接收规则

Web 构建使用内容寻址的本地 URL。脚本和样式均依赖同一个资源树，SDK 要求安装文件名和逐文件摘要与审核集合完全相同。UE5 还会将文件交给固定资源接口，UE 4.18 在构建阶段生成文件摘要表。单独投放图集需要同时修改这些信任来源和两种宿主的资源映射。当前保留一份完整 ZIP，播放器按状态请求图集。UE5 在挂载时仍会准备整套内存资源。

普通包保持 8 MiB 限制。无发布凭据的结构检查不会读取超限包。当前大包接入仅适用于以下完整组合。

| 项目 | 值 |
| --- | --- |
| 文件 | `dcc-assistant-web-0.1.0.zip` |
| 字节 | 19,032,927 |
| SHA-256 | `f0c41b9ff852c1a4022a5132737508cca008ea82b230994ca42dbf08103f8c6c` |
| 展开 | 110 项，20,021,362 字节，另保留 512 项和 32 MiB 上限 |

`motion_archive.py` 中的兼容记录不会自动授权该包。运行时还要求传入已安装 SDK 的 `bundle.PIN` 对象、匹配全部文件摘要。复制一个同值 Release、传入其他 SHA、改名、替换文件或追加内容均不能获得额度。先校验整包再读 ZIP 目录，检查文件名、类型、重复项、加密标志和展开限制后才解压。用户提供的 ZIP 旁路摘要文件不作为权限依据。

## 本地复建

只使用可信的三份审阅过的本地源码，目录名依次为 `dcc-assistant-host`、`unreal-assistant` 和 `blender-assistant`，位于同一个父目录。工具会执行这些源码的 Python 构建和验证代码。使用已配置的 CPython 3.11.14 与 setuptools 80.9.0，在 SDK 根目录运行。输出目录应为新路径。命令不安装依赖、不获取网络资源、不生成提交。

```powershell
python -IB tools/build_motion_candidate.py --archive $webZip --output $newDirectory
```

五宿主构建使用另一个全新输出目录。`$clones` 应包含 `integration-lock.json` 中的三个宿主仓库和固定提交。工具只从本地 Git 对象导出，忽略工作区修改。`$hatchPython` 指向已安装 Hatchling 1.33.0 的 Python 3.12 解释器，用于 Maya。

```powershell
python -IB tools/build_motion_candidate.py --archive $webZip --output $fiveHostDirectory --source-root $clones --hatch-python $hatchPython
```

构建使用固定时间戳，保留当前包声明的版本。工具核对候选锁和全部 Web 成员后，仅在临时 SDK 副本内生成候选 PIN 和逐文件表，验证 wheel RECORD、输入清单与最终安装包。输出包括 `DCC-Buddy-local-motion-candidate.zip`、`checksums.json` 和 `inputs.json`。后者用独立的 `local-motion-candidate` 模式记录 Web 提交、Artwork 提交及本地源码摘要。未合并的 SDK 和宿主代码只按文件摘要记录。正式工作区构建器拒绝此模式。

打包后从成包回读安装树，校验 SDK 展开文件、Blender 加载器及 UE5 资源集。UE 4.18 的离线测试使用临时惰性 PE 夹具，验证打包表与原始文件，夹具不会进入交付包。部署真正的 UE 4.18 插件仍需受信的 AuroraView 头文件、Win64 运行库及匹配的适配器。离线测试不验证实际窗口、渲染、宿主内存预算或动态库 ABI。

## 正式升级条件

1. Web 源码现已合并。正式分发前应核对最终发布的 ZIP、110 项文件表和本地候选摘要。若产物变化，须重新审查精确大小、SHA 和展开清单。不要把候选摘要当成已发布版本。
2. 在正式 SDK 的 `src/dcc_assistant_host/bundle.py` 同步更新 `PIN` 和 `_ASSETS`，在 `integration-lock.json` 更新 `web.revision`、`web.sha256`。同时审查 `tools/build_kit.py` 中的通道隔离、精确字节限制和对应回归测试。重建 SDK wheel 和安装包。
3. 固定接入变更合并后的 Unreal 宿主提交，更新 SDK 集成锁的对应 package。两份宿主的 CI 也应固定包含新校验模块的 SDK 提交。若 SDK 包升版，同时审查五个宿主的精确依赖和构建器的版本一致性约束。
4. 使用正式固定输入重新执行两端打包和原生验收。Blender 外部服务夹具与 Unreal 4.18 的历史说明另行更新，不要直接改写已安装的校验标记。
