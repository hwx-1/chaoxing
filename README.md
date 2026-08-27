# 学习通课程助手

当前仓库正在从单进程 Flask 原型重构为跨平台、持久化的个人任务助手。
现有 Web 入口仍可使用；新版基础设施以增量方式接入，不会自动执行或
提交任何学习通任务。

## 开发环境

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

Windows 将 `.venv/bin/python` 替换为 `.venv\\Scripts\\python.exe`。

## 当前入口

```bash
.venv/bin/python app.py
```

浏览器打开 `http://127.0.0.1:8000`。

## 新版数据基础

复制 `config.example.json` 为 `config.local.json` 后，可以初始化数据库：

```bash
.venv/bin/python manage.py --config config.local.json init-db
.venv/bin/python manage.py --config config.local.json backup
```

数据库只保存账号掩码和不可逆标识。密码、Cookie、AI Key 与 WxPusher
Token 必须进入操作系统凭证库；无桌面的 Linux 环境使用主密码保护的
Argon2id + AES-256-GCM 凭证文件。

## 已接入的持久化功能

- 课程、签到、作业、考试查询订单；同账号串行、跨账号并行，签到优先。
- 普通/手势/签到码签到可按策略执行；位置和照片只使用账号自己的预设，二维码转本地处理。
- 章节视频、文档和测验任务支持进度检查点、取消、崩溃后暂停核验。
- 共享本地题库、精确/模糊匹配、冲突检测，以及主模型 + 复核模型决策。
- 作业/考试详情只读解析和答案草稿；正式考试始终停在本地核对，不自动提交。
- WxPusher 完成、失败和待处理通知；通知不承担远程审批。

登录后可在主页配置双模型，然后在作业或考试列表中点击“准备答案”。
该操作由用户明确发起，不会按课表主动扫描或自动创建订单。

## 真实接口样本

不要把账号密码、Cookie 或 `.debug/` 内容提交到 Git。需要采集测试样本时：

```bash
.venv/bin/python -m scripts.capture_samples --max-courses 2
```

密码只通过交互输入。原始响应保存在操作系统临时目录并在进程结束时删除，
程序只在应用数据目录留下脱敏样本。提交脱敏样本前仍应人工检查一次。

## 安全边界

- 提交类操作必须使用幂等键。
- Worker 异常退出后任务进入“需要核验”，不会直接重试。
- 正式考试未经本地界面确认不得提交。
- 默认日志脱敏；协议原文调试必须限时开启。
