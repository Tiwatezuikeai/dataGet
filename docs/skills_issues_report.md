# dataGet 技能采集问题报告

**生成日期**: 2026-07-04 | **数据来源**: `metadata.csv` + `Skills/` 目录分析

---

## 概述

| 指标 | 数值 |
|------|:----:|
| metadata.csv 总记录数 | 9,631 |
| Skills/ 目录技能数 | 8,744 |
| **存在问题的技能数** | **887** (9.2%) |
| 存在问题的 GitHub 仓库数 | 271 |
| 零字节文件数 | 79 (分布在 55 个目录) |
| 空目录数 | 4 |

### 问题分类速览

| 类别 | 数量 | 严重程度 |
|------|:----:|:--------:|
| 非 GitHub 第三方平台技能 | 91 | 中 - 设计上无法 git clone |
| 完全下载失败的 GitHub 仓库 | 207 仓库、405 技能 | 高 - 全部缺失 |
| 部分下载失败的 GitHub 仓库 | 64 仓库、428 技能 | 中 - 部分缺失 |
| 文件名含冒号的技能 | 14 | 中 - Windows 不兼容 |
| 空目录 (下载后无文件) | 4 | 低 - 占位符 |
| 零字节/占位文件 | 79 | 低 - 不影响功能 |
| 解析产物 (非真实仓库) | 5 | 低 - 数据源问题 |

---

## 1. 非 GitHub 第三方平台技能 (91 技能)

### 说明

skills.sh API 返回的 `source` 字段并非全部指向 GitHub 仓库，约有 **17 个外部平台** 共 91 个技能指向非 GitHub 域名。这些技能无法通过 git clone 下载，因为不存在对应的 Git 仓库。

### 完整清单

| 平台 | 技能数 | 性质 |
|------|:------:|------|
| `open.feishu.cn` | 28 | 飞书开放平台 — Lark SDK 技能 |
| `code.deepline.com` | 16 | DeepLine 低代码平台 |
| `skills.volces.com` | 15 | 火山引擎技能平台 |
| `smithery.ai` | 9 | MCP Registry 技能市场 |
| `modelscope.cn` | 8 | ModelScope 魔搭社区 |
| `mintlify.com` | 3 | Mintlify 文档平台 |
| `evlog.dev` | 2 | EVLog 开发平台 |
| `agent.qq.com` | 1 | 腾讯元器平台 |
| `apifox.com` | 1 | Apifox API 工具 |
| `bun.sh` | 1 | Bun 运行时 |
| `cli.sentry.dev` | 1 | Sentry CLI 文档 |
| `docs.stripe.com` | 1 | Stripe 支付文档 |
| `likec4.dev` | 1 | LikeC4 架构工具 |
| `mcp-hub.momenta.works` | 1 | Momenta MCP Hub |
| `react-aria.adobe.com` | 1 | Adobe React Aria 文档 |
| `react-spectrum.adobe.com` | 1 | Adobe React Spectrum 文档 |
| `walle.17usoft.com` | 1 | 17usoft 平台 |

### 单独列出的技能

- **open.feishu.cn** (28): lark-approval, lark-apps, lark-attendance, lark-base, lark-calendar, lark-contact, lark-doc, lark-drive, lark-event, lark-im, lark-mail, lark-markdown, lark-minutes, lark-note, lark-okr, lark-openapi-explorer, lark-shared, lark-sheets, lark-skill-maker, lark-slides, lark-task, lark-vc, lark-vc-agent, lark-whiteboard, lark-whiteboard-cli, lark-wiki, lark-workflow-meeting-summary, lark-workflow-standup-report
- **code.deepline.com** (16): build-tam, clay-to-deepline, deepline-ads-audiences, deepline-analytics, deepline-feedback, deepline-gtm, deepline-plays, deepline-quickstart, deepline-sdk, find-qualified-titles, gtm-meta-skill, linkedin-url-lookup, niche-signal-discovery, portfolio-prospecting, public-social-research, workflow-hello-world
- **skills.volces.com** (15): agent-browser, byted-ark-seedance-skill, byted-ark-seedream-skill, byted-kickart-marketing-material-generator, byted-seedream-image-generate, byted-web-search, copywriting, find-skills, image-generate, ocr-document-processor, self-improving-agent, skill-vetter, summarize, tavily-search, web-search
- **smithery.ai** (9): docx, frontend-design, pdf, pptx, skill-creator, smithery-ai-cli, ui-ux-pro-max, webapp-testing, xlsx
- **modelscope.cn** (8): find-skills, frontend-design, minimax-docx, minimax-pdf, minimax-xlsx, pptx-generator, self-improving-agent, skill-creator
- **mintlify.com** (3): mintlify, mintlify-api, mintlify-docs
- **evlog.dev** (2): analyze-logs, review-logging-patterns
- 其余平台各 1 个技能（见上表）

