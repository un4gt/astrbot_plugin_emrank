# EMRank for AstrBot

让 AstrBot 按语义搜索知识库，再把最相关的段落排到前面。比如用户问「忘了密码怎么办」，也能找到标题为「重置登录凭据」的说明。

支持 AstrBot **4.11.0 至 4.30.5**。从 **4.29.4** 起，还能用决策模型做判断、选择和评分。

## 安装

1. [下载插件](https://github.com/un4gt/astrbot_plugin_emrank/releases/latest)。按 AstrBot 所在系统选择以 `windows-x64.zip` 或 `linux-x64.zip` 结尾的文件并解压。Linux 用户先[配置密钥文件](https://github.com/un4gt/astrbot_plugin_emrank/blob/main/GUIDE.md#linux)。
2. 使用 **AstrBot 的 Python 环境**，进入解压后含 `.whl` 的目录，运行以下命令。确认状态显示 `emrank-astrbot`。

   ```sh
   python -m pip install --no-index --find-links . emrank-oauth-client
   emrank-provider status
   ```

3. 把 `astrbot_plugin_emrank` 文件夹放到 `data/plugins/` 下，在 AstrBot 中启用插件。

## 登录并选择模型

在插件的 **EMRank** 页面点击 **Sign in with EMRank**。用浏览器打开链接并授权，把一次性授权码粘贴回插件页，点击「完成登录并同步模型」。

如果没有插件页，在同一终端运行 `emrank-provider login`，或[通过插件配置登录](https://github.com/un4gt/astrbot_plugin_emrank/blob/main/GUIDE.md#通过插件配置登录)。

登录后，插件会自动同步可用模型。打开知识库设置，选择以 `EMRank/` 开头的向量模型和重排模型。已有知识库更换向量模型后，可能需要重建索引。

[版本兼容性、手动选模型与退出登录](https://github.com/un4gt/astrbot_plugin_emrank/blob/main/GUIDE.md)
