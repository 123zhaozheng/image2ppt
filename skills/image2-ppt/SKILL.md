---
name: image2-ppt
description: "底板母版整页出图 SOP（融合版）：入口判断整份PPT/单页精调两条路径；baseboard + 五段提示词 + /v1/images/edits 出图；可上传风格 PPT 自动渲染成逐页图片作底板/风格参考；真实图片（Logo/截图/图表）用角标骨架槽位留白（用户自行放置）；元素级编辑 + 版本回滚；全程 API Key（openai/xai）。不做 HTML→SVG→可编辑对象转换。触发：/image2-ppt、/图ppt、底板PPT、image2做PPT、母版生PPT、整页生图PPT、自定义风格PPT、参考这个PPT做、精调一页。"
---

# image2-ppt · 底板母版融合 SOP

**核心理念：Image 直出即成品。** 不要把图再转成可编辑文字框；不满意就用 **edit 重画该页**，不要手改像素。

**单一路径，全程 API Key。** 无原生无 Key 通道；出图/编辑走 `/v1/images/edits`（openai multipart 或 xai JSON，底板/参考图模式），无任何参考图时退化 `/v1/images/generations`（文生图），需要 `OPENAI_API_KEY` / `XAI_API_KEY`。

**两条路径，入口判断：**
```
路径A 整份PPT: 底板(可选,baseboard) → 大纲(plan) → 五段提示词 → 批量出图 → 质检 → 编辑/回滚 → assemble PPTX
路径B 单页精调: 底图+参考图 → 逐步确认参考维度 → Agent拼prompt → edits出图 → 三件套确认 → assemble单页
```

---

## 流程总览

```mermaid
flowchart TD
  A[Step0 确认主题/风格/通道] --> INT{整份PPT<br/>还是精调一页?}
  INT -->|整份| B{Step1 底板?<br/>可选}
  INT -->|精调一页| RB[路径B 单页精调]

  B -->|有底板| B2[底板 baseboard<br/>用户确认 G2]
  B -->|无底板| C[直接进 Step2 大纲 slides_plan]
  B2 --> C[Step2 大纲 slides_plan]
  C --> D[用户确认文案 G3]
  D --> E[Step3 五段提示词 build_prompts]
  E --> E2[透明展示提示词摘要+路径 不阻塞]
  E2 --> F[Step4 试水 1 页]
  F --> F2[三件套确认 G4]
  F2 --> G{满意?}
  G -->|否| H[调底板描述/视觉要求]
  H --> F
  G -->|是| I[Step5 批量 generate_slides<br/>比例校验/瞬态重试/槽位骨架<br/>参考图清单写入metadata]
  I --> J[Step6 交付确认<br/>全部图给用户看]
  J --> K[Step7 元素级编辑 + 回滚]
  K --> L[Step8 assemble_pptx 槽位留白]

  RB --> RB1[用户上传底图+参考图]
  RB1 --> RB2[VL看底图 逐像素写baseboard_desc]
  RB2 --> RB3{用户需求是否模糊?}
  RB3 -->|模糊| RB4[逐步询问:<br/>风格? 配色? 布局? 内容保真?]
  RB3 -->|明确| RB5[跳过询问]
  RB4 --> RB6[Agent拼prompt<br/>底图+参考图均作reference送image2]
  RB5 --> RB6
  RB6 --> RB7[三件套确认 G4]
  RB7 --> RB8{满意?}
  RB8 -->|否| RB9[调prompt/参考维度]
  RB9 --> RB6
  RB8 -->|是| RB10[assemble单页PPTX]
```

**产物目录（工作区 cwd）：**

```text
outputs/image2-ppt/<timestamp>/
  style_profile.md      # 用户风格档案（自由描述优先）
  baseboard.png
  baseboard_desc.md      # 底板描述：顶部/底部/中央/标题样式 四段（VL 看图提炼）
  template_renders/     # 用户参考 PPT 逐页渲染图（render_template.py）
  slides_plan.md
  slides_plan.json      # 含每页 slide_spec（title/bullets/takeaway/slots）
  prompts/slide-01.txt ...
  images/slide-01.png ...
  references/slide-XX-skeleton-*.png   # 真实图片槽位角标参考图
  prompts_manifest.json # 含每页 slots 声明
  metadata.json         # 生成记录 + 槽位坐标 + 编辑版本历史
  deck.pptx             # 有槽位页 = 背景图（槽位区域留白，用户自行放置图片）
  deck.pdf              # 可选
```

