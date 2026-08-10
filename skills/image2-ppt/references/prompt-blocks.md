# 五段提示词模板（每页固定结构）

`build_prompts.py` 按下列顺序拼接。Agent 手写时也必须遵守同一结构。

---

## 区块一：底板约束（仅底板模式使用，最重要）

> 无底板模式下此块由 `build_prompts.py` 自动替换为「整体风格统一约束」（对应脚本 `INSTRUCTIONS_NO_BASEBOARD`），各页自由排版、靠风格档案统一气质。

写得不具体 → 底板被重画 → 整套 PPT 不统一。

```text
【统一底板约束, 每页必须严格遵守】
使用用户提供的参考图作为唯一 16:9 母版底板。
上下区域保持完全不变:
- 顶部: {TOP_ELEMENTS_DETAILED}
- 底部: {BOTTOM_ELEMENTS_DETAILED}
- 底部条必须保持窄版高度, 禁止变厚、上移或占用中央内容区。
- 禁止重画、移动、放大、缩小、替换这些底板元素。

唯一允许变化的底板元素: {MUTABLE_BASE_ELEMENTS 如左上角标题文字、顶部数字方块的数字}
- 左上角标题区: 标题的字体/字号/位置/编号格式必须与底板标题完全一致, 但标题文字内容由本页决定, 禁止复制底图上原标题的文字。
不要添加页码、日期、Logo、额外页脚文字（除非本页内容明确要求）。
中央白色/浅色内容区是唯一可编辑区域。
图像模型只负责排版与视觉设计, 不得自行改写、删减或泛化用户给出的正文信息。
```

**写法经验：** 逐像素级描述顶栏每个图标、色块、斜切、线条位置与颜色。

---

## 区块二：视觉设计要求

不加 → 纯文字列表，极丑。

```text
【强视觉设计要求, 必须体现在画面中】
这不是普通文字页, 必须做成精修版汇报页。中央内容区要有设计感:
1. 主标题用大号强调色, 左侧可加竖线或色条装饰
2. 正文不要堆成单调项目符号列表, 排成 3-4 个信息卡片/分区条/标签组
3. 每页至少 3 种视觉元素: 渐变卡片、细线分隔、编号圆点、图标标签、强调色词、结论色带、流程箭头等
4. 信息量足但高级: 字号大、行距舒适、重点醒目; 不能大片空白也不能过密
5. 风格: {STYLE_KEYWORDS}
6. 所有新增元素只放在中央内容区
7. 中文用清晰无衬线黑体/苹方风格, 严禁草书艺术字; 英文专有名词可保留
8. 画面比例 16:9 横版宽屏, 宽度明显大于高度
```

---

## 区块三：本页设置

```text
【本页固定设置】
顶部数字方块/章节号显示: {PAGE_NO 如 01}
本页类型: {PAGE_TYPE}
本页主标题: {TITLE}
标题排版要求: 严格按底板左上角标题样式排版（{TITLE_STYLE 如字体/字号/位置/编号格式}）; 标题文字只来自本页, 禁止复制底图上原标题的文字。
```

---

## 区块四：本页内容（必须完整）

```text
【需要排入中央内容区的完整文字 — 禁止改写为更短空话】
{BULLETS_OR_PARAS}

结论强调: {TAKEAWAY}
```

- 每条写**完整句子**或「标签：具体事实」
- 数据页写清数字与单位
- 禁止「待补充」「xxx」占位

---

## 区块五：禁止项

```text
【本页禁止项】
不要页码水印; 不要日期栏; 不要额外 Logo; 不要改动底板上下元素;
不要卡通贴纸; 不要低对比浅灰字; 不要把正文挤到顶栏/底栏上。
```

---

## edits 系统指令（API instructions / 文首加强）

```text
Use the input image as the exclusive slide template.
Keep the top and bottom decorative bars pixel-identical.
Only redesign the central content area and the chapter number if specified.
Do not invent facts; typeset the provided Chinese text faithfully.
```

无底板模式（无任何参考图）系统指令改为文生图：

```text
This deck has NO baseboard template: design each page freely,
but keep a consistent visual style (colors / fonts / layout language) across ALL pages.
Output a 16:9 landscape slide.
Do not invent facts; typeset the provided Chinese text faithfully.
```
