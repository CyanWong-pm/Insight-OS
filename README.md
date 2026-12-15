# Insight OS

一个在本机运行的中文研究和写作工作台。从产品、开源项目、技术博客和论文中选题，查看原文与证据，再把选中的材料整理成可编辑、可导出的稿件。

- **每日四榜** 汇总产品、GitHub 项目、技术博客和论文，支持按日期回看。
- **创作台** 把多条材料放进同一篇稿件，保留来源、正文和历史版本。
- **研究工具** 从命令行检索 GitHub、arXiv 和 Hacker News 等来源，按研究问题整理证据。
- **导出** 保存 Markdown、HTML 和小红书分页图片。生成草稿和导出不会自动发布文章。

## 本地启动

推荐在 macOS 上使用 Python 3.12、Node.js 22.12+、npm 和 Bash。首次运行会下载依赖并在本地构建网页。默认只监听本机，定时采集默认关闭。

```bash
git clone https://github.com/CyanWong-pm/Insight-OS.git
cd Insight-OS
./scripts/start_app.sh
```

打开 [本地工作台](http://127.0.0.1:8765/)。先在设置里选择模型和数据来源。全新安装没有预置日报或账号。按 Ctrl+C 停止服务。

若要生成每日四榜，确认允许访问外部来源和使用已配置的模型后，再以定时模式启动。北京时间 04:45 开始准备，06:30 切换到当期。启动时可能立即补采。

```bash
./scripts/start_app.sh --schedule-daily
```

使用小红书图文排版、PNG 导出或浏览器采集前，安装 Chromium。

```bash
.venv/bin/python -m playwright install chromium
```

## 数据及外部服务

工作台在项目内的 `.insight/` 保存设置、缓存、稿件、数据库和导出文件。命令行配置通常位于 `~/.config/insight-os/research/`。这两个目录都可能含敏感信息，请勿提交或分享。模型密钥等设置可能以明文保存在本机配置文件。

工作台会读取现有的用户配置、项目配置与环境变量。按需检索、定时采集、模型分析或写作时，会向相应服务发送查询词、所选材料或提示词，可能使用已有的 GitHub CLI、Codex 会话或付费 API。关闭模型后，外部检索仍可能联网。微信推送默认关闭，启用前请检查接收方和 `WEWORK_WEBHOOK_URL`。浏览器登录会在本机保留会话。请仅使用获准访问的账号和内容，分享前检查导出文件内的文本、图片与嵌入字体。

## 命令行与测试

首次启动创建虚拟环境后，可在项目根目录运行以下命令。诊断只检查本地配置，研究命令会访问指定来源。

```bash
.venv/bin/insight diagnose --sources github,arxiv --emit md
.venv/bin/insight research "local note taking" --sources github,arxiv --days 30 --limit 5 --emit json
.venv/bin/python -m pytest -q
(cd web && npm run build)
```

单独安装可使用 `python3 -m pip install -e '.[app,dev]'`。测试中的浏览器排版需要 Chromium。可选评估和集成测试需要各自的额外依赖。

## 公开版范围

本仓库提供工作台、研究与创作源码、测试和合成样例。小红书检索使用自行配置的 MCP HTTP 服务，抖音检索需要相应账号或服务。命令行的 X 搜索使用 xAI，工作台的 X 数据接口单独配置。未附带第三方爬虫套件、小红书服务端及补丁、WeWrite 运行环境或真实采集记录。

## 许可证

原创代码采用 [MIT 许可证](LICENSE)。移植代码的来源和授权见 [第三方声明](THIRD_PARTY_NOTICES.md)。上游服务的数据、文章、图片与字体由各权利人另行授权。