---

## Step 0 — 澄清需求与意图判断（先做再出图）

### 0.1 意图判断（第一步）

向用户确认：**做一整份 PPT（多页，走路径 A）还是精调一页（单页，走路径 B）？**

- 整份 PPT → 继续 0.2 确认需求，走 Step 1–8
- 精调一页 → 跳转 **路径 B（单页精调）**，见下方专节

### 0.2 需求确认（路径 A）

向用户确认：

1. **主题 / 信息源**（论文、报告 md、口述大纲）
2. **页数**（默认 8–15；封面+目录+内容+结论）
3. **风格**（**用户任意表述优先**，不限于预设）
4. **语言**：默认简体中文
5. **出图通道**：有 `OPENAI_API_KEY` 用 openai（默认）；有 `XAI_API_KEY` 用 xai。**没有 Key 就停下来让用户配 Key，不要走原生工具**

### 风格解析（必读）

完整规则见 `references/style-resolution.md`。

| 优先级 | 来源 |
|:------:|------|
| 1 | 用户口述/粘贴：「苹果深空灰超大标题」「藏青 #003B70 银行风」… |
| 2 | 用户参考图 / 喜欢的 PPT 截图（Agent 看图提炼） |
| 3 | 用户上传的**风格 PPT**（Step 1.2 渲染成逐页图片后提炼） |
| 4 | session 内 `style_profile.md` |
| 5 | plan frontmatter 的 `style` / `style_brief`（可为自由文本） |
| 6 | 内置预设 id（仅快捷，**不得覆盖用户原话**） |

**Agent 动作：** 收到风格表述后立刻写入 `{session}/style_profile.md`（用户原话 + 视觉要求 + 底板描述），再生成底板与 prompts。  
**禁止** 把「墨绿学术」擅自改成蓝预设；预设只在用户点名或完全没说风格时使用。

```bash
# 用户自由描述（推荐）
python {SKILLDIR}/scripts/build_prompts.py \
  --plan {session}/slides_plan.md \
  --style-brief "新中式水墨大留白, 朱砂点缀, 标题沉稳" \
  --out-dir {session}

# 或 plan frontmatter 里直接写
# style: 日式杂志 Kinfolk, 米白底, 大量留白
# style_brief: |
#   主色松烟墨, 强调朱砂, 禁止霓虹

# 预设仍可用
python {SKILLDIR}/scripts/build_prompts.py \
  --plan ... --style academic-blue --out-dir {session}
```

---

## 路径 B — 单页精调

用户只需精调一页 PPT 时走此路径。**不走大纲/五段提示词/批量出图**，Agent 直接拼一段 prompt + 底图 + 参考图调 image2。

### B.1 用户上传底图 + 参考图

> 路径 B 是"基于用户图片精调一页"，**底图本身就是用户输入**（不是管线里的可选组件），因此 B 恒为底板模式，不适用"无底板"。

- **底图**：作为母版底板，模型必须严格保持上下装饰不变（同路径 A 的底板要求）
- **参考图**：用户喜欢的一张图，告诉 Agent 想参考它的哪些方面

### B.2 VL 看底图，逐像素写 `baseboard_desc.md`

Agent 用 `read_file` 看底图，按 **Step 1「底板描述必须具体」** 的同样标准写 `baseboard_desc.md`（四段：顶部/底部/中央/标题样式，刻画到配色/字体/装饰元素级别）。

> **【硬规定】底图标题只参考样式**：`baseboard_desc.md` 的「标题样式」段只记录字体/配色/字号/位置/编号格式。本页标题文字来自用户口述，**绝不保留/复制底图上的原标题文字**。Agent 拼 prompt 时必须在区块一、三、五三层都强制写入此规定。

### B.3 逐步确认参考维度（仅当用户需求模糊时）

Agent 用 `read_file` 看参考图后，判断用户的需求是否明确：

- **用户需求明确**（如"参考这张图的深蓝色调，把我的数据放进去"）→ 跳过询问，直接按用户说的来
- **用户需求模糊**（如"参考这张图帮我做一页"）→ **逐步询问**，每问一个等用户回答：