---

## 2. 完全下载失败的 GitHub 仓库 (207 仓库, 405 技能)

### 说明

这些仓库在 Phase 2 (Tree API) 中可能被处理，但在 Phase 3 (git clone) 中**没有任何技能被成功下载**。可能原因包括：

- 仓库不存在/已删除/已重命名
- 仓库为 Private
- GitHub API 限流导致 Tree API 未返回结果
- git clone 因网络或超时全部失败
- skills.sh 索引的技能路径在仓库中不存在对应目录

### Top 20 完全失败仓库

| 仓库 | 缺失技能数 | 可能原因 |
|------|:----------:|----------|
| `serpdownloaders/skills` | 127 | 仓库不存在或无法访问；大量下载器类技能（成人内容下载器居多），可能已被 GitHub 封禁或设为 Private |
| `qu-skills/skills` | 26 | 仓库不存在或 git clone 完全失败 |
| `wordpress/agent-skills` | 17 | 仓库不存在或不在默认分支 |
| `mvanhorn/printing-press-library` | 6 | 仓库可能已删除 |
| `google/adk-docs` | 6 | 仓库结构不同于预期 |
| `404kidwiz/claude-supercode-skills` | 5 | 仓库不存在 |
| `teachingai/full-stack-skills` | 4 | 仓库不存在 |
| `hero-ui-inc/heroui` | 3 | 仓库已重命名 (原 heroui-inc) |
| `vercel/next.js` | 3 | skills.sh 索引路径在 next.js 主仓库中不匹配 |
| `supabase/supabase` | 2 | skills.sh 索引路径不匹配 |
| `woocommerce/woocommerce` | 2 | 同上 |
| `vercel/nextjs-skills` | 2 | 仓库不存在 |
| `different-ai/openwork` | 2 | 仓库不存在 |
| `code-yeongyu/oh-my-opencode` | 2 | 仓库不存在 |
| `cexll/myclaude` | 2 | 仓库不存在 |
| `api/git` | 5 | 解析产物 — 非真实仓库 (详见第 7 节) |
| ... 剩余 190 个仓库 | 各 1 | 多为仓库不存在或路径不匹配 |

### 值得注意的仓库

#### serpdownloaders/skills (127 技能)

该仓库索引了 127 个"下载器"类技能，覆盖了大量视频/图片下载站。从其技能名可以判断：
- **成人内容相关** (约 40+): xvideos-video-downloader, pornhub-video-downloader, xhamster-video-downloader, onlyfans-video-downloader, chaturbate-downloader 等
- **主流平台下载器**: youtube-downloader, netflix-downloader, hulu-downloader, udemy-video-downloader 等
- **设计素材下载**: adobe-stock-downloader, shutterstock-downloader, freepik-downloader 等

该仓库可能因 DMCA 投诉或违反 GitHub ToS 被删除/设为 Private。

#### qu-skills/skills (26 技能)

从已成功下载的 11 个 `qu-skills/skills` 技能来看，该仓库的部分技能可正常匹配。26 个缺失技能可能是仓库目录结构或分支问题。

### 完全失败仓库清单 (节选)

```
serpdownloaders/skills                    (127 缺失)
qu-skills/skills                          (26 缺失)
wordpress/agent-skills                    (17 缺失)
mvanhorn/printing-press-library           (6 缺失)
google/adk-docs                           (6 缺失)
404kidwiz/claude-supercode-skills         (5 缺失)
api/git                                   (5 缺失 — 解析产物)
teachingai/full-stack-skills              (4 缺失)
heroui-inc/heroui                         (3 缺失)
vercel/next.js                            (3 缺失)
supabase/supabase                         (2 缺失)
woocommerce/woocommerce                   (2 缺失)
vercel/nextjs-skills                      (2 缺失)
different-ai/openwork                     (2 缺失)
code-yeongyu/oh-my-opencode              (2 缺失)
cexll/myclaude                            (2 缺失)
... 另 190 个仓库各缺失 1 个技能
```

