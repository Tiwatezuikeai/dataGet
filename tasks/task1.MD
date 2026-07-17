从 skills.sh 平台批量获取所有公开的 Agent 技能，解析其真实存储路径，并将所有技能文件夹下载到本地的统一目录结构中，如
changliu: /volume/posttrain/users/rjin/skillben/skillsh
数据介绍
skills.sh是一个索引库，提供一个 JSON 列表，告诉我们有哪些技能（name）以及它们托管在哪个 GitHub 仓库（repo），如下
每一个skill的子页面如下：
数据格式需求
需要在skills.sh的初始页面，抓取每一个skill的注册信息（具体字段见下文），以及通过每一个skill解析后的路径来源，找到并下载每一个skill forder（解析方式见下文），保存在一个本地路径。最终保存的数据应该如下
/Local_Agent_Skills_Dataset/             <-- 根目录
├── metadata.csv                         <-- 全局技能索引与数据统计文件
└── /Skills/                             <-- 统一的技能文件夹存放处
    ├── {find-skills-name}/              <-- 直接以 skill_name 命名的文件夹
    │   ├── SKILL.md
    │   └── README.md
    │   └── ...
    ├── frontend-design/
    │   └── SKILL.md
    ├── vercel-react-best-practices/
    │   └── SKILL.md
    └── ...
metadata.csv 需要抓取的字段
- Skill Name（技能名称）：对应具体技能页面的主标题。
- Source Repository（来源仓库）：对应技能页面属性栏的 REPOSITORY 字段（格式为 Owner/Repo）。
- Target GitHub Path（目标拉取路径）：根据上述字段自动拼接为目标仓库根目录下的 skills/{Skill_Name}/。
- Metrics（下载量统计）：对应首页列表的三个维度：
  - 总下载量 (All Time)
  - 24小时下载量 (Trending / 24h)
  - 实时下载量 (Hot / Real-time)
skill forder路径来源解析
在单个skill页面（图二）中，获取skill name（例如frontend-design），以及Repository（例如anthropics/skills）
拼接得到github地址
https://github.com/anthropics/skills.git
可以得到skill folder的下载路径https://github.com/anthropics/skills/tree/main/skills/frontend-design