| 顺序 | 问题 | 作用 |
|:----:|------|------|
| ① | 是否参考参考图的整体**风格**？（如商务/科技/学术） | 决定 prompt 里是否加风格指令 |
| ② | 是否参考其**配色搭配**？（主色/强调色/背景色） | 决定 prompt 里是否指定配色 |
| ③ | 是否参考其**布局排版**？（卡片/分栏/留白比例） | 决定 prompt 里是否指定版式 |
| ④ | 是否**严格按照参考图中的内容**？（文字/数据/结构照搬） | 决定 prompt 里是否要求内容保真 |

> **不是每题都问**——用户在前一题已明确的维度不再重复问。目的是让用户对"参考图怎么用"有完全的掌控。

### B.4 Agent 拼 prompt + 调脚本出图

Agent 根据底板描述 + 用户确认的参考维度 + 本页内容（用户口述或从材料提炼），直接拼一段 prompt 写入 `prompts/slide-01.txt`，然后调脚本：

```bash
python {SKILLDIR}/scripts/generate_slides.py \
  --session {session} \
  --baseboard {底图路径} \
  --ref {参考图路径} \
  --only 1 \
  --provider openai
```

- `--baseboard`：底图作为第一张参考图（母版保真）
- `--ref`：参考图作为第二张参考图（风格/配色/布局参考）
- prompt 中明确写出：底板约束（从 `baseboard_desc.md` 提取）+ 参考维度（按用户回答）+ 本页内容
- **参考图说明**：脚本自动在 prompt 最前面插入「参考图说明」块，按顺序编号（图片1=底图、图片2=参考图），让模型精确对应每张图的角色
- 默认每页只生成 1 张，不产出多张变体让用户挑选

### B.5 三件套确认（阻塞 gate G4）

同路径 A 的 Step 4，一次性向用户亮出：

1. **prompt 摘要 + 文件路径**（`prompts/slide-01.txt`）—— 底板约束关键句 + 参考维度（风格/配色/布局/内容保真各写了什么）
2. **传入 image2 的参考图清单** —— 底图 + 参考图
3. **结果图** —— `read_file` 看 `slide-01.png`，把图直接给用户看

满意 → assemble 单页 PPTX；不满意 → 用户指出问题，调 prompt 或参考维度，重试。

### B.6 组装

```bash
python {SKILLDIR}/scripts/assemble_pptx.py \
  --session {session} \
  --title "单页标题" \
  --pdf
```

---

## 路径 A — 整份 PPT（Step 1–8）

以下为整份 PPT 的完整 SOP。

### Step 1 — 底板（母版，可选）

> **底板不是强制项**：有底板 → 模板路径（顶栏像素级锁定，页间一致性最强）；无底板 → 纯 prompt 出图（每页独立设计，靠 `style_profile.md` 风格档案统一气质，一致性弱于模板）。
> 自动判定：`build_prompts.py` 未传 `--baseboard-desc` 且 session 里没有 `baseboard_desc.md` → 进入**无底板模式**（区块一替换为「整体风格统一约束」，不再报错）；`generate_slides.py` 找不到 `baseboard.png` → 不传底板参考图，没有任何参考图时退化文生图 `/v1/images/generations`。

底板 = **顶栏 + 底栏装饰 + 中央大留白**。中央必须空白，装饰只在上下边缘。三种来源：

### 1.1 用户给底板图

用户给 PNG/JPG → **先检查左上角是否有明确标题**（如「年度工作报告」）：

- ✅ **有** → 复制为 `baseboard.png`，Agent 用 `read_file` **看图**写 `baseboard_desc.md`
- ❌ **没有** → **提示用户重新上传**带左上角标题的底板，不继续

> **为什么必须要有标题**：左上角标题是「标题样式」的唯一样本。VL 提炼它的字体/字号/位置/编号格式（1、2、3 怎么编），复用到每一页。
>
> **【硬规定】底图标题只参考样式，文字必须替换**：每页标题文字来自本页 plan，**绝不保留/复制底图上的原标题文字**。底图标题只是"字体/配色/字号/位置/编号格式"的样本，不是内容来源。

### 1.2 用户给风格 PPT —— 参考 PPT 转图片（融合点①）