---

## 3. 部分下载失败的 GitHub 仓库 (64 仓库, 428 技能)

### 说明

这些仓库的部分技能已成功下载，但仍有部分技能缺失。原因为：

1. **SKILL.md 路径未命中**: skills.sh 索引的技能路径经 Tree API 9 类匹配后未能定位到实际目录
2. **目录结构不一致**: 技能实际在仓库中的路径与 API 返回的路径不同
3. **嵌套技能未探索到**: 部分仓库的技能嵌套过深，截断 Tree 未能覆盖
4. **git sparse checkout 部分失败**: 仓库克隆成功但部分技能目录不存在

### 高失败率仓库 (失败率 > 50%)

| 仓库 | 失败/总数 | 失败率 | 成功 | 分析 |
|------|:---------:|:-----:|:----:|------|
| `rudrankriyam/asc-skills` | 21/22 | 95% | 1 | 几乎全部失败，目录结构可能不符合 9 类匹配模式 |
| `pbakaus/impeccable` | 22/24 | 92% | 2 | 22 个"变体"技能与主技能共用目录，名不匹配 |
| `railwayapp/railway-skills` | 13/14 | 93% | 1 | 几乎全部失败 |
| `coinbase/agentic-wallet-skills` | 9/10 | 90% | 1 | 几乎全部失败 |
| `flutter/skills` | 43/54 | 80% | 11 | 大量缺失，可能因目录结构调整 |
| `halt-catch-fire/skills` | 21/26 | 81% | 5 | 大部分缺失 |
| `apify/agent-skills` | 9/14 | 64% | 5 | 超过一半缺失 |
| `heygen-com/skills` | 9/14 | 64% | 5 | 超过一半缺失 |
| `wecomteam/wecom-cli` | 12/19 | 63% | 7 | 超过一半缺失 |
| `google-labs-code/stitch-skills` | 8/15 | 53% | 7 | 含 `::` 和 `:` 命名空间技能 |
| `firebase/agent-skills` | 11/21 | 52% | 10 | 约一半缺失 |
| `binance/binance-skills-hub` | 14/28 | 50% | 14 | 约一半缺失 |
| `leonxlnx/taste-skill` | 7/14 | 50% | 7 | 约一半缺失 |
| `better-auth/skills` | 3/6 | 50% | 3 | 约一半缺失 |

### 低失败率但值得关注的仓库 (失败率 < 10%)

| 仓库 | 失败/总数 | 失败率 | 说明 |
|------|:---------:|:------:|------|
| `jezweb/claude-skills` | 8/71 | 11% | 名称不匹配导致，旧版报告已指出 |
| `nvidia/skills` | 7/201 | 3% | 7 个技能路径特殊未覆盖 |
| `github/awesome-copilot` | 16/301 | 5% | 16 个技能因仓库复杂度未完全匹配 |
| `kostja94/marketing-skills` | 12/169 | 7% | 同上 |
| `affaan-m/everything-claude-code` | 1/254 | <1% | 1 个名不匹配 |
| `anthropics/knowledge-work-plugins` | 1/178 | <1% | 1 个嵌套路径 (`ui-toolkit/web`) 未覆盖 |

高失败率仓库说明 Tree API 匹配对该仓库特定目录结构失效，可能需要新的匹配规则。

### 关于 pbakaus/impeccable (22 缺失)

该仓库有特色的多层次"变体"技能结构。`impeccable` 是核心 skill，而 `polish`, `critique`, `audit`, `animate` 等是基于同一代码库的不同功能变体。这些变体在仓库中共用 `skills/impeccable/` 目录但以不同配置运行，skills.sh 将它们索引为独立技能，导致 22 个变体无法定位到独立目录。

---

## 4. 文件名含冒号的技能 (14 技能, 2 仓库)

### 说明

