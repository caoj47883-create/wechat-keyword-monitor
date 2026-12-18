# 微信关键词筛选 / 本地消息提醒

只读方式读取本机微信（Weixin 4.x）的本地加密数据库，把命中关键词的消息筛出来汇成 HTML 报告；
附带一个可选的桌面弹窗提醒（实时版本默认不启用，需要时手动启动）。

不注入微信进程、不修改任何聊天数据、不联网上报，所有数据留在本机。

## 功能

- **关键词筛选报告**（主功能）：扫描历史消息，输出一份可直接在浏览器里筛选/搜索的 HTML 清单，
  关键词高亮、同一条内容被重复转发时自动合并并标注次数、按会话统计。
- **同步词**：`道法` 也认「道德与法治 / 道德法治」，`文科` 也认「文科生」等（可在配置里改）。
- **可选实时提醒**：右下角桌面弹窗 + 提示音；群聊只在命中关键词时弹窗，私聊始终提醒；
  同一会话连续消息合并为带 `×N` 的弹窗；已读游标持久化，重启不重复提醒。
- **历史查询命令行**：列会话、看某个群/人的近期消息、跨会话搜关键词。

## 环境要求

- Windows 10/11
- 微信电脑版 4.x，**且此时已登录**（数据库密钥在微信进程内存里，需要微信在运行）
- Python 3.10+（建议 64 位，安装时勾选 Add to PATH）

安装依赖：

```bat
pip install -r requirements.txt
```

## 快速开始

1. 确认电脑微信已登录。
2. 双击 **`微信关键词筛选.bat`** → 扫描最近 30 天，生成报告到桌面 `微信关键词命中.html` 并自动打开。

命令行等价的用法：

```bat
python scan.py                 :: 最近 30 天 → 桌面 HTML
python scan.py --days 90       :: 最近 90 天
python scan.py --days 0        :: 全部历史
python scan.py --open          :: 生成后自动打开
python scan.py --days 30 --out D:\report.html
```

报告页面里可以：点顶部的关键词标签只看某个词；在搜索框里按群名/发送者/正文过滤。

### 可选：开启实时提醒

- 启动：双击 `启动提醒.bat`（再次启动会提示并退出，不会重复弹窗）
- 停止：双击 `停止提醒.bat`

实时规则（`config.json` 可改）：

- `only_keywords: true` → 群聊只有命中关键词才弹窗（未命中的仍写进 `messages.jsonl`，历史查询能看到）
- `private_always: true` → 私聊消息始终弹窗
- 命中弹窗左侧橙色条 + 「命中关键词 语文 · 历史」标签，正文自动截取关键词附近一段

### 历史查询

```bat
看历史.bat list                          :: 会话列表
看历史.bat chat 教育联盟 -n 30 --days 7  :: 某个群/人的近期消息（群名写一部分即可）
看历史.bat search 南山 -n 20 --days 3   :: 跨会话搜索
看历史.bat events -n 30                 :: 提醒事件流水
```

## 配置 `config.json`

```json
{
  "poll_seconds": 2.0,
  "sound": true,
  "max_popups": 4,
  "popup_life_ms": 9000,
  "hit_popup_life_ms": 15000,
  "text_max": 240,
  "only_keywords": true,
  "private_always": true,
  "keywords": ["文科", "语文", "历史", "道法", "政治", "地理"],
  "keyword_aliases": { "道法": ["道德与法治", "道德法治", "道法课"] },
  "mute_users": [],
  "mute_groups": [],
  "mute_keywords": [],
  "show_system": false
}
```

改完保存即生效（下次轮询读取）。`scan.py` 读取同一份 `config.json` 里的 `keywords` / `keyword_aliases`。

## 数据目录

数据库目录默认自动探测（读微信配置/注册表/常见位置）。如果你的微信数据目录比较特殊（例如自定义到其他盘），
可设置环境变量 `WECHAT_DB_DIR` 指向 `xwechat_files` 目录，再运行程序；或在代码里改 `DB_DIR`。

程序自己的运行文件都在本目录：

| 文件 | 作用 |
| --- | --- |
| `monitor.py` | 实时提醒主程序（轮询 + 弹窗 + 筛选），`--test` 可看弹窗演示 |
| `keywords.py` | 关键词/同义词匹配、HTML 高亮 |
| `scan.py` | 历史关键词筛选，生成桌面 HTML 报告 |
| `query.py` | 历史查询命令行 |
| `wxdb/` | 数据库解密与消息解析模块 |
| `state.json` | 各会话已读游标（自动生成） |
| `messages.jsonl` | 提醒事件流水（自动生成，含聊天内容，注意别外传） |
| `monitor-error.log` | 出错时的堆栈记录 |

## 原理与限制

- **原理**：微信把聊天记录加密存在本地 SQLCipher 数据库。程序只读扫描微信进程内存中的
  `com.Tencent.WCDB.Config.Cipher` 配置对象，取出各数据库的 32 字节密钥，把库连同 `-wal`
  增量解密到临时目录后用 sqlite3 查询。全程不写微信的原文件，也不注入微信进程。
- **新消息依赖微信在运行**：微信退出后数据库不更新（历史仍可查）。
- **密钥缓存**在 `%TEMP%\wechatauto_db\`。
- **升级微信可能失效**：密钥定位依赖版本偏移，升级后若提示连接失败，需要重新适配常量。
- 仅支持读取，不支持发送消息。

## 合规提示

- 本工具只适合读取**你自己登录的微信账号**在本机的数据；未经允许获取他人聊天记录可能违法。
- 请勿把 `messages.jsonl`、生成的 HTML 报告或截图上传/分享，它们包含真实聊天内容。
- 微信版本升级或账号风控相关风险请自行评估。

## 第三方代码

`wxdb/` 源自 wechatauto-replica（Apache-2.0），详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
本项目其余代码采用 MIT 许可证，见 [`LICENSE`](LICENSE)。