用户上传一个「觉得不错」的 .pptx 作为风格参考，先用 `render_template.py` 把**每一页渲染成 PNG**，再让 Agent 看图提炼底板：

```bash
# 前置检查：本机必须有可执行的 PPTX 渲染后端（Windows PowerPoint COM > LibreOffice）
python {SKILLDIR}/scripts/render_template.py --check
# 没有可用后端：装 LibreOffice（winget install LibreOffice.LibreOffice），
# 或让用户手动把模板每页导出为 page-01.png 后，直接当参考图给 Agent 看图

python {SKILLDIR}/scripts/render_template.py user-style.pptx
# → <cwd>/template_renders/user_style/page-01.png ... page-NN.png
```

Agent 动作：
1. 用 `read_file` 逐页看图，挑出装饰最干净、最适合当母版的 1 页 → 复制为 `baseboard.png`
2. 确认该页**左上角有明确标题**；没有则换一页或提示用户重新上传
3. 把顶部/底部每个元素（色带、斜切、图标、数字方块、线条）**逐像素级写死**进 `baseboard_desc.md`
4. 提炼**左上角标题样式**（字体/字号/颜色/位置/编号格式）写进 `baseboard_desc.md` 的「标题样式」段
5. 同时把整体风格气质（配色/字体/留白）提炼进 `style_profile.md`

> 这与"用户给截图/参考图"是同一条路径的两种输入：**参考 PPT → 渲染 → 看图 → 底板 + 风格档案**。

### 1.3 文生底板

```bash
python {SKILLDIR}/scripts/generate_slides.py --mode baseboard \
  --prompt-file {session}/baseboard_prompt.txt \
  --out {session}/baseboard.png \
  --provider openai|xai
```

底板提示词模板见 `references/baseboard-prompts.md`。**生成 1 张即可，不再多生变体。**

### 底板描述必须极其严格（固定四段：顶部 / 底部 / 中央 / 标题样式）

VL 看图时必须刻画到**像素级细节**，不能有任何含糊。每个装饰元素都要写清：位置、尺寸占比、颜色 hex、形状。

❌「顶部有蓝色装饰」  
✅「顶部左侧深蓝 #0B3A6E 电路纹斜切区（宽约画面 30%，高约 8%），内含白色 #FFFFFF 盾牌图标（约 40×40px）；中间细横线（#CCCCCC，1px）；右侧数字方块（深蓝底白字，28×28px）；底部窄条折线纹理（#0B3A6E），高度约画面 6%」

**标题样式段必须包含：**
- 字体（黑体/宋体/无衬线，Bold/Regular/Medium）
- 字号（approximate pt）
- 颜色 hex（标题文字色 + 编号色，如不同则分别写）
- 位置（左上角，距左/距上占比）
- 编号格式 + **编号的具体配色和底色**（如"01 用白色 #FFFFFF，编号底块深蓝 #0B3A6E"）
- **是否有红框/色块/下划线/竖线**等装饰（如"标题左侧有 4px 朱砂红 #C0392B 竖线装饰"）

```markdown
顶部: 左侧深蓝 #0B3A6E 电路纹斜切区（宽约30%, 高约8%）+ 白色盾牌图标；中间细横线 #CCCCCC；右侧数字方块（深蓝底白字）
底部: 窄条折线纹理 #0B3A6E，高度约画面 6%
中央: 大留白；除左上角标题外不放装饰
标题样式: 左上角（距左3%, 距上4%）；微软雅黑 Bold 28pt 深蓝 #0B3A6E；编号格式「01、02…」编号白色 #FFFFFF + 底块深蓝 #0B3A6E；标题左侧有 4px 朱砂红 #C0392B 竖线装饰；无红框
```

写入 `baseboard_desc.md`，供每页提示词 **区块一**（前三段）与 **区块三**（标题样式 → 标题排版要求）复用。

> **编号格式跟随底板**：底板标题带「01 / 一、」编号，则每页按页码/章节号变化；底板标题无编号，则每页也不加编号。

### 1.4 底板描述确认（阻塞 gate G2，仅底板模式）

底板描述 + 风格档案生成后，**必须把四段摘要贴给用户确认**，阻塞等用户点头或修改：

- 顶部 / 底部 / 中央 / 标题样式 四段摘要
- `style_profile.md` 风格要点（配色 / 字体 / 留白气质）