`:` 和 `::` 在 Windows 文件系统中**不能用作文件名**，但 Linux/macOS 允许。Docker 容器在 Linux 下运行时可正常克隆，但复制到宿主机 Windows 文件系统时会失败。本项目当前在 Docker 中运行 git clone，但在 `copytree` 到宿主机挂载卷时仍会受影响。

下列技能因名称含 `:` 或 `::` 而无法正常下载：

#### google-labs-code/stitch-skills (7 技能)

| 技能 ID | 实际路径 |
|---------|----------|
| `react:components` | `skills/react:components/` |
| `stitch::generate-design` | `skills/stitch::generate-design/` |
| `stitch::extract-design-md` | `skills/stitch::extract-design-md/` |
| `stitch::manage-design-system` | `skills/stitch::manage-design-system/` |
| `stitch::code-to-design` | `skills/stitch::code-to-design/` |
| `stitch::upload-to-stitch` | `skills/stitch::upload-to-stitch/` |
| `stitch::extract-static-html` | `skills/stitch::extract-static-html/` |
| `stitch::react-native` | `skills/stitch::react-native/` |

> 注：`:` 在 Windows 下是保留字符（用于盘符，如 `C:`），`::` 在 NTFS 中表示"备用数据流 (ADS)"。该仓库共 15 个技能，8 个缺失中 7 个是因为冒号字符（另 1 个 `design-md` 也已下载成功，缺失原因不明）。

#### nextlevelbuilder/ui-ux-pro-max-skill (6 技能)

| 技能 ID | 实际路径 |
|---------|----------|
| `ckm:design-system` | `skills/ckm:design-system/` |
| `ckm:design` | `skills/ckm:design/` |
| `ckm:ui-styling` | `skills/ckm:ui-styling/` |
| `ckm:brand` | `skills/ckm:brand/` |
| `ckm:banner-design` | `skills/ckm:banner-design/` |
| `ckm:slides` | `skills/ckm:slides/` |

> 注：该仓库共 13 个技能，7 个成功下载。6 个 `ckm:` 前缀的技能全部因冒号问题失败。7 个成功下载的不含冒号。

### 根因分析

Project 长期运行在 Linux Docker 容器中，Linux 文件系统完全支持 `:` 字符。但当将数据通过 bind mount 或 `docker cp` 复制到 Windows 宿主机时，这些目录会触发文件系统错误。

**潜在解决方案**：
- 在技能目录名中将 `:` / `::` 替换为 `-` 或其他安全字符
- 完全在容器内保留数据，通过 MinIO 对象存储访问

---

## 5. 空目录 (4 技能)

### 说明

以下技能目录存在于 `Skills/` 目录中，但**内部没有任何文件**（空文件夹）：

| 目录 | 所属仓库 | 可能原因 |
|------|---------|----------|
| `yaklang_hack-skills_nosql-injection` | yaklang/hack-skills | git sparse checkout 拉取了空目录 |
| `yaklang_hack-skills_reverse-shell-techniques` | yaklang/hack-skills | 同上 |
| `yaklang_hack-skills_unauthorized-access-common-services` | yaklang/hack-skills | 同上 |
| `yaklang_hack-skills_upload-insecure-files` | yaklang/hack-skills | 同上 |

### 分析

所有 4 个空目录均来自同一仓库 **`yaklang/hack-skills`**，内容涉及网络安全/渗透测试（NoSQL 注入、反弹 Shell、未授权访问等）。仓库中的 `skills/` 目录可能是空目录结构或 `SKILL.md` 文件被排除在 sparse checkout 之外。

---

## 6. 零字节/占位文件 (79 个文件, 55 个目录)

### 说明

这些文件存在于已下载的技能目录中，但**内容为空**（0 字节）。绝大多数是占位符文件（`__init__.py`、`.gitkeep`），本身不携带技能内容，不影响技能功能。

### 按类型统计

| 文件类型 | 数量 | 说明 |
|---------|:----:|------|
| `__init__.py` | 19 | Python 包标记文件 |
| `.gitkeep` | 48 | Git 空目录占位符 |
| `.keep` | 1 | 同上 |
| 其他真实文件 | 11 | 空 `.css`、`.sql`、`.gitignore`、`app.css`、`style.css` 等 |

### 具体清单

