# LearnFlow Research

LearnFlow 是一款可以在本机部署的个人科研助手。从一个研究问题出发，你可以追踪领域动态、检索论文、精读 PDF，再把文献和笔记整理成可随时提问的个人知识库。

> **适用范围**　目前仅在英文文献上有较好的使用体验，中文文献相关功能尚不完整。选题探索和综述生成仍需进一步完善。

## 主要功能

### 科研概览

关注感兴趣的研究方向，查看近期推荐论文、热门关键词和期刊会议的发文趋势。

![科研概览中的方向推荐、热门关键词和发文趋势](1.png)

### 文献检索

通过 OpenAlex、Crossref 和 arXiv 查找论文，按发表年份、期刊或会议筛选结果，查看摘要并收藏文献。

![文献检索中的关键词搜索、筛选条件和论文结果](2.png)

### 论文精读

在浏览器中阅读 PDF，划选原文即可翻译、解释或提问，也可以保存高亮、摘录和阅读笔记。

![PDF 划词菜单和右侧阅读助手](3.png)

### 个人科研知识库

集中管理收藏的论文和上传的 PDF，选中多篇文献进行跨文献问答，比较不同论文的研究方法与结论。

![个人科研知识库中的论文列表和跨文献问答](4.png)

## Docker 一键部署

安装 Git、Docker 和 Docker Compose v2 或更高版本，启动 Docker。用带有 OpenSSL 的 Bash 终端执行以下命令，Windows 用户可使用 WSL。

```bash
git clone https://github.com/sxl-sxl-code/learnflow.git
cd learnflow
bash scripts/docker-local.sh
```

首次启动会构建镜像、初始化数据库，并将自动生成的密码和密钥保存在 `.env.docker`，请妥善保留该文件。确保本机的 3000、8010 和 5433 端口可用。

启动完成后，打开 [http://127.0.0.1:3000](http://127.0.0.1:3000) 注册并登录。在设置中配置模型和 API Key，即可使用 AI 翻译、解释和问答功能。

停止服务可运行 `bash scripts/docker-local.sh stop`，再次启动运行 `bash scripts/docker-local.sh`。