> 仅**底板模式**需要此门；无底板模式跳过（但 `style_profile.md` 风格档案仍应与用户确认，它是页间一致性的唯一来源）。
> 底板描述错了 = 全 deck 顶栏漂移、标题样式错，15 页全废。这一关必须硬阻塞。

---

## Step 2 — 大纲 `slides_plan.md`（含真实图片槽位声明）

```markdown
---
title: 汇报标题
style: 用户可写任意描述，或 academic-blue 等预设 id
style_brief: |
  可选更长风格说明（优先于 style）
language: zh-CN
---

## 1. [cover] 主标题
副标题：……
汇报人 / 日期：……

## 2. [agenda] 目录
- 一、……
- 二、……

## 3. [content] 本页标题
- 完整句子 1（不要写「要点一」这种空话）
- 完整句子 2
- 完整句子 3
结论强调：一句话

## 4. [data] 关键数据
- 指标 A：数值 + 含义
图片槽位: chart = assets/营收图.png | 右侧 | contain
结论强调：……

## N. [closing] 总结与展望
- ……
```

`page_type`：`cover` | `agenda` | `section` | `content` | `data` | `quote` | `closing`

### 真实图片槽位声明（融合点②）

某页要贴**真实图片**（Logo、截图、图表、报表、产品图）时，在该页正文里加一行：

```text
图片槽位: <id> = <图片路径> | <位置> | <fit>
```

- `<位置>`：`右侧`/`左侧`/`中央`/`居中`/`底部`/`右上`/`左上`/`右下`/`左下`，或精确归一化坐标 `0.6,0.15,0.35,0.5`
- `<fit>`：`contain`（完整保留原图，默认）/ `cover`（铺满裁剪）
- 路径相对 session 目录或当前工作目录；可一页多行（多个槽位）

**保真原则**：真实图片默认走"槽位留白"，**不让模型重画**。医疗影像、财务表、论文图表、证据截图、精确 UI 一律如此；只有用户明确说「可重绘 / 更重融合」才作为 edits 的普通参考图（会失去像素保真）。

**信息必须写满**：模型只负责排版，不负责编造业务内容。从论文/材料提炼具体事实，禁止泛泛「提升效率、赋能业务」。

与用户确认后再：

```bash
# 底板模式：传 --baseboard-desc（无底板模式去掉此行即可，脚本自动进入无底板模式）
python {SKILLDIR}/scripts/build_prompts.py \
  --plan {session}/slides_plan.md \
  --baseboard-desc {session}/baseboard_desc.md \
  --style-brief "按用户原话…" \
  --out-dir {session}
```

产出：`slides_plan.json`（含每页 slide_spec：title / bullets / takeaway / slots）+ `prompts/slide-XX.txt` + `prompts_manifest.json`（含每页 slots）+ `style_profile.md`。

---

## Step 3 — 五段提示词（核心）

每页 prompt 固定 5 块（详版见 `references/prompt-blocks.md`）：

| 区块 | 作用 |
|------|------|
| 一 底板约束（仅底板模式） | **绝对不能动**的上下元素；中央白区唯一可编辑。无底板模式下自动替换为「整体风格统一约束」 |
| 二 视觉设计 | 卡片/色带/编号/图标，禁止纯 bullet 墙 |
| 三 本页设置 | 页码数字、主标题（**排版严格按底板标题样式，文字只来自本页**）|
| 四 本页内容 | 完整句子，信息量足 |
| 五 禁止项 | 勿加页码/日期/Logo/改底板 |
| 六 槽位避让（有槽位页自动追加）| 告诉模型真实图覆盖区，禁止放关键信息/画占位框 |

`build_prompts.py` 自动拼好（槽位页自动加**区块六**）；Agent 可对某页微调 `prompts/slide-XX.txt`。

> **抗雷同建议**：同一 deck 内不同 `page_type` 在「区块二 视觉设计」给不同版式指令（数据页用大数字卡片、议程页用编号时间线），避免每页雷同。

> **透明展示（不阻塞）**：提示词生成后，主动把每页摘要 + 文件路径告知用户——
> 「已生成 `prompts/slide-01.txt`~`slide-NN.txt`，每页摘要：[页1] 区块一底板约束…/区块三标题…；全文见路径。要改某页直接说，不改我继续试水。」
> 用户不响应即继续，不强制等待。

