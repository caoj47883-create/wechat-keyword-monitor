# 第三方代码声明

`wxdb/db.py`（以及 `wxdb/logger.py`、`wxdb/__init__.py` 适配层）源自
**wechatauto-replica 1.3.0.3** 的数据库读取模块，通过读取本机微信 4.x
本地数据库（SQLCipher）实现只读查询；本项目仅做了少量适配（日志桩、导入方式）。

- 原项目许可证：**Apache License 2.0**（见 `LICENSE-APACHE-2.0.txt`）
- 本项目其余代码：MIT（见 `LICENSE`）

使用或再分发时请保留上述许可证与声明。
