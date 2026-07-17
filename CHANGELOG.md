# Changelog

## 2026-06-19 — git clone 作为唯一下载方式

### 概述
移除项目中所有非 git 下载方法（npx skills add、GitHub Contents API、raw.githubusercontent.com HTTP 直连），使 **git sparse checkout** 成为唯一的技能文件下载方式。

### 删除的文件

| 文件 | 原因 |
|------|------|
| `scripts/npx_fallback.py` | 完整的 npx + Contents API 兜底脚本 |
| `dataGet/scripts/npx_fallback.py` | 旧副本 |
| `dataGet/spiders/skills_sh_spider.py` | 旧版蜘蛛（Contents API 文件发现 + npx 兜底） |
| `dataGet/spiders/skills_git_spider.py` | 旧版蜘蛛（npx 兜底，3 级降级） |

### 修改的文件

| 文件 | 改动 |
|------|------|
| `spiders/skills__linux_git_spider.py` | 移除 `raw.githubusercontent.com` 从 `allowed_domains` |
| `settings.py` + `dataGet/settings.py` | 移除 `SkillsFilePipeline` 注册 |
| `pipelines/skills_pipeline.py` + 旧副本 | 删除 `SkillsFilePipeline` 类，清理 unused imports |
| `middlewares/distributed.py` | 移除 `raw.githubusercontent.com` 从 `BASE_DELAY` |
| `README.md` | 移除 npx/fallback/旧版 skills_sh 所有引用 |
| `CLAUDE.md` | 更新项目结构，移除 npx_fallback 引用 |
| `dataGet/run.sh` | 移除 npx 检测和 npx-fallback 菜单选项 |
| `docs/distributed_crawler_complete_guide.md` | 更新降级路径描述 |

### 下载流程（变更后）

```
Phase 1: API 分页 → 技能信息获取（不变）
Phase 2: Tree API → 文件发现/SKILL.md 匹配（不变）
Phase 3: git sparse checkout → 唯一下载方式（移除了 npx 兜底）
Phase 4: 下载报告 → 统计并报告失败（不再降级）
```

### 测试结果
- 全量爬取 9,589 个技能，52.4 分钟完成
- git clone 成功: 3（新技能），跳过: 9,006（已有），失败: 28
- 无法匹配（无 SKILL.md）: 1,030
- 总文件数: 13,203
- **无 npx/Contents API 调用**，无异常退出