---

## Step 4 — 试水 1 页（三件套确认 gate G4）

**先生成封面或第 1 个内容页**，确认底板保真 + 版式审美，再全量。（无底板模式同样先试 1 页确认风格统一性；命令去掉 `--baseboard` 即可，脚本自动退化。）

```bash
python {SKILLDIR}/scripts/generate_slides.py \
  --session {session} \
  --baseboard {session}/baseboard.png \
  --only 1 \
  --provider openai
```

默认每页只出 1 张；不满意 → 用户指出问题，走 Step 7 编辑/回滚重画本页，不产出多张变体让用户挑。

### 三件套确认（阻塞）

生成后，一次性向用户亮出三件套，**阻塞等用户判断**：

1. **该页 prompt 摘要 + 文件路径** —— 区块一底板约束关键句 + 区块三标题设置 + 区块六槽位避让（如有）；全文见 `prompts/slide-01.txt`
2. **传入 image2 的参考图清单** —— `baseboard.png` + `references/slide-01-skeleton-*.png`（有槽位时）+ 其他 `--ref`
3. **结果图** —— `read_file` 看 `slide-01.png`，把图直接给用户看

满意 → 全量（Step 5）；不满意 → 用户指出问题，调底板描述 / 视觉要求 / prompt 哪一层，重试本页。

---

## Step 5 — 批量出图（融合点③：robust 生成）

> **可追溯**：每页实际传入的 prompt 文件路径 + 参考图清单（底板 / skeleton / ref）写入 `metadata.json`，事后可查。

```bash
python {SKILLDIR}/scripts/generate_slides.py \
  --session {session} \
  --baseboard {session}/baseboard.png \
  --provider openai \
  --concurrency 3
```

- 默认读 `prompts/slide-*.txt`，写 `images/slide-XX.png`；已存在且非 `--force` 则跳过
- 并发建议 2–4，避免限流
- 可选多参考图：`--ref logo.png --ref chart.png`（openai 多图 / xai 最多 3 张）
- **无底板模式**：session 无 `baseboard.png` 时自动不传底板；若该页既无底板也无参考图（无槽位、无 `--ref`）→ 自动退化文生图 `/v1/images/generations`，不再报错

**融合进来的健壮性（来自参考仓库脚本）：**

| 能力 | 说明 |
|------|------|
| 瞬态错误分类重试 | 524/502/503/504/timeout/连接断开等**瞬态**错误才退避重试（默认 3 次）；4xx 等永久错误立即失败 |
| 宽高比校验 + 自动重生 | 出图后读 PNG 尺寸，偏离目标比例（默认 ±15%）自动重生成（默认最多 2 次），并追加 16:9 强制提示 |
| 安全下载 | 仅 http(s)、50MB 上限、打印 host |

**真实图片槽位自动处理（有槽位页）：**
1. 读真实图尺寸，在声明位置按真实比例**量体裁衣**算槽位矩形（`contain`/`cover`）
2. 生成**透明画布 + 四角短角标**的 `references/slide-XX-skeleton-*.png`（只标记覆盖区，不是图片框）
3. 与底板一起作为 edits 参考图传入，prompt 自动追加槽位避让指令
4. 把槽位坐标写进 `metadata.json`，供用户在 PPT 中放置图片时参考

> **参考图与提示词精确对应**：`generate_slides.py` 传多张参考图时，会在 prompt 最前面插入「参考图说明」块，按传入顺序给每张图编号 + 角色描述（图片1=底板母版、图片2=槽位骨架、图片3=风格参考…），让模型不会混淆。

---

## Step 6 — 交付确认

把全部生成的图直接给用户看，**由用户评判是否满意**：

- 满意 → Step 8 组装 PPTX
- 不满意 → 用户指出哪页、什么问题 → 走 Step 7 元素级编辑，或回到对应环节调整

> Agent 不做自动质检——用户一眼就能看出图好不好，不需要 Agent 替他看。

### 修改原则

**不要 PS 手改。** 用 edit（见 Step 7）。

---

## Step 7 — 元素级编辑与回滚（融合点④）

两种改法：

