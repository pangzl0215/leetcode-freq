# Memory 的高频题

一个本地运行的 LeetCode 高频题刷题与记忆复习系统。

系统每天固定加入 3 道新题，并使用简化的 SM-2 算法安排旧题复习。所有进度保存在本地 JSON 文件中，不需要数据库和账号。

## 界面预览

### 学习进度与未来预测

![学习进度与未来预测](docs/images/progress-overview.png)

### 明日待做题目

![明日待做题目](docs/images/tomorrow-tasks.png)

### 高频题目列表

![高频题目列表](docs/images/problem-list.png)

### 学习分享卡片

![学习分享卡片](docs/images/study-share-card.png)

## 当前功能

### 复习刷题

首页 `/preview` 是统一的刷题页面，内容依次为：

1. 过去 7 天 / 未来 14 天柱状图
2. 当天待做题单
3. 明天待做题单
4. 今天已做题单

当天和明天的题单都会把新题、遗留题和到期复习题放在一起，并按照复习阶段升序排列。

明天题单也可以直接操作。如果今天完成任务后还有时间，可以继续提前刷明天的题；提交结果后，题目会进入“今天已做”，同时更新下一次复习日期。

### 每日新题

- 每个学习日固定新增 3 道题
- 当天没有完成的新题会顺延到下一个学习日
- 顺延题不会占用第二天新增的 3 道题
- 新题从未刷题库中按难度尽量均衡选取
- 可以进入“高频题单”自行选择其他题目

每日题单可以表示为：

```text
当天待做 = 到期及逾期复习题 + 往日未完成题 + 当天新增 3 题
```

### 两种刷题结果

系统只保留两个结果：

| 结果 | 含义 | 调度效果 |
| --- | --- | --- |
| 😄 秒 A / 很稳 | 独立完成，掌握稳定 | 进入下一复习阶段并延长间隔 |
| 😩 卡住 | 未能独立完成 | 回到短间隔，下一个学习日再次复习 |

点击结果按钮后，卡片会淡出 2 秒：

- 2 秒内再次点击相同按钮可以撤销
- 2 秒内点击另一个结果可以更换选择
- 提交后题目从待做题单消失，并进入“今天已做”

### SM-2 记忆调度

当前使用适合刷题场景的保守 SM-2 设置：

- 第一次“很稳”：3 天后复习
- 连续第二次“很稳”：6 天后复习
- 后续间隔最多按 2 倍增长，例如 `3 → 6 → 12 → 24`
- 最长复习间隔为 180 天
- “卡住”会重置连续成功次数，并安排到下一个学习日
- 只有“很稳”才会推进到下一复习阶段

题目不会自动归档。刷过的题会持续按照记忆结果参与后续复习。

### 21 天柱状图

柱状图固定展示三周，共 21 天：

- 第 1～7 格：过去 7 天实际完成量
  - 绿色 `#34A853`：很稳
  - 红色 `#ED4436`：卡住
- 第 8～21 格：未来 14 天预测
  - 蓝色：SM-2 预测复习题
  - 橙色：每天固定新增的 3 道题

未来预测假设到期题都按时完成并选择“很稳”。真实结果变化后，预测会自动重新计算。

### 总体进度

柱状图上方显示：

- 已刷题目
- 题目总数
- 当前进度
- 预计剩余天数和预计完成日期

一道题完成首次刷题后只计为已刷 1 题，之后重复复习不会重复增加已刷数量。预计完成时间根据剩余未首刷题目、每天 3 道新题以及今天已经完成的新题动态计算。

### 学习日边界

默认以凌晨 4 点切换学习日：

```text
当天 04:00 ～ 次日 03:59:59 = 同一个学习日
```

因此凌晨完成的题仍会记录在前一个学习日中。边界时间可以在设置中调整。

### 高频题单

`/题库/` 展示完整高频题库，可以按分类和状态查看题目，并点击题名前往力扣。

## 快速开始

### 环境要求

- Python 3.10+
- macOS、Linux 或 Windows

### 安装

```bash
git clone https://github.com/pangzl/leetcode-freq.git
cd leetcode-freq

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

也可以使用 `uv`：

```bash
uv sync
```

### 启动

```bash
.venv/bin/python app.py
```

或：

```bash
uv run python app.py
```

浏览器打开：

```text
http://127.0.0.1:5001/
```

根路由会自动进入“复习刷题”页面。

## 配置

默认配置位于 [config.json](config.json)：

```json
{
  "daily_quota": {
    "weekday": 3,
    "weekend": 3
  },
  "review_intervals_days": [1, 2, 4, 7, 15, 30, 60],
  "sm2": {
    "first_interval_days": 3,
    "second_interval_days": 6,
    "maximum_growth_factor": 2.0,
    "maximum_interval_days": 180
  },
  "overdue_alert_days": 3,
  "day_boundary_hour": 4,
  "port": 5001
}
```

| 配置项 | 说明 |
| --- | --- |
| `daily_quota` | 工作日和周末每日新增题数，当前均为 3 |
| `review_intervals_days` | 复习阶段标签的显示参考 |
| `sm2.first_interval_days` | 第一次“很稳”后的间隔 |
| `sm2.second_interval_days` | 连续第二次“很稳”后的间隔 |
| `sm2.maximum_growth_factor` | 单次复习间隔最大增长倍数 |
| `sm2.maximum_interval_days` | 最长复习间隔 |
| `overdue_alert_days` | 超过多少天显示为严重逾期 |
| `day_boundary_hour` | 学习日切换时间 |
| `port` | 本地服务端口 |

网页设置会写入 `config.local.json`，不会覆盖公开配置。

## 数据文件

```text
leetcode-freq/
├── app.py
├── config.json
├── config.local.json          # 本地配置，可选
├── data/
│   ├── problems.json          # 高频题库
│   ├── progress.json          # 默认进度数据
│   └── progress.local.json    # 本地私人进度，优先读取
├── templates/
│   ├── base.html
│   ├── preview.html
│   ├── problems.html
│   └── problem_detail.html
├── static/
│   ├── style.css
│   ├── app.js
│   └── checkin.js
└── requirements.txt
```

进度读取顺序：

1. 如果存在 `data/progress.local.json`，优先使用本地私人进度
2. 否则使用 `data/progress.json`

修改页面代码不会改变刷题数据。建议定期备份实际使用的进度 JSON 文件。

## 常见问题

### 为什么“很稳”不是第二天再做？

当前第一次“很稳”的间隔是 3 天。例如 7 月 24 日选择“很稳”，下一次复习安排在 7 月 27 日对应的学习日。

### 连续卡住会怎样？

每次“卡住”都会安排到下一个学习日。之后即使选择“很稳”，也会从较短的早期阶段重新建立记忆，因此这道题在近期会出现得更频繁。

### 为什么明天的题今天也能操作？

这是为了支持提前加练。提前完成会按今天的学习日记录，并立即进入“今天已做”；下一次复习日期也从实际完成日开始计算。

### 到期题当天没做会消失吗？

不会。判断条件是 `next_review <= 当前学习日`，所以未完成的到期题会继续留在之后的题单中。

### 可以修改题库吗？

可以，直接编辑 [data/problems.json](data/problems.json)，刷新页面后生效。

## 技术栈

- Python
- Flask
- Jinja2
- 原生 JavaScript
- CSS
- JSON 本地存储

## License

本项目基于 [jadehare818/leetcode-hot100](https://github.com/jadehare818/leetcode-hot100) 修改。

本项目采用 [MIT License](LICENSE)。