| 技能目录 | 零字节文件 | 数量 |
|---------|-----------|:----:|
| `gogf_skills_goframe-v2` | `.gitkeep` (×6) | 6 |
| `openprose_prose_open-prose` | `.gitkeep` (×7) | 7 |
| `prompt-security_clawsec_clawsec-suite` | `.gitkeep` (×4) | 4 |
| `parthjadhav_app-store-screenshots_app-store-screenshots` | `.gitkeep` (×3) | 3 |
| `anthropics_skills_pptx` | `__init__.py` (×2) | 2 |
| `davila7_claude-code-templates_pptx` | `__init__.py` (×2) | 2 |
| `forcedotcom_sf-skills_investigating-agentforce-architecture` | `__init__.py` (×2) | 2 |
| `forcedotcom_sf-skills_investigating-agentforce-d360` | `__init__.py` (×2) | 2 |
| `giuseppe-trisciuoglio_developer-kit_spring-boot-actuator` | `.gitkeep` (×2) | 2 |
| `heygen-com_hyperframes_remotion-to-hyperframes` | `.gitkeep` (×2) | 2 |
| `k-dense-ai_scientific-agent-skills_pptx` | `__init__.py` (×2) | 2 |
| `rkiding_awesome-finance-skills_alphaear-stock` | `__init__.py` (×2) | 2 |
| ... 其余 43 个目录各 1 个 | — | 1 |

### 对数据质量的影响

- **无影响**: `.gitkeep` 和 `__init__.py` 只是版本控制占位符，不含实际技能内容
- **低影响**: 空 `.css`/`.sql` 文件可能导致技能功能不完整，但概率极低
- 整体技能可用性不受这些空文件影响

---

## 7. 解析产物 — 非真实仓库 (5 技能)

### 说明

以下仓库在 metadata.csv 中列为 `api/git`，这并非一个真实的 GitHub 仓库，而是 skills.sh API 返回的 `source` 字段的**解析产物**。原始 source 可能是 `api.github.com/...` 或其他包含 `api` 和 `git` 路径的 URL 被错误拆分为仓库名。

| 技能 ID | 记录的仓库 | GitHub 路径 |
|---------|-----------|-------------|
| `vip-test-plan` | api/git | `https://github.com/api/git/...` |
| `vip-test-executor` | api/git | `https://github.com/api/git/...` |
| `agent-memory` | api/git | `https://github.com/api/git/...` |
| `mws-shared` | api/git | `https://github.com/api/git/...` |
| `fireworks-tech-graph` | api/git | `https://github.com/api/git/...` |

---

## 8. 附录 A: 按仓库分类的完整缺失清单

### 非 GitHub 平台 (17 平台, 91 技能)

参见第 1 节完整表格。

### GitHub 完全失败仓库 (207 仓库, 405 技能)

```
serpdownloaders/skills                    127 技能
qu-skills/skills                          26 技能
wordpress/agent-skills                    17 技能
mvanhorn/printing-press-library            6 技能
google/adk-docs                            6 技能
404kidwiz/claude-supercode-skills          5 技能
api/git                                    5 技能
teachingai/full-stack-skills               4 技能
heroui-inc/heroui                          3 技能
vercel/next.js                             3 技能
supabase/supabase                          2 技能
woocommerce/woocommerce                    2 技能
vercel/nextjs-skills                       2 技能
different-ai/openwork                      2 技能
code-yeongyu/oh-my-opencode               2 技能
cexll/myclaude                             2 技能
sentry/dev                                 1 技能
currents-dev/playwright-best-practices-skill  1 技能
nozomio-labs/nia-skill                     1 技能
alchaincyf/huashu-design                   1 技能
... (另 187 个仓库各 1 技能)
```

### GitHub 部分失败仓库 (64 仓库, 428 技能 缺失)

各仓库缺失技能明细如下：

#### flutter/skills (43/54 缺失)
```
ai-bot, ai-chat, analysis, animation, audio, auto, chat, clean-code, core-data,
data, design-system-design, dev-tools, diagram, document, download, firebase, form,
game, i18n, image, login, map, monorepo, native, navigation, network, notification,
payment, publish, qrcode, realtime, search, security, seo, state-management, storage,
style, template, terminal, test, vcs, video, wearable
```