```bash
# 自然语言改法
python {SKILLDIR}/scripts/edit_slide.py \
  --session {session} --slide 3 \
  --instruction "将第三条改为：……；保持顶底底板与其余卡片不动"

# 元素级改法：自动读 slides_plan.json 里的 slide_spec，拼出"把 X 从旧改为新"的指令
python {SKILLDIR}/scripts/edit_slide.py \
  --session {session} --slide 3 \
  --element-updates '{"title": {"content": "新的主标题"}}'
# 支持 key: title / bullets（数组）/ takeaway
```

每次编辑前自动备份原图到 `images/slide-XX_bak_<ts>.png`，并把指令写入 `metadata.json` 的 edits 历史。

```bash
python {SKILLDIR}/scripts/edit_slide.py --session {session} --slide 3 --list-versions   # 查看历史
python {SKILLDIR}/scripts/edit_slide.py --session {session} --slide 3 --rollback --to-version 1   # 回到第1次编辑前（原图）
```

编辑后把结果图给用户看；不满意继续 edit 或回滚。

---

## Step 8 — 组装 PPTX / PDF（槽位留白）

```bash
python {SKILLDIR}/scripts/assemble_pptx.py \
  --session {session} \
  --title "汇报标题" \
  --pdf
```

- 普通页：**整图铺满** 13.333"×7.5"（16:9）
- 有真实图片槽位的页：只铺整页背景图，槽位区域保持留白；用户在 PowerPoint 中自行放置图片（坐标见 `metadata.json`）
- 不拆文字框 —— 这是设计选择，不是缺陷

---

## 命令速查

```
/image2-ppt                              # 引导完整 SOP（先问整份/精调）
/image2-ppt 精调一页                     # 直接进路径 B 单页精调
/image2-ppt 论文.pdf                     # 从材料做大纲（路径 A）
/image2-ppt 风格：新中式水墨留白         # 用户自由描述风格（优先）
/image2-ppt --style academic-blue        # 可选：内置预设快捷方式
/image2-ppt 参考这个PPT.pptx             # Step 1.2：渲染参考 PPT 提炼底板
/image2-ppt --edit 3 "把结论改成…"       # 只改第 3 页（自然语言）
/image2-ppt --edit 3 --element title=新标题   # 元素级改
/image2-ppt --assemble                   # 已有 PNG 只打包
```

---

## 安装依赖

依赖：`requests` / `python-dotenv` / `python-pptx` / `Pillow` / `pymupdf`。国内用户直连 PyPI 很慢，推荐用国内镜像（默认清华 TUNA）。

```powershell
# Windows（推荐：默认清华镜像）
powershell -ExecutionPolicy Bypass -File {SKILLDIR}/install.ps1
# 换阿里云镜像 / 直连官方：
powershell -ExecutionPolicy Bypass -File {SKILLDIR}/install.ps1 -Mirror "https://mirrors.aliyun.com/pypi/simple"
powershell -ExecutionPolicy Bypass -File {SKILLDIR}/install.ps1 -NoMirror
```

```bash
# macOS / Linux（手动，国内加 -i 镜像）
pip install -r {SKILLDIR}/requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

> `render_template.py` 在 Windows 下会按需自动补装 `pywin32`（同样走 pip）。若想让它也走镜像，设置全局环境变量 `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple` 即可（pip 原生生效，无需改代码）。

---

## 环境变量（仅 API Key；脚本不读业务项目 `.env`）

脚本只读进程环境 + skill 目录 `.env`（不向上递归读项目 `.env`）：

```bash
# openai（默认）
OPENAI_API_KEY=sk-...
OPENAI_BASE_URL=https://api.openai.com/v1   # 可选
IMAGE2_PPT_PROVIDER=openai
IMAGE2_PPT_MODEL=gpt-image-2
IMAGE2_PPT_QUALITY=high
IMAGE2_PPT_SIZE=1536x1024                   # 16:9 近似；投屏可 post-upscale

