# 动漫下载器

从多个漫画站同时搜索作品，挑出想看的卷或话，按章节保存为 ZIP。你可以在终端用键盘选章节，也可以让 Claude Code、Codex、OpenCode 或 goose 帮你下载指定版本、检查本地连载有没有出新话。

![动漫下载器终端操作演示](docs/demo.gif)

## 开始使用

**直接运行**　从发布页下载对应系统的可执行文件，无需安装 Python。以 Windows 为例，在文件所在目录打开 PowerShell，运行下面的命令，把漫画保存到 `D:\Comics`。省略路径会保存到当前目录。[下载 Windows、macOS 或 Linux 版](https://github.com/fjcanyue/comic_downloader/releases/latest)

```powershell
.\comic_downloader_windows.exe "D:\Comics"
```

**使用 AI 助手或从源码运行**　先安装 uv，再运行下面三条命令准备项目。要从源码打开终端界面，在项目目录运行 `uv run main.py "D:\Comics"`。[uv 安装指南](https://docs.astral.sh/uv/getting-started/installation/)

```shell
git clone https://github.com/fjcanyue/comic_downloader.git
cd comic_downloader
uv sync
```

## 用一句话选卷或追更

在项目目录新开 AI 助手会话，并允许执行本机命令。助手会按需使用项目自带的 `comic-library` 技能。

> 下载《蝙蝠侠》新52的最后 3 卷到 D:\Comics。

助手会根据作品名、版本和分组寻找对应的单行本。如果来源只列出了单话，还需要核实这些话属于哪几卷。

> 检查 D:\Comics\王者天下 有没有新话，有的话自动下载。

下载器会比对同一连载分组中的本地 ZIP，只下载本地最新一话之后的章节。每次请求检查一次，适用于 `漫画库/作品名/分组名/章节名.zip` 目录。只想查看更新时，可以说“看看有没有新话，先别下载”。

要在其他项目使用，把完整的 `comic-library` 文件夹复制到用户技能目录。Claude Code 用 `~/.claude/skills/`，其余三个工具用 `~/.agents/skills/`。确保助手能运行支持 `agent` 子命令的下载器，或告诉它本仓库的绝对路径。[完整技能目录](.agents/skills/comic-library/)

## 搜索结果键盘浏览

1. 在下载器中输入 `s 猎人`。搜索完成后，用方向键选择作品，按 `Enter` 查看该来源的章节目录。
2. 按 `Tab` 切到目录，选中卷名或话名后按 `v`。要下载同卷内连续几话，在起始话按空格，再移到截止话按 `v`。
3. 在确认框核对作品、章节和保存路径，选择“确认下载”并回车。下载结束后可继续浏览，按 `Esc` 返回命令行。

长篇连载可以在目录里按 `f` 搜话名，或按 `g` 输入 `1 80` 跳到第 1 分组的第 80 个条目。想下载整本时，在搜索结果上按 `d` 即可。

## 下载中断后继续

用**同一个漫画库路径**重新打开下载器。输入 `tasks unfinished` 找到未完成的任务，再输入 `retry <任务ID>`。下载器会接着处理剩余章节，校验并复用已有图片和 ZIP。

## 更多用法

| 想做什么 | 命令或指南 |
| --- | --- |
| 查看已启用的漫画源，排查某个站点连不上 | 在下载器中输入 `sources`，用 `check <源代码名>` 检查该站首页的连通性 |
| 按 URL 下载、使用文本命令、管理或归档任务 | [详细使用指南](docs/basic-usage.md) |
| 调整启用的漫画源或页面加载方式 | [运行配置示例](configs/runtime.sample.json) |
| 排查浏览器驱动、保存目录等问题 | [常见问题](docs/faq.md) |
