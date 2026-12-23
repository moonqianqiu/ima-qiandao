# ima-qiandao —— ima 每日算力自动签到

ima（ima.copilot）「每日登录福利」自动领取：GitHub Actions 每天定时签到，部署全程只需扫码一次，之后零人工。

> **还没有 ima 账号？** [通过邀请链接注册](https://ima.qq.com/copilot-invite-reward-token/assist/V_5sR6LWxL2uVkAf86vMxQ) 可领 **500 算力新人福利**（邀请者也会获得 100 算力，活动至 2026-12-31）。

## 特点

- 每天自动签到，零人工；短期凭证自动续期，无需维护
- 扫码授权即可，无需抓包、无需安装 ima 客户端
- 凭证持久化在 Actions Cache，不进仓库，公开仓库也不泄露
- 失效后自动发二维码到邮箱，扫码 10 秒恢复
- 运行失败任务标红 + GitHub 邮件告警，不会悄悄断签

> 用法：Fork 本仓库，按下面三步部署你自己的账号。不要使用任何别人提供的凭证文件。
>

## 部署方法

### 第 1 步：配置 SMTP Secrets

仓库 → Settings → Secrets and variables → Actions → New repository secret，逐个添加（用于把登录二维码发到邮箱）：

| Secret | 值 |
|---|---|
| `IMA_SMTP_HOST` | SMTP 服务器，QQ 邮箱填 `smtp.qq.com`，网易企业邮箱填 `smtphz.qiye.163.com`（华东）或 `smtp.qiye.163.com` |
| `IMA_SMTP_PORT` | `465`（SSL） |
| `IMA_SMTP_USER` | 发件邮箱（SMTP 认证账号） |
| `IMA_SMTP_PASS` | SMTP 授权码，不是邮箱密码（QQ 邮箱：设置 → 账号 → POP3/SMTP 服务 → 生成授权码；网易企业邮箱：网页版设置 → 客户端设置 → 开启 SMTP 并生成授权码） |
| `IMA_MAIL_TO` | 选填：二维码的收件邮箱。不填则发给 `IMA_SMTP_USER` 自己；填了就可以发件、收件用不同账号 |

> 发件与收件分开时，`IMA_SMTP_USER` 配发件账号（含其认证授权码），`IMA_MAIL_TO` 配你想收二维码的邮箱——两者不必相同。

### 第 2 步：扫码授权

Actions → 「ima 授权维护」→ Run workflow：

1. 工作流生成微信登录二维码，发送到你的邮箱
2. 手机打开邮件，长按二维码图片用微信识别（或保存图片后用微信「扫一扫 → 相册」选取）
3. 在微信里确认登录
4. 工作流自动换取凭证、存入 Actions 缓存并验证签到，全部绿勾即授权完成

二维码 5 分钟有效，过期自动补发（最多 3 次）；错过了就重跑一次工作流。

### 第 3 步：验证

Actions → 「ima 每日福利」→ Run workflow，日志出现「签到成功」或「今天已签到」即部署完成。

### 部署完成后的行为

| 项目 | 说明 |
|---|---|
| 定时 | 每天北京时间 01:05 自动签到一次（cron 为 UTC `5 17 * * *`，即前一天 17:05 UTC；平台延迟实测 2.8~17.6 小时，01:05 触发给当天留出近 23 小时余量，避免延迟跨天漏签） |
| 记录 | 结果只留在 Actions 运行日志里，不回写仓库（仓库不再产生自动提交） |
| 告警 | 运行失败任务标红，GitHub 发送失败邮件（刷新登录失败、缺凭证、查询活动失败、**签到接口返回失败码**都会触发） |

> Fork 的仓库需先在 Actions 页面点「I understand…Enable workflows」启用工作流。

## 本地备选方案（不想配邮箱）

在任意电脑上（无需安装 ima 客户端）：

```bash
python ima_recover.py
```

脚本在当前目录生成 `login_qr.png`，微信扫码后凭证写入 `credentials.json`。GitHub 环境请把该文件内容存入 Actions Cache 或 Secret（勿提交进仓库）。装了 ima 客户端的 Windows 机器也可以用 `python extract_credentials.py` 直接提取，效果相同。

配好 SMTP 后想先验证发信是否正常，用这一条（不生成二维码、不消耗扫码）：

```bash
python ima_recover.py --test-mail --to you@example.com
```

## 文件说明

| 文件 | 说明 |
|---|---|
| `.github/workflows/daily.yml` | 每日执行工作流 |
| `.github/workflows/auth.yml` | 扫码授权 / 凭证恢复工作流 |
| `.github/workflows/keepalive.yml` | 仓库保活：距上次提交满 50 天自动推空提交，防止 60 天无活动被停用 schedule |
| `ima_checkin.py` | 签到脚本（纯标准库） |
| `ima_recover.py` | 扫码授权脚本（被 recover 工作流调用，也可本地运行） |
| `extract_credentials.py` | 从 ima 客户端提取凭证（备选，Windows 专用） |
| `test_bonus.py` | 满签奖励回归测试（mock 网络层，纯本地运行） |
| `test_checkin.py` | 响应解析 / 今日状态 / Cookie 解密的回归测试 |

## 常见问题

**凭证存在哪？公开仓库会泄露吗？**

不会。凭证（`credentials.json`）不进 git 仓库，持久化在 GitHub Actions Cache 中——缓存不属于仓库内容，对外没有任何下载端点，仓库访客不可见（与 [Rainyun-Qiandao](https://github.com/LeapYa/Rainyun-Qiandao) 用 actions/cache 持久化 cookie 同款方案）。

**为什么必须扫码？不能像别的签到脚本一样维护一个长期 Token 吗？**

ima 的 access token 只有 2 小时寿命，长期凭证（refresh token）又没有账号密码通道可以续期——登录唯一方式是微信扫码。所以「抓包拿一个长期 Token」的路在 ima 这里走不通，本项目把人工压缩到获取/恢复凭证时扫一次码，日常签到完全自动。

**凭证失效后怎么办？**

凭证有效期由服务端控制。失效后「ima 每日福利」会失败并收到邮件提醒——重新执行部署方法的**第 2 步**（同一条工作流）即可，无需其他操作。

**签到结果在哪看？仓库长期没有提交会不会被停用？**

在 Actions →「ima 每日福利」的运行记录里看，每次运行都会打印一行 JSON（含奖励、本周进度与本周算力）。本项目不再回写 `history.jsonl`，日常运行不会产生提交；另有一个「仓库保活」工作流每周一检查一次，距上次提交满 50 天就自动推一个空提交续期——公开仓库连续 60 天没有提交活动会被 GitHub 停用 schedule，这样能一直保住定时任务（需要仓库允许 Actions 写入：Settings → Actions → General → Workflow permissions 选 Read and write，否则保活任务会 403 失败并告警）。

**SMTP 配错了会怎样？**

发件账号必须与 SMTP 服务器属于同一邮箱服务，混用会认证失败：

| 发件邮箱 | `IMA_SMTP_HOST` | `IMA_SMTP_PORT` |
|---|---|---|
| QQ 邮箱 | `smtp.qq.com` | `465` |
| 网易企业邮箱 | `smtphz.qiye.163.com`（华东）或 `smtp.qiye.163.com` | `465` |
| 163 个人邮箱 | `smtp.163.com` | `465` |
| Gmail | `smtp.gmail.com` | `465` |

比如用 QQ 邮箱账号却配了 `smtphz.qiye.163.com`，认证会被拒。**邮件发不出去时工作流会立即失败并报出具体原因**（认证失败 / 域名解析失败 / 发件人被拒 / 端口协议不匹配），不会再空等扫码——云端拿不到二维码，等下去没有意义。收件人可以用 `IMA_MAIL_TO` 单独指定，不必等于发件账号。

## 许可证

本项目采用 [Mozilla Public License 2.0](LICENSE)（MPL-2.0）。