# xai（可选）
# IMAGE2_PPT_PROVIDER=xai
# XAI_API_KEY=xai-...
# IMAGE2_PPT_MODEL=grok-imagine-image-quality
# IMAGE2_PPT_ASPECT=16:9
# IMAGE2_PPT_RESOLUTION=2k
```

**没有配 Key 就不出图**——直接告知用户配置 `OPENAI_API_KEY` 或 `XAI_API_KEY`。

---

## 文件索引

| 路径 | 用途 |
|------|------|
| `scripts/build_prompts.py` | plan + 自由风格/预设 + 底板描述 + **槽位声明** → 五段(+六)提示词 + slide_spec |
| `scripts/generate_slides.py` | generations / edits 批量出图（**瞬态重试 / 比例校验重生 / 安全下载 / 槽位骨架**）|
| `scripts/edit_slide.py` | 单页修改（自然语言 + **元素级 --element-updates**）+ **版本历史 / 回滚** |
| `scripts/assemble_pptx.py` | PNG → PPTX（**槽位留白不后贴**，可选 PDF）|
| `scripts/render_template.py` | **参考 .pptx → 每页 PNG**（PowerPoint COM / LibreOffice）|
| `references/prompt-blocks.md` | 五段模板说明 |
| `references/style-resolution.md` | 用户风格解析优先级 |
| `references/baseboard-prompts.md` | 底板生成提示词 |
| `references/styles/*.md` | 预设（academic-blue / gov-report / tech-dark / business-clean）|
| `examples/slides_plan.sample.md` | 大纲样例 |

运行时产物都在 `<cwd>` 下：`outputs/image2-ppt/<timestamp>/`、`template_renders/`；建议加进项目的 `.gitignore`。

---

## 红线

1. **禁止** 默认走 HTML/SVG→PPTX 矢量转换当主路径
2. **禁止** 内容写「待补充」「lorem」就出图
3. **禁止** 底板描述含糊导致每页顶栏漂移
4. **禁止** 用预设覆盖用户明确的风格/配色表述
5. **修改走 edit**，不建议用户在 PPT 里硬改像素图文字
6. 精确表格/财务长表：可接受 image 排版，但交付前必须人工对数字
7. **真实素材保真优先**：Logo/截图/报表默认槽位留白（用户自行放置），**禁止**默认重绘；医疗影像/财务表/证据截图绝不重绘
8. **禁止** 脚本读业务项目根目录 `.env`（密钥只在进程环境 / skill 目录 `.env`）
9. **全程 API Key**：不提供原生无 Key 通道；无 Key 时停下来让用户配置
10. 参考 PPT 渲染（`render_template.py --check`）无可用后端时，先让用户装 LibreOffice 或手动导出页面图片，不得跳过
11. **底板模式下底板必须带左上角标题**：无标题 → 提示用户重新上传，不继续；无底板模式不受此限
12. **风格/底板提炼只用 VL（Agent 看图）**：脚本不做关键词推断。底板模式下 `baseboard_desc.md` 缺失时自动进入无底板模式（不再报错），提示词区块一替换为「整体风格统一约束」
13. **底板模式下，底板描述与风格档案未经用户确认（G2）不得进入大纲与提示词阶段**；无底板模式跳过 G2（风格档案仍须确认）。试水页三件套（G4）未经用户确认不得全量出图
14. **底板描述必须像素级严格**：每个装饰元素写清位置/尺寸/颜色 hex；标题样式必须包含字体/字号/颜色/编号配色/是否有红框或装饰线——含糊一律重写
15. **底板模式下底图必须作为参考图传给 image2**：`generate_slides.py` 的 `--baseboard` 始终传入；prompt 中必须明确要求"参考这张底图作为母版"。无底板模式不传底图，无任何参考图时退化文生图
16. **单页精调（路径 B）必须逐步确认参考维度**：用户需求模糊时不得跳过风格/配色/布局/内容保真的询问；底图 + 参考图都必须作为 reference 送 image2
17. **底图标题只参考样式，文字必须替换【硬规定】**：底图左上角的标题只是样式样本（字体/配色/字号/位置/编号格式），**标题文字内容必须来自本页**（路径 A 来自 plan，路径 B 来自用户口述），**绝不保留/复制底图上的原标题文字**——违反即废稿。此规定在 prompt 四层（INSTRUCTIONS / 区块一 / 区块三 / 区块五）均强制写入

---

## 致谢与来源

健壮性生成、真实图片槽位（角标骨架 + 后贴）、参考 PPT 逐页渲染、元素级编辑/回滚，移植自 **JuneYaooo/gpt-image2-ppt-skills**（[GitHub](https://github.com/JuneYaooo/gpt-image2-ppt-skills)，Apache-2.0，`LICENSE` 随附）。底板母版 + 五段提示词为本技能原有方案。
