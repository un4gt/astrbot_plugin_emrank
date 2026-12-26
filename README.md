# EMRank for AstrBot

从 AstrBot Dashboard 登录 EMRank，同步 System One 决策、文本向量和重排模型。

**最低要求为 AstrBot 4.29.4**。当前声明支持 4.29.4 至 4.30.5，两个端点版本都已完成宿主加载、授权、模型调用和撤销验证。4.29.3 及更早版本缺少插件依赖的原生 System One 决策接口，4.11.0 还缺少插件登录页所用的 Web API。修改版本号或跳过宿主版本检查无法补齐这些接口。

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

1. 将解压出的 `astrbot_plugin_emrank` 文件夹放到 `data/plugins/` 下并启用插件。
2. 在 Dashboard 打开插件的 EMRank 页面，点击 **Sign in with EMRank**，复制链接到浏览器新标签页。
3. 核对应用、账号和授权时长，允许后复制完整的一次性码，返回插件页面点「完成登录并同步模型」。
4. 在模型管理按类型查找 `EMRank/<公开模型 ID>`。知识库中可选择向量和重排提供商。使用决策服务的功能可选择原生 `decision` 提供商，支持判断、选择和评分。

管理员更改模型白名单后点击「同步模型」。同步会保留手动停用的条目，移除目录中已不可用的托管条目。缺少默认维度的向量模型会跳过。更换向量模型时先核对现有索引，必要时重建。

卸载前请在插件页面退出登录，撤销本机授权并清除托管的模型。若撤销未确认，请到 EMRank「我的授权」检查。网站撤销会影响同一应用的其他设备。

## 贡献者检查

[CI](.github/workflows/ci.yml) 在 PR、推送到 `main` 或推送 `v*` 标签时运行，也可手动触发。用 AstrBot 4.29.4 和 4.30.5 验证插件注册、模型同步及三类提供商。测试用模拟客户端代替私有 wheel。标签须为 `vX.Y.Z`，数字段不能有多余的前导零。此流程只做检查，不请求发行权限或发布附件。

本地可在**没有初始化 Core 的干净克隆**中执行 `act push -P ubuntu-24.04=catthehacker/ubuntu:act-latest --container-daemon-socket -`。首次运行会下载依赖，无需提供 GitHub 或 EMRank 凭据。

## 维护者构建

有私有 Core 权限的维护者可在本仓库根目录执行 `git submodule update --init --checkout core`，按当前提交固定的版本构建。配置该应用和平台的发行材料后运行 `maturin build --release --locked --manifest-path core/Cargo.toml --out dist`。发布包仅包含插件运行文件、说明、许可和相应 wheel。
