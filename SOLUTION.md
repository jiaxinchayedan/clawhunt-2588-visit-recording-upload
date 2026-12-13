## 做了什么

按订单 S5-SAI-024 交付拜访录音的分片上传与生命周期管理，代码与证据在 `repo/`，PostgreSQL 实跑日志在 `evidence-server/`：

- 分片上传接口 `POST /api/sai/visits/{visit_id}/recordings`：每片 ≤5 MB，按 `upload_id` + 已收分片号断点续传，`(upload_id, part_no)` 唯一索引防重传；单文件 ≤500 MB、时长 ≤180 分钟（`repo/app/config.py:12-16`、`repo/app/routers/recordings.py:87-99`、`:161-200`）。
- 格式校验只读文件头前 12 字节魔数（m4a / mp3 / wav / aac），扩展名不参与判定（`repo/app/audio_format.py:20-53`）。
- `sai_recording`、`sai_recording_part`、`cleanup_log` 三张表的模型与 Alembic 迁移 0001、0002（`repo/app/models.py:33-120`、`repo/alembic/versions/`）。
- 私有对象存储桶：对象键为 `org_id/site_id/visit_id/uuid`，不含人名或企业名；`public_read=true` 时拒绝启动（`repo/app/routers/recordings.py:115`、`repo/app/storage.py:77-84`）。
- 预签名下载 `GET /api/sai/recordings/{recording_id}/download-url`：有效期 10 分钟，仅上传人、其主管与审计角色（`repo/app/iam.py:75-87`、`repo/app/presign.py:37-64`）。
- 保留期清理任务 `python -m app.tasks.cleanup`：转写完成后按 `SAI_RECORDING_RETENTION_DAYS`（默认 30）写 `retention_until`，逐条删除对象并写 `cleanup_log`（`repo/app/routers/recordings.py:326-330`、`repo/app/tasks/cleanup.py:74-161`）。
- S2-IAM 与对象存储以接口桩提供（`HeaderIAMStub`、`LocalPrivateBucket`），替换位置见 `repo/README.md` 第 7 节。
- 测试与证据：4 个 pytest 文件、11 个检查脚本、`repo/evidence/` 输出与 3 张截图、`repo/openapi.json`、README。

运行环境为本地 Windows + Python 3.14.3 + SQLite 与远程服务器 PostgreSQL 16.16；演示数据全部虚构（org-demo / site-demo / visit-demo / user-*），按 README 第 9 节交付仓库为公开仓库，仓库内不含密钥、客户名称或真实数据。

## 逐条验收对照

1) 把 txt 文件改成 mp3 扩展名上传被拒绝，返回 415
   怎么满足：首片上传时读文件头前 12 字节判定格式，识别不出即返回 415，且在建记录之前拒绝，不落库。
   证据：`repo/app/audio_format.py:42-53`、`repo/app/routers/recordings.py:105-109`、`repo/tests/test_upload.py:62-72`；`repo/evidence/03_check_upload_fake_415.txt`（HTTP 415、该拜访录音记录数 = 0）、`repo/evidence/02_check_magic_bytes.txt`（txt 改名 mp3 被拒绝，wav 头配 .txt 仍通过）。

2) 到期录音在定时任务运行后被删除，状态为 deleted，清理日志有记录
   怎么满足：任务筛选 `retention_until <= now` 且未删除的录音，逐条删除对象、置 `status=deleted`、写 `cleanup_log(result=ok, deleted_at 非空)`。
   证据：`repo/app/tasks/cleanup.py:84-124`、`repo/tests/test_cleanup.py:27-52`；`repo/evidence/09_check_cleanup_due.txt`（子进程实跑：3 条到期全部 deleted、2 条未到期保持 transcribed、cleanup_log 新增 3 条且 result 全为 ok、进程退出码 0）。

3) 模拟对象存储删除失败时产生告警日志，任务退出码非零
   怎么满足：删除抛异常时写 ERROR 级 `ALERT` 日志（含 recording_id 与 object_key）、写 `cleanup_log(result=failed, error 非空)`、该条保持原状态并继续处理后续条目，批次结束返回退出码 1；删除失败为注入的桩异常（模拟）。
   证据：`repo/app/tasks/cleanup.py:102-116` 与 `:161`、`repo/tests/test_cleanup.py:116-140` 与 `:143-200`；`repo/evidence/10_check_cleanup_failure.txt`（第 2 条抛 ClientError：第 1、3 条 deleted、第 2 条保持 transcribed、result=failed 且 error 非空、ERROR 日志含 object_key、进程退出码 1）。