#### forcedotcom/sf-skills (29/69 缺失)
```
action-plan-builder, admin-monitoring-app, agentforce-partner-best-practices, (... 等 29 个)
```

#### pbakaus/impeccable (22/24 缺失)
```
impeccable, polish, critique, audit, animate, adapt, clarify, optimize, colorize,
bolder, delight, distill, quieter, typeset, overdrive, normalize, extract, onboard,
frontend-design, harden, teach-impeccable, arrange, shape, layout
```
(仅 2 个已下载: `shape`, `layout`)

#### halt-catch-fire/skills (21/26 缺失)
```
azure, ci-cd, cloudflare, database, design, devops, dns, docker, godot, kafka,
kubernetes, monitoring, networking, nginx, nodejs, postgres, python, redis, terraform,
tls, web-server
```
(仅 5 个已下载)

#### rudrankriyam/asc-skills (21/22 缺失)
```
analytics, app-store-optimization, build, core-data, crash, design, distribution,
game-center, healthkit, icloud, in-app-purchase, local-notification, mapkit,
push-notification, review, search-ads, sign-in, sirikit, storekit, testflight,
wallet
```
(仅 1 个已下载)

#### coreyhaines31/marketingskills (19/64 缺失)
```
ab-testing, account-based-marketing, brand, compliance, content-personalization,
crm, demand-generation, email, events, landing-page, lead-generation, linkedin,
marketing-automation, marketo, ppc, sales, salesforce, seo, social-media
```

#### google-labs-code/stitch-skills (8/15 缺失)
```
react:components, stitch::generate-design, stitch::extract-design-md,
stitch::manage-design-system, stitch::code-to-design, stitch::upload-to-stitch,
stitch::extract-static-html, stitch::react-native
```
(均为 `:` / `::` 文件名问题)

#### nextlevelbuilder/ui-ux-pro-max-skill (6/13 缺失)
```
ckm:design-system, ckm:design, ckm:ui-styling, ckm:brand, ckm:banner-design, ckm:slides
```
(均为 `:` 文件名问题)

#### binance/binance-skills-hub (14/28 缺失)
```
algo, alpha, assets, convert, derivatives-trading-coin-futures,
derivatives-trading-options, derivatives-trading-portfolio-margin,
derivatives-trading-portfolio-margin-pro, derivatives-trading-usds-futures,
margin-trading, simple-earn, spot, sub-account, vip-loan
```

#### coinbase/agentic-wallet-skills (9/10 缺失)
```
balance, nft, staking, swap, trade, transfer, wallet, web3-inject, web3-onboard
```

#### firebase/agent-skills (11/21 缺失)
```
app-check, auth, firestore, functions, hosting, ml, remote-config,
storage, test-lab, vertex-ai, messaging
```

#### railwayapp/railway-skills (13/14 缺失)
```
backup, cron-job, deploy, domain, environment, log, mysql, network, postgresql,
project, redis, service, team
```

---

## 9. 附录 B: 数据质量总结与改进建议

### 整体质量

- **整体下载成功率**: 90.8% (8,744 / 9,631)
- **排除非 GitHub 平台后**: 93.2%
- **纯 git clone 成功率**: ~97% (基于历史运行数据)
- **缺失主因**: 非 GitHub 平台 (10.3%) + 路径不匹配 (约 5.4%) + git clone 失败 (约 0.3%)

### 可改进方向

| 改进方向 | 预计覆盖技能 | 难度 |
|---------|:-----------:|:----:|
| 非 GitHub 平台技能单独标注（添加 Source Type 字段） | 91 | 低 |
| `:` 替换为 `-` 处理 Windows 兼容性 | 14 | 低 |
| 为 `pbakaus/impeccable` 类变体技能添加映射规则 | 22 | 中 |
| 扩展 Tree API 匹配模式（第 10+K 类） | ~50-100 | 高 |
| 孤儿 SKILL.md 反向匹配增强 | ~30-50 | 高 |
| serpdownloaders 等已不存在仓库的手动清理 | 127 | 低 |

### 文件层面的完整性

- 8,744 个已下载目录中仅 4 个为空目录（0.05%）
- 79 个零字节文件占所有下载文件的极小比例（<0.01%）
- 无断裂符号链接
- 数据文件完整性良好
