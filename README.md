# LearnFlow Research

## 2026-12-29 更新

- **文献检索** 新增 Google Scholar（Serper）、Web of Science Starter、万方数据、PaperHub（含 OpenReview）、国家哲学社会科学学术期刊数据库和中华医学期刊库。现可在「设置 → 文献数据源」中选择 12 个来源之一作为默认检索库，或使用自动选择。OpenAlex 支持按研究领域多选筛选。
- **PDF 阅读器** 优先按论文书签生成分级目录，无书签时根据标题编号和排版识别章节。点击小节可定位到双栏论文中的对应位置。已有 PDF 重新打开即可使用，无需重新上传。
- **原文引用** 同一篇论文的同一小节只列一次，展开可核对各段证据。无法确定小节时保留页码。复制、笔记和导出沿用相同编号。
- **科研发现** 热搜榜和论文推荐分批显示，本期结果先展示，上期统计随后补齐。多库论文去重后再统计关键词。
- **个人知识库** 按文件夹浏览文献，支持跨文件夹搜索、移动和删除。移除旧版学习工具菜单及其五个页面，已有资料保留。

## 主要功能

LearnFlow 是一款可在本机部署的个人科研助手，支持追踪研究动态、检索文献、精读 PDF、管理知识库、探索选题和生成综述。

### 科研概览

关注感兴趣的研究方向，查看近期推荐论文、热门关键词和期刊会议的发文趋势。

![科研概览中的方向推荐、热门关键词和发文趋势](1.png)

### 文献检索

在「文献检索」切换数据源，查看题录和摘要，将论文收藏到指定文件夹。各库支持的筛选条件和返回字段有所不同。

| 密钥要求 | 数据源 |
| --- | --- |
| 无需密钥 | arXiv、Crossref、DataCite、PaperHub / OpenReview、国家哲学社会科学学术期刊数据库、中华医学期刊库 |
| 可选个人密钥 | OpenAlex、Semantic Scholar、PubMed |
| 需要个人或机构密钥 | Google Scholar（Serper API Key）、Web of Science Starter（Clarivate API Key）、万方数据（AppKey） |

在「设置 → 文献数据源」中填写密钥，可测试连接、保存或移除。热搜榜默认统计 arXiv，配置个人密钥后会合并 OpenAlex、Semantic Scholar、PubMed、Google Scholar 和 Web of Science 中可用的结果。连接测试、检索与热搜榜可能消耗服务额度。万方题录仅提供发表年份，暂不参与按天统计。

![文献检索中的关键词搜索、筛选条件和论文结果](2.png)

### 论文精读

在浏览器中阅读 PDF，划选原文即可翻译、解释或提问，也可以保存高亮、摘录和阅读笔记。

![PDF 划词菜单和右侧阅读助手](3.png)

### 个人科研知识库

打开文件夹查看论文，在「未分类」整理尚未归档的资料。已有论文可在精读页直接关联 PDF。需要比较多篇论文时，在「科研对话」中选择文献提问。

![个人知识库的文件夹视图](4.png)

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
