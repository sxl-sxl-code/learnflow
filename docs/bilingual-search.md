# 双语文献检索与中文数据源

## 使用与部署

文献检索页默认启用「中英双语检索」。需要精确复现检索时可关闭。自动模式会将包含至少 5 个空白分隔词、至少 12 个汉字或特定题名标点的文本识别为标题。较长的研究方向可手动选「关键词」。标题、DOI、arXiv 编号、带主题 ID 的趋势下钻和超过 200 字符的查询不扩展。直接调用原有 API 时用 `bilingual=true` 开启双语。

- 期刊和会议检索对两个词分别沿用年份、来源、排序和页码。每路每页最多取 10 条，按原词与译词交替合并，按日期或被引量排序时再对当前页排序。按 ID、DOI 或缺失 DOI 时的规范化题名进行页内去重。同一论文可能出现在不同页。两路命中数有重叠，API 的 total 取较大值来计算页数。双语可能额外消耗文献接口额度。
- arXiv 预印本检索把中文原词和英文译词合为一次 OR 请求。首页用英文方向统计两期 arXiv 样本。英文输入直接使用英文。中文标签和用户检索记录保留原文。
- 翻译在本地完成，优先查术语，再用 OPUS-MT。检索仍会把相应关键词发送到文献数据源。机器翻译可能误译专业术语，可关闭扩展或指定英文词。原有 OpenAlex 趋势比较保持原词口径。

新环境在项目根目录安装项目依赖，执行 `python scripts/install_translation.py` 后再构建后端镜像或启动 API。脚本校验下载包的 SHA-256，模型存放于未纳入 Git 的 configs/translation/。缺少模型时仍使用内置术语，其他词回退到原词。模型由 [Argos 目录](https://github.com/argosopentech/argospm-index) 提供，使用中英及英中 1.9 版。原始 OPUS-MT 模型为 Jörg Tiedemann 与 Santhosh Thottingal 的工作，许可为 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。保留包内说明，未修改权重。

## 中文文献 API 调研（2026-12-27）

以下为匿名请求实测快照。命中数取各接口返回值，检索语义、语言标注及索引覆盖不同，不能据此直接计算覆盖率。题录可查不代表全文可下载。

| 检索词 | OpenAlex 中文文章题名检索 | DOAJ 题名短语检索 |
| --- | ---: | ---: |
| 多模态情感分析 | 16 | 0 |
| 扩散模型 | 233 | 12 |
| 遥感图像变化检测 | 8 | 0 |

- 已接入 [OpenAlex](https://help.openalex.org/api/authentication/)。测试使用 `GET https://api.openalex.org/works`，参数 `filter=language:zh,type:article,title.search:关键词`。匿名额度按 IP 共享，免费密钥有独立额度。这里的语言筛选用于调研，产品默认不限制论文语言。
- 已接入 [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/)。测试使用 `GET https://api.crossref.org/works`，参数 `query.title=机器学习&filter=type:journal-article`。返回中文题名《机器学习面临的挑战》，DOI 为 10.1360/n112013-00074。相关性搜索的总数不宜当作中文精确命中数。
- [DOAJ](https://blog.doaj.org/2026/03/03/doajs-new-premium-metadata-services/) 的公开 API 可补充开放获取期刊。测试路径为 `https://doaj.org/api/search/articles/bibjson.title:"关键词"`，对路径中的检索式进行 URL 编码。「机器学习」返回 105 条，包含《机器学习在水质管理中的应用》。检索结果也可能显示其他语言题名。建议作为可选补充，接入时按 DOI 去重并单列开放获取链接。
- [PubMed](https://www.ncbi.nlm.nih.gov/books/NBK25497/) 适合生物医学。匿名调用 ESearch，参数 `db=pubmed&term=machine learning[Title] AND chinese[lang]&retmode=json` 返回 281 条。语言标签描述原文，题录可能仅显示英文。
- [万方选题 API](https://topic.wanfangdata.com.cn/api.html) 有接口说明，需要 AppKey。本次未核实万方、知网、维普对个人开发者提供长期免费的通用论文检索 API。

本次新增的是双语查询能力。DOAJ、PubMed 和国内商业数据库仅调研，未接入应用。