4) 非上传人、非主管、非审计角色请求下载链接返回 403
   怎么满足：`can_download` 只放行同一 org 的上传人、其主管与 auditor，其余一律 403，且在签发之前拒绝，响应不含任何预签名字段。
   证据：`repo/app/iam.py:75-87`、`repo/app/routers/recordings.py:357-359`、`repo/tests/test_presign.py:32-38`；`repo/evidence/07_check_presign_forbidden.txt`（第四人 403 且无预签名字段，上传人 / 主管 / 审计均 200）、`repo/evidence/08_check_presign_ttl.txt`（三种身份 expires_in=600、过期时间差 600.00s）；`evidence-server/pg2588_uvicorn_curl.log`（跨 org 陌生人 HTTP 403）。

## 运行与验证

- 本地 pytest（SQLite）：`repo/test.log` 记录 `34 passed, 1 warning in 1.33s`，failures / errors / skipped 均为 0。
- 11 个检查脚本：`repo/evidence/01_check_env.txt` 至 `11_check_openapi.txt` 全部 `RESULT …: PASS`，由 `repo/checks/run_all.py` 串行执行。
- PostgreSQL 16.16 迁移往返：`alembic upgrade head`、`alembic downgrade -1`、再 `alembic upgrade head`、`alembic current` 退出码均为 0，current 为 `0002_contract_fields (head)`；日志 `evidence-server/pg2588_alembic_roundtrip.log`。
- PostgreSQL 表结构：4 张表（`alembic_version`、`sai_recording`、`sai_recording_part`、`cleanup_log`），`\d` 三张业务表与 `\dT sai_recording_status`（六态）退出码均为 0；日志 `evidence-server/pg2588_psql_schema.log`。
- 真实 uvicorn + curl：`GET /healthz` → HTTP 200；`POST /api/sai/visits/visit-pg2588/recordings`（单分片 wav）→ HTTP 202、`completed=true`、`size_bytes=80`、`format=wav`；上传人 `GET …/download-url` → HTTP 200、`expires_in=600`；跨 org 陌生人同接口 → HTTP 403；随后 psql 查到该记录已落在 PG16（`status=uploaded`，`uploader_id` / `supervisor_id` 已写入）；日志 `evidence-server/pg2588_uvicorn_curl.log`。该次实跑使用 `LocalPrivateBucket` 与 `HeaderIAMStub` 接口桩。
- 服务器 pytest 重跑：`pytest -q` → `34 passed, 1 warning in 0.46s`，退出码 0；日志 `evidence-server/pg2588_pytest.log`。测试夹具按设计使用 SQLite 内存库（`repo/tests/conftest.py:70`、`:89`），该段通过不覆盖 PostgreSQL。
- 清理任务子进程实跑：到期清理退出码 0（`repo/evidence/09_check_cleanup_due.txt`），注入删除失败退出码 1（`repo/evidence/10_check_cleanup_failure.txt`）。
- 截图：`repo/evidence/screenshots/` 下 3 张 PNG 由 `repo/tools/render_text_png.ps1` 把检查脚本输出文本本地渲染而成（默认宽 1600），不是浏览器或设备截图，内容以 `repo/evidence/*.txt` 原文为准。

## 已知限制

1. 对象存储与 S2-IAM 当前为接口桩（`LocalPrivateBucket` 只写 SSE 标记不做真加密、身份取自请求头的 `HeaderIAMStub`、预签名为本地 HMAC 实现），生产接入真实私有桶与 S2-IAM 时按 README 第 7 节的对接点替换。
2. 生产部署必须显式设置 `SAI_PRESIGN_SECRET`，未设置时会回落到代码内的开发默认值（`repo/app/config.py:72-75`）。
3. 清理任务只提供可执行入口与退出码约定，需由外部调度器每日调用 `python -m app.tasks.cleanup`。

## 回滚方式

- 数据库：`alembic downgrade 0001_sai_recording` 再 `alembic downgrade base`（`0002` 的 downgrade 逐表 drop；PostgreSQL 不支持删除枚举值，`failed` 会保留，见 `repo/alembic/versions/0002_contract_fields.py:72-81`）；降级已在 PG16 实跑，`alembic downgrade -1` 退出码 0。
- 任务：停掉调用 `python -m app.tasks.cleanup` 的调度条目即可，无常驻进程。
- 数据：本单只新增表与对象，无历史数据迁移；如需清理，删除桶内 `org_id/site_id/visit_id/uuid` 对象与 `_uploads/` 前缀的分片临时对象（`repo/app/upload_sessions.py:17`）。
- 代码：回退仓库提交，或丢弃本地工作目录中的 `repo/`。
