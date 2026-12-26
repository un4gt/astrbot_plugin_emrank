# EMRank for AstrBot

**最低支持 AstrBot 4.11.0**。每个平台只需一个安装包。登录后，插件会按当前 AstrBot 支持的能力自动同步模型，无需选择功能包或填写模型 ID。

| AstrBot 版本 | 模型 | 登录方式 |
| --- | --- | --- |
| 4.11.0、4.24.1 | 向量、重排 | 终端 |
| 4.26.0、4.29.3 | 向量、重排 | 插件页或终端 |
| 4.29.4、4.30.5 | 向量、重排、System One 决策 | 插件页或终端 |

声明兼容范围为 4.11.0 至 4.30.5。表中列出测试版本，中间版本按宿主实际提供的接口启用功能。原生决策最低要求为 4.29.4。

## 安装

从 [GitHub Releases](https://github.com/un4gt/astrbot_plugin_emrank/releases) 下载适合宿主系统和架构的预编译包。若尚无对应附件，请等待该平台的正式发行。GitHub 自动生成的源码压缩包不含原生模块。普通用户无需访问私有子模块。

解压后，在**宿主实际使用的 Python 环境**中安装随包的 wheel。请替换命令中的文件名。需要 CPython 3.10 或更高版本，并满足宿主自身的 Python 要求。

```sh
python -m pip install ./emrank_oauth_client-<版本和平台>.whl
emrank-provider status
```

确认输出的客户端 ID 是 `emrank-astrbot`。AstrBot 与麦麦的 wheel 同名，绑定不同的 OAuth 应用，请为它们使用独立的 Python 环境。

### 凭据存储

- Windows 使用当前系统用户的 DPAPI。Linux 和 macOS 需要将 `EMRANK_PROVIDER_KEY_FILE` 设为 32 字节随机二进制文件的绝对路径。可在受保护目录中执行下方命令创建一次，已有密钥请保留。
- `EMRANK_PROVIDER_HOME` 可指定持久化数据目录的绝对路径。容器中应将密钥与数据目录分开挂载。宿主和登录终端要使用同一系统用户及环境变量。
- 原生客户端直连 `https://emrank.tech`。机器人调用会使用授权账户的额度。授权可选 7 天、30 天、90 天或不过期。不要将授权链接或一次性码发到聊天中。

```sh
umask 077
python -c 'import secrets; open("provider-storage.key", "xb").write(secrets.token_bytes(32))'
```

## 登录与模型选择

将解压出的 `astrbot_plugin_emrank` 文件夹放到 `data/plugins/` 下并启用插件。选择一种方式登录即可。

- **插件页**　在 AstrBot Dashboard 打开插件的 EMRank 页面，点击 **Sign in with EMRank**，在浏览器中打开链接。核对应用、账号和授权时长，允许后复制一次性码，回到插件页面点「完成登录并同步模型」。
- **终端**　在 AstrBot 所用的环境执行 `emrank-provider login`。打开命令给出的链接，允许后把一次性码粘贴回终端。运行中的插件通常在 5 秒内检测到登录并开始同步，无需重启。容器部署请在机器人容器内执行。

在模型管理按类型查找 `EMRank/<公开模型 ID>`。知识库可以选择向量和重排提供商。使用决策服务的功能可以选择原生 `decision` 提供商，支持判断、选择和评分。插件不会改变默认模型或重新建立知识库索引。

三个模型类型默认开启。需要关闭某一类时，在插件配置中关闭相应开关并保存。重新开启后，之前手动停用的单个模型仍保持停用。这些开关只影响 AstrBot 本地模型，不改变 EMRank 授权范围。

插件在启动和登录状态变化时自动同步。管理员调整模型白名单，或在终端直接切换到相同授权到期时间的账号时，可在插件页点「同步模型」，旧版可重载插件。同步会移除目录中已不可用的托管条目，跳过缺少默认维度的向量模型。更换向量模型时先核对现有索引，必要时重建。

卸载前请在插件页退出登录，或在相同环境运行 `emrank-provider logout`，等插件清除托管模型。若撤销未确认，请到 EMRank「我的授权」检查。网站撤销会影响同一应用的其他设备。

## 贡献者检查

[CI](.github/workflows/ci.yml) 在 PR、推送到 `main` 或推送 `v*` 标签时运行，也可手动触发。在 4.11.0、4.29.3、4.29.4 和 4.30.5 验证插件注册、登录状态变化、模型开关和各宿主支持的提供商。测试用模拟客户端代替私有 wheel。标签须为 `vX.Y.Z`，数字段不能有多余的前导零。此流程只做检查，不请求发行权限或发布附件。

本地可在**没有初始化 Core 的干净克隆**中执行 `act push -P ubuntu-24.04=catthehacker/ubuntu:act-latest --container-daemon-socket -`。首次运行会下载依赖，无需提供 GitHub 或 EMRank 凭据。

## 维护者构建

有私有 Core 权限的维护者可在本仓库根目录执行 `git submodule update --init --checkout core`，按当前提交固定的版本构建。配置该应用和平台的发行材料后运行 `maturin build --release --locked --manifest-path core/Cargo.toml --out dist`。发布包仅包含插件运行文件、说明、许可和相应 wheel。